---
id: qnx-msgsend-server-from-c-to-rust
title: Move a QNX MsgSend Server from C to Rust
summary: Port a small name_attach server to safe Rust with the qnx-ipc crate, keep its C client unchanged, and check on a QNX 8.0 target that both servers give the same answers.
categories: Rust
tags: intermediate
platforms: x86_64 virtual machine
published: 2026-12-02
featured: false
status: draft
authors: Neric Joel A
feedback_link: https://github.com/qnx/codelabs/issues
---

# Move a QNX MsgSend Server from C to Rust

## Overview
Duration: 2:00

A QNX service written in C talks to its clients with `MsgSend`, `MsgReceive` and `MsgReply`. If you rewrite the server in Rust, every C client that already uses it has to keep working without being touched. This codelab does that for one small server and then checks the result on a QNX 8.0 target instead of trusting it.

### What you'll build

- A thermostat server in C that registers a name and answers three message types.
- The same server in safe Rust, built on the `qnx-ipc` crate, with no `unsafe` in it.
- A set of test cases that the unchanged C client runs against both servers on the target.

### What you'll learn

- How a `MsgReceive` loop maps onto `Channel::receive()` and a `ReplyToken`.
- How to describe a C message struct in Rust so both sides agree on every byte.
- Why a forgotten `MsgReply` is a hang in C and an error code in Rust.
- How to read the report that compares the two servers, and how it looks when a port is wrong.

### What you'll need

- QNX SDP 8.0 with the Rust toolchain from QNX Software Center.
- A QNX 8.0 target you can reach with SSH. An x86_64 virtual machine from `mkqnximage` is enough.
- Python 3.11 or later and an OpenSSH client on the host.
- Some C and some Rust. You do not need to have written QNX message passing before.

## Get the checker ready
Duration: 5:00

Clone the QNX Rustify repository into a path **without spaces**. The QNX linker fails on paths that contain one.

Open `rustify.toml` in the repository root and set three things: where the SDP is, the address of your target, and the private SSH key that logs in to it.

```toml
[sdp]
root = "D:/qnx800"

[target]
host = "192.168.56.101"
user = "root"
key = "D:/qnxvm/key/qnxvm_key"
```

Then ask the tool what it thinks of your setup:

```console
python -m rustify doctor
```

`doctor` compiles and links a Rust hello world for the target, copies it over and runs it. Go on when the last line says `0 to fix`. Lines marked `note` do not stop you. If something is marked for fixing, the line below it says what to do; `docs/SETUP.md` in the repository covers the SDP, the virtual machine and the SSH option that Windows needs.

You will not call `qcc`, `rustc`, `scp` or `ssh` yourself in this codelab. The checker does the building, the copying and the running.

## Write the C server
Duration: 6:00

The finished files for every step are in `docs/codelab/thermo/`, laid out like the repository. You can type them or copy them.

Start with the header the server and its client share. Create `corpus/thermo/thermo.h`:

```c
#ifndef THERMO_H
#define THERMO_H

#include <stddef.h>
#include <stdint.h>

#define TH_NAME   "thermo"      /* name_attach / name_open */
#define TH_ZONES  4

/* Message types. 0x100..0x1FF belong to QNX I/O messages, so start above them. */
#define TH_SET   0x301          /* store a reading     -> th_reading (the previous one) */
#define TH_GET   0x302          /* read the latest one -> th_reading, or ENOENT         */
#define TH_QUIT  0x303          /* stop the server     -> empty reply                   */

struct th_request {
    uint16_t type;
    uint16_t zone;
    int32_t  value;             /* tenths of a degree; used by TH_SET only */
};

struct th_reading {
    int32_t  value;
    uint32_t count;             /* readings stored for this zone so far */
};

/* The layout a client and a server have to agree on, checked by the compiler. */
_Static_assert(sizeof(struct th_request) == 8, "th_request size");
_Static_assert(offsetof(struct th_request, zone) == 2, "th_request.zone");
_Static_assert(offsetof(struct th_request, value) == 4, "th_request.value");
_Static_assert(sizeof(struct th_reading) == 8, "th_reading size");
_Static_assert(offsetof(struct th_reading, count) == 4, "th_reading.count");

#endif
```

