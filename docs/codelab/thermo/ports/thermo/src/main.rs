//! thermo: the latest reading per zone, served over QNX message passing.
//! Rust port of corpus/thermo/thermo.c, written by hand in the codelab.

use qnx_ipc::{errno, wire_struct, Channel, Event, Wire};
use std::process::ExitCode;

const NAME: &str = "thermo"; // TH_NAME
const ZONES: usize = 4; // TH_ZONES

const SET: u16 = 0x301;
const GET: u16 = 0x302;
const QUIT: u16 = 0x303;

wire_struct! {
    /// `struct th_request`
    struct Request: 8 {
        0 => msg_type: u16,
        2 => zone: u16,
        4 => value: i32,
    }
}

wire_struct! {
    /// `struct th_reading`
    struct Reading: 8 {
        0 => value: i32,
        4 => count: u32,
    }
}

fn main() -> ExitCode {
    let mut value = [0i32; ZONES];
    let mut count = [0u32; ZONES];

    let channel = match Channel::attach(NAME) { // C:30
        Ok(channel) => channel,
        Err(_) => {
            println!("thermo: name_attach failed");
            return ExitCode::from(1);
        }
    };
    println!("thermo: ready");

    loop {
        // C:45 C:49 C:53 receive() detaches a disconnected client, accepts
        // _IO_CONNECT and refuses the other system I/O messages itself.
        let (token, bytes) = match channel.receive() { // C:38
            Ok(Event::Message(token, bytes)) => (token, bytes),
            Ok(_) => continue,
            Err(_) => break,
        };
        let Some(req) = Request::decode(&bytes) else {
            let _ = token.error(errno::EINVAL); // C:57
            continue;
        };
        let zone = req.zone as usize;

        match req.msg_type {
            SET => {
                if zone >= ZONES {
                    let _ = token.error(errno::EINVAL); // C:66
                    continue;
                }
                let previous = Reading { value: value[zone], count: count[zone] };
                value[zone] = req.value;
                count[zone] = count[zone].wrapping_add(1);
                let _ = token.reply_wire(&previous); // C:73
            }
            GET => {
                if zone >= ZONES {
                    // C:80 the C code leaves this client unanswered; dropping
                    // the token answers it with EIO.
                    drop(token);
                    continue;
                }
                if count[zone] == 0 {
                    let _ = token.error(errno::ENOENT); // C:82
                    continue;
                }
                let reading = Reading { value: value[zone], count: count[zone] };
                let _ = token.reply_wire(&reading); // C:87
            }
            QUIT => {
                let _ = token.reply(&[]); // C:91
                break;
            }
            _ => {
                let _ = token.error(errno::ENOSYS); // C:95
            }
        }
    }
    println!("thermo: stopped");
    ExitCode::SUCCESS
}
