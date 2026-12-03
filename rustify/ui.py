"""The local web app and the single-file report.

`qnx-rustify ui` serves the files in ui/ on 127.0.0.1, hands the browser the
last report and can start a check, whose progress events it streams. The same
page, with its style, script, fonts and the report data written into it, is
report/report.html: one file that opens without a server.

Only the Python standard library is used.
"""

from __future__ import annotations

import base64
import json
import re
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import __version__, suite as suite_mod
from .config import REPORT, ROOT, Config
from .events import Events, console

UI = ROOT / "ui"
FONTS = UI / "fonts"
TYPES = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
         ".js": "text/javascript; charset=utf-8", ".woff2": "font/woff2", ".svg": "image/svg+xml"}

# ui/fonts/<Family>-<Style>.woff2, for example IBMPlexSans-Medium.woff2. The
# folder may be empty: the page then uses the fonts of the system it runs on.
FONT_WEIGHTS = {"Regular": 400, "Medium": 500, "SemiBold": 600}


def font_css(inline: bool) -> str:
    rules = []
    for file in sorted(FONTS.glob("*.woff2")):
        family, _, style = file.stem.partition("-")
        weight = FONT_WEIGHTS.get(style)
        if not weight:
            continue
        name = re.sub(r"(?<=[a-z])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", " ", family)
        src = ("data:font/woff2;base64," + base64.b64encode(file.read_bytes()).decode("ascii")) if inline \
            else f"fonts/{file.name}"
        rules.append(f'@font-face{{font-family:"{name}";font-weight:{weight};font-style:normal;'
                     f'font-display:swap;src:url({src}) format("woff2")}}')
    return "\n".join(rules)


def standalone_html(report: dict) -> str:
    """index.html with everything it loads written into it."""
    page = (UI / "index.html").read_text(encoding="utf-8")
    style = font_css(inline=True) + "\n" + (UI / "app.css").read_text(encoding="utf-8")
    script = (UI / "app.js").read_text(encoding="utf-8")
    data = json.dumps(report, separators=(",", ":")).replace("</", "<\\/")
    page = page.replace('<link rel="stylesheet" href="fonts.css">\n', "")
    page = page.replace('<link rel="stylesheet" href="app.css">', f"<style>\n{style}\n</style>")
    page = page.replace('<script src="app.js"></script>',
                        f'<script id="report-data" type="application/json">{data}</script>\n'
                        f"<script>\n{script}\n</script>")
    return page


class Run:
    """One check started from the browser. Events are kept so that a page that
    connects late, or reloads, gets the whole run."""

    def __init__(self):
        self.events: list[dict] = []
        self.changed = threading.Condition()
        self.running = False

    def add(self, event: dict) -> None:
        event = {k: v for k, v in event.items() if k != "at"}       # no timings leave this process
        with self.changed:
            self.events.append(event)
            self.changed.notify_all()

    def start(self, cfg: Config, options: dict) -> bool:
        with self.changed:
            if self.running:
                return False
            self.running = True
            self.events = []
        threading.Thread(target=self._work, args=(cfg, options), daemon=True).start()
        return True

    def _work(self, cfg: Config, options: dict) -> None:
        from . import report as report_mod
        from .checker import Checker
        events = Events(console, self.add)
        try:
            suite = suite_mod.load()
            known = {p.id for p in suite.programs}
            only = {p for p in options.get("programs") or [] if p in known} or None
            checker = Checker(cfg, suite, events, runs=3, mutations=bool(options.get("mutations", True)), only=only)
            report = report_mod.assemble(checker.run())
            report_mod.write(report)
            events.emit("verdict", text=report["verdict"], lines=report["reasons"])
            self.add({"t": "done", "ok": True})
        except Exception as exc:                                    # shown in the page, not swallowed
            self.add({"t": "done", "ok": False, "error": str(exc) or exc.__class__.__name__})
        finally:
            with self.changed:
                self.running = False
                self.changed.notify_all()