The asserts at the end look like decoration. They are the numbers you will type into the Rust port later, and here the C compiler confirms them.

Now the server. Create `corpus/thermo/thermo.c`. Keep the comment at the top: the port will refer to this file by line number.

```c
/* thermo.c - a small QNX message-passing server: the latest reading per zone.
 *
 * Written for the codelab. It has one deliberate bug, marked SEEDED FAULT.
 */
#include <errno.h>
#include <stdio.h>
#include <sys/dispatch.h>
#include <sys/iomsg.h>
#include <sys/neutrino.h>

#include "thermo.h"

typedef union {
    uint16_t type;
    struct _pulse pulse;
    struct th_request req;
} th_msg_t;

int main(void)
{
    static int32_t value[TH_ZONES];
    static uint32_t count[TH_ZONES];
    name_attach_t *att;
    struct _msg_info info;
    th_msg_t msg;
    rcvid_t rcvid;
    int running = 1;

    setvbuf(stdout, NULL, _IOLBF, 0);
    att = name_attach(NULL, TH_NAME, 0);
    if (att == NULL) {
        printf("thermo: name_attach failed\n");
        return 1;
    }
    printf("thermo: ready\n");

    while (running) {
        rcvid = MsgReceive(att->chid, &msg, sizeof msg, &info);
        if (rcvid == -1) {
            if (errno == EINTR) continue;
            break;
        }
        if (rcvid == 0) {                               /* a pulse */
            if (msg.pulse.code == _PULSE_CODE_DISCONNECT)
                ConnectDetach(msg.pulse.scoid);
            continue;
        }
        if (msg.type == _IO_CONNECT) {                  /* sent by name_open on some setups */
            MsgReply(rcvid, EOK, NULL, 0);
            continue;
        }
        if (msg.type >= _IO_BASE && msg.type <= _IO_MAX) {
            MsgError(rcvid, ENOSYS);
            continue;
        }
        if (info.msglen < (ssize_t)sizeof msg.req) {
            MsgError(rcvid, EINVAL);
            continue;
        }

        switch (msg.type) {
        case TH_SET: {
            struct th_reading previous;

            if (msg.req.zone >= TH_ZONES) {
                MsgError(rcvid, EINVAL);
                break;
            }
            previous.value = value[msg.req.zone];
            previous.count = count[msg.req.zone];
            value[msg.req.zone] = msg.req.value;
            count[msg.req.zone]++;
            MsgReply(rcvid, EOK, &previous, sizeof previous);
            break;
        }
        case TH_GET: {
            struct th_reading reading;

            if (msg.req.zone >= TH_ZONES)
                break;                                  /* SEEDED FAULT: no reply on this path */
            if (count[msg.req.zone] == 0) {
                MsgError(rcvid, ENOENT);
                break;
            }
            reading.value = value[msg.req.zone];
            reading.count = count[msg.req.zone];
            MsgReply(rcvid, EOK, &reading, sizeof reading);
            break;
        }
        case TH_QUIT:
            MsgReply(rcvid, EOK, NULL, 0);
            running = 0;
            break;
        default:
            MsgError(rcvid, ENOSYS);
            break;
        }
    }
    printf("thermo: stopped\n");
    name_detach(att, 0);
    return 0;
}
```

Three things in this loop matter for the port.

- **The first half of the loop is the same in every server.** Receive, tell pulses from messages, detach a client that went away, accept `_IO_CONNECT`, refuse the rest of the system I/O range.
- **Every path has to end in exactly one `MsgReply` or `MsgError`.** The client that sent the message is REPLY-blocked until one of them runs. Nothing in C checks this for you.
- **One path does not.** A `TH_GET` for a zone that does not exist leaves the `switch` without answering. It is marked `SEEDED FAULT`. It compiles without a warning, and it is the kind of bug a review misses because the line that is wrong is a line that is not there.

