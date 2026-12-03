"""The checker: builds the C original and the Rust port with the QNX SDP, runs
both on the QNX target against the same committed cases and compares them.

Nothing here decides that a port is correct. It reports how many cases gave
the same result on the target, which did not, and what a person still has to
review.
"""

from __future__ import annotations

import re
from pathlib import Path

from . import analyze
from .config import BIN, ROOT, Config, rel
from .convert import origin
from .events import Events
from .sdp import Sdp
from .suite import Case, Program, Suite
from .target import Target, Upload

REMOTE_SH = Path(__file__).with_name("remote.sh")

# Client/server pairings of a message-passing program. The first letter is the
# client, the second the server; "cc" is the all-C baseline.
PAIRINGS = {"cc": ("c", "c"), "cr": ("c", "rs"), "rc": ("rs", "c"), "rr": ("rs", "rs")}
LANG = {"c": "C", "rs": "Rust"}

SIGNALS = {6: "SIGABRT", 9: "SIGKILL", 11: "SIGSEGV", 7: "SIGBUS", 8: "SIGFPE"}


def normalise(text: str) -> list[str]:
    """Transcript lines with run-specific ids removed."""
    lines = []
    for line in text.replace("\r\n", "\n").split("\n"):
        line = re.sub(r"\b(pid|tid|rcvid|coid|scoid|chid)[= ]\d+", r"\1=N", line.rstrip())
        line = re.sub(r"0x[0-9a-f]{8,}", "0xADDR", line)
        lines.append(line)
    while lines and not lines[-1]:
        lines.pop()
    return lines


def describe_exit(code) -> str:
    if code is None:
        return "no exit code"
    if isinstance(code, int) and code > 128:
        return f"killed by {SIGNALS.get(code - 128, f'signal {code - 128}')} (exit {code})"
    return f"exit {code}"


