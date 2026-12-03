"""Turns a checker result into the report: one JSON file, and one HTML file
that carries the same JSON and renders it without a server."""

from __future__ import annotations

import datetime
import json
from pathlib import Path

from . import __version__
from .config import REPORT, ROOT

PASSED = "passed on QNX - needs review"
DIFFERENCES = "differences found - needs review"
INCOMPLETE = "incomplete - needs review"

# Said in every report, because a matching test run is not a proof.
LIMITS = [
    "Inputs outside the committed cases. The port is only known to agree with the C original on these.",
    "Every interleaving of concurrent clients. Each case was run three times, not exhaustively.",
    "Timing. No latency or throughput was measured, and none is claimed.",
    "Certification. This is a migration aid, not certification evidence.",
]


def verdict(result: dict) -> tuple[str, list[str]]:
    """The overall status and the reasons for it. There is no "success"."""
    reasons: list[str] = []
    incomplete = False
    crate = result["crate"]
    if crate["tests"]["total"] == 0 or crate["tests"]["passed"] != crate["tests"]["total"]:
        reasons.append(f"qnx-ipc tests: {crate['tests']['passed']} of {crate['tests']['total']} passed on the target")
    if not crate["layout"]["identical"]:
        reasons.append("the Rust struct layouts are not identical to the C ones")
    if crate["unsafe"]["files"] and set(crate["unsafe"]["files"]) != {"src/sys.rs"}:
        reasons.append("unsafe code found outside qnx-ipc/src/sys.rs")
    for p in result["programs"]:
        if p["state"] != "checked":
            incomplete = True
            reasons.append(f"{p['title']}: {p['note']}")
            continue
        counts = p["counts"]
        if counts["differing"]:
            reasons.append(f"{p['title']}: {counts['differing']} case(s) differ between C and Rust")
        if counts["flaky"]:
            reasons.append(f"{p['title']}: {counts['flaky']} case(s) did not repeat")
        safety = p["rust"]["safety"]
        if safety and not safety["clean"]:
            reasons.append(f"{p['title']}: the port fails the pre-build check ({', '.join(safety['problems'])})")
        for row in p["interop"]:
            if row["matching"] != row["cases"]:
                reasons.append(f"{p['title']}: {row['client']} client with {row['server']} server differs in "
                               f"{row['cases'] - row['matching']} case(s)")
    if incomplete:
        return INCOMPLETE, reasons
    return (DIFFERENCES if reasons else PASSED), reasons


def assemble(result: dict) -> dict:
    status, reasons = verdict(result)
    programs = [p for p in result["programs"] if p["state"] == "checked"]
    totals = {
        "programs": len(result["programs"]),
        "cases": sum(p["counts"]["cases"] for p in programs),
        "matching": sum(p["counts"]["matching"] for p in programs),
        "differing": sum(p["counts"]["differing"] for p in programs),
        "flaky": sum(p["counts"]["flaky"] for p in programs),
        "c_faults": sum(p["counts"]["c_fault"] for p in programs),
        "review_items": sum(len(p["review"]["items"]) + len(p["review"]["unmapped"]) for p in programs),
        "unsafe_in_ports": sum((p["rust"]["safety"] or {}).get("unsafe", 0) for p in programs),
        "unsafe_in_crate": result["crate"]["unsafe"]["total"],
    }
    return {
        "schema": 1,
        "tool": {"name": "qnx-rustify", "version": __version__},
        "generated": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "verdict": status,
        "reasons": reasons,
        "totals": totals,
        "limits": LIMITS,
        **result,
    }


def write(report: dict, directory: Path | None = None) -> dict[str, Path]:
    directory = directory or REPORT
    directory.mkdir(parents=True, exist_ok=True)
    paths = {"json": directory / "report.json"}
    paths["json"].write_text(json.dumps(report, indent=1), encoding="utf-8", newline="\n")
    ui = ROOT / "ui"
    if (ui / "index.html").exists():
        from .ui import standalone_html
        paths["html"] = directory / "report.html"
        paths["html"].write_text(standalone_html(report), encoding="utf-8", newline="\n")
    return paths