## Write the test client
Duration: 3:00

The client is what makes the check possible. It reads a file of commands, sends each one with `MsgSend`, and prints one line per message: what it asked, and what came back.

Copy `docs/codelab/thermo/corpus/thermo/thermo_client.c` to `corpus/thermo/thermo_client.c`. Its core is one function:

```c
/* Sends one request and describes the answer in `out`. */
static void ask(int coid, uint16_t type, long zone, long value, const char *first, char *out, size_t size)
{
    struct th_request m = { type, (uint16_t)zone, (int32_t)value };
    struct th_reading r = { 0, 0 };

    if (MsgSend(coid, &m, sizeof m, &r, sizeof r) == -1)
        snprintf(out, size, "error %s", errname(errno));
    else if (first == NULL)
        snprintf(out, size, "ok");
    else
        snprintf(out, size, "ok %s=%d count=%u", first, r.value, r.count);
}
```

and its output looks like this:

```console
01 get zone=1 -> error ENOENT
02 set zone=1 value=215 -> ok previous=0 count=0
```

This program is compiled once and never changed. It will talk to the C server and to the Rust server, and it has no way to tell which one it got. That is the point: if its output is the same both times, a real client would not notice the rewrite either.

## Write the cases before the port
Duration: 3:00

Decide what the server has to do before a line of Rust exists. Cases written after the port tend to check what the port happens to do.

Create `cases/thermo/basic.vec`, which touches every message type and every error the server can answer with:

```text
get 1
set 1 215
set 1 220
get 1
set 9 100
raw 0x3ff
quit
```

Create `cases/thermo/zones.vec`:

```text
set 0 190
set 3 -45
set 0 195
get 0
get 3
get 2
set 2 0
get 2
quit
```

and `cases/thermo/bad_zone.vec`, which walks into the bug:

```text
set 0 190
get 7
get 0
quit
```

Then list them in `cases/thermo/cases.toml`:

```toml
[[case]]
id = "basic"
title = "Set, get and every error code"
vector = "basic.vec"

[[case]]
id = "zones"
title = "Each zone keeps its own reading"
vector = "zones.vec"

[[case]]
id = "bad-zone"
title = "Reading a zone that does not exist"
vector = "bad_zone.vec"
limit = 4
c_fault = "forgotten reply"
```

`limit` is how many seconds the client may take before it counts as hung. `c_fault` tells the checker that the C original is known to fail this case. Without it, a hang on the C side would simply be reported as a difference. With it, the case is reported as a fault only in C, provided the Rust port finishes cleanly.

## Describe the messages in Rust
Duration: 4:00

A C client and a Rust server agree only if every field sits at the same byte. C gets that from the shared header. In Rust you write the layout down once, with the numbers from the asserts in `thermo.h`.

Create `ports/thermo/src/main.rs` and start it like this:

```rust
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
```

The number after the struct name is `sizeof` the C struct. The number before each `=>` is that field's `offsetof`. `wire_struct!` writes a plain Rust struct with `decode` and `encode` functions that read and write the fields at exactly those offsets. There is no `#[repr(C)]`, no pointer cast and no `unsafe`, and a message that is too short decodes to `None` instead of being read past its end.

For a larger protocol, do not rely on reading offsets off a header. The repository's gateway example has a probe (`corpus/probe/layout_probe.c`) that prints `offsetof` for every struct on the target, and the checker compares it line by line with what the Rust side declares.

## Port the receive loop
Duration: 8:00

Add the rest of `ports/thermo/src/main.rs`:

```rust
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
```

Read it next to the C file.

