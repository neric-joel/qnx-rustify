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
