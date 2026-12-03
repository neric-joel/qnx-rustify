# QNX Rustify

Move a QNX message-passing service from C to Rust, and check the port against the original on a QNX 8.0 target.

![One unchanged C client, two servers: the C server's answers on the left, the Rust server's on the right](docs/img/mirror.png)

A Rust rewrite of a C server is only worth shipping if every C client that already talks to it keeps working. QNX Rustify is the tooling to find that out before you ship:

- **`qnx-ipc`**, a Rust crate for QNX native message passing (`MsgSend`, `MsgReceive`, `MsgReply`, pulses). Ports written on it contain no `unsafe`.
- **A checker** that builds the C original and the Rust port with the QNX SDP, runs both on the target against the same unchanged C client and the same inputs, and compares every reply, every error number, every line of output and both exit codes.
- **A report**, as a local web app and as a single HTML file, that puts the two side by side and lists the lines a person still has to read.
- **A converter** (optional) that drafts a port with Claude and lets the compiler and the target judge the draft. The checker itself never calls a model.

The best result a run can give is **passed on QNX - needs review**. There is no status called success.

## What a run showed

The repository holds two C programs written for this project, their Rust ports, and the cases they are checked with. The report of the last run is in [docs/sample-report](docs/sample-report) (open `report.html` in a browser).

| | |
|---|---|
| Target | QNX 8.0.0, x86_64, a VM built with `mkqnximage` and run in VirtualBox |
| C compiler | `qcc` 12.2.0, `-Vgcc_ntox86_64` |
| Rust compiler | `rustc` 1.97.1 (Ferrocene 26.08.0, from the QNX SDP), target `x86_64-pc-qnx` |
| Host | Windows 11, Python 3.12 |

| Check | Result |
|---|---|
| Builds with the QNX SDP | 12 of 12, 0 warnings |
| `qnx-ipc` tests on the target | 17 of 17 |
| Struct layouts, Rust against C `offsetof` | 65 of 65 lines identical |
| Sensor gateway, 12 cases, 3 runs per build | 11 the same in C and Rust, 1 fault only in C |
| Mixed pairings (C client / Rust server, Rust client / C server, Rust / Rust) | 8 of 8 each, same as the all-C baseline |
| Seeded faults: six deliberately wrong ports | 6 of 6 flagged by the cases |
| Key-value store, 24 cases, 3 runs per build | 23 the same in C and Rust, 1 fault only in C |
| Left for a person | 49 sites in the review queue |

The two faults only in C are real bugs of the kind a Rust port removes:

- **A forgotten reply.** When the gateway's waiter table is full, the C server takes a path with no `MsgReply` and no `MsgError`. The client stays REPLY-blocked; the checker shows it with `pidin` and has to stop the server to release it. In the port the `ReplyToken` goes out of scope and the client gets `EIO`.
- **A buffer overflow.** The C key-value store copies a 32-character key into a 16-byte field with `strcpy`. On the target the C build is killed by `SIGABRT`, and `librcheck` names the bad write. The Rust build owns its strings and finishes normally.

![The forgotten reply: C left the client blocked, the port answered](docs/img/fault-only-in-c.png)

No timings appear anywhere in this repository. The checker does not measure latency or throughput, and it removes the durations test harnesses print before they reach the report.

## Where QNX is used

Everything that is checked happens on the QNX target.

- **Native message passing.** `name_attach` / `name_open`, `MsgSend`, `MsgReceive`, `MsgReply`, `MsgError`, and `MsgRead` for messages longer than the receive buffer.
- **Pulses.** `MsgSendPulse` from clients, a timer that delivers pulses to the server's own channel, and the kernel's `_PULSE_CODE_UNBLOCK` and `_PULSE_CODE_DISCONNECT`.
- **Priority inheritance.** Two cases start the client with `on -p 10` and `on -p 40` and check that the handler runs at the sender's priority, in C and in Rust.
- **Blocked states.** `pidin` is the evidence that a client is still REPLY-blocked when a case's limit runs out.
- **Memory checking.** A C build that crashes is run once more with `librcheck` preloaded, which reports the bad write.
- **Toolchain.** `qcc` for the C side and the SDP's Rust compiler for the Rust side. `qnx-ipc` declares the kernel calls it needs itself, so it builds without `libc`, a build script or a proc macro.

## Requirements

- QNX SDP 8.0 with the Rust toolchain installed through QNX Software Center.
- A QNX 8.0 target you can reach with SSH as a user who can run programs in `/tmp`. An x86_64 VM from `mkqnximage` is what this was developed on.
- Python 3.11 or later, and an OpenSSH client. No Python packages are needed.
- A checkout path **without spaces**. The QNX linker fails on them.

[docs/SETUP.md](docs/SETUP.md) goes through the SDP, the VM and the two problems that cost the most time on Windows.

## Quick start

Clone the repository into a path without spaces (`git clone https://github.com/neric-joel/qnx-rustify.git`), then set the SDP folder, the target's address and the SSH key in `rustify.toml`.

```
python -m rustify doctor
```

`doctor` checks the SDP, both compilers, the Rust target, the SSH connection and the tools on the target, and prints what to do about each thing it finds. When it has nothing left to fix:

```
python -m rustify verify
```

builds everything, runs it on the target and writes `report/report.html` and `report/report.json`. To read the report and start checks from the browser instead:

```
python -m rustify ui
```

The web app listens on 127.0.0.1 only. `qnx-rustify.cmd` (Windows) and `qnx-rustify` (POSIX shell) in the repository root run the same commands from any directory.

