"""Drafts a Rust port of one program with a model, then lets the compiler and
the QNX target judge the draft.

The model is never asked whether its port is right. A draft has to pass, in
this order: the pre-build check (no `unsafe`, no foreign crates), the compiler
from the QNX SDP, and every committed case on the target. Whatever fails goes
back to the model as the next prompt, at most `--attempts` times. Every
prompt, reply and result is kept under fixtures/<program>/ so that a run can
be read afterwards, and `verify` never calls a model at all.

Backends
    api    the Anthropic API through the official Python SDK (pip install anthropic)
    cli    the local `claude` command in print mode
    file   no model call: the prompt is written to a file, and the reply is
           read from the file next to it on the next run
"""

from __future__ import annotations

import dataclasses
import datetime
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from . import analyze
from .config import BUILD, ROOT, Config, rel
from .events import Events, console
from .suite import Program, Suite

FIXTURES = ROOT / "fixtures"
DEFAULT_MODEL = "claude-opus-5-5"

RULES = """\
You port C programs written for the QNX Neutrino RTOS (QNX SDP 8.0) to safe Rust.

You are given one C program with line numbers, the headers it includes and the Rust code it has to be built on. Reply with one complete Rust source file inside a single ```rust code block. Anything outside that block is ignored.

The port is not judged by reading it. It is compiled with the QNX SDP and run on a QNX target next to the C original, with the same unchanged C test client and the same inputs, and the two are compared: every reply, every error number, every line of standard output and both exit codes. You do not see those inputs.

Rules

1. Behaviour is the contract. Same replies, same error numbers, same text on standard output, same exit code, for every request the C program can receive, including malformed ones. Do not fix, extend or tidy up behaviour. Rules 5 and 6 are the only exceptions.

2. Safe Rust only. No `unsafe`, no `extern`, no `#[link]`, no `#![feature]`, no `include!`. The file is compiled by `rustc --edition 2021` without Cargo, so the only crates are `std` and the ones listed under "Crates you may use".

3. All QNX message passing goes through `qnx_ipc`. Take message layouts from the wire structs you are given and do not redefine them. Use `qnx_ipc::errno` constants, never numeric literals: QNX error numbers are not the Linux ones.

4. Mark every line that ports a message-passing or memory-handling site with a trailing comment `// C:<line>`, where <line> is the line of the C program it came from: MsgReceive, MsgReply, MsgError, MsgRead, name_attach, timer_create, each pulse case, malloc, free, strcpy and the like. One marker per site, on the line that does the work. A reviewer uses the markers to read the two programs side by side, so a wrong line number is worse than none.

5. Where the C program can leave a client without an answer (a path with neither MsgReply nor MsgError), do not copy that. Let the ReplyToken go out of scope, which answers the client with EIO, and put the `// C:<line>` marker of that path on a comment that says so.

6. Where the C program has undefined behaviour, such as writing past a fixed buffer, do what an owned Rust value does naturally, and mark the line.

7. Keep it recognisable: the same handler per message type, the same order of checks, names a reviewer can match. No new features, options or output.

8. Print with `println!` exactly what the C program prints with `printf`.

9. The C library is part of the behaviour. The buffer size given to `fgets`, the field widths and whitespace rules of `scanf`, truncation and integer conversion all decide what the program does with unusual input. Input is bytes and need not be valid UTF-8.
"""


class ConvertError(RuntimeError):
    pass


# -- prompts ------------------------------------------------------------------

def _numbered(text: str) -> str:
    return "\n".join(f"{n:4} | {line}" for n, line in enumerate(text.splitlines(), 1))


def _block(path: Path, numbered: bool = False) -> str:
    text = path.read_text(encoding="utf-8")
    lang = {".rs": "rust", ".c": "c", ".h": "c"}.get(path.suffix, "")
    body = _numbered(text) if numbered else text.rstrip("\n")
    return f"### {rel(path)}\n\n```{lang}\n{body}\n```\n"


