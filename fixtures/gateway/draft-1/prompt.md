<!-- system prompt -->

You port C programs written for the QNX Neutrino RTOS (QNX SDP 8.0) to safe Rust.

You are given one C program with line numbers, the headers it includes and the Rust code it has to be built on. Reply with one complete Rust source file inside a single ```rust code block. Anything outside that block is ignored.

The port is not judged by reading it. It is compiled with the QNX SDP and run on a QNX target next to the C original, with the same unchanged C test client and the same inputs, and the two are compared: every reply, every error number, every line of standard output and both exit codes. You do not see those inputs.

Rules

1. Behaviour is the contract. Same replies, same error numbers, same text on standard output, same exit code, for every request the C program can receive, including malformed ones. Do not fix, extend or tidy up behaviour. Rules 5 and 6 are the only exceptions.

2. Safe Rust only. No `unsafe`, no `extern`, no `#[link]`, no `#![feature]`, no `include!`. The file is compiled by `rustc --edition 2021` without Cargo, so the only crates are `std` and the ones listed under "Crates you may use".

3. All QNX message passing goes through `qnx_ipc`. Take message layouts from the wire structs you are given and do not redefine them. Use `qnx_ipc::errno` constants, never numeric literals: QNX error numbers are not the Linux ones.

4. Mark every line that ports a message-passing or memory-handling site with a trailing comment `// C:<line>`, where <line> is the line of the C program it came from: MsgReceive, MsgReply, MsgError, MsgRead, name_attach, timer_create, each pulse case, malloc, free, strcpy and the like. One marker per site, on the line that does the work. A reviewer uses the markers to read the two programs side by side, so a wrong line number is worse than none.

5. Where the C program can leave a client without an answer (a path with neither MsgReply nor MsgError), do not copy that. Let the ReplyToken go out of scope, which answers the client with EIO, and put the `// C:<line>` marker of that path on a comment that says so.

6. Where the C program has undefined behaviour, such as writing past a fixed buffer, do what an owned Rust value does naturally, and mark the line.

7. Keep it recognisable: the same handler per message type, the same order of checks, names a reviewer can match. No new features, options or output.

8. Print with `println!` exactly what the C program prints with `printf`.

<!-- user prompt -->

# Port `corpus/gateway/gateway.c` to Rust

A name_attach server that stores sensor values, parks clients for deferred replies, times them out from a timer pulse and reads long bursts with MsgRead.

## Crates you may use

`std`, `qnx_ipc`, `gateway_proto`

## The `qnx_ipc` crate

Its public modules follow. `sys.rs`, the only file with `unsafe`, is left out; you cannot call it.

### qnx-ipc/src/lib.rs

```rust
//! # qnx-ipc
//!
//! Safe Rust for QNX native message passing (`MsgSend` / `MsgReceive` /
//! `MsgReply`), so a C service can be rewritten in Rust while every C client
//! keeps working unchanged.
//!
//! ```no_run
//! use qnx_ipc::{errno, Channel, Event};
//!
//! fn main() -> std::io::Result<()> {
//!     let channel = Channel::attach("echo")?; // C clients: name_open("echo", 0)
//!     loop {
//!         match channel.receive()? {
//!             Event::Message(token, bytes) if bytes.is_empty() => token.error(errno::EINVAL)?,
//!             Event::Message(token, bytes) => token.reply(&bytes)?,
//!             Event::Pulse { .. } | Event::Unblock(_) | Event::Disconnect { .. } => {}
//!         }
//!     }
//! }
//! ```
//!
//! What the types rule out:
//!
//! * **A client left unanswered.** [`ReplyToken`] answers `EIO` when dropped.
//! * **A client answered twice.** `reply` and `error` consume the token.
//! * **A message cut short.** [`Channel::receive`] fetches the rest with `MsgRead`.
//! * **A misread pulse.** Unblock and disconnect pulses are their own [`Event`] variants.
//! * **A layout mismatch with C.** [`wire_struct!`] pins every field to its C
//!   offset and prints a layout a C probe can be diffed against.
//!
//! All `unsafe` code is in `sys.rs`. The crate depends on `std` only: no
//! `libc`, no build script, no proc macro.

pub mod errno;
pub mod wire;

pub use wire::Wire;

#[cfg(any(target_os = "qnx", target_os = "nto"))]
mod channel;
#[cfg(any(target_os = "qnx", target_os = "nto"))]
mod client;
#[cfg(any(target_os = "qnx", target_os = "nto"))]
mod sys;
#[cfg(any(target_os = "qnx", target_os = "nto"))]
mod token;

#[cfg(any(target_os = "qnx", target_os = "nto"))]
pub use channel::{Channel, Event, Timer};
#[cfg(any(target_os = "qnx", target_os = "nto"))]
pub use client::Connection;
#[cfg(any(target_os = "qnx", target_os = "nto"))]
pub use token::{ClientId, ReplyToken};

/// The calling thread's `(assigned priority, current priority)`.
///
/// A QNX server thread runs each message at the sender's priority, so inside
/// a handler the current priority equals [`ReplyToken::sender_priority`].
#[cfg(any(target_os = "qnx", target_os = "nto"))]
pub fn thread_priority() -> std::io::Result<(i32, i32)> {
    sys::thread_priority()
}