**The part every server repeats is gone.** `Channel::attach` is `name_attach`. `Channel::receive` is the `MsgReceive` call together with everything every server does after it: it retries on `EINTR`, releases the connection of a client that disconnected, accepts `_IO_CONNECT`, refuses the system I/O range, and fetches the rest of a long message with `MsgRead`. What reaches your code is an `Event`. This server only cares about `Event::Message`.

**The `rcvid` became a `ReplyToken`.** In C the receive id is an integer, and nothing connects it to the duty of answering. The token is a value you own, and it can end in three ways:

- `token.reply(...)` or `token.reply_wire(...)` answers the client. Both take the token by value, so it is gone afterwards. Answering the same client twice does not compile.
- `token.error(errno)` fails the client's `MsgSend` with that errno. It consumes the token in the same way.
- If the token goes out of scope without either, its `Drop` answers the client with `EIO`.

The third one is what happens on the path where the C server forgets to reply. The port says so in a comment and drops the token on purpose, so the next reader does not have to work it out. Had the line been forgotten in Rust as well, the result would be the same `EIO`. A forgotten path is an error the client can see instead of a hang nobody can.

**Error numbers come from `qnx_ipc::errno`.** QNX does not number them the way Linux does (`ENOSYS` is 89 and `ENOTSUP` is 48, for example), so a literal copied from another system is wrong without looking wrong.

**The `// C:<line>` comments are for the review.** Each one names the line of `thermo.c` that the Rust line replaces. The checker pairs them up in the next step. A marker on a comment line stands for the code below it.

## Register the program and run the check
Duration: 4:00

Tell the checker that the program exists. Append this to `suite.toml` in the repository root:

```toml
[[program]]
id = "thermo"
title = "Thermostat"
kind = "server"
blurb = "A name_attach server that keeps the latest reading per zone. The codelab example."
name = "thermo"
c = "corpus/thermo/thermo.c"
headers = ["corpus/thermo/thermo.h"]
rust = "ports/thermo/src/main.rs"
deps = ["qnx_ipc"]
client_c = "corpus/thermo/thermo_client.c"
cases = "cases/thermo/cases.toml"
```

`name` is the name the server registers; the checker waits for it to appear under `/dev/name/local` before it starts the client. `deps` lists the crates the port may use besides `std`. A port that contains `unsafe`, `extern` or any other crate cannot get the verdict `passed on QNX`.

Run the check for this program only:

```console
python -m rustify verify --program thermo
```

```console
QNX Rustify 0.1.0: C original against Rust port, on the QNX target

  ok    toolchain and target   QNX qnxdev 8.0.0 2026/10/30-09:10:05EDT x86pc x86_64
  ok    build with the QNX SDP 9 of 9 built, 0 warnings
  ok    copy to the target     11 files, 3.4 MB, into /tmp/rustify
  ok    qnx-ipc on the target  17 of 17 tests passed, layout 65 of 65 lines identical to C
  ok    Thermostat             2 of 3 cases matching, 1 fault only in C

  passed on QNX - needs review
  2 of 3 cases gave the same result in C and Rust
  1 fault(s) seen only in the C original
  13 items in the review queue
  report: report/report.json
  report: report/report.html
```

What just happened, in order:

1. `qcc` built the C server and the C client. The SDP's `rustc` built `qnx-ipc` and the port, for `x86_64-pc-qnx`.
2. The binaries and the case files were copied to the target.
3. The crate's own tests ran on the target. They need a QNX kernel, so they cannot run on the host.
4. For each case, three times each: the C server was started and the C client run against it, then the Rust server was started and the same client run against it.
5. The transcripts and exit codes were compared.

The best verdict there is reads `passed on QNX - needs review`. It means the two servers gave the same results on every case that was run. It does not mean the port is correct, and the tool has no status called success.

## Read the report
Duration: 5:00

Open the report in the browser:

```console
python -m rustify ui
```

Choose **Thermostat** on the left. The case `basic` shows what the unchanged C client sent down the middle, what the C server answered on the left and what the Rust server answered on the right.

![The basic case: the same seven answers from the C server and from the Rust server](img/thermo-matching.png)

