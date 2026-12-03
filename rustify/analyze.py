"""Static checks on the sources: what is `unsafe`, what a port may depend on,
and the review queue that pairs each C message-passing site with its Rust line."""

from __future__ import annotations

import re
from pathlib import Path

# A port may use the standard library, qnx-ipc and the crates listed for it in
# suite.toml. Anything else is refused before the compiler runs.
BASE_CRATES = {"std", "core", "alloc", "crate", "self", "super", "qnx_ipc"}

# Tokens that must not appear in a port (outside comments and strings).
FORBIDDEN = {
    "unsafe": r"\bunsafe\b",
    "extern": r"\bextern\b",
    "#[link]": r"#\s*\[\s*link\b",
    "#![feature]": r"#\s*!\s*\[\s*feature\b",
    "no_mangle": r"\bno_mangle\b",
    "include!": r"\binclude(_str|_bytes)?\s*!",
    "asm!": r"\b(global_)?asm\s*!",
}


def strip_rust(text: str) -> str:
    """Blanks out comments, strings and char literals, keeping line numbers."""
    out = []
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if ch == "/" and nxt == "/":
            j = text.find("\n", i)
            j = n if j == -1 else j
            out.append(" " * (j - i))
            i = j
        elif ch == "/" and nxt == "*":
            j = text.find("*/", i + 2)
            j = n if j == -1 else j + 2
            out.append(re.sub(r"[^\n]", " ", text[i:j]))
            i = j
        elif ch == '"':
            j = i + 1
            while j < n and text[j] != '"':
                j += 2 if text[j] == "\\" else 1
            j = min(j + 1, n)
            out.append('"' + re.sub(r"[^\n]", " ", text[i + 1:j - 1]) + '"')
            i = j
        elif ch == "'" and re.match(r"'(\\.|[^\\'])'", text[i:i + 4]):
            m = re.match(r"'(\\.|[^\\'])'", text[i:i + 4])
            out.append(" " * m.end())
            i += m.end()
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def safety(text: str, allowed_crates: set[str] | None = None) -> dict:
    """What the pre-build check looks at. `clean` means the port may be compiled."""
    code = strip_rust(text)
    found = {name: len(re.findall(pattern, code)) for name, pattern in FORBIDDEN.items()}
    allowed = BASE_CRATES | (allowed_crates or set())
    crates = set(re.findall(r"^\s*(?:pub\s+)?use\s+(?:::)?([A-Za-z_][A-Za-z0-9_]*)", code, re.M))
    crates |= set(re.findall(r"\b([a-z_][a-z0-9_]*)::", code)) & {"libc", "nix", "tokio", "serde", "rand"}
    foreign = sorted(c for c in crates if c not in allowed and not _is_local_path(c, code))
    problems = [f"{name} x{count}" for name, count in found.items() if count]
    problems += [f"crate `{c}` is not allowed" for c in foreign]
    return {"unsafe": found["unsafe"], "extern": found["extern"], "foreign_crates": foreign,
            "problems": problems, "clean": not problems}


def _is_local_path(name: str, code: str) -> bool:
    """True if `name` is a module or an import alias declared in this file."""
    return bool(re.search(rf"\bmod\s+{name}\b", code) or re.search(rf"\bas\s+{name}\s*;", code))


def unsafe_report(crate_dir: Path) -> dict:
    """Counts `unsafe` per source file of the crate."""
    files = {}
    for path in sorted(crate_dir.rglob("*.rs")):
        code = strip_rust(path.read_text(encoding="utf-8"))
        count = len(re.findall(r"\bunsafe\b", code))
        if count:
            files[path.relative_to(crate_dir.parent).as_posix()] = count
    return {"files": files, "total": sum(files.values())}


# -- review queue ---------------------------------------------------------------