/// The layouts of the kernel structs this crate declares by hand, in the text
/// format printed by the C probe (`corpus/probe/layout_probe.c`).
#[cfg(any(target_os = "qnx", target_os = "nto"))]
pub fn kernel_layout_lines() -> Vec<String> {
    sys::layout_lines()
}
```

### qnx-ipc/src/channel.rs

```rust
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
```

### qnx-ipc/src/token.rs

```rust
//! The reply-once token: the type that makes "forgot to answer the client"
//! and "answered the client twice" impossible to write.

use crate::errno;
use crate::sys::{self, MsgInfo, RcvId};
use crate::wire::Wire;
use std::io;

/// Identifies one waiting client. Compare it with the id carried by
/// [`Event::Unblock`](crate::Event::Unblock) to find that client's parked token.
#[derive(Clone, Copy, PartialEq, Eq, Hash, Debug)]
pub struct ClientId(pub(crate) RcvId);

/// Owns one received message until it is answered.
///
/// In C, a server answers a client by passing a bare `rcvid` integer to
/// `MsgReply` or `MsgError`. Nothing stops a handler from returning without
/// doing either (the client then stays REPLY-blocked for good), or from doing
/// it twice.
///
/// A `ReplyToken` closes both holes:
///
/// * [`reply`](Self::reply) and [`error`](Self::error) take `self`, so the
///   token is gone after the first answer and a second one does not compile.
/// * Dropping an unanswered token fails the client's `MsgSend` with `EIO`, so
///   a forgotten code path produces an error the client can see instead of a
///   hang nobody can.
///
/// A token can be moved into a table and answered later (a deferred reply);
/// the same two guarantees hold for as long as it lives.
#[must_use = "an unanswered client stays blocked until this token is answered or dropped"]
#[derive(Debug)]
pub struct ReplyToken {
    rcvid: RcvId,
    scoid: i32,
    pid: i32,
    priority: i16,
    sent_len: usize,
    reply_capacity: usize,
}

impl ReplyToken {
    pub(crate) fn new(rcvid: RcvId, info: &MsgInfo, sent_len: usize) -> ReplyToken {
        ReplyToken {
            rcvid,
            scoid: info.scoid,
            pid: info.pid,
            priority: info.priority,
            sent_len,
            reply_capacity: info.dstmsglen.max(0) as usize,
        }
    }

    /// Gives up ownership without running `Drop`, returning the receive id.
    fn consume(self) -> RcvId {
        let rcvid = self.rcvid;
        std::mem::forget(self);
        rcvid
    }

    /// Answers the client: its `MsgSend` returns 0 and receives `data`.
    pub fn reply(self, data: &[u8]) -> io::Result<()> {
        sys::msg_reply(self.consume(), 0, data)
    }

    /// Answers the client with a [`Wire`] value encoded at its C offsets.
    pub fn reply_wire<T: Wire>(self, value: &T) -> io::Result<()> {
        let bytes = value.to_bytes();
        self.reply(&bytes)
    }

    /// Answers the client with a non-zero `MsgSend` return value.
    pub fn reply_status(self, status: i64, data: &[u8]) -> io::Result<()> {
        sys::msg_reply(self.consume(), status, data)
    }

    /// Fails the client's `MsgSend`: it returns -1 with `errno` set to `errno`.
    pub fn error(self, errno: i32) -> io::Result<()> {
        sys::msg_error(self.consume(), errno)
    }

    /// The id to match against [`Event::Unblock`](crate::Event::Unblock).
    pub fn id(&self) -> ClientId {
        ClientId(self.rcvid)
    }

    /// The server connection id of the sender (`_msg_info.scoid`). Matches the
    /// id carried by [`Event::Disconnect`](crate::Event::Disconnect).
    pub fn scoid(&self) -> i32 {
        self.scoid
    }

    /// The sender's process id (`_msg_info.pid`).
    pub fn sender_pid(&self) -> i32 {
        self.pid
    }

    /// The sender's priority (`_msg_info.priority`). While the message is being
    /// handled, the receiving thread runs at this priority.
    pub fn sender_priority(&self) -> i32 {
        self.priority as i32
    }

    /// How many bytes the client sent, even if fewer were delivered because
    /// the channel's message limit is lower.
    pub fn sent_len(&self) -> usize {
        self.sent_len
    }

    /// How many reply bytes the client has room for (`_msg_info.dstmsglen`).
    pub fn reply_capacity(&self) -> usize {
        self.reply_capacity
    }
}

impl Drop for ReplyToken {
    fn drop(&mut self) {
        // The client may already be gone, in which case the kernel reports
        // ESRCH and there is nobody left to tell.
        let _ = sys::msg_error(self.rcvid, errno::EIO);
    }
}
```

### qnx-ipc/src/client.rs

```rust
//! The client side: a connection to a channel.

use crate::channel::Channel;
use crate::sys;
use crate::wire::Wire;
use std::ffi::CString;
use std::io;

#[derive(Debug)]
enum Kind {
    /// Opened with `name_open`, closed with `name_close`.
    Named,
    /// Attached straight to a channel of this process.
    Local,
}

/// A connection a client sends messages and pulses over.
#[derive(Debug)]
pub struct Connection {
    coid: i32,
    kind: Kind,
}

impl Connection {
    /// Connects to a server that registered `name` with `name_attach`, whether
    /// that server is written in C or in Rust.
    pub fn open(name: &str) -> io::Result<Connection> {
        let c_name = CString::new(name).map_err(|_| io::Error::from(io::ErrorKind::InvalidInput))?;
        let coid = sys::open_name(&c_name)?;
        Ok(Connection { coid, kind: Kind::Named })
    }

