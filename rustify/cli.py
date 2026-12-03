"""Command line: qnx-rustify <doctor | verify | convert | ui | report | sdp>."""

from __future__ import annotations

import argparse
import json
import sys

from . import __version__, config, suite as suite_mod
from .events import Events, console, verbose


def _verify(args) -> int:
    from . import report as report_mod
    from .checker import Checker

    cfg, suite = config.load(), suite_mod.load()
    sinks = [console] + ([verbose] if args.verbose else [])
    events = Events(*sinks)
    events.emit("banner", text=f"QNX Rustify {__version__}: C original against Rust port, on the QNX target\n")
    checker = Checker(cfg, suite, events, runs=args.runs, mutations=not args.no_mutations,
                      only=set(args.program) if args.program else None)
    try:
        result = checker.run()
    except RuntimeError as exc:
        print(f"\n  stopped: {exc}", file=sys.stderr)
        return 2
    report = report_mod.assemble(result)
    paths = report_mod.write(report)
    totals = report["totals"]
    lines = [f"{totals['matching']} of {totals['cases']} cases gave the same result in C and Rust"]
    if totals["c_faults"]:
        lines.append(f"{totals['c_faults']} fault(s) seen only in the C original")
    lines += report["reasons"]
    lines.append(f"{totals['review_items']} items in the review queue")
    lines += [f"report: {config.rel(p)}" for p in paths.values()]
    events.emit("verdict", text=report["verdict"], lines=lines)
    return 0 if report["verdict"] == report_mod.PASSED else 1


def _doctor(args) -> int:
    from .doctor import run
    return run(config.load())


def _convert(args) -> int:
    from .convert import run
    return run(config.load(), suite_mod.load(), args)


def _ui(args) -> int:
    from .ui import serve
    return serve(config.load(), port=args.port, open_browser=not args.no_open)


def _report(args) -> int:
    from . import report as report_mod
    path = config.REPORT / "report.json"
    if not path.exists():
        print("no report yet: run `qnx-rustify verify` first", file=sys.stderr)
        return 2
    for p in report_mod.write(json.loads(path.read_text(encoding="utf-8"))).values():
        print(config.rel(p))
    return 0


def _sdp(args) -> int:
    from .sdp import Sdp
    proc = Sdp(config.load()).run(args.command)
    sys.stdout.write(proc.out)
    sys.stderr.write(proc.err)
    return proc.rc


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="qnx-rustify", description=__doc__)
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("doctor", help="check the SDP, the Rust toolchain and the target, and print each fix")
    p.set_defaults(fn=_doctor)

    p = sub.add_parser("verify", help="build C and Rust, run both on the QNX target, compare, write the report")
    p.add_argument("--program", action="append", help="check only this program (repeatable)")
    p.add_argument("--runs", type=int, default=3, help="runs per case and build (default 3)")
    p.add_argument("--no-mutations", action="store_true", help="skip the mutation check")
    p.add_argument("-v", "--verbose", action="store_true", help="show every line from the target")
    p.set_defaults(fn=_verify)

    p = sub.add_parser("convert", help="draft a Rust port of one program with Claude, then check it on the target")
    p.add_argument("program", help="program id from suite.toml")
    p.add_argument("--backend", choices=["auto", "api", "cli", "file"], default="auto",
                   help="api: Anthropic API through the Python SDK; cli: the local `claude` command; "
                        "file: write the prompt to a file and read the reply from one")
    p.add_argument("--model", default=None, help="model id (default claude-opus-5-5)")
    p.add_argument("--attempts", type=int, default=3, help="fix attempts after the first draft (default 3)")
    p.add_argument("--runs", type=int, default=3, help="runs per case and build (default 3)")
    p.set_defaults(fn=_convert)

    p = sub.add_parser("ui", help="open the report in a local web app and run the checker from it")
    p.add_argument("--port", type=int, default=8787)
    p.add_argument("--no-open", action="store_true")
    p.set_defaults(fn=_ui)

    p = sub.add_parser("report", help="rebuild report.html from report.json")
    p.set_defaults(fn=_report)

    p = sub.add_parser("sdp", help="run one tool inside the QNX SDP environment")
    p.add_argument("command", nargs=argparse.REMAINDER)
    p.set_defaults(fn=_sdp)

    args = parser.parse_args(argv)
    return args.fn(args)