class Checker:
    def __init__(self, cfg: Config, suite: Suite, events: Events, runs: int = 3,
                 mutations: bool = True, only: set[str] | None = None):
        self.cfg, self.suite, self.events = cfg, suite, events
        self.runs = runs
        self.with_mutations = mutations
        self.only = only
        self.sdp = Sdp(cfg)
        self.target = Target(cfg)
        self.builds: list[dict] = []
        self.built: set[str] = set()
        self.rust_bins: list[str] = []
        self.info: dict = {}

    # -- small helpers ----------------------------------------------------

    def programs(self) -> list[Program]:
        return [p for p in self.suite.programs if not self.only or p.id in self.only]

    def _record(self, name: str, lang: str, role: str, proc) -> bool:
        warnings = len(re.findall(r"^warning", proc.text, re.M))
        self.builds.append({"output": name, "lang": lang, "role": role, "command": proc.command,
                            "ok": proc.ok, "warnings": warnings, "log": proc.text})
        if proc.ok:
            self.built.add(name)
        self.events.log(f"{'built' if proc.ok else 'FAILED'} {name}" + (f" ({warnings} warnings)" if warnings else ""),
                        stage="build")
        return proc.ok

    def _job(self, lines: list[str], stage: str, timeout: int = 900) -> str:
        script = "\n".join([". ./remote.sh", "mkdir -p out", *lines, ""])
        proc = self.target.stream(script, lambda line: self.events.log(line, stage=stage), timeout=timeout)
        return proc.out

    # -- stages -----------------------------------------------------------

    def preflight(self) -> None:
        with self.events.stage("preflight", "toolchain and target") as st:
            if " " in str(ROOT):
                raise RuntimeError(f"the repository path contains a space ({ROOT}); the QNX linker fails on that")
            rustc = self.sdp.run(["rustc", "-V"])
            if not rustc.ok:
                raise RuntimeError(f"rustc from the QNX SDP did not run: {rustc.text}")
            qcc = self.sdp.run(["qcc", "-V"])
            qcc_version = re.search(r"(\d+\.\d+\.\d+),gcc_nto", qcc.text)
            uname = self.target.sh("uname -a")
            if not uname.ok:
                raise RuntimeError(f"no SSH connection to the QNX target at {self.cfg.host}: {uname.text or 'timed out'}")
            self.info = {
                "target": {"uname": uname.out.strip(), "host": self.cfg.host},
                "toolchain": {
                    "qcc": qcc_version.group(1) if qcc_version else "unknown",
                    "qcc_variant": self.cfg.qcc_variant,
                    "rustc": rustc.out.strip().removeprefix("rustc ").strip(),
                    "rust_target": self.cfg.rust_target,
                },
            }
            st["detail"] = uname.out.strip()

    def build(self) -> None:
        with self.events.stage("build", "build with the QNX SDP") as st:
            sdp, suite = self.sdp, self.suite
            for lib in suite.libraries:
                self._record(f"lib{lib.name}.rlib", "Rust", "library", sdp.rust_lib(lib.name, lib.source, lib.deps))
            if "libqnx_ipc.rlib" in self.built:
                unit = next(l for l in suite.libraries if l.name == "qnx_ipc")
                self._rust("qnx_ipc_unit", "crate tests", sdp.rust_bin(unit.source, "qnx_ipc_unit", test=True, crate_name="qnx_ipc"))
                for i, test in enumerate(suite.crate_tests):
                    self._rust(f"qnx_ipc_target{i or ''}", "crate tests",
                               sdp.rust_bin(test, f"qnx_ipc_target{i or ''}", deps=("qnx_ipc",), test=True))
            if suite.probe_c and suite.probe_rust:
                self._record("probe_c", "C", "layout probe", sdp.qcc(suite.probe_c, "probe_c"))
                self._rust("probe_rs", "layout probe", sdp.rust_bin(suite.probe_rust, "probe_rs", deps=suite.probe_deps))
            for p in self.programs():
                if p.c.exists():
                    self._record(p.bin("c"), "C", "original", sdp.qcc(p.c, p.bin("c")))
                if p.rust.exists():
                    self._rust(p.bin("rs"), "port", sdp.rust_bin(p.rust, p.bin("rs"), deps=p.deps))
                if p.client_c:
                    self._record(p.client("c"), "C", "test client", sdp.qcc(p.client_c, p.client("c")))
                if p.client_rust:
                    self._rust(p.client("rs"), "test client", sdp.rust_bin(p.client_rust, p.client("rs"), deps=p.deps))
            ready = [n for n in self.rust_bins if n in self.built]
            if ready:
                sdp.strip(ready)
            failed = [b["output"] for b in self.builds if not b["ok"]]
            warnings = sum(b["warnings"] for b in self.builds)
            st["detail"] = f"{len(self.builds) - len(failed)} of {len(self.builds)} built, {warnings} warnings"
            if failed:
                st["state"] = "fail"
                st["detail"] += f"; failed: {', '.join(failed)}"

    def _rust(self, name: str, role: str, proc) -> bool:
        self.rust_bins.append(name)
        return self._record(name, "Rust", role, proc)

    def deploy(self) -> None:
        with self.events.stage("deploy", "copy to the target") as st:
            ready = self.target.reset()
            if not ready.ok:
                raise RuntimeError(f"could not prepare {self.cfg.remote_dir} on the target: {ready.text}")
            files = [Upload.text("remote.sh", REMOTE_SH.read_text(encoding="utf-8"))]
            files += [Upload.binary(BIN / name) for name in sorted(self.built) if (BIN / name).is_file()]
            for p in self.programs():
                for case in p.cases:
                    for name in {case.vector, case.input, case.hold} - {""}:
                        files.append(Upload.text(f"in/{p.id}/{name}", (p.cases_dir / name).read_text(encoding="utf-8")))
            pushed = self.target.push(files)
            if not pushed.ok:
                raise RuntimeError(f"copy to the target failed: {pushed.text}")
            size = sum(len(f.data) for f in files)
            st["detail"] = f"{len(files)} files, {size / 1e6:.1f} MB, into {self.cfg.remote_dir}"

    def crate_checks(self) -> dict:
        result: dict = {"unsafe": analyze.unsafe_report(ROOT / "qnx-ipc" / "src")}
        with self.events.stage("crate", "qnx-ipc on the target") as st:
            tests = [n for n in sorted(self.built) if n.startswith("qnx_ipc_")]
            lines = [f"./{name} --test-threads=1 2>&1; echo \"@exit {name} $?\"" for name in tests]
            out = self._job(lines, "crate", timeout=180) if tests else ""
            cases = [{"name": m.group(1), "ok": m.group(2) == "ok"} for m in re.finditer(r"^test (\S+) \.\.\. (\w+)", out, re.M)]
            result["tests"] = {"passed": sum(c["ok"] for c in cases), "total": len(cases), "cases": cases}

            layout = {"lines": 0, "identical": False, "diff": [], "c": [], "rust": []}
            if {"probe_c", "probe_rs"} <= self.built:
                self._job(["./probe_c > out/probe.c 2>&1", "./probe_rs > out/probe.rs 2>&1"], "crate")
                fetched = self.target.fetch()
                c_lines, r_lines = normalise(fetched.get("probe.c", "")), normalise(fetched.get("probe.rs", ""))
                diff = [{"line": i + 1, "c": a, "rust": b}
                        for i, (a, b) in enumerate(zip_longest(c_lines, r_lines)) if a != b]
                layout = {"lines": len(c_lines), "identical": bool(c_lines) and not diff, "diff": diff,
                          "c": c_lines, "rust": r_lines}
            result["layout"] = layout
            tests_ok = cases and all(c["ok"] for c in cases)
            st["detail"] = (f"{result['tests']['passed']} of {result['tests']['total']} tests passed, "
                            f"layout {layout['lines'] - len(layout['diff'])} of {layout['lines']} lines identical to C")
            if not tests_ok or not layout["identical"]:
                st["state"] = "fail"
        return result

    # -- one program ------------------------------------------------------

    def check_program(self, p: Program) -> dict:
        report = self._describe(p)
        if p.bin("c") not in self.built or p.bin("rs") not in self.built:
            missing = "the C original" if p.bin("c") not in self.built else "the Rust port"
            report["state"] = "not built"
            report["note"] = f"{missing} did not build, so nothing was run"
            self.events.emit("stage", id=f"check:{p.id}", title=p.title, state="fail", detail=report["note"])
            return report
        with self.events.stage(f"check:{p.id}", p.title) as st:
            if p.kind == "server":
                self._run_server(p, report)
            else:
                self._run_filter(p, report)
            counts = report["counts"]
            parts = [f"{counts['matching']} of {counts['cases']} cases matching"]
            if counts["c_fault"]:
                parts.append(f"{counts['c_fault']} fault only in C")
            if counts["differing"]:
                parts.append(f"{counts['differing']} differing")
            if counts["flaky"]:
                parts.append(f"{counts['flaky']} flaky")
            st["detail"] = ", ".join(parts)
            if counts["differing"] or counts["flaky"]:
                st["state"] = "fail"
        if p.kind == "server" and p.client_rust and p.client("rs") in self.built:
            self._interop(p, report)
        if self.with_mutations and p.mutations and p.mutations.exists():
            from .mutate import mutation_check
            report["mutation"] = mutation_check(self, p, report)
        return report

    def _describe(self, p: Program) -> dict:
        c_text = p.c.read_text(encoding="utf-8") if p.c.exists() else ""
        rust_text = p.rust.read_text(encoding="utf-8") if p.rust.exists() else ""
        allowed = set(p.deps)
        embed = p.redistributable
        builds = {b["output"]: b for b in self.builds}
        return {
            "id": p.id, "title": p.title, "kind": p.kind, "blurb": p.blurb, "name": p.name,
            "state": "checked", "note": "",
            "redistributable": p.redistributable,
            "c": {"path": rel(p.c), "lines": analyze.count_lines(c_text), "source": c_text if embed else "",
                  "build": _build_summary(builds.get(p.bin("c")))},
            "headers": [{"path": rel(h), "source": h.read_text(encoding="utf-8")} for h in p.headers if embed],
            "rust": {"path": rel(p.rust), "lines": analyze.count_lines(rust_text), "source": rust_text if embed else "",
                     "origin": origin(p),
                     "safety": analyze.safety(rust_text, allowed) if rust_text else None,
                     "build": _build_summary(builds.get(p.bin("rs")))},
            "review": analyze.review_queue(c_text, rust_text) if c_text and rust_text else {"items": [], "unmapped": []},
            "counts": {"cases": 0, "matching": 0, "differing": 0, "flaky": 0, "c_fault": 0},
            "cases": [], "interop": [], "faults": [], "mutation": None,
        }

    def _run_server(self, p: Program, report: dict) -> None:
        lines = [f"export HOLD_CLIENT=./{p.client('c')}"]
        for case in p.cases:
            for pairing in ("cc", "cr"):
                for run in range(1, self.runs + 1):
                    lines.append(self._serve_line(p, case, pairing, run))
        self._job(lines, f"check:{p.id}")
        files = self.target.fetch()
        for case in p.cases:
            c_side = self._side(files, p, case, "cc")
            r_side = self._side(files, p, case, "cr")
            self._add_case(p, report, case, c_side, r_side)

    def _serve_line(self, p: Program, case: Case, pairing: str, run: int, server: str | None = None,
                    tag: str | None = None) -> str:
        client_side, server_side = PAIRINGS[pairing]
        tag = tag or f"{p.id}.{case.id}.{pairing}.{run}"
        hold = f"in/{p.id}/{case.hold}" if case.hold else "-"
        launcher = f"{case.launcher} " if case.launcher else ""
        return (f"serve {tag} {case.limit} {server or p.bin(server_side)} {p.name} {hold} "
                f"{launcher}./{p.client(client_side)} in/{p.id}/{case.vector}")

    def _run_filter(self, p: Program, report: dict) -> None:
        lines = []
        for case in p.cases:
            for side in ("c", "rs"):
                for run in range(1, self.runs + 1):
                    lines.append(f"filter {p.id}.{case.id}.{side}.{run} {p.bin(side)} in/{p.id}/{case.input}")
        self._job(lines, f"check:{p.id}")
        files = self.target.fetch()
        for case in p.cases:
            self._add_case(p, report, case, self._side(files, p, case, "c"), self._side(files, p, case, "rs"))
        crashed = [c for c in report["cases"] if c["status"] == "c-fault" and (c["c"]["exit"] or 0) > 128]
        if crashed:
            self._crash_evidence(p, report, crashed[0])

    def _side(self, files: dict[str, str], p: Program, case: Case, key: str, runs: int | None = None) -> dict:
        """Collects the runs of one case for one build and checks they agree."""
        seen = []
        for run in range(1, (runs or self.runs) + 1):
            tag = f"{p.id}.{case.id}.{key}.{run}"
            crc = files.get(f"{tag}.crc", "").strip()
            seen.append({
                "status": files.get(f"{tag}.status", "missing").strip(),
                "transcript": normalise(files.get(f"{tag}.cli", "")),
                "exit": int(crc) if crc.lstrip("-").isdigit() else None,
                "server_exit": files.get(f"{tag}.src", "").strip(),
                "server_log": normalise(files.get(f"{tag}.srv", "")),
                "pidin": files.get(f"{tag}.pidin", "").rstrip(),
                "kill": files.get(f"{tag}.kill", "").strip(),
            })
        first = dict(seen[0])
        compared = ("status", "transcript", "exit", "server_exit")
        first["stable"] = all(all(s[k] == first[k] for k in compared) for s in seen)
        first["runs"] = len(seen)
        return first

    def _add_case(self, p: Program, report: dict, case: Case, c_side: dict, r_side: dict) -> None:
        status, note = judge(case, c_side, r_side)
        entry = {
            "id": case.id, "title": case.title, "group": case.group, "covers": case.covers,
            "input": case.vector or case.input, "launcher": case.launcher, "expect": case.expect,
            "c_fault": case.c_fault, "status": status, "note": note, "runs": self.runs,
            "c": c_side, "rust": r_side, "diff": first_differences(c_side["transcript"], r_side["transcript"]),
        }
        report["cases"].append(entry)
        counts = report["counts"]
        counts["cases"] += 1
        counts[{"matching": "matching", "c-fault": "c_fault", "flaky": "flaky"}.get(status, "differing")] += 1
        if status == "c-fault" and c_side["status"] == "hung":
            survived = c_side["kill"] == "survived"
            report["faults"].append({
                "case": case.id, "kind": case.c_fault, "title": f"{case.title}: {case.c_fault}",
                "c": "The client was still REPLY-blocked on the C server when the "
                     f"{case.limit} s limit ran out" + (", and SIGKILL did not end it until the server was stopped."
                                                         if survived else "."),
                "rust": f"The client finished with {describe_exit(r_side['exit'])}; the unanswered request got an error instead of a hang.",
                "evidence": [{"label": "pidin of the stuck client (C server)", "text": c_side["pidin"]}] if c_side["pidin"] else [],
            })
        self.events.emit("case", program=p.id, id=case.id, status=status)

    def _crash_evidence(self, p: Program, report: dict, case: dict) -> None:
        """Re-runs a crashing C case to collect the core file and a librcheck report."""
        binary, source = p.bin("c"), f"in/{p.id}/{case['input']}"
        rcheck = self.cfg.sdp_root / "target" / "qnx" / "x86_64" / "usr" / "lib" / "librcheck.so.1"
        have_rcheck = rcheck.exists() and self.target.push([Upload.binary(rcheck)]).ok
        core = f"/data/var/dumper/{binary}.core"
        lines = [f"rm -f {core} out/{p.id}.rcheck; touch out/{p.id}.mark",
                 f"./{binary} < {source} > /dev/null 2>&1; echo \"@plain exit=$?\"",
                 f"if [ {core} -nt out/{p.id}.mark ]; then echo \"@core $(ls -l {core})\"; fi"]
        if have_rcheck:
            lines.append(f"LD_PRELOAD=./librcheck.so.1 MALLOC_CKACCESS=1 MALLOC_CKALLOC=1 MALLOC_FILE=out/{p.id}.rcheck "
                         f"./{binary} < {source} > /dev/null 2>&1; echo \"@rcheck exit=$?\"")
        lines.append(f"rm -f {core}")
        out = self._job(lines, f"check:{p.id}")
        rcheck_log = self.target.fetch().get(f"{p.id}.rcheck", "") if have_rcheck else ""
        evidence = []
        core_line = re.search(r"^@core (.*)$", out, re.M)
        if core_line:
            evidence.append({"label": "core file written by the QNX dumper", "text": core_line.group(1).strip()})
        errors = [l for l in rcheck_log.splitlines() if ",ERR," in l]
        where = re.search(r"loc=\{fn=(\w+)", errors[0]) if errors else None
        if errors:
            evidence.append({"label": "librcheck (QNX runtime memory checker), first error", "text": errors[0]})
        report["faults"].append({
            "case": case["id"], "kind": case["c_fault"], "title": f"{case['title']}: {case['c_fault']}",
            "c": f"The C build was {describe_exit(case['c']['exit'])}"
                 + (f"; librcheck reports the bad write in {where.group(1)}()." if where else "."),
            "rust": f"The Rust build finished with {describe_exit(case['rust']['exit'])}.",
            "evidence": evidence,
        })

    def _interop(self, p: Program, report: dict) -> None:
        """Runs the cases with a Rust client too, against both servers."""
        cases = [c for c in p.cases if not c.c_fault and not c.hold and not c.launcher]
        with self.events.stage(f"interop:{p.id}", f"{p.title}: interop") as st:
            lines = [self._serve_line(p, case, pairing, 1) for case in cases for pairing in ("rc", "rr")]
            self._job(lines, f"interop:{p.id}")
            files = self.target.fetch()
            baseline = {c["id"]: c["c"] for c in report["cases"]}
            ported = {c["id"]: c["rust"] for c in report["cases"]}
            rows = []
            for pairing in ("cc", "cr", "rc", "rr"):
                client, server = PAIRINGS[pairing]
                same, differing = 0, []
                for case in cases:
                    side = (baseline if pairing == "cc" else ported)[case.id] if pairing in ("cc", "cr") \
                        else self._side(files, p, case, pairing, runs=1)
                    if same_outcome(side, baseline[case.id]):
                        same += 1
                    else:
                        differing.append(case.id)
                rows.append({"client": LANG[client], "server": LANG[server], "baseline": pairing == "cc",
                             "matching": same, "cases": len(cases), "differing": differing})
            report["interop"] = rows
            ok = all(r["matching"] == r["cases"] for r in rows)
            st["detail"] = ", ".join(f"{r['client']} client / {r['server']} server {r['matching']} of {r['cases']}" for r in rows[1:])
            if not ok:
                st["state"] = "fail"

    # -- whole run --------------------------------------------------------

    def run(self) -> dict:
        self.preflight()
        self.build()
        self.deploy()
        crate = self.crate_checks()
        programs = [self.check_program(p) for p in self.programs()]
        self.target.cleanup()
        return {
            "runs_per_case": self.runs,
            **self.info, "crate": crate, "programs": programs, "builds": self.builds,
        }