    /// Connects to a channel owned by this process.
    pub fn attach(channel: &Channel) -> io::Result<Connection> {
        let coid = sys::connect_attach_local(channel.chid())?;
        Ok(Connection { coid, kind: Kind::Local })
    }

    /// `MsgSend`: sends `msg` and blocks until the server answers. On a reply
    /// the server's status is returned and `reply` holds its bytes. If the
    /// server answered with an error, the `io::Error` carries that errno
    /// (`raw_os_error()`).
    pub fn send(&self, msg: &[u8], reply: &mut [u8]) -> io::Result<i64> {
        sys::msg_send(self.coid, msg, reply)
    }

    /// Sends a [`Wire`] request and decodes a [`Wire`] reply.
    pub fn call<Req: Wire, Rep: Wire>(&self, request: &Req) -> io::Result<Rep> {
        let mut reply = vec![0u8; Rep::SIZE];
        self.send(&request.to_bytes(), &mut reply)?;
        Rep::decode(&reply).ok_or_else(|| io::Error::from(io::ErrorKind::InvalidData))
    }

    /// `MsgSendPulse` at the caller's priority. Never blocks, never answered.
    pub fn pulse(&self, code: i8, value: i64) -> io::Result<()> {
        sys::msg_send_pulse(self.coid, code, value)
    }
}

impl Drop for Connection {
    fn drop(&mut self) {
        match self.kind {
            Kind::Named => sys::close_name(self.coid),
            Kind::Local => sys::connect_detach(self.coid),
        }
    }
}
```

### qnx-ipc/src/wire.rs

```rust
//! Message layouts described once, at their C byte offsets, with no `unsafe`.
//!
//! A C client and a Rust server only interoperate if both agree on every
//! byte of every message. C gets that from a shared header. [`wire_struct!`]
//! is the Rust side of that header: each field is written with the offset the
//! C compiler gave it, and [`Wire::LAYOUT`] lets a probe print those offsets
//! so they can be diffed against `offsetof()` output from qcc on the target.
//!
//! This module has no QNX dependency; its tests run on any host.

/// A fixed-size integer that can be read from and written to message bytes
/// in the machine's native byte order.
pub trait Scalar: Copy {
    const SIZE: usize;
    /// Reads a value from the start of `bytes`. Panics if `bytes` is shorter
    /// than [`SIZE`](Self::SIZE); use [`read`] for a checked version.
    fn get(bytes: &[u8]) -> Self;
    /// Writes the value to the start of `out`.
    fn put(self, out: &mut [u8]);
}

macro_rules! scalar {
    ($($ty:ty),*) => {$(
        impl Scalar for $ty {
            const SIZE: usize = std::mem::size_of::<$ty>();
            fn get(bytes: &[u8]) -> Self {
                let mut raw = [0u8; std::mem::size_of::<$ty>()];
                raw.copy_from_slice(&bytes[..Self::SIZE]);
                <$ty>::from_ne_bytes(raw)
            }
            fn put(self, out: &mut [u8]) {
                out[..Self::SIZE].copy_from_slice(&self.to_ne_bytes());
            }
        }
    )*};
}
scalar!(u8, i8, u16, i16, u32, i32, u64, i64);

/// Reads a scalar at `offset`, or `None` if the message is too short.
pub fn read<T: Scalar>(bytes: &[u8], offset: usize) -> Option<T> {
    let end = offset.checked_add(T::SIZE)?;
    bytes.get(offset..end).map(T::get)
}

/// Writes a scalar at `offset`. Returns `false` if it does not fit.
pub fn write<T: Scalar>(out: &mut [u8], offset: usize, value: T) -> bool {
    match offset.checked_add(T::SIZE).and_then(|end| out.get_mut(offset..end)) {
        Some(slot) => {
            value.put(slot);
            true
        }
        None => false,
    }
}

/// One field of a [`Wire`] type, as a layout probe prints it.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Field {
    pub name: &'static str,
    pub offset: usize,
    pub size: usize,
}

/// A message with a fixed layout shared with C.
pub trait Wire: Sized {
    /// The struct's name on the C side.
    const NAME: &'static str;
    /// `sizeof` the C struct, padding included.
    const SIZE: usize;
    /// Every field with its offset and size.
    const LAYOUT: &'static [Field];

    /// Writes the fields at their offsets. `out` must hold [`SIZE`](Self::SIZE) bytes.
    fn encode(&self, out: &mut [u8]);

    /// Reads the fields, or `None` if `bytes` is shorter than [`SIZE`](Self::SIZE).
    fn decode(bytes: &[u8]) -> Option<Self>;

    /// The encoded message, padding bytes zeroed.
    fn to_bytes(&self) -> Vec<u8> {
        let mut out = vec![0u8; Self::SIZE];
        self.encode(&mut out);
        out
    }

    /// The layout in the text format the C probe prints.
    fn layout_lines() -> Vec<String> {
        let mut lines = vec![format!("{} size={}", Self::NAME, Self::SIZE)];
        for f in Self::LAYOUT {
            lines.push(format!("{}.{} offset={} size={}", Self::NAME, f.name, f.offset, f.size));
        }
        lines
    }
}

