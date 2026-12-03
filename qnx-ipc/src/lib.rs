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
