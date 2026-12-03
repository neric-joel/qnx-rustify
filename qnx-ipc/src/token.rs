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