| Command | What it does |
|---|---|
| `doctor` | Checks the SDP, the Rust toolchain and the target, and prints each fix |
| `verify` | Builds C and Rust, runs both on the target, compares, writes the report. `--program gateway` checks one program, `--no-mutations` skips the seeded faults, `-v` shows every line from the target |
| `ui` | Serves the report and runs the checker from the browser. `--port 8787`, `--no-open` |
| `convert <program>` | Drafts a port with Claude and checks it on the target (see below) |
| `report` | Rebuilds `report.html` from `report.json` |
| `sdp <command>` | Runs one tool inside the SDP environment, for example `sdp qcc -V` |

## How a case is judged

Every case runs three times against the C build and three times against the Rust build.

| Status | Meaning |
|---|---|
| matching | The same transcript and the same exit codes, in every run of both builds |
| fault only in C | The C original failed the way the case says it does (it left a client blocked, or was killed by a signal) and the port finished with exit 0. Kept apart from matching, because the behaviour changed |
| flaky | One build did not give the same result in every run. Nothing is concluded from the case |
| differing | Anything else: another transcript, another exit code, or a hang on one side only |

A run ends with one of three verdicts: **passed on QNX - needs review** (no case differing or flaky, every pairing agrees with the baseline, the crate tests passed, the struct layouts are identical, no port contains `unsafe` or a crate it was not given), **differences found - needs review**, or **incomplete - needs review** (a program did not build).

Two further checks say something about the cases themselves:

- **Pairings.** The cases are run again with a Rust client against the C server, a C client against the Rust server, and Rust against Rust. Each has to agree with the all-C baseline.
- **Seeded faults.** Six small faults (a wrong errno, a reply left out, a field at the wrong offset and so on) are put into a copy of the port, one at a time. A fault the cases do not flag is a gap in the cases, and the report lists it.

## The review queue

A port marks each line that replaces a message-passing or memory-handling call with `// C:<line>`. The checker pairs every such C call with its Rust line, says what to confirm there, and lists C calls that no Rust line claims. It does not judge them. That part is left to a person, and the report keeps track of what has been read.

![The review queue: each C call beside the Rust line that replaced it](docs/img/review-queue.png)

## The converter

```
python -m rustify convert kv --backend file
```

drafts a Rust port of one program from `suite.toml`. A draft has to pass three gates in order: a source check (no `unsafe`, no `extern`, no crate beyond `std`, `qnx-ipc` and the ones listed for the program), the compiler from the QNX SDP, and every committed case on the target. Whatever fails goes back to the model as the next prompt, at most three times. The model never sees the cases, and it is never asked whether its port is right.

| Backend | How the prompt reaches the model |
|---|---|
| `file` | The prompt is written to a file; the reply is read from the file next to it on the next run |
| `cli` | The local `claude` command |
| `api` | The Anthropic API, through the official Python SDK (`pip install anthropic`, `ANTHROPIC_API_KEY`) |

Both ports in `ports/` are draft 1 from the `file` backend with Claude Opus 5.5, unedited. The report labels them "converter output, unedited" and changes the label if a byte of the file changes. The `cli` backend was tried once and stopped at authentication; the `api` backend has not been run. Every prompt, reply and result is kept in [fixtures](fixtures).

A hand-written port of the gateway came first and is in the git history. The converter did not see it.

## Checking your own program

1. Put the C source under `corpus/` and add a `[[program]]` entry to `suite.toml`: `kind = "server"` for a `name_attach` server with a test client, `kind = "filter"` for a program driven by stdin.
2. Write the cases before the port: a `cases.toml` with one entry per input. `expect` is text both transcripts must contain, `launcher` is a prefix such as `on -p 40`, `hold` names a client that is killed while it is blocked, `c_fault` says the C original is known to fail this case.
3. Describe the messages once with `wire_struct!` and add them to the layout probe, so the offsets are compared with the C header on the target.
4. Write the port, or run `convert`, then `verify`.

[The codelab](docs/codelab/qnx-msgsend-server-from-c-to-rust.md) does this step by step for a small server.

## Repository layout

```
qnx-ipc/            the crate; all unsafe code (21 uses) is in src/sys.rs
corpus/             the C originals: gateway (server, client, header), kv, layout probe
ports/              the Rust side: gateway, gwclient, gateway-proto, kv, probe
cases/              inputs, expected faults and seeded faults, written before the ports
fixtures/           what the converter was given and what it answered
rustify/            the checker (Python, standard library only)
ui/                 the report page: one HTML file, one stylesheet, one script, no build step
docs/               setup guide, codelab, screenshots, sample report
suite.toml          what `verify` builds and checks
rustify.toml        where the SDP and the target are
```

## Building with Cargo

The checker calls `rustc` from the SDP directly, so it also runs where Cargo cannot. For building by hand there is a workspace:

```
cargo build --release --target x86_64-pc-qnx
```

with the SDP environment loaded. The manifests have not been built with Cargo on the development machine, where a Windows application-control policy blocks `cargo.exe`; `doctor` reports whether Cargo starts on yours. With upstream Rust the target is called `x86_64-pc-nto-qnx800`.

## Limits

- **Inputs outside the committed cases.** A port is only known to agree with the C original on the cases that were run.
- **Concurrency.** Each case ran three times, not under every interleaving of clients.
- **Timing.** Nothing about latency or throughput is measured or claimed.
- **Certification.** This is a migration aid, not certification evidence.
- **Scope.** One target (x86_64) and one host (Windows) were used. Servers are single-threaded receive loops; resource managers are not covered.
- Safe Rust prevents most memory bugs, not all bugs. A port can still be wrong in ways no case exercises, which is why the review queue exists.

## Licence

Apache License 2.0, see [LICENSE](LICENSE). The repository contains no QNX SDP files and no binaries built with it; you need your own SDP licence to build and run. Both programs in `corpus/` were written for this project.

QNX is a trademark of BlackBerry Limited. This project is not affiliated with or endorsed by BlackBerry.
