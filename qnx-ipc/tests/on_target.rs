//! Tests that need a QNX kernel. They are cross-compiled on the host and run
//! on the target by `qnx-rustify verify` (stage "crate tests").
#![cfg(any(target_os = "qnx", target_os = "nto"))]

use qnx_ipc::{errno, thread_priority, wire_struct, Channel, Connection, Event, Timer};
use std::thread;
use std::time::Duration;

/// Pulse code of the watchdog timer every test arms, so a missing event fails
/// the test instead of hanging the run.
const WATCHDOG: i8 = 120;

fn channel() -> (Channel, Timer) {
    let ch = Channel::create().expect("ChannelCreate");
    let dog = ch.timer_pulse(WATCHDOG, 0, Duration::from_secs(5), Duration::ZERO).expect("watchdog");
    (ch, dog)
}

fn next(ch: &Channel) -> Event {
    match ch.receive().expect("MsgReceive") {
        Event::Pulse { code: WATCHDOG, .. } => panic!("no event within 5 s"),
        event => event,
    }
}

fn next_message(ch: &Channel) -> (qnx_ipc::ReplyToken, Vec<u8>) {
    loop {
        match next(ch) {
            Event::Message(token, bytes) => return (token, bytes),
            Event::Disconnect { .. } => continue,
            other => panic!("expected a message, got {other:?}"),
        }
    }
}

fn os_error(result: std::io::Result<i64>) -> i32 {
    result.expect_err("MsgSend should fail").raw_os_error().unwrap_or(-1)
}

#[test]
fn reply_reaches_the_client() {
    let (ch, _dog) = channel();
    thread::scope(|s| {
        let client = s.spawn(|| {
            let conn = Connection::attach(&ch).unwrap();
            let mut reply = [0u8; 4];
            let status = conn.send(b"ping", &mut reply).unwrap();
            (status, reply)
        });
        let (token, bytes) = next_message(&ch);
        assert_eq!(bytes, b"ping");
        assert_eq!(token.sent_len(), 4);
        assert_eq!(token.reply_capacity(), 4);
        token.reply(b"pong").unwrap();
        assert_eq!(client.join().unwrap(), (0, *b"pong"));
    });
}

#[test]
fn error_sets_the_clients_errno() {
    let (ch, _dog) = channel();
    thread::scope(|s| {
        let client = s.spawn(|| os_error(Connection::attach(&ch).unwrap().send(b"x", &mut [])));
        let (token, _) = next_message(&ch);
        token.error(errno::ENOTSUP).unwrap();
        assert_eq!(client.join().unwrap(), errno::ENOTSUP);
    });
}

#[test]
fn dropped_token_answers_eio() {
    let (ch, _dog) = channel();
    thread::scope(|s| {
        let client = s.spawn(|| os_error(Connection::attach(&ch).unwrap().send(b"x", &mut [])));
        let (token, _) = next_message(&ch);
        drop(token); // a handler that forgot to answer
        assert_eq!(client.join().unwrap(), errno::EIO);
    });
}

#[test]
fn parked_token_can_be_answered_later() {
    let (ch, _dog) = channel();
    thread::scope(|s| {
        let waiter = s.spawn(|| {
            let mut reply = [0u8; 1];
            Connection::attach(&ch).unwrap().send(b"wait", &mut reply).unwrap();
            reply[0]
        });
        let (parked, _) = next_message(&ch);
        let sender = s.spawn(|| Connection::attach(&ch).unwrap().send(b"data", &mut []).unwrap());
        let (token, bytes) = next_message(&ch);
        assert_eq!(bytes, b"data");
        parked.reply(&[7]).unwrap();
        token.reply(&[]).unwrap();
        assert_eq!(waiter.join().unwrap(), 7);
        assert_eq!(sender.join().unwrap(), 0);
    });
}

#[test]
fn long_message_is_completed_with_msgread() {
    let (ch, _dog) = channel();
    let payload: Vec<u8> = (0..5000u32).map(|i| (i % 251) as u8).collect();
    thread::scope(|s| {
        let client = s.spawn(|| Connection::attach(&ch).unwrap().send(&payload, &mut []).unwrap());
        let (token, bytes) = next_message(&ch);
        assert_eq!(bytes.len(), 5000);
        assert!(bytes == payload, "bytes after the first 256 differ");
        token.reply(&[]).unwrap();
        client.join().unwrap();
    });
}