def build_prompt(p: Program, suite: Suite) -> str:
    parts = [f"# Port `{rel(p.c)}` to Rust\n", p.blurb + "\n" if p.blurb else ""]
    crates = ["std", *p.deps]
    parts.append("## Crates you may use\n\n" + ", ".join(f"`{c}`" for c in crates) + "\n")
    if "qnx_ipc" in p.deps:
        crate = ROOT / "qnx-ipc" / "src"
        parts.append("## The `qnx_ipc` crate\n\nIts public modules follow. `sys.rs`, the only file with "
                     "`unsafe`, is left out; you cannot call it.\n")
        for name in ("lib.rs", "channel.rs", "token.rs", "client.rs", "wire.rs", "errno.rs"):
            parts.append(_block(crate / name))
    if p.context:
        parts.append("## Rust code the port builds on\n")
        parts += [_block(path) for path in p.context]
        libs = {lib.source.resolve(): lib.name for lib in suite.libraries}
        names = [libs[path.resolve()] for path in p.context if path.resolve() in libs]
        if names:
            parts.append("These are available as the crate" + ("s " if len(names) > 1 else " ")
                         + ", ".join(f"`{n}`" for n in names) + ".\n")
    if p.headers:
        parts.append("## C headers\n")
        parts += [_block(h) for h in p.headers]
    parts.append("## The C program\n\nThe number before each `|` is the line number to use in `// C:<line>` markers.\n")
    parts.append(_block(p.c, numbered=True))
    if p.kind == "server":
        parts.append(f"The server registers the name `{p.name}`. It is started without arguments and stopped by its "
                     "own quit message.\n")
    else:
        parts.append("The program reads standard input to the end and writes to standard output.\n")
    return "\n".join(part for part in parts if part)


def followup_prompt(base: str, previous: str, problems: list[str]) -> str:
    listed = "\n".join(f"- {line}" for line in problems)
    return (f"{base}\n\n## Your previous draft\n\n```rust\n{previous.rstrip()}\n```\n\n"
            f"## What went wrong with it\n\n{listed}\n\n"
            "Send the whole corrected file again, in one ```rust block. Change what these findings require "
            "and leave the rest as it is.\n")


def extract_rust(reply: str) -> str | None:
    blocks = re.findall(r"```(?:rust|rs)[^\n]*\n(.*?)```", reply, re.S)
    if not blocks:
        return None
    return max(blocks, key=len).strip("\n") + "\n"


# -- backends -----------------------------------------------------------------

def ask_api(system: str, prompt: str, model: str) -> str:
    try:
        import anthropic
    except ImportError as exc:
        raise ConvertError("the api backend needs the Anthropic SDK: pip install anthropic") from exc
    client = anthropic.Anthropic()
    try:
        # Streamed, because a whole source file with thinking can take minutes.
        # A request the model declines is re-run on Anthropic's default
        # fallback model inside the same call.
        with client.beta.messages.stream(
            model=model, max_tokens=64000,
            thinking={"type": "adaptive"},
            output_config={"effort": "high"},
            betas=["server-side-fallback-2026-07-01"], fallbacks="default",
            system=system,
            messages=[{"role": "user", "content": prompt}],
        ) as stream:
            message = stream.get_final_message()
    except anthropic.AuthenticationError as exc:
        raise ConvertError("the Anthropic API refused the credentials: set ANTHROPIC_API_KEY") from exc
    except anthropic.NotFoundError as exc:
        raise ConvertError(f"the Anthropic API does not know the model {model!r}") from exc
    except anthropic.RateLimitError as exc:
        raise ConvertError("the Anthropic API rate limit was hit; try again later") from exc
    except anthropic.APIStatusError as exc:
        raise ConvertError(f"the Anthropic API answered {exc.status_code}: {exc.message}") from exc
    except anthropic.APIConnectionError as exc:
        raise ConvertError(f"no connection to the Anthropic API: {exc}") from exc
    if message.stop_reason == "refusal":
        raise ConvertError("the model declined the request")
    if message.stop_reason == "max_tokens":
        raise ConvertError("the reply was cut off at the output limit")
    return "".join(block.text for block in message.content if block.type == "text")


def find_claude() -> str | None:
    found = shutil.which("claude")
    if found and not found.lower().endswith((".cmd", ".bat")):
        return found
    name = "claude.exe" if sys.platform == "win32" else "claude"
    local = Path.home() / ".local" / "bin" / name
    return str(local) if local.exists() else found


def ask_cli(system: str, prompt: str, model: str) -> str:
    exe = find_claude()
    if not exe:
        raise ConvertError("the cli backend needs the `claude` command on PATH")
    work = BUILD / "convert"
    work.mkdir(parents=True, exist_ok=True)
    system_file = work / "system.txt"
    system_file.write_text(system, encoding="utf-8", newline="\n")
    # No tools, no MCP servers, no skills: one prompt in, one reply out. It
    # runs in an empty directory so that no project instructions are picked up.
    argv = [exe, "-p", "--model", model, "--tools", "", "--strict-mcp-config", "--disable-slash-commands",
            "--no-session-persistence", "--output-format", "json", "--system-prompt-file", str(system_file)]
    try:
        done = subprocess.run(argv, input=prompt.encode("utf-8"), capture_output=True, cwd=work, timeout=1800, check=False)
    except subprocess.TimeoutExpired as exc:
        raise ConvertError("the claude command did not answer within 30 minutes") from exc
    try:
        result = json.loads(done.stdout.decode("utf-8", "replace"))
    except ValueError as exc:
        raise ConvertError(f"the claude command gave no JSON: {done.stderr.decode('utf-8', 'replace').strip()[:300]}") from exc
    if result.get("is_error"):
        raise ConvertError(f"the claude command failed: {result.get('result')} (run `claude` once and log in)")
    return result.get("result") or ""


