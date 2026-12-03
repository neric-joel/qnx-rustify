Port of `gateway.c`: same handlers, same checks in the same order. The waiter table holds the `ReplyToken`s, and the full-table WAIT path drops its token, so that client gets EIO.

```rust
//! gateway: sensor gateway, a QNX message-passing server.
//! Safe Rust port of corpus/gateway/gateway.c.

use gateway_proto::{
    BulkReply, BulkRequest, Header, Priority, SetRequest, Stats, Value, WaitRequest, BULK, CALIBRATE, GET,
    MAX_BULK, MAX_SENSORS, MAX_WAITERS, NAME, PRIO, PULSE_RESET, PULSE_TICK, QUIT, SET, STATS, TICK_MS, WAIT,
};
use qnx_ipc::{errno, Channel, ClientId, Event, ReplyToken, Wire};
use std::io;
use std::process::ExitCode;
use std::time::Duration;

/// `struct waiter`: a client parked in GW_WAIT. A slot holding `Some` is `used`.
struct Waiter {
    token: ReplyToken,
    scoid: i32,
    sensor: u32,
    ticks: u32, // 0 = no timeout
}

struct Gateway {
    value: [i32; MAX_SENSORS as usize],
    seq: [u32; MAX_SENSORS as usize],
    have: [bool; MAX_SENSORS as usize],
    waiters: [Option<Waiter>; MAX_WAITERS],
    stats: Stats,
}

/// The text `strerror(errno)` gives, without Rust's " (os error N)" suffix.
fn strerror(e: &io::Error) -> String {
    let s = e.to_string();
    match s.rfind(" (os error ") {
        Some(i) => s[..i].to_string(),
        None => s,
    }
}

impl Gateway {
    fn new() -> Gateway {
        Gateway {
            value: [0; MAX_SENSORS as usize],
            seq: [0; MAX_SENSORS as usize],
            have: [false; MAX_SENSORS as usize],
            waiters: std::array::from_fn(|_| None),
            stats: Stats::default(),
        }
    }

    fn store(&mut self, sensor: u32, v: i32) {
        let s = sensor as usize;
        self.value[s] = v;
        self.seq[s] = self.seq[s].wrapping_add(1);
        self.have[s] = true;
        let first = self.stats.sets.wrapping_add(self.stats.bulk_values) == 0;
        if first || v < self.stats.min {
            self.stats.min = v;
        }
        if first || v > self.stats.max {
            self.stats.max = v;
        }
    }

    /// Answer every client that is waiting for this sensor.
    fn wake(&mut self, sensor: u32) {
        let s = sensor as usize;
        for slot in self.waiters.iter_mut() {
            if matches!(slot, Some(w) if w.sensor == sensor) {
                if let Some(w) = slot.take() {
                    let reply = Value { value: self.value[s], seq: self.seq[s] };
                    let _ = w.token.reply_wire(&reply); // C:69
                    self.stats.waiting = self.stats.waiting.wrapping_sub(1);
                }
            }
        }
    }

    fn tick(&mut self) {
        for slot in self.waiters.iter_mut() {
            let expired = match slot {
                Some(w) if w.ticks > 0 => {
                    w.ticks -= 1;
                    w.ticks == 0
                }
                _ => false,
            };
            if expired {
                if let Some(w) = slot.take() {
                    let _ = w.token.error(errno::ETIMEDOUT); // C:82
                    self.stats.waiting = self.stats.waiting.wrapping_sub(1);
                    println!("gateway: wait on sensor {} timed out", w.sensor);
                }
            }
        }
    }

    fn handle_pulse(&mut self, code: i8, value: i64) {
        match code {
            PULSE_TICK => {
                // C:95
                self.tick();
            }
            PULSE_RESET => {
                // C:98
                let v = value as i32; // sival_int
                if (v as u32) < MAX_SENSORS {
                    self.value[v as usize] = 0;
                    self.have[v as usize] = false;
                    self.stats.resets = self.stats.resets.wrapping_add(1);
                    println!("gateway: reset sensor {}", v);
                }
            }
            _ => {}
        }
    }

    /// A blocked client was signalled or killed. The kernel keeps it blocked
    /// until we answer, so give its rcvid back.
    fn handle_unblock(&mut self, id: ClientId) {
        // C:106
        for slot in self.waiters.iter_mut() {
            if matches!(slot, Some(w) if w.token.id() == id) {
                if let Some(w) = slot.take() {
                    let _ = w.token.error(errno::EINTR); // C:111
                    self.stats.waiting = self.stats.waiting.wrapping_sub(1);
                    println!("gateway: unblocked a waiter on sensor {}", w.sensor);
                }
            }
        }
    }

    fn handle_disconnect(&mut self, scoid: i32) {
        // C:118
        for slot in self.waiters.iter_mut() {
            if matches!(slot, Some(w) if w.scoid == scoid) {
                // C:121 the C code frees the slot without answering; the token is dropped here (EIO to a client that is already gone)
                *slot = None;
                self.stats.waiting = self.stats.waiting.wrapping_sub(1);
            }
        }
        // C:125 ConnectDetach(scoid) has already been done by Channel::receive
    }

    /// Handles one message. Returns false when the server should stop.
    fn handle_message(&mut self, token: ReplyToken, bytes: &[u8]) -> bool {
        // C:182 _IO_CONNECT is answered with an empty reply inside Channel::receive
        // C:186 other _IO_BASE.._IO_MAX messages are refused with ENOSYS inside Channel::receive
        let hdr = match Header::decode(bytes) {
            Some(h) => h,
            None => {
                let _ = token.error(errno::EINVAL); // C:190
                return true;
            }
        };

        match hdr.msg_type {
            SET => {
                let req = match SetRequest::decode(bytes) {
                    Some(r) if r.sensor < MAX_SENSORS => r,
                    _ => {
                        let _ = token.error(errno::EINVAL); // C:199
                        return true;
                    }
                };
                let s = req.sensor as usize;
                let previous = if self.have[s] { self.value[s] } else { 0 };
                self.store(req.sensor, req.value);
                self.stats.sets = self.stats.sets.wrapping_add(1);
                let reply = Value { value: previous, seq: self.seq[s] };
                let _ = token.reply_wire(&reply); // C:206
                println!("gateway: set sensor {} = {}", req.sensor, req.value);
                self.wake(req.sensor);
            }
            GET => {
                if hdr.sensor >= MAX_SENSORS {
                    let _ = token.error(errno::EINVAL); // C:215
                    return true;
                }
                self.stats.gets = self.stats.gets.wrapping_add(1);
                let s = hdr.sensor as usize;
                if !self.have[s] {
                    let _ = token.error(errno::ENOENT); // C:220
                    return true;
                }
                let reply = Value { value: self.value[s], seq: self.seq[s] };
                let _ = token.reply_wire(&reply); // C:225
            }
            WAIT => {
                let req = match WaitRequest::decode(bytes) {
                    Some(r) if r.sensor < MAX_SENSORS => r,
                    _ => {
                        let _ = token.error(errno::EINVAL); // C:230
                        return true;
                    }
                };
                let free = self.waiters.iter().position(|w| w.is_none());
                let i = match free {
                    Some(i) => i,
                    None => {
                        println!("gateway: waiter table full, request dropped");
                        // C:240 the C code leaves this client unanswered; dropping the token answers it with EIO
                        drop(token);
                        return true;
                    }
                };
                self.waiters[i] = Some(Waiter {
                    token, // C:243
                    scoid: 0,
                    sensor: req.sensor,
                    ticks: req.ticks,
                });
                if let Some(w) = self.waiters[i].as_mut() {
                    w.scoid = w.token.scoid();
                }
                self.stats.waits = self.stats.waits.wrapping_add(1);
                self.stats.waiting = self.stats.waiting.wrapping_add(1);
            }
            BULK => {
                let req = match BulkRequest::decode(bytes) {
                    Some(r) if r.sensor < MAX_SENSORS => r,
                    _ => {
                        let _ = token.error(errno::EINVAL); // C:257
                        return true;
                    }
                };
                if req.count > MAX_BULK {
                    let _ = token.error(errno::E2BIG); // C:261
                    return true;
                }
                let need = req.count as usize * std::mem::size_of::<i32>();
                let mut vals: Vec<i32> = Vec::with_capacity(req.count as usize); // C:265
                // The values did not fit in msg; fetch them from the sender.
                let rest = bytes.get(BulkRequest::SIZE..).unwrap_or(&[]);
                let got = rest.len().min(need); // C:271
                if got != need {
                    drop(vals); // C:272
                    let _ = token.error(errno::EINVAL); // C:273
                    return true;
                }
                vals.extend(rest[..need].chunks_exact(4).map(|c| i32::from_ne_bytes([c[0], c[1], c[2], c[3]])));
                let mut reply = BulkReply { stored: req.count, last: 0, sum: 0 };
                for &v in vals.iter() {
                    self.store(req.sensor, v);
                    self.stats.bulk_values = self.stats.bulk_values.wrapping_add(1);
                    reply.sum = reply.sum.wrapping_add(v as i64);
                    reply.last = v;
                }
                drop(vals); // C:285
                let _ = token.reply_wire(&reply); // C:286
                println!("gateway: bulk sensor {}, {} values", req.sensor, reply.stored);
                if reply.stored > 0 {
                    self.wake(req.sensor);
                }
            }
            STATS => {
                let _ = token.reply_wire(&self.stats); // C:292
            }
            PRIO => {
                let (_, running) = qnx_ipc::thread_priority().unwrap_or((0, 0)); // C:297
                let reply = Priority { sender: token.sender_priority(), running };
                let _ = token.reply_wire(&reply); // C:300
            }
            CALIBRATE => {
                let _ = token.error(errno::ENOTSUP); // C:304
            }
            QUIT => {
                let _ = token.reply(&[]); // C:307
                println!("gateway: quit");
                return false;
            }
            _ => {
                let _ = token.error(errno::ENOSYS); // C:312
            }
        }
        true
    }

    /// Nobody may be left blocked on a server that is going away.
    fn shutdown(&mut self) {
        for slot in self.waiters.iter_mut() {
            if let Some(w) = slot.take() {
                let _ = w.token.error(errno::ESRCH); // C:319
            }
        }
    }
}

fn main() -> ExitCode {
    let channel = match Channel::attach(NAME) {
        // C:159
        Ok(c) => c,
        Err(e) => {
            println!("gateway: name_attach failed: {}", strerror(&e));
            return ExitCode::from(1);
        }
    };
    let period = Duration::from_millis(TICK_MS);
    let timer = match channel.timer_pulse(PULSE_TICK, 0, period, period) {
        // C:142
        Ok(t) => t,
        Err(e) => {
            println!("gateway: timer failed: {}", strerror(&e));
            return ExitCode::from(1);
        }
    };
    println!("gateway: ready");

    let mut gw = Gateway::new();
    let mut running = true;
    while running {
        let event = match channel.receive() {
            // C:171
            Ok(ev) => ev,
            Err(e) => {
                println!("gateway: MsgReceive failed: {}", strerror(&e));
                break;
            }
        };
        match event {
            Event::Pulse { code, value } => gw.handle_pulse(code, value), // C:178
            Event::Unblock(id) => gw.handle_unblock(id),
            Event::Disconnect { scoid } => gw.handle_disconnect(scoid),
            Event::Message(token, bytes) => {
                running = gw.handle_message(token, &bytes);
            }
        }
    }

    gw.shutdown();
    drop(timer);
    drop(channel); // C:321
    ExitCode::SUCCESS
}
```
