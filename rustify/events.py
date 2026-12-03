"""Progress events. The console and the local web UI both listen to the same stream."""

from __future__ import annotations

import re
import sys
import time
from contextlib import contextmanager
from typing import Callable

Sink = Callable[[dict], None]

# Rust's test harness ends with "; finished in 0.10s". Timings measured on QNX
# are not published, so they are cut before a line enters the stream.
TIMING = re.compile(r";?\s*finished in [0-9.]+\s*s\b")


class Events:
    def __init__(self, *sinks: Sink):
        self.sinks = list(sinks)
        self.started = time.time()

    def emit(self, kind: str, **data) -> None:
        event = {"t": kind, "at": round(time.time() - self.started, 2), **data}
        for sink in self.sinks:
            sink(event)

    def log(self, line: str, stage: str = "") -> None:
        self.emit("log", stage=stage, line=TIMING.sub("", line))

    @contextmanager
    def stage(self, stage_id: str, title: str):
        """Brackets one pipeline stage. The body sets `result["detail"]` and may
        set `result["state"]` to "warn" or "fail"; an exception marks it failed."""
        result = {"state": "ok", "detail": ""}
        self.emit("stage", id=stage_id, title=title, state="start")
        try:
            yield result
        except Exception as exc:
            self.emit("stage", id=stage_id, title=title, state="fail", detail=str(exc))
            raise
        self.emit("stage", id=stage_id, title=title, state=result["state"], detail=result["detail"])


def console(event: dict) -> None:
    """Prints one line per finished stage, and the lines that matter in between."""
    kind = event["t"]
    if kind == "stage" and event["state"] != "start":
        mark = {"ok": "ok  ", "warn": "note", "fail": "FAIL"}[event["state"]]
        print(f"  {mark}  {event['title']:<22} {event.get('detail', '')}", flush=True)
    elif kind == "banner":
        print(event["text"], flush=True)
    elif kind == "log" and event.get("show"):
        print(f"        {event['line']}", flush=True)
    elif kind == "verdict":
        print(f"\n  {event['text']}", flush=True)
        for line in event.get("lines", []):
            print(f"  {line}", flush=True)


def verbose(event: dict) -> None:
    if event["t"] == "log":
        print(f"        {event['line']}", file=sys.stderr, flush=True)
