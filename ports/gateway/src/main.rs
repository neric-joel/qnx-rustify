// reference port, written by hand (not converter output)
//
// Sensor gateway in Rust: a port of corpus/gateway/gateway.c on top of
// qnx-ipc. `// C:n` comments name the line of the C original each
// message-passing site was ported from; the report pairs the two.
use gateway_proto as gw;
use gateway_proto::{BulkReply, BulkRequest, Header, Priority, SetRequest, Stats, Value, WaitRequest};
use qnx_ipc::{errno, wire, Channel, Event, ReplyToken, Wire};
use std::time::Duration;

struct Waiter {
    token: ReplyToken,
    sensor: u32,
    ticks: u32, // 0 = no timeout
}

#[derive(Default)]
struct Gateway {
    value: [i32; gw::MAX_SENSORS as usize],
    seq: [u32; gw::MAX_SENSORS as usize],
    have: [bool; gw::MAX_SENSORS as usize],
    waiters: Vec<Waiter>,
    stats: Stats,
}

impl Gateway {
    fn store(&mut self, sensor: usize, v: i32) {
        self.value[sensor] = v;
        self.seq[sensor] += 1;
        self.have[sensor] = true;
        let first = self.stats.sets + self.stats.bulk_values == 0;
        if first || v < self.stats.min {
            self.stats.min = v;
        }
        if first || v > self.stats.max {
            self.stats.max = v;
        }
    }

    /// Answers every client that is waiting for this sensor.
    fn wake(&mut self, sensor: u32) {
        let reply = Value { value: self.value[sensor as usize], seq: self.seq[sensor as usize] };
        let (woken, rest): (Vec<Waiter>, Vec<Waiter>) = self.waiters.drain(..).partition(|w| w.sensor == sensor);
        self.waiters = rest;
        for waiter in woken {
            let _ = waiter.token.reply_wire(&reply); // C:69
            self.stats.waiting -= 1;
        }
    }

    fn tick(&mut self) {
        let mut kept = Vec::new();
        for mut waiter in self.waiters.drain(..) {
            if waiter.ticks > 0 {
                waiter.ticks -= 1;
                if waiter.ticks == 0 {
                    let _ = waiter.token.error(errno::ETIMEDOUT); // C:82
                    self.stats.waiting -= 1;
                    println!("gateway: wait on sensor {} timed out", waiter.sensor);
                    continue;
                }
            }
            kept.push(waiter);
        }
        self.waiters = kept;
    }

    fn pulse(&mut self, code: i8, value: i64) {
        match code {
            gw::PULSE_TICK => self.tick(),
            gw::PULSE_RESET => {
                let sensor = value as i32;
                if (sensor as u32) < gw::MAX_SENSORS {
                    self.value[sensor as usize] = 0;
                    self.have[sensor as usize] = false;
                    self.stats.resets += 1;
                    println!("gateway: reset sensor {sensor}");
                }
            }
            _ => {}
        }
    }