Now open `bad-zone`.

![The bad-zone case: the C server never answers the second request, the Rust server answers EIO](img/thermo-forgotten-reply.png)

Against the C server the client sent `get zone=7` and never got past it. When the four seconds were up, the checker recorded what the client was doing before it tore anything down. The link **Evidence** shows it:

```console
     pid tid name                         prio STATE          Blocked
96473114   1 ./thermo_client_c             10r REPLY          96460825
```

That is `pidin` on the target. The client is in state `REPLY`, blocked on the process id of the server. The checker then sent it `SIGKILL`, and it stayed. A channel made by `name_attach` asks the kernel to keep a signalled client blocked until the server has answered it, so that the server can clean up first, and this server never answers. The client only went away when the server was stopped.

Against the Rust server the same request came back as `error EIO`, the next two requests were answered normally, and both processes exited with 0.

Last, open the tab **Review queue**.

![The review queue: thirteen C calls, each beside the Rust line that replaced it](img/thermo-review-queue.png)

It lists the thirteen message-passing calls in `thermo.c`, each beside the Rust line that carries its `// C:` marker, with a sentence on what to confirm there. The checker does not judge these pairs. It finds them, and it lists any C call that no Rust line claims. Reading them is your part, and the ticks you set are kept in the browser.

## Break the port on purpose
Duration: 4:00

A checker that has only ever said yes has not shown you much. Give it a wrong port.

In `ports/thermo/src/main.rs`, change the errno a `GET` answers for a zone that was never set:

```rust
                if count[zone] == 0 {
                    let _ = token.error(errno::EINVAL); // C:82
                    continue;
                }
```

This compiles. It is safe Rust. It is also not what the C server does. Run the check again:

```console
python -m rustify verify --program thermo
```

```console
  FAIL  Thermostat             0 of 3 cases matching, 1 fault only in C, 2 differing

  differences found - needs review
  0 of 3 cases gave the same result in C and Rust
  1 fault(s) seen only in the C original
  Thermostat: 2 case(s) differ between C and Rust
```

Reload the report. The case says where the transcripts part, and the row is marked on both sides:

![The basic case with the wrong errno: C answered ENOENT, the port answered EINVAL](img/thermo-differing.png)

Put `ENOENT` back and run the check once more to return to `passed on QNX - needs review`.

The repository does this systematically for its larger example. `cases/gateway/mutations.toml` lists six small faults of this kind; the checker puts each one into a copy of the port and reports any that the cases fail to flag. A fault that slips through is a gap in the cases, not in the port.

## What you have now
Duration: 2:00

You moved a QNX message-passing server from C to Rust, left its client alone, and ran both servers on a QNX 8.0 target with the same inputs.

- The port has no `unsafe`. The kernel calls are inside `qnx-ipc`, in one file.
- Two cases gave the same transcript and the same exit codes, three times each.
- One case showed a bug in the C original that the port does not have: a client left REPLY-blocked.
- Thirteen lines are waiting for a person to read them.

Keep the limits in mind. The port is known to agree with the C original on the cases you wrote and on nothing else. Three runs are not every interleaving of several clients. Nothing here measures timing. Safe Rust prevents most memory bugs; it does not make a port right.

### Where to go next

- **Park a client.** A server that answers later moves the `ReplyToken` into a table and replies from another event. `ports/gateway/src/main.rs` does this for a `WAIT` message, and handles `Event::Unblock` for a client that was signalled while it waited.
- **Add a Rust client.** With `client_rust` set in `suite.toml`, the checker also runs a Rust client against the C server and Rust against Rust, and compares each pairing with the all-C baseline.
- **Use timers and pulses.** `Channel::timer_pulse` delivers a pulse to your own channel; client pulses arrive as `Event::Pulse`.
- **Let a model draft the port.** `python -m rustify convert thermo --backend file` writes a prompt for the program and takes the reply through the same checks you just ran: the source check, the compiler, and every case on the target.