# -- comparison -------------------------------------------------------------

def zip_longest(a: list, b: list):
    for i in range(max(len(a), len(b))):
        yield (a[i] if i < len(a) else None, b[i] if i < len(b) else None)


def same_outcome(a: dict, b: dict) -> bool:
    return all(a[k] == b[k] for k in ("status", "transcript", "exit", "server_exit"))


def first_differences(c_lines: list[str], r_lines: list[str], limit: int = 6) -> list[dict]:
    diff = [{"line": i + 1, "c": a, "rust": b} for i, (a, b) in enumerate(zip_longest(c_lines, r_lines)) if a != b]
    return diff[:limit]


def judge(case: Case, c: dict, r: dict) -> tuple[str, str]:
    """Classifies one case. Returns (status, note).

    matching   same transcript and exit codes in every run of both builds
    c-fault    the C original failed the way the case says it does, the port did not
    flaky      one build did not give the same result in every run
    differing  anything else
    """
    if not c["stable"] or not r["stable"]:
        which = " and ".join(n for n, s in (("C", c), ("Rust", r)) if not s["stable"])
        return "flaky", f"the {which} build did not give the same result in every run"
    c_failed = c["status"] == "hung" or (c["exit"] or 0) > 128
    r_fine = r["status"] == "done" and r["exit"] == 0
    if case.c_fault:
        if c_failed and r_fine:
            what = "left the client REPLY-blocked" if c["status"] == "hung" else f"was {describe_exit(c['exit'])}"
            return "c-fault", f"behaviour differs: C {what}, Rust did not"
        if same_outcome(c, r):
            return "matching", f"the known C fault ({case.c_fault}) did not show in this run"
        return "differing", "neither the same result nor the known C fault"
    if not same_outcome(c, r):
        if c["status"] != r["status"]:
            return "differing", f"C run {c['status']}, Rust run {r['status']}"
        if c["transcript"] != r["transcript"]:
            diff = first_differences(c["transcript"], r["transcript"], 1)[0]
            return "differing", f"transcripts differ from line {diff['line']}"
        if c["exit"] != r["exit"]:
            return "differing", f"exit codes differ: C {c['exit']}, Rust {r['exit']}"
        return "differing", f"server exit differs: C {c['server_exit']}, Rust {r['server_exit']}"
    if c["status"] != "done":
        return "differing", f"both runs ended as {c['status']}"
    if case.expect and case.expect not in "\n".join(c["transcript"]):
        return "differing", f"both builds agree, but neither shows the expected `{case.expect}`"
    return "matching", ""


def _build_summary(build: dict | None) -> dict | None:
    if build is None:
        return None
    return {"command": build["command"], "ok": build["ok"], "warnings": build["warnings"], "log": build["log"]}
