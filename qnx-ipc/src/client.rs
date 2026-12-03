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