/// Declares a message struct and implements [`Wire`] for it.
///
/// ```
/// use qnx_ipc::{wire_struct, Wire};
///
/// wire_struct! {
///     /// `struct set_req` from the C header.
///     pub struct SetReq: 12 {
///         0 => msg_type: u16,
///         4 => sensor: u32,
///         8 => value: i32,
///     }
/// }
///
/// let bytes = SetReq { msg_type: 0x201, sensor: 3, value: -40 }.to_bytes();
/// assert_eq!(bytes.len(), 12);
/// assert_eq!(SetReq::decode(&bytes).unwrap().value, -40);
/// ```
///
/// The number after the colon is `sizeof` the C struct; the number before each
/// `=>` is that field's `offsetof`. A field that would not fit inside the
/// struct fails to compile.
#[macro_export]
macro_rules! wire_struct {
    (
        $(#[$meta:meta])*
        $vis:vis struct $name:ident : $size:literal {
            $( $offset:literal => $field:ident : $ty:ty ),+ $(,)?
        }
    ) => {
        $(#[$meta])*
        #[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
        $vis struct $name {
            $( pub $field: $ty ),+
        }

        impl $crate::Wire for $name {
            const NAME: &'static str = stringify!($name);
            const SIZE: usize = $size;
            const LAYOUT: &'static [$crate::wire::Field] = &[
                $( $crate::wire::Field {
                    name: stringify!($field),
                    offset: $offset,
                    size: <$ty as $crate::wire::Scalar>::SIZE,
                } ),+
            ];

            fn encode(&self, out: &mut [u8]) {
                $( <$ty as $crate::wire::Scalar>::put(self.$field, &mut out[$offset..]); )+
            }

            fn decode(bytes: &[u8]) -> Option<Self> {
                if bytes.len() < $size {
                    return None;
                }
                Some($name {
                    $( $field: <$ty as $crate::wire::Scalar>::get(&bytes[$offset..]) ),+
                })
            }
        }

        const _: () = {
            $( assert!($offset + <$ty as $crate::wire::Scalar>::SIZE <= $size, "field does not fit in the struct"); )+
        };
    };
}

#[cfg(test)]
mod tests {
    use super::*;

    wire_struct! {
        struct Sample: 16 {
            0 => kind: u16,
            2 => flags: u16,
            4 => sensor: u32,
            8 => value: i64,
        }
    }

    #[test]
    fn fields_land_at_their_offsets() {
        let bytes = Sample { kind: 0x0201, flags: 0, sensor: 7, value: -2 }.to_bytes();
        assert_eq!(bytes.len(), 16);
        assert_eq!(&bytes[0..2], &0x0201u16.to_ne_bytes());
        assert_eq!(&bytes[4..8], &7u32.to_ne_bytes());
        assert_eq!(&bytes[8..16], &(-2i64).to_ne_bytes());
    }

    #[test]
    fn decode_reverses_encode() {
        let msg = Sample { kind: 9, flags: 1, sensor: u32::MAX, value: i64::MIN };
        assert_eq!(Sample::decode(&msg.to_bytes()), Some(msg));
    }

    #[test]
    fn short_message_is_refused() {
        assert_eq!(Sample::decode(&[0u8; 15]), None);
    }

    #[test]
    fn checked_read_and_write_respect_bounds() {
        let mut buf = [0u8; 6];
        assert!(write(&mut buf, 2, 0x1234_5678u32));
        assert_eq!(read::<u32>(&buf, 2), Some(0x1234_5678));
        assert!(!write(&mut buf, 4, 1u32));
        assert_eq!(read::<u32>(&buf, 4), None);
        assert_eq!(read::<u16>(&buf, usize::MAX), None);
    }

    #[test]
    fn layout_lines_match_the_probe_format() {
        let lines = Sample::layout_lines();
        assert_eq!(lines[0], "Sample size=16");
        assert_eq!(lines[3], "Sample.sensor offset=4 size=4");
    }
}
```

### qnx-ipc/src/errno.rs

```rust
//! QNX `errno` values (from `errno.h` in SDP 8.0). Several differ from Linux,
//! for example `ENOTSUP` is 48, `ENOSYS` is 89 and `ETIMEDOUT` is 260.

pub const EOK: i32 = 0;
pub const EPERM: i32 = 1;
pub const ENOENT: i32 = 2;
pub const ESRCH: i32 = 3;
pub const EINTR: i32 = 4;
pub const EIO: i32 = 5;
pub const E2BIG: i32 = 7;
pub const EBADF: i32 = 9;
pub const EAGAIN: i32 = 11;
pub const ENOMEM: i32 = 12;
pub const EFAULT: i32 = 14;
pub const EBUSY: i32 = 16;
pub const EEXIST: i32 = 17;
pub const EINVAL: i32 = 22;
pub const ENOSPC: i32 = 28;
pub const ERANGE: i32 = 34;
pub const ENOTSUP: i32 = 48;
pub const ENOSYS: i32 = 89;
pub const EMSGSIZE: i32 = 240;
pub const ETIMEDOUT: i32 = 260;

/// The symbolic name of a QNX errno, for logs and test transcripts.
pub fn name(errno: i32) -> &'static str {
    match errno {
        EOK => "EOK",
        EPERM => "EPERM",
        ENOENT => "ENOENT",
        ESRCH => "ESRCH",
        EINTR => "EINTR",
        EIO => "EIO",
        E2BIG => "E2BIG",
        EBADF => "EBADF",
        EAGAIN => "EAGAIN",
        ENOMEM => "ENOMEM",
        EFAULT => "EFAULT",
        EBUSY => "EBUSY",
        EEXIST => "EEXIST",
        EINVAL => "EINVAL",
        ENOSPC => "ENOSPC",
        ERANGE => "ERANGE",
        ENOTSUP => "ENOTSUP",
        ENOSYS => "ENOSYS",
        EMSGSIZE => "EMSGSIZE",
        ETIMEDOUT => "ETIMEDOUT",
        _ => "E?",
    }
}
```

## Rust code the port builds on

### ports/gateway-proto/src/lib.rs

```rust
//! The sensor gateway's wire protocol: the Rust counterpart of
//! `corpus/gateway/gateway.h`.
//!
//! Written by hand, once, before the server was ported. Every offset below is
//! checked on the target against `offsetof()` from the C header by the layout
//! probe (`corpus/probe/layout_probe.c` vs `ports/probe`).

