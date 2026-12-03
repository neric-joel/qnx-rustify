//! Test client for the sensor gateway, in Rust: the counterpart of
//! `corpus/gateway/gwclient.c`. It reads the same vector files and prints the
//! same transcript lines, so the checker can also run a Rust client against
//! the C server.

use gateway_proto as gw;
use gateway_proto::{BulkReply, BulkRequest, Header, Priority, SetRequest, Stats, Value, WaitRequest};
use qnx_ipc::{errno, Connection, Wire};
use std::io;
use std::sync::Arc;
use std::thread::{self, JoinHandle};
use std::time::Duration;

struct Background {
    index: u32,
    sensor: u32,
    ticks: u32,
    thread: JoinHandle<String>,
}

fn outcome<T>(result: io::Result<T>, show: impl FnOnce(T) -> String) -> String {
    match result {
        Ok(reply) => show(reply),
        Err(e) => format!("error {}", errno::name(e.raw_os_error().unwrap_or(-1))),
    }
}

fn wait(conn: &Connection, sensor: u32, ticks: u32) -> String {
    let request = WaitRequest { msg_type: gw::WAIT, flags: 0, sensor, ticks };
    outcome(conn.call::<_, Value>(&request), |r| format!("ok value={} seq={}", r.value, r.seq))
}

fn header(msg_type: u16, sensor: u32) -> Vec<u8> {
    Header { msg_type, flags: 0, sensor }.to_bytes()
}

fn main() {
    let Some(path) = std::env::args().nth(1) else {
        println!("usage: gwclient <vector file>");
        std::process::exit(2);
    };
    let Ok(vector) = std::fs::read_to_string(&path) else {
        println!("usage: gwclient <vector file>");
        std::process::exit(2);
    };
    let conn = match Connection::open(gw::NAME) {
        Ok(conn) => Arc::new(conn),
        Err(e) => {
            println!("name_open({}) failed: {}", gw::NAME, errno::name(e.raw_os_error().unwrap_or(-1)));
            std::process::exit(1);
        }
    };

    let mut line_no = 0u32;
    let mut background: Vec<Background> = Vec::new();

    for line in vector.lines() {
        let words: Vec<&str> = line.split_whitespace().collect();
        let Some(&cmd) = words.first() else { continue };
        if cmd.starts_with('#') {
            continue;
        }
        let num = |i: usize| -> i64 {
            let text = words.get(i).copied().unwrap_or("0");
            match text.strip_prefix("0x") {
                Some(hex) => i64::from_str_radix(hex, 16).unwrap_or(0),
                None => text.parse().unwrap_or(0),
            }
        };

        match cmd {
            "sleep" => {
                thread::sleep(Duration::from_millis(num(1) as u64));
                continue;
            }
            "join" => {
                for bg in background.drain(..) {
                    let result = bg.thread.join().unwrap_or_else(|_| "error E?".into());
                    println!("{:02} wait sensor={} ticks={} (background) -> {}", bg.index, bg.sensor, bg.ticks, result);
                }
                continue;
            }
            "bg" => {
                if words.get(1) == Some(&"wait") && words.len() >= 4 {
                    line_no += 1;
                    let (sensor, ticks) = (num(2) as u32, num(3) as u32);
                    let conn = Arc::clone(&conn);
                    let thread = thread::spawn(move || wait(&conn, sensor, ticks));
                    background.push(Background { index: line_no, sensor, ticks, thread });
                }
                continue;
            }
            _ => {}
        }

        line_no += 1;
        match cmd {
            "set" => {
                let (sensor, value) = (num(1), num(2));
                let request = SetRequest { msg_type: gw::SET, flags: 0, sensor: sensor as u32, value: value as i32 };
                let out = outcome(conn.call::<_, Value>(&request), |r| format!("ok previous={} seq={}", r.value, r.seq));
                println!("{line_no:02} set sensor={sensor} value={value} -> {out}");
            }
            "get" => {
                let sensor = num(1);
                let mut reply = [0u8; Value::SIZE];
                let out = outcome(conn.send(&header(gw::GET, sensor as u32), &mut reply), |_| {
                    let r = Value::decode(&reply).unwrap_or_default();
                    format!("ok value={} seq={}", r.value, r.seq)
                });
                println!("{line_no:02} get sensor={sensor} -> {out}");
            }
            "wait" => {
                let (sensor, ticks) = (num(1), num(2));
                let out = wait(&conn, sensor as u32, ticks as u32);
                println!("{line_no:02} wait sensor={sensor} ticks={ticks} -> {out}");
            }
            "bulk" => {
                let (sensor, sent) = (num(1), num(2));
                let declared = if words.len() >= 4 { num(3) } else { sent } as u32;
                let mut msg = BulkRequest { msg_type: gw::BULK, flags: 0, sensor: sensor as u32, count: declared }.to_bytes();
                for i in 0..sent {
                    let value = ((i * 37 + sensor * 11) % 1000) as i32 - 300;
                    msg.extend_from_slice(&value.to_ne_bytes());
                }
                let mut reply = [0u8; BulkReply::SIZE];
                let out = outcome(conn.send(&msg, &mut reply), |_| {
                    let r = BulkReply::decode(&reply).unwrap_or_default();
                    format!("ok stored={} last={} sum={}", r.stored, r.last, r.sum)
                });
                println!("{line_no:02} bulk sensor={sensor} sent={sent} declared={declared} -> {out}");
            }
            "stats" => {
                let mut reply = [0u8; Stats::SIZE];
                let out = outcome(conn.send(&header(gw::STATS, 0), &mut reply), |_| {
                    let r = Stats::decode(&reply).unwrap_or_default();
                    format!(
                        "ok sets={} gets={} waits={} bulk_values={} resets={} waiting={} min={} max={}",
                        r.sets, r.gets, r.waits, r.bulk_values, r.resets, r.waiting, r.min, r.max
                    )
                });
                println!("{line_no:02} stats -> {out}");
            }
            "prio" => {
                let mut reply = [0u8; Priority::SIZE];
                let out = outcome(conn.send(&header(gw::PRIO, 0), &mut reply), |_| {
                    let r = Priority::decode(&reply).unwrap_or_default();
                    format!("ok sender={} running={}", r.sender, r.running)
                });
                println!("{line_no:02} prio -> {out}");
            }
            "calibrate" => {
                let sensor = num(1);
                let out = outcome(conn.send(&header(gw::CALIBRATE, sensor as u32), &mut []), |_| "ok".into());
                println!("{line_no:02} calibrate sensor={sensor} -> {out}");
            }
            "raw" => {
                let (msg_type, mut bytes) = (num(1), num(2));
                if !(0..=64).contains(&bytes) {
                    bytes = 64;
                }
                let mut msg = vec![0u8; 64];
                msg[0] = (msg_type & 0xff) as u8;
                msg[1] = ((msg_type >> 8) & 0xff) as u8;
                let out = outcome(conn.send(&msg[..bytes as usize], &mut []), |_| "ok".into());
                println!("{line_no:02} raw type={msg_type:#x} bytes={bytes} -> {out}");
            }
            "pulse" => {
                let sensor = num(1);
                let out = outcome(conn.pulse(gw::PULSE_RESET, sensor), |_| "sent".into());
                println!("{line_no:02} pulse reset sensor={sensor} -> {out}");
            }
            "quit" => {
                let out = outcome(conn.send(&header(gw::QUIT, 0), &mut []), |_| "ok".into());
                println!("{line_no:02} quit -> {out}");
            }
            other => println!("{line_no:02} unknown command: {other}"),
        }
    }
}