def pick_backend(name: str) -> str:
    if name != "auto":
        return name
    if os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"):
        return "api"
    return "cli" if find_claude() else "file"


# -- judging a draft ----------------------------------------------------------

def sha256(text: str) -> str:
    return hashlib.sha256(text.replace("\r\n", "\n").encode("utf-8")).hexdigest()


def header(p: Program, model: str, attempt: int) -> str:
    return (f"// Drafted by `qnx-rustify convert {p.id}` ({model}, draft {attempt}) from {rel(p.c)}.\n"
            "// The report says whether this file is still that draft or has been edited since.\n")


def evaluate(cfg: Config, suite: Suite, p: Program, code: str, events: Events, runs: int) -> dict:
    """Runs one draft through the three gates. Returns what failed, if anything."""
    from .checker import Checker
    from .sdp import Sdp

    safety = analyze.safety(code, set(p.deps))
    if not safety["clean"]:
        return {"ok": False, "gate": "pre-build check", "summary": ", ".join(safety["problems"]),
                "problems": [f"The pre-build check refused the file: {x}. Rule 2 forbids it." for x in safety["problems"]]}
    c_text = p.c.read_text(encoding="utf-8")
    queue = analyze.review_queue(c_text, code)
    bad = [i for i in queue["items"] if i["kind"] == "bad reference"]
    if bad or not queue["items"]:
        problems = [f"Rust line {i['rust_line']}: {i['check']}" for i in bad] or \
                   ["The file has no `// C:<line>` markers. Rule 4 requires one per ported site."]
        return {"ok": False, "gate": "markers", "summary": problems[0], "problems": problems}

    draft = BUILD / "convert" / p.id / "main.rs"
    draft.parent.mkdir(parents=True, exist_ok=True)
    draft.write_text(code, encoding="utf-8", newline="\n")
    built = Sdp(cfg).rust_bin(draft, f"{p.id}_draft", deps=p.deps)
    if not built.ok:
        errors = _compiler_errors(built.text)
        return {"ok": False, "gate": "compiler", "summary": f"{len(errors)} compiler error(s)",
                "problems": ["The compiler from the QNX SDP rejected the file:\n\n```\n" + "\n\n".join(errors[:8]) + "\n```"]}

    candidate = dataclasses.replace(p, rust=draft, mutations=None)
    trial = dataclasses.replace(suite, programs=[candidate if x.id == p.id else x for x in suite.programs])
    result = Checker(cfg, trial, events, runs=runs, mutations=False, only={p.id}).run()
    report = result["programs"][0]
    counts = report["counts"]
    failing = [c for c in report["cases"] if c["status"] in ("differing", "flaky")]
    interop = [r for r in report["interop"] if r["matching"] != r["cases"]]
    summary = (f"{counts['matching']} of {counts['cases']} cases matching"
               + (f", {counts['c_fault']} fault only in C" if counts["c_fault"] else ""))
    if not failing and not interop and report["state"] == "checked":
        return {"ok": True, "gate": "", "summary": summary, "problems": [], "counts": counts,
                "warnings": (report["rust"]["build"] or {}).get("warnings", 0)}
    problems = [f"On the QNX target, {len(failing)} of {counts['cases']} cases did not give the same result as the C program."]
    for case in failing[:4]:
        lines = [f"Case `{case['id']}` ({case['title']}): {case['note']}."]
        for d in case["diff"][:3]:
            lines.append(f"  line {d['line']} with the C program:    {d['c']}")
            lines.append(f"  line {d['line']} with the Rust program: {d['rust']}")
        if case["c"]["exit"] != case["rust"]["exit"]:
            lines.append(f"  client exit code: {case['c']['exit']} with C, {case['rust']['exit']} with Rust")
        problems.append("\n".join(lines))
    for row in interop:
        problems.append(f"With a {row['client']} client and a {row['server']} server, {row['cases'] - row['matching']} "
                        f"case(s) differ: {', '.join(row['differing'][:4])}.")
    return {"ok": False, "gate": "cases on the target", "summary": summary + f", {len(failing)} not matching",
            "problems": problems, "counts": counts}


def _compiler_errors(log: str) -> list[str]:
    chunks = re.split(r"\n(?=error)", "\n" + log)
    return [c.strip() for c in chunks if c.strip().startswith("error") and not c.startswith("error: aborting")]


# -- the loop -----------------------------------------------------------------