use qnx_ipc::{wire_struct, Wire};

/// The name the server registers and clients open.
pub const NAME: &str = "sensor_gateway";
pub const MAX_SENSORS: u32 = 16;
pub const MAX_WAITERS: usize = 4;
/// Most values one `BULK` message may carry.
pub const MAX_BULK: u32 = 512;
/// Period of the timeout timer, in milliseconds.
pub const TICK_MS: u64 = 100;

// Message types. 0x100..=0x1FF belong to QNX I/O messages.
pub const SET: u16 = 0x201;
pub const GET: u16 = 0x202;
pub const WAIT: u16 = 0x203;
pub const BULK: u16 = 0x204;
pub const STATS: u16 = 0x205;
pub const PRIO: u16 = 0x206;
pub const CALIBRATE: u16 = 0x207;
pub const QUIT: u16 = 0x208;

// Pulse codes.
/// From a client; the pulse value is the sensor to clear.
pub const PULSE_RESET: i8 = 1;
/// From the server's own timer.
pub const PULSE_TICK: i8 = 2;

wire_struct! {
    /// `struct gw_hdr`: starts every request.
    pub struct Header: 8 {
        0 => msg_type: u16,
        2 => flags: u16,
        4 => sensor: u32,
    }
}

wire_struct! {
    /// `struct gw_set`
    pub struct SetRequest: 12 {
        0 => msg_type: u16,
        2 => flags: u16,
        4 => sensor: u32,
        8 => value: i32,
    }
}

wire_struct! {
    /// `struct gw_wait`. `ticks == 0` waits for ever.
    pub struct WaitRequest: 12 {
        0 => msg_type: u16,
        2 => flags: u16,
        4 => sensor: u32,
        8 => ticks: u32,
    }
}

wire_struct! {
    /// `struct gw_bulk`, followed by `count` `i32` values.
    pub struct BulkRequest: 12 {
        0 => msg_type: u16,
        2 => flags: u16,
        4 => sensor: u32,
        8 => count: u32,
    }
}

wire_struct! {
    /// `struct gw_value`: reply to `SET` (the previous value), `GET` and `WAIT`.
    pub struct Value: 8 {
        0 => value: i32,
        4 => seq: u32,
    }
}

wire_struct! {
    /// `struct gw_bulk_reply`
    pub struct BulkReply: 16 {
        0 => stored: u32,
        4 => last: i32,
        8 => sum: i64,
    }
}

wire_struct! {
    /// `struct gw_stats`
    pub struct Stats: 32 {
        0 => sets: u32,
        4 => gets: u32,
        8 => waits: u32,
        12 => bulk_values: u32,
        16 => resets: u32,
        20 => waiting: u32,
        24 => min: i32,
        28 => max: i32,
    }
}

wire_struct! {
    /// `struct gw_prio`
    pub struct Priority: 8 {
        0 => sender: i32,
        4 => running: i32,
    }
}

/// The layout of every message, in the order the C probe prints them.
pub fn layout_lines() -> Vec<String> {
    [
        Header::layout_lines(),
        SetRequest::layout_lines(),
        WaitRequest::layout_lines(),
        BulkRequest::layout_lines(),
        Value::layout_lines(),
        BulkReply::layout_lines(),
        Stats::layout_lines(),
        Priority::layout_lines(),
    ]
    .concat()
}
```

These are available as the crate `gateway_proto`.

## C headers

### corpus/gateway/gateway.h

```c
/* gateway.h - wire protocol of the sensor gateway.
 *
 * Shared by the C server and every C client. The Rust side describes the same
 * bytes in ports/gateway_proto.rs; corpus/probe/layout_probe.c prints the
 * layout so the two can be compared on the target.
 */
#ifndef GATEWAY_H
#define GATEWAY_H

#include <stdint.h>
#include <sys/neutrino.h>

#define GW_NAME         "sensor_gateway"   /* name_attach / name_open */
#define GW_MAX_SENSORS  16
#define GW_MAX_WAITERS  4
#define GW_MAX_BULK     512                /* values in one GW_BULK message */
#define GW_TICK_MS      100                /* period of the timeout timer */

/* Message types. 0x100..0x1FF belong to QNX I/O messages (_IO_BASE.._IO_MAX). */
#define GW_SET          0x201   /* store one value                  -> gw_value (previous)  */
#define GW_GET          0x202   /* read the latest value            -> gw_value             */
#define GW_WAIT         0x203   /* block until the next GW_SET      -> gw_value, or timeout */
#define GW_BULK         0x204   /* store a burst of values          -> gw_bulk_reply        */
#define GW_STATS        0x205   /* counters                         -> gw_stats             */
#define GW_PRIO         0x206   /* priorities seen by the handler   -> gw_prio              */
#define GW_CALIBRATE    0x207   /* not supported on this build      -> ENOTSUP              */
#define GW_QUIT         0x208   /* stop the server                  -> empty reply          */