#[test]
fn message_over_the_limit_is_cut_and_reported() {
    let (mut ch, _dog) = channel();
    ch.set_max_message(1024);
    let payload = vec![0xA5u8; 5000];
    thread::scope(|s| {
        let client = s.spawn(|| os_error(Connection::attach(&ch).unwrap().send(&payload, &mut [])));
        let (token, bytes) = next_message(&ch);
        assert_eq!(bytes.len(), 1024);
        assert_eq!(token.sent_len(), 5000);
        token.error(errno::EMSGSIZE).unwrap();
        assert_eq!(client.join().unwrap(), errno::EMSGSIZE);
    });
}

#[test]
fn status_reply_is_returned_by_msgsend() {
    let (ch, _dog) = channel();
    thread::scope(|s| {
        let client = s.spawn(|| Connection::attach(&ch).unwrap().send(b"x", &mut []).unwrap());
        let (token, _) = next_message(&ch);
        token.reply_status(42, &[]).unwrap();
        assert_eq!(client.join().unwrap(), 42);
    });
}

#[test]
fn user_pulse_arrives_with_code_and_value() {
    let (ch, _dog) = channel();
    let conn = Connection::attach(&ch).unwrap();
    conn.pulse(5, 12345).unwrap();
    match next(&ch) {
        Event::Pulse { code: 5, value: 12345 } => {}
        other => panic!("unexpected event {other:?}"),
    }
}

#[test]
fn timer_pulses_repeat() {
    let (ch, _dog) = channel();
    let _timer = ch.timer_pulse(9, 77, Duration::from_millis(20), Duration::from_millis(20)).unwrap();
    for _ in 0..3 {
        match next(&ch) {
            Event::Pulse { code: 9, value: 77 } => {}
            other => panic!("unexpected event {other:?}"),
        }
    }
}

#[test]
fn handler_runs_at_the_senders_priority() {
    let (ch, _dog) = channel();
    thread::scope(|s| {
        let client = s.spawn(|| {
            let (_, current) = thread_priority().unwrap();
            Connection::attach(&ch).unwrap().send(b"x", &mut []).unwrap();
            current
        });
        let (token, _) = next_message(&ch);
        let sender = token.sender_priority();
        let (_, running) = thread_priority().unwrap();
        token.reply(&[]).unwrap();
        let client_priority = client.join().unwrap();
        assert_eq!(sender, client_priority);
        assert_eq!(running, sender);
    });
}

wire_struct! {
    struct Reading: 16 {
        0 => msg_type: u16,
        4 => sensor: u32,
        8 => value: i64,
    }
}

wire_struct! {
    struct Ack: 8 {
        0 => sensor: u32,
        4 => stored: i32,
    }
}

#[test]
fn wire_structs_cross_the_channel() {
    let (ch, _dog) = channel();
    thread::scope(|s| {
        let client = s.spawn(|| {
            let conn = Connection::attach(&ch).unwrap();
            conn.call::<Reading, Ack>(&Reading { msg_type: 0x201, sensor: 3, value: -40 }).unwrap()
        });
        let (token, bytes) = next_message(&ch);
        let reading = <Reading as qnx_ipc::Wire>::decode(&bytes).unwrap();
        assert_eq!(reading, Reading { msg_type: 0x201, sensor: 3, value: -40 });
        token.reply_wire(&Ack { sensor: reading.sensor, stored: reading.value as i32 }).unwrap();
        assert_eq!(client.join().unwrap(), Ack { sensor: 3, stored: -40 });
    });
}

#[test]
fn named_channel_serves_a_name_open_client() {
    let ch = Channel::attach("qnx_ipc_selftest").expect("name_attach");
    let _dog = ch.timer_pulse(WATCHDOG, 0, Duration::from_secs(5), Duration::ZERO).unwrap();
    thread::scope(|s| {
        let client = s.spawn(|| {
            let conn = Connection::open("qnx_ipc_selftest").expect("name_open");
            let mut reply = [0u8; 2];
            conn.send(b"hi", &mut reply).unwrap();
            reply
        });
        let (token, bytes) = next_message(&ch);
        assert_eq!(bytes, b"hi");
        token.reply(b"ok").unwrap();
        assert_eq!(&client.join().unwrap(), b"ok");
    });
}