# What a reviewer should confirm at each kind of site. The key is the C call
# or marker found on the C line; the first match wins.
CHECKS: list[tuple[str, str, str]] = [
    ("SEEDED FAULT", "no reply in C",
     "C has no reply on this path. The Rust port drops the token, so the client gets EIO instead of blocking for ever. Confirm every client treats EIO as a failure."),
    ("MsgRead", "MsgRead",
     "C fetches the tail of a long message with MsgRead. Channel::receive() has already fetched it. Confirm the length check accepts and refuses the same messages."),
    ("MsgReceive", "MsgReceive",
     "Receive loop. C copies at most sizeof(msg) bytes; Rust gets the whole message. Confirm no handler relies on the message being cut short."),
    ("_PULSE_CODE_UNBLOCK", "unblock pulse",
     "The kernel keeps a signalled client blocked until it is answered. Confirm every parked token can be found by its id."),
    ("_PULSE_CODE_DISCONNECT", "disconnect pulse",
     "qnx-ipc detaches the scoid itself. Confirm tokens parked for that client are dropped."),
    ("ConnectDetach", "ConnectDetach",
     "Done inside qnx-ipc when a disconnect pulse arrives. Nothing to port; confirm it is not called twice."),
    ("MsgReply", "MsgReply",
     "Same status and the same bytes. The reply type is a Wire struct whose offsets are checked against the C header on the target."),
    ("MsgError", "MsgError",
     "Same errno. QNX numbers differ from Linux (ENOTSUP 48, ENOSYS 89, ETIMEDOUT 260), so use qnx_ipc::errno, not a literal."),
    ("name_attach", "name_attach",
     "The registered name must not change, or C clients will not find the server."),
    ("timer", "timer pulse",
     "Same pulse code, first expiry and period."),
    ("strcpy", "strcpy",
     "Unbounded copy into a fixed buffer in C. Rust owns a String, so longer input is accepted instead of corrupting memory. Confirm that is the behaviour you want."),
    ("malloc", "malloc",
     "Manual allocation in C, owned value in Rust. Confirm nothing relied on the allocation outliving its owner."),
    ("free", "free",
     "Manual free in C, Drop in Rust. Confirm nothing used the value after this point."),
    ("sscanf", "sscanf",
     "Width-limited tokens in C. Confirm the Rust parser splits over-long tokens the same way."),
]

C_SITES = re.compile(r"\b(MsgReceive|MsgReply|MsgError|MsgRead|MsgSendPulse|name_attach|ConnectDetach|timer_create|strcpy|malloc)\s*\(|SEEDED FAULT")


def _classify(c_line: str, c_context: str) -> tuple[str, str]:
    for needle, kind, check in CHECKS:
        if needle in c_line:
            return kind, check
    for needle, kind, check in CHECKS:
        if needle in c_context:
            return kind, check
    return "marked line", "The port names this C line as where the code came from. Compare the two."


def review_queue(c_text: str, rust_text: str) -> dict:
    """Pairs `// C:n` markers in the port with the C lines they name."""
    c_lines = c_text.splitlines()
    rust_lines = rust_text.splitlines()
    items, claimed = [], set()
    for marker_no, marker_line in enumerate(rust_lines, 1):
        for m in re.finditer(r"\bC:(\d+)", marker_line):
            c_no = int(m.group(1))
            rust_no, line = marker_no, marker_line
            if marker_line.lstrip().startswith("//"):
                # A marker on a line of its own stands for the code below it.
                below = next((n for n in range(marker_no + 1, len(rust_lines) + 1)
                              if rust_lines[n - 1].strip() and not rust_lines[n - 1].lstrip().startswith("//")), None)
                if below:
                    rust_no, line = below, rust_lines[below - 1]
            if not 1 <= c_no <= len(c_lines):
                items.append({"c_line": c_no, "rust_line": rust_no, "kind": "bad reference", "c_code": "",
                              "rust_code": line.strip(), "check": f"The port refers to C line {c_no}, which does not exist."})
                continue
            c_code = c_lines[c_no - 1]
            context = "\n".join(c_lines[max(0, c_no - 2):c_no + 1])
            kind, check = _classify(c_code, context)
            claimed.update({c_no - 1, c_no, c_no + 1})
            items.append({"c_line": c_no, "rust_line": rust_no, "kind": kind, "c_code": c_code.strip(),
                          "rust_code": re.sub(r"\s*//\s*C:\d+.*$", "", line).strip() or line.strip(), "check": check})
    unmapped = []
    for c_no, line in enumerate(c_lines, 1):
        if C_SITES.search(line) and c_no not in claimed and not line.lstrip().startswith(("*", "/*", "//")):
            unmapped.append({"c_line": c_no, "c_code": line.strip()})
    items.sort(key=lambda item: (item["c_line"], item["rust_line"]))
    for i, item in enumerate(items, 1):
        item["id"] = f"R{i}"
    return {"items": items, "unmapped": unmapped}


def count_lines(text: str) -> int:
    return sum(1 for line in text.splitlines() if line.strip())