    /// Handles one request. Returns `false` when the server should stop.
    fn message(&mut self, token: ReplyToken, bytes: &[u8]) -> bool {
        let Some(hdr) = Header::decode(bytes) else {
            let _ = token.error(errno::EINVAL); // C:190
            return true;
        };
        let sensor = hdr.sensor as usize;
        match hdr.msg_type {
            gw::SET => {
                let Some(req) = SetRequest::decode(bytes).filter(|_| hdr.sensor < gw::MAX_SENSORS) else {
                    let _ = token.error(errno::EINVAL); // C:199
                    return true;
                };
                let previous = if self.have[sensor] { self.value[sensor] } else { 0 };
                self.store(sensor, req.value);
                self.stats.sets += 1;
                let _ = token.reply_wire(&Value { value: previous, seq: self.seq[sensor] }); // C:206
                println!("gateway: set sensor {} = {}", hdr.sensor, req.value);
                self.wake(hdr.sensor);
            }
            gw::GET => {
                if hdr.sensor >= gw::MAX_SENSORS {
                    let _ = token.error(errno::EINVAL); // C:215
                    return true;
                }
                self.stats.gets += 1;
                if !self.have[sensor] {
                    let _ = token.error(errno::ENOENT); // C:220
                    return true;
                }
                let _ = token.reply_wire(&Value { value: self.value[sensor], seq: self.seq[sensor] }); // C:225
            }
            gw::WAIT => {
                let Some(req) = WaitRequest::decode(bytes).filter(|_| hdr.sensor < gw::MAX_SENSORS) else {
                    let _ = token.error(errno::EINVAL); // C:230
                    return true;
                };
                if self.waiters.len() == gw::MAX_WAITERS {
                    // C:237 has no reply on this path. Here the token is dropped,
                    // which answers the client with EIO.
                    println!("gateway: waiter table full, request dropped");
                    return true;
                }
                self.waiters.push(Waiter { token, sensor: hdr.sensor, ticks: req.ticks }); // C:244
                self.stats.waits += 1;
                self.stats.waiting += 1;
            }
            gw::BULK => {
                let Some(req) = BulkRequest::decode(bytes).filter(|_| hdr.sensor < gw::MAX_SENSORS) else {
                    let _ = token.error(errno::EINVAL); // C:257
                    return true;
                };
                if req.count > gw::MAX_BULK {
                    let _ = token.error(errno::E2BIG); // C:261
                    return true;
                }
                // receive() already fetched the whole message (C:271 uses MsgRead).
                let values = &bytes[BulkRequest::SIZE..];
                if values.len() < req.count as usize * 4 {
                    let _ = token.error(errno::EINVAL); // C:273
                    return true;
                }
                let mut reply = BulkReply { stored: req.count, last: 0, sum: 0 };
                for i in 0..req.count as usize {
                    let v: i32 = wire::read(values, i * 4).unwrap_or(0);
                    self.store(sensor, v);
                    self.stats.bulk_values += 1;
                    reply.sum += v as i64;
                    reply.last = v;
                }
                let _ = token.reply_wire(&reply); // C:286
                println!("gateway: bulk sensor {}, {} values", hdr.sensor, reply.stored);
                if reply.stored > 0 {
                    self.wake(hdr.sensor);
                }
            }
            gw::STATS => {
                let _ = token.reply_wire(&self.stats); // C:292
            }
            gw::PRIO => {
                let sender = token.sender_priority();
                let running = qnx_ipc::thread_priority().map(|(_, current)| current).unwrap_or(-1);
                let _ = token.reply_wire(&Priority { sender, running }); // C:300
            }
            gw::CALIBRATE => {
                let _ = token.error(errno::ENOTSUP); // C:304
            }
            gw::QUIT => {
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
}

fn main() {
    let channel = match Channel::attach(gw::NAME) { // C:159
        Ok(channel) => channel,
        Err(e) => {
            println!("gateway: name_attach failed: {e}");
            std::process::exit(1);
        }
    };
    let tick = Duration::from_millis(gw::TICK_MS);
    let _timer = match channel.timer_pulse(gw::PULSE_TICK, 0, tick, tick) { // C:164
        Ok(timer) => timer,
        Err(e) => {
            println!("gateway: timer failed: {e}");
            std::process::exit(1);
        }
    };
    println!("gateway: ready");

    let mut gateway = Gateway::default();
    loop {
        match channel.receive() { // C:171
            Ok(Event::Message(token, bytes)) => {
                if !gateway.message(token, &bytes) {
                    break;
                }
            }
            Ok(Event::Pulse { code, value }) => gateway.pulse(code, value),
            Ok(Event::Unblock(id)) => {
                // C:106: a blocked client was signalled or killed; give its token back.
                if let Some(at) = gateway.waiters.iter().position(|w| w.token.id() == id) {
                    let waiter = gateway.waiters.remove(at);
                    let _ = waiter.token.error(errno::EINTR); // C:111
                    gateway.stats.waiting -= 1;
                    println!("gateway: unblocked a waiter on sensor {}", waiter.sensor);
                }
            }
            Ok(Event::Disconnect { scoid }) => {
                // C:118: qnx-ipc has already detached the scoid (C:125).
                let before = gateway.waiters.len();
                gateway.waiters.retain(|w| w.token.scoid() != scoid);
                gateway.stats.waiting -= (before - gateway.waiters.len()) as u32;
            }
            Err(e) => {
                println!("gateway: MsgReceive failed: {e}");
                break;
            }
        }
    }

    // Nobody may be left blocked on a server that is going away.
    for waiter in gateway.waiters.drain(..) {
        let _ = waiter.token.error(errno::ESRCH); // C:319
    }
}
