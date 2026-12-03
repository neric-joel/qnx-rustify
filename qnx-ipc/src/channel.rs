//! The server side: a channel, and the typed events that arrive on it.

use crate::errno;
use crate::sys;
use crate::token::{ClientId, ReplyToken};
use std::ffi::CString;
use std::io;
use std::time::Duration;

/// `_PULSE_CODE_UNBLOCK`: a REPLY-blocked client wants out (signal, timeout or kill).
const PULSE_CODE_UNBLOCK: i8 = -32;
/// `_PULSE_CODE_DISCONNECT`: a client closed its last connection to the channel.
const PULSE_CODE_DISCONNECT: i8 = -33;
/// `_IO_CONNECT`, the message `name_open()` may send first, and the range of
/// system I/O message types (`_IO_BASE..=_IO_MAX`) a name server must refuse.
const IO_CONNECT: u16 = 0x100;
const IO_MAX: u16 = 0x1FF;

/// Bytes received by the first `MsgReceive`. Longer messages are completed
/// with `MsgRead`, so this only decides how often that second call happens.
const HEAD: usize = 256;
/// Default upper bound for one message. See [`Channel::set_max_message`].
const DEFAULT_MAX_MESSAGE: usize = 64 * 1024;

/// What [`Channel::receive`] hands back.
#[derive(Debug)]
pub enum Event {
    /// A client sent a message and is now REPLY-blocked. The token must be
    /// answered, parked for later, or dropped (which answers `EIO`).
    Message(ReplyToken, Vec<u8>),
    /// A pulse from a client or a timer. Pulses never block the sender and
    /// are never answered.
    Pulse { code: i8, value: i64 },
    /// A REPLY-blocked client was hit by a signal, a timeout or a kill. The
    /// kernel keeps it blocked until the server answers, so find the token
    /// whose [`ReplyToken::id`] equals this id and answer or drop it.
    Unblock(ClientId),
    /// A client closed its connection. The crate has already released the
    /// server connection id; drop any tokens parked for
    /// [`ReplyToken::scoid`] `== scoid`.
    Disconnect { scoid: i32 },
}

/// A QNX channel that receives messages and pulses.
#[derive(Debug)]
pub struct Channel {
    chid: i32,
    // Dropped after `chid` is no longer used; detaching the name destroys the channel.
    name: Option<sys::NameHandle>,
    max_message: usize,
}

impl Channel {
    /// Registers `name` with the QNX name service (`name_attach`) so clients
    /// can find the channel with `name_open(name)`, from C or from Rust.
    pub fn attach(name: &str) -> io::Result<Channel> {
        let c_name = CString::new(name).map_err(|_| io::Error::from(io::ErrorKind::InvalidInput))?;
        let (handle, chid) = sys::attach_name(&c_name)?;
        Ok(Channel { chid, name: Some(handle), max_message: DEFAULT_MAX_MESSAGE })
    }

    /// Creates an unnamed channel (`ChannelCreate`) with the unblock and
    /// disconnect flags set, for threads of this process and for timers.
    pub fn create() -> io::Result<Channel> {
        let chid = sys::channel_create(sys::NTO_CHF_UNBLOCK | sys::NTO_CHF_DISCONNECT)?;
        Ok(Channel { chid, name: None, max_message: DEFAULT_MAX_MESSAGE })
    }

    /// The channel id.
    pub fn chid(&self) -> i32 {
        self.chid
    }

    /// Sets the largest message [`receive`](Self::receive) will copy. A longer
    /// message is delivered cut to this size; [`ReplyToken::sent_len`] still
    /// reports what the client sent, so the server can refuse it.
    pub fn set_max_message(&mut self, bytes: usize) {
        self.max_message = bytes;
    }