def suite_outline() -> dict:
    """What a run will do, so the page can draw it before the first event."""
    suite = suite_mod.load()
    programs = []
    for p in suite.programs:
        programs.append({
            "id": p.id, "title": p.title, "kind": p.kind,
            "cases": [{"id": c.id, "title": c.title} for c in p.cases],
            "interop": p.kind == "server" and bool(p.client_rust),
            "mutations": bool(p.mutations and p.mutations.exists()),
        })
    return {"version": __version__, "programs": programs}


def make_handler(cfg: Config, run: Run):
    class Handler(BaseHTTPRequestHandler):
        server_version = "qnx-rustify"

        def log_message(self, *args) -> None:
            pass

        def _send(self, status: int, body: bytes, kind: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status: int, value) -> None:
            self._send(status, json.dumps(value).encode("utf-8"), "application/json; charset=utf-8")

        def _local(self) -> bool:
            """Refuses requests that another site's page made the browser send."""
            host = self.headers.get("Host", "").split(":")[0]
            origin = self.headers.get("Origin")
            if host not in ("127.0.0.1", "localhost"):
                return False
            return origin is None or re.fullmatch(r"http://(127\.0\.0\.1|localhost)(:\d+)?", origin) is not None

        def do_GET(self) -> None:
            path = self.path.split("?")[0]
            if not self._local():
                return self._json(403, {"error": "local requests only"})
            if path == "/api/report":
                file = REPORT / "report.json"
                if not file.exists():
                    return self._json(404, {"error": "no report yet"})
                return self._send(200, file.read_bytes(), "application/json; charset=utf-8")
            if path == "/api/suite":
                return self._json(200, {**suite_outline(), "running": run.running})
            if path == "/api/events":
                return self._events()
            if path == "/fonts.css":
                return self._send(200, font_css(inline=False).encode("utf-8"), TYPES[".css"])
            name = "index.html" if path == "/" else path.lstrip("/")
            file = (UI / name).resolve()
            if UI.resolve() not in file.parents or not file.is_file() or file.suffix not in TYPES:
                return self._json(404, {"error": "not found"})
            self._send(200, file.read_bytes(), TYPES[file.suffix])

        def do_POST(self) -> None:
            if not self._local() or "application/json" not in self.headers.get("Content-Type", ""):
                return self._json(403, {"error": "local JSON requests only"})
            if self.path != "/api/run":
                return self._json(404, {"error": "not found"})
            try:
                options = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            except ValueError:
                return self._json(400, {"error": "the request body is not JSON"})
            if not run.start(cfg, options if isinstance(options, dict) else {}):
                return self._json(409, {"error": "a check is already running"})
            self._json(202, {"started": True})

        def _events(self) -> None:
            """Server-sent events: the run so far, then each event as it happens."""
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            sent = 0
            try:
                while True:
                    with run.changed:
                        while sent >= len(run.events) and run.running:
                            if not run.changed.wait(timeout=15):
                                break
                        batch = run.events[sent:]
                        finished = not run.running
                    if not batch and not finished:
                        self.wfile.write(b": waiting\n\n")           # keeps the connection open
                    for event in batch:
                        self.wfile.write(f"data: {json.dumps(event)}\n\n".encode("utf-8"))
                    self.wfile.flush()
                    sent += len(batch)
                    if finished and sent >= len(run.events):
                        self.wfile.write(b"event: end\ndata: {}\n\n")
                        self.wfile.flush()
                        return
            except (BrokenPipeError, ConnectionError):
                return

    return Handler


def serve(cfg: Config, port: int = 8787, open_browser: bool = True) -> int:
    if not (UI / "index.html").exists():
        print("ui/index.html is missing", flush=True)
        return 2
    try:
        server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(cfg, Run()))
    except OSError as exc:
        print(f"could not listen on 127.0.0.1:{port}: {exc}\nTry another port:  qnx-rustify ui --port {port + 1}")
        return 2
    server.daemon_threads = True
    url = f"http://127.0.0.1:{port}/"
    print(f"QNX Rustify {__version__}\n  report and checker at {url}\n  Ctrl+C stops it", flush=True)
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped")
    finally:
        server.server_close()
    return 0