def run(cfg: Config, suite: Suite, args) -> int:
    p = suite.program(args.program)
    backend = pick_backend(args.backend)
    model = args.model or (DEFAULT_MODEL if backend != "file" else "model not recorded")
    events = Events(console)
    home = FIXTURES / p.id
    base = build_prompt(p, suite)
    prompt, history, drafts = base, [], args.attempts + 1
    print(f"QNX Rustify: drafting a Rust port of {rel(p.c)} ({backend} backend, {model})\n")

    for attempt in range(1, drafts + 1):
        step = home / f"draft-{attempt}"
        step.mkdir(parents=True, exist_ok=True)
        reply_file = step / "reply.md"
        # A prompt that already has its reply is a record and is left alone.
        if not (backend == "file" and reply_file.exists()):
            (step / "prompt.md").write_text(f"<!-- system prompt -->\n\n{RULES}\n<!-- user prompt -->\n\n{prompt}",
                                            encoding="utf-8", newline="\n")
        if backend == "file":
            if not reply_file.exists():
                print(f"  draft {attempt}: give {rel(step / 'prompt.md')} to a model,\n"
                      f"  save its reply as {rel(reply_file)} and run this command again.")
                return 3
            reply = reply_file.read_text(encoding="utf-8")
        else:
            print(f"  draft {attempt}: asking {model} ...", flush=True)
            try:
                reply = (ask_api if backend == "api" else ask_cli)(RULES, prompt, model)
            except ConvertError as exc:
                print(f"  stopped: {exc}", file=sys.stderr)
                return 2
            reply_file.write_text(reply, encoding="utf-8", newline="\n")

        body = extract_rust(reply)
        if body is None:
            verdict = {"ok": False, "gate": "reply format", "summary": "no ```rust block in the reply",
                       "problems": ["The reply had no ```rust code block."]}
            code = ""
        else:
            code = header(p, model, attempt) + body
            (step / "port.rs").write_text(code, encoding="utf-8", newline="\n")
            saved = step / "result.json"
            if backend == "file" and saved.exists():
                verdict = json.loads(saved.read_text(encoding="utf-8"))
            else:
                try:
                    verdict = evaluate(cfg, suite, p, code, events, args.runs)
                except RuntimeError as exc:
                    print(f"  stopped: {exc}", file=sys.stderr)
                    return 2
            saved.write_text(json.dumps(verdict, indent=1), encoding="utf-8", newline="\n")
        history.append({"draft": attempt, "ok": verdict["ok"], "gate": verdict["gate"], "summary": verdict["summary"]})
        print(f"  draft {attempt}: " + ("passed every gate, " if verdict["ok"] else f"stopped at the {verdict['gate']}: ")
              + verdict["summary"], flush=True)
        if verdict["ok"]:
            p.rust.parent.mkdir(parents=True, exist_ok=True)
            p.rust.write_text(code, encoding="utf-8", newline="\n")
            _record(home, p, backend, model, history, code, installed=True)
            print(f"\n  wrote {rel(p.rust)}\n  passed on QNX - needs review. Run `qnx-rustify verify` for the full report.")
            return 0
        prompt = followup_prompt(base, body or "(no code)", verdict["problems"])

    _record(home, p, backend, model, history, "", installed=False)
    print(f"\n  no draft passed in {drafts} tries. {rel(p.rust)} was left as it is; the drafts are in {rel(home)}.")
    return 1


def _record(home: Path, p: Program, backend: str, model: str, history: list[dict], code: str, installed: bool) -> None:
    record = {
        "program": p.id, "backend": backend, "model": model,
        "date": datetime.date.today().isoformat(),
        "drafts": len(history), "installed": installed, "history": history,
        "c_sha256": sha256(p.c.read_text(encoding="utf-8")),
        "sha256": sha256(code) if installed else "",
    }
    (home / "conversion.json").write_text(json.dumps(record, indent=1), encoding="utf-8", newline="\n")


def origin(p: Program) -> dict:
    """Where the port in the repository came from, judged by its hash and
    not by what its header says."""
    record_file = FIXTURES / p.id / "conversion.json"
    record = json.loads(record_file.read_text(encoding="utf-8")) if record_file.exists() else None
    if not p.rust.exists():
        return {"label": "no port yet", "kind": "none", "record": record}
    if not record or not record.get("installed"):
        return {"label": "written by hand", "kind": "hand", "record": record}
    same = sha256(p.rust.read_text(encoding="utf-8")) == record["sha256"]
    stale = sha256(p.c.read_text(encoding="utf-8")) != record["c_sha256"]
    return {"label": "converter output, unedited" if same else "converter output, edited by hand since",
            "kind": "converter" if same else "edited", "c_changed": stale, "record": record}