    /// Blocks until the next message or pulse.
    ///
    /// * The whole message is returned, however long: what did not fit in the
    ///   first receive is fetched with `MsgRead`.
    /// * An interrupted receive (`EINTR`) is retried.
    /// * On a named channel, `_IO_CONNECT` from `name_open` is accepted and
    ///   other system I/O messages are refused with `ENOSYS`, as `name_attach`
    ///   requires. Message types `0x100..=0x1FF` are therefore reserved there.
    /// * Unblock and disconnect pulses arrive as their own [`Event`] variants.
    pub fn receive(&self) -> io::Result<Event> {
        let mut head = [0u8; HEAD];
        loop {
            let (rcvid, info) = match sys::msg_receive(self.chid, &mut head) {
                Ok(received) => received,
                Err(e) if e.kind() == io::ErrorKind::Interrupted => continue,
                Err(e) => return Err(e),
            };
            if rcvid == 0 {
                return Ok(decode_pulse(&head));
            }
            let got = (info.msglen.max(0) as usize).min(HEAD);
            let sent = info.srcmsglen.max(info.msglen).max(0) as usize;
            let token = ReplyToken::new(rcvid, &info, sent);
            if self.name.is_some() && got >= 2 {
                let msg_type = u16::from_ne_bytes([head[0], head[1]]);
                if msg_type == IO_CONNECT {
                    let _ = token.reply(&[]);
                    continue;
                }
                if (IO_CONNECT..=IO_MAX).contains(&msg_type) {
                    let _ = token.error(errno::ENOSYS);
                    continue;
                }
            }
            let want = sent.min(self.max_message);
            let mut bytes = head[..got.min(want)].to_vec();
            if want > got {
                bytes.resize(want, 0);
                match sys::msg_read(rcvid, &mut bytes[got..], got) {
                    Ok(n) => bytes.truncate(got + n),
                    // The client died between the receive and the read. Its
                    // token is dropped and the server carries on.
                    Err(_) => continue,
                }
            }
            return Ok(Event::Message(token, bytes));
        }
    }

    /// Starts a monotonic timer that sends pulse `(code, value)` to this
    /// channel after `first`, then every `period` (zero for a single shot).
    /// The timer stops when the returned [`Timer`] is dropped.
    pub fn timer_pulse(&self, code: i8, value: i32, first: Duration, period: Duration) -> io::Result<Timer> {
        let coid = sys::connect_attach_local(self.chid)?;
        match sys::timer_pulse_create(coid, code, value, first.as_nanos() as u64, period.as_nanos() as u64) {
            Ok(id) => Ok(Timer { id, coid }),
            Err(e) => {
                sys::connect_detach(coid);
                Err(e)
            }
        }
    }
}

fn decode_pulse(buf: &[u8; HEAD]) -> Event {
    let code = buf[sys::PULSE_CODE_OFFSET] as i8;
    let mut value = [0u8; 8];
    value.copy_from_slice(&buf[sys::PULSE_VALUE_OFFSET..sys::PULSE_VALUE_OFFSET + 8]);
    let value = i64::from_ne_bytes(value);
    let mut scoid = [0u8; 4];
    scoid.copy_from_slice(&buf[sys::PULSE_SCOID_OFFSET..sys::PULSE_SCOID_OFFSET + 4]);
    let scoid = i32::from_ne_bytes(scoid);
    match code {
        PULSE_CODE_DISCONNECT => {
            sys::connect_detach(scoid);
            Event::Disconnect { scoid }
        }
        PULSE_CODE_UNBLOCK => Event::Unblock(ClientId(value)),
        _ => Event::Pulse { code, value },
    }
}

impl Drop for Channel {
    fn drop(&mut self) {
        if self.name.is_none() {
            sys::channel_destroy(self.chid);
        }
    }
}

/// A running timer created by [`Channel::timer_pulse`]. Dropping it stops the
/// timer and closes the connection it used.
#[derive(Debug)]
pub struct Timer {
    id: i32,
    coid: i32,
}

impl Drop for Timer {
    fn drop(&mut self) {
        sys::timer_destroy(self.id);
        sys::connect_detach(self.coid);
    }
}