/* Pulses. */
#define GW_PULSE_RESET  (_PULSE_CODE_MINAVAIL + 1)   /* from a client; value = sensor */
#define GW_PULSE_TICK   (_PULSE_CODE_MINAVAIL + 2)   /* from the server's own timer   */

struct gw_hdr {
    uint16_t type;
    uint16_t flags;
    uint32_t sensor;
};

struct gw_set {
    struct gw_hdr hdr;
    int32_t value;
};

struct gw_wait {
    struct gw_hdr hdr;
    uint32_t ticks;             /* give up after this many ticks; 0 = wait for ever */
};

struct gw_bulk {
    struct gw_hdr hdr;
    uint32_t count;             /* followed by count int32_t values */
};

struct gw_value {
    int32_t value;
    uint32_t seq;               /* number of values stored for this sensor so far */
};

struct gw_bulk_reply {
    uint32_t stored;
    int32_t last;
    int64_t sum;
};

struct gw_stats {
    uint32_t sets;
    uint32_t gets;
    uint32_t waits;
    uint32_t bulk_values;
    uint32_t resets;
    uint32_t waiting;           /* clients blocked in GW_WAIT right now */
    int32_t min;
    int32_t max;
};

struct gw_prio {
    int32_t sender;             /* _msg_info.priority of the request            */
    int32_t running;            /* priority the handler thread is running at    */
};

#endif
```

## The C program

The number before each `|` is the line number to use in `// C:<line>` markers.

### corpus/gateway/gateway.c

```c
   1 | /* gateway.c - sensor gateway: a QNX message-passing server in C.
   2 |  *
   3 |  * Clients find it with name_open("sensor_gateway") and talk to it with
   4 |  * MsgSend. It keeps the latest value of each sensor, lets clients block until
   5 |  * a sensor changes (deferred replies with a timeout driven by a timer pulse),
   6 |  * accepts bursts of values that are longer than its receive buffer (MsgRead),
   7 |  * and handles the unblock and disconnect pulses that name_attach turns on.
   8 |  *
   9 |  * This is the "before" program of the QNX Rustify corpus. It is written the
  10 |  * way such services usually are, and it contains one seeded fault of the kind
  11 |  * a migration is meant to surface: see the GW_WAIT handler.
  12 |  */
  13 | #include <errno.h>
  14 | #include <limits.h>
  15 | #include <pthread.h>
  16 | #include <stdio.h>
  17 | #include <stdlib.h>
  18 | #include <string.h>
  19 | #include <time.h>
  20 | #include <sys/dispatch.h>
  21 | #include <sys/iomsg.h>
  22 | #include <sys/neutrino.h>
  23 | #include <sys/siginfo.h>
  24 | 
  25 | #include "gateway.h"
  26 | 
  27 | typedef union {
  28 |     uint16_t type;
  29 |     struct gw_hdr hdr;
  30 |     struct gw_set set;
  31 |     struct gw_wait wait;
  32 |     struct gw_bulk bulk;
  33 |     struct _pulse pulse;
  34 | } gw_msg_t;
  35 | 
  36 | struct waiter {
  37 |     int used;
  38 |     rcvid_t rcvid;
  39 |     int scoid;
  40 |     uint32_t sensor;
  41 |     uint32_t ticks;             /* 0 = no timeout */
  42 | };
  43 | 
  44 | static int32_t value[GW_MAX_SENSORS];
  45 | static uint32_t seq[GW_MAX_SENSORS];
  46 | static int have[GW_MAX_SENSORS];
  47 | static struct waiter waiters[GW_MAX_WAITERS];
  48 | static struct gw_stats stats;
  49 | 
  50 | static void store(uint32_t sensor, int32_t v)
  51 | {
  52 |     value[sensor] = v;
  53 |     seq[sensor]++;
  54 |     have[sensor] = 1;
  55 |     if (stats.sets + stats.bulk_values == 0 || v < stats.min) stats.min = v;
  56 |     if (stats.sets + stats.bulk_values == 0 || v > stats.max) stats.max = v;
  57 | }
  58 | 
  59 | /* Answer every client that is waiting for this sensor. */
  60 | static void wake(uint32_t sensor)
  61 | {
  62 |     struct gw_value reply;
  63 |     int i;
  64 | 
  65 |     for (i = 0; i < GW_MAX_WAITERS; i++) {
  66 |         if (waiters[i].used && waiters[i].sensor == sensor) {
  67 |             reply.value = value[sensor];
  68 |             reply.seq = seq[sensor];
  69 |             MsgReply(waiters[i].rcvid, EOK, &reply, sizeof reply);
  70 |             waiters[i].used = 0;
  71 |             stats.waiting--;
  72 |         }
  73 |     }
  74 | }
  75 | 
  76 | static void tick(void)
  77 | {
  78 |     int i;
  79 | 
  80 |     for (i = 0; i < GW_MAX_WAITERS; i++) {
  81 |         if (waiters[i].used && waiters[i].ticks > 0 && --waiters[i].ticks == 0) {
  82 |             MsgError(waiters[i].rcvid, ETIMEDOUT);
  83 |             waiters[i].used = 0;
  84 |             stats.waiting--;
  85 |             printf("gateway: wait on sensor %u timed out\n", waiters[i].sensor);
  86 |         }
  87 |     }
  88 | }
  89 | 
  90 | static void handle_pulse(const struct _pulse *p)
  91 | {
  92 |     int i;
  93 | 
  94 |     switch (p->code) {
  95 |     case GW_PULSE_TICK:
  96 |         tick();
  97 |         break;
  98 |     case GW_PULSE_RESET:
  99 |         if ((uint32_t)p->value.sival_int < GW_MAX_SENSORS) {
 100 |             value[p->value.sival_int] = 0;
 101 |             have[p->value.sival_int] = 0;
 102 |             stats.resets++;
 103 |             printf("gateway: reset sensor %d\n", p->value.sival_int);
 104 |         }
 105 |         break;
 106 |     case _PULSE_CODE_UNBLOCK:
 107 |         /* A blocked client was signalled or killed. The kernel keeps it
 108 |          * blocked until we answer, so give its rcvid back. */
 109 |         for (i = 0; i < GW_MAX_WAITERS; i++) {
 110 |             if (waiters[i].used && waiters[i].rcvid == p->value.sival_long) {
 111 |                 MsgError(waiters[i].rcvid, EINTR);
 112 |                 waiters[i].used = 0;
 113 |                 stats.waiting--;
 114 |                 printf("gateway: unblocked a waiter on sensor %u\n", waiters[i].sensor);
 115 |             }
 116 |         }
 117 |         break;
 118 |     case _PULSE_CODE_DISCONNECT:
 119 |         for (i = 0; i < GW_MAX_WAITERS; i++) {
 120 |             if (waiters[i].used && waiters[i].scoid == p->scoid) {
 121 |                 waiters[i].used = 0;
 122 |                 stats.waiting--;
 123 |             }
 124 |         }
 125 |         ConnectDetach(p->scoid);
 126 |         break;
 127 |     default:
 128 |         break;
 129 |     }
 130 | }
 131 | 
 132 | static int start_tick_timer(int chid)
 133 | {
 134 |     struct sigevent ev;
 135 |     struct itimerspec it;
 136 |     timer_t id;
 137 |     int coid;
 138 | 
 139 |     coid = ConnectAttach(0, 0, chid, _NTO_SIDE_CHANNEL, 0);
 140 |     if (coid == -1) return -1;
 141 |     SIGEV_PULSE_INIT(&ev, coid, SIGEV_PULSE_PRIO_INHERIT, GW_PULSE_TICK, 0);
 142 |     if (timer_create(CLOCK_MONOTONIC, &ev, &id) == -1) return -1;
 143 |     it.it_value.tv_sec = 0;
 144 |     it.it_value.tv_nsec = GW_TICK_MS * 1000000L;
 145 |     it.it_interval = it.it_value;
 146 |     return timer_settime(id, 0, &it, NULL);
 147 | }
 148 | 
 149 | int main(void)
 150 | {
 151 |     name_attach_t *att;
 152 |     struct _msg_info info;
 153 |     struct sched_param sp;
 154 |     gw_msg_t msg;
 155 |     rcvid_t rcvid;
 156 |     int policy, i, running = 1;
 157 | 
 158 |     setvbuf(stdout, NULL, _IOLBF, 0);
 159 |     att = name_attach(NULL, GW_NAME, 0);
 160 |     if (att == NULL) {
 161 |         printf("gateway: name_attach failed: %s\n", strerror(errno));
 162 |         return 1;
 163 |     }
 164 |     if (start_tick_timer(att->chid) == -1) {
 165 |         printf("gateway: timer failed: %s\n", strerror(errno));
 166 |         return 1;
 167 |     }
 168 |     printf("gateway: ready\n");
 169 | 
 170 |     while (running) {
 171 |         rcvid = MsgReceive(att->chid, &msg, sizeof msg, &info);
 172 |         if (rcvid == -1) {
 173 |             if (errno == EINTR) continue;
 174 |             printf("gateway: MsgReceive failed: %s\n", strerror(errno));
 175 |             break;
 176 |         }
 177 |         if (rcvid == 0) {
 178 |             handle_pulse(&msg.pulse);
 179 |             continue;
 180 |         }
 181 |         if (msg.type == _IO_CONNECT) {          /* sent by name_open on some setups */
 182 |             MsgReply(rcvid, EOK, NULL, 0);
 183 |             continue;
 184 |         }
 185 |         if (msg.type >= _IO_BASE && msg.type <= _IO_MAX) {
 186 |             MsgError(rcvid, ENOSYS);
 187 |             continue;
 188 |         }
 189 |         if (info.msglen < (ssize_t)sizeof msg.hdr) {
 190 |             MsgError(rcvid, EINVAL);
 191 |             continue;
 192 |         }
 193 | 
 194 |         switch (msg.type) {
 195 |         case GW_SET: {
 196 |             struct gw_value reply;
 197 | 
 198 |             if (info.msglen < (ssize_t)sizeof msg.set || msg.hdr.sensor >= GW_MAX_SENSORS) {
 199 |                 MsgError(rcvid, EINVAL);
 200 |                 break;
 201 |             }
 202 |             reply.value = have[msg.hdr.sensor] ? value[msg.hdr.sensor] : 0;
 203 |             store(msg.hdr.sensor, msg.set.value);
 204 |             stats.sets++;
 205 |             reply.seq = seq[msg.hdr.sensor];
 206 |             MsgReply(rcvid, EOK, &reply, sizeof reply);
 207 |             printf("gateway: set sensor %u = %d\n", msg.hdr.sensor, msg.set.value);
 208 |             wake(msg.hdr.sensor);
 209 |             break;
 210 |         }
 211 |         case GW_GET: {
 212 |             struct gw_value reply;
 213 | 
 214 |             if (msg.hdr.sensor >= GW_MAX_SENSORS) {
 215 |                 MsgError(rcvid, EINVAL);
 216 |                 break;
 217 |             }
 218 |             stats.gets++;
 219 |             if (!have[msg.hdr.sensor]) {
 220 |                 MsgError(rcvid, ENOENT);
 221 |                 break;
 222 |             }
 223 |             reply.value = value[msg.hdr.sensor];
 224 |             reply.seq = seq[msg.hdr.sensor];
 225 |             MsgReply(rcvid, EOK, &reply, sizeof reply);
 226 |             break;
 227 |         }
 228 |         case GW_WAIT:
 229 |             if (info.msglen < (ssize_t)sizeof msg.wait || msg.hdr.sensor >= GW_MAX_SENSORS) {
 230 |                 MsgError(rcvid, EINVAL);
 231 |                 break;
 232 |             }
 233 |             for (i = 0; i < GW_MAX_WAITERS; i++) {
 234 |                 if (!waiters[i].used) break;
 235 |             }
 236 |             if (i == GW_MAX_WAITERS) {
 237 |                 /* SEEDED FAULT: no MsgReply and no MsgError on this path.
 238 |                  * The client stays REPLY-blocked until the server exits. */
 239 |                 printf("gateway: waiter table full, request dropped\n");
 240 |                 break;
 241 |             }
 242 |             waiters[i].used = 1;
 243 |             waiters[i].rcvid = rcvid;
 244 |             waiters[i].scoid = info.scoid;
 245 |             waiters[i].sensor = msg.hdr.sensor;
 246 |             waiters[i].ticks = msg.wait.ticks;
 247 |             stats.waits++;
 248 |             stats.waiting++;
 249 |             break;
 250 |         case GW_BULK: {
 251 |             struct gw_bulk_reply reply;
 252 |             int32_t *vals;
 253 |             size_t need;
 254 |             uint32_t n;
 255 | 
 256 |             if (info.msglen < (ssize_t)sizeof msg.bulk || msg.hdr.sensor >= GW_MAX_SENSORS) {
 257 |                 MsgError(rcvid, EINVAL);
 258 |                 break;
 259 |             }
 260 |             if (msg.bulk.count > GW_MAX_BULK) {
 261 |                 MsgError(rcvid, E2BIG);
 262 |                 break;
 263 |             }
 264 |             need = msg.bulk.count * sizeof(int32_t);
 265 |             vals = malloc(need ? need : 1);
 266 |             if (vals == NULL) {
 267 |                 MsgError(rcvid, ENOMEM);
 268 |                 break;
 269 |             }
 270 |             /* The values did not fit in msg; fetch them from the sender. */
 271 |             if (MsgRead(rcvid, vals, need, sizeof msg.bulk) != (ssize_t)need) {
 272 |                 free(vals);
 273 |                 MsgError(rcvid, EINVAL);
 274 |                 break;
 275 |             }
 276 |             reply.stored = msg.bulk.count;
 277 |             reply.last = 0;
 278 |             reply.sum = 0;
 279 |             for (n = 0; n < msg.bulk.count; n++) {
 280 |                 store(msg.hdr.sensor, vals[n]);
 281 |                 stats.bulk_values++;
 282 |                 reply.sum += vals[n];
 283 |                 reply.last = vals[n];
 284 |             }
 285 |             free(vals);
 286 |             MsgReply(rcvid, EOK, &reply, sizeof reply);
 287 |             printf("gateway: bulk sensor %u, %u values\n", msg.hdr.sensor, reply.stored);
 288 |             if (reply.stored > 0) wake(msg.hdr.sensor);
 289 |             break;
 290 |         }
 291 |         case GW_STATS:
 292 |             MsgReply(rcvid, EOK, &stats, sizeof stats);
 293 |             break;
 294 |         case GW_PRIO: {
 295 |             struct gw_prio reply;
 296 | 
 297 |             pthread_getschedparam(pthread_self(), &policy, &sp);
 298 |             reply.sender = info.priority;
 299 |             reply.running = sp.sched_curpriority;
 300 |             MsgReply(rcvid, EOK, &reply, sizeof reply);
 301 |             break;
 302 |         }
 303 |         case GW_CALIBRATE:
 304 |             MsgError(rcvid, ENOTSUP);
 305 |             break;
 306 |         case GW_QUIT:
 307 |             MsgReply(rcvid, EOK, NULL, 0);
 308 |             printf("gateway: quit\n");
 309 |             running = 0;
 310 |             break;
 311 |         default:
 312 |             MsgError(rcvid, ENOSYS);
 313 |             break;
 314 |         }
 315 |     }
 316 | 
 317 |     /* Nobody may be left blocked on a server that is going away. */
 318 |     for (i = 0; i < GW_MAX_WAITERS; i++) {
 319 |         if (waiters[i].used) MsgError(waiters[i].rcvid, ESRCH);
 320 |     }
 321 |     name_detach(att, 0);
 322 |     return 0;
 323 | }
```

The server registers the name `sensor_gateway`. It is started without arguments and stopped by its own quit message.
