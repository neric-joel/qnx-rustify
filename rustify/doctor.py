"""`qnx-rustify doctor`: checks the QNX SDP, the Rust toolchain in it and the
target, one item per line, and prints the fix next to anything that is wrong.

Every item here cost somebody an evening once. The fixes are the ones that
worked on QNX SDP 8.0 with the Ferrocene rustc it ships.
"""

from __future__ import annotations

import re
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path

from .config import BUILD, ROOT, SSH_MACS, Config
from .sdp import Sdp, SdpError
from .target import Target

OK, NOTE, FAIL = "ok", "note", "FAIL"
DOCUMENTED_TARGET = "x86_64-pc-nto-qnx800"


@dataclass
class Item:
    state: str
    title: str
    detail: str = ""
    fix: str = ""


def check_host(cfg: Config) -> list[Item]:
    items = []
    version = sys.version_info
    items.append(Item(OK if version >= (3, 11) else FAIL, "Python", f"{version.major}.{version.minor}.{version.micro}",
                      "" if version >= (3, 11) else "Python 3.11 or newer is needed (tomllib)."))
    spaced = " " in str(ROOT)
    items.append(Item(FAIL if spaced else OK, "repository path", str(ROOT),
                      "Move the repository to a path without spaces. The QNX linker driver splits "
                      "arguments on spaces and then cannot find its inputs." if spaced else ""))
    return items


def check_sdp(cfg: Config) -> tuple[list[Item], Sdp | None]:
    sdp = Sdp(cfg)
    try:
        env = sdp.env()
    except SdpError as exc:
        return [Item(FAIL, "QNX SDP", str(exc), "Set [sdp] root in rustify.toml (or QNX_SDP_ROOT) to the directory "
                                                 "that holds qnxsdp-env.bat / qnxsdp-env.sh.")], None
    items = [Item(OK, "QNX SDP", f"{cfg.sdp_root}  (QNX_TARGET={env.get('QNX_TARGET', '?')})")]

    qcc = sdp.run(["qcc", "-V"])
    variants = re.findall(r"^\s*(\S*gcc_nto\S+)", qcc.text, re.M)
    version = re.search(r"(\d+\.\d+\.\d+),gcc_nto", qcc.text)
    if not variants:
        items.append(Item(FAIL, "qcc", qcc.text[:120] or "did not run", "Install the QNX SDP 8.0 host tools."))
    elif not any(cfg.qcc_variant in v for v in variants):
        items.append(Item(FAIL, "qcc", f"no variant {cfg.qcc_variant}", f"Known variants: {', '.join(variants[:6])}. "
                          "Set [sdp] qcc_variant in rustify.toml."))
    else:
        items.append(Item(OK, "qcc", f"{version.group(1) if version else '?'}, -V{cfg.qcc_variant}"))

    rustc = sdp.run(["rustc", "-V"])
    if not rustc.ok:
        items.append(Item(FAIL, "rustc", rustc.text[:160] or "not found in the SDP environment",
                          "Install the Rust package for QNX SDP 8.0 from QNX Software Center. "
                          "A rustup toolchain has no std for QNX and will not do."))
        return items, sdp
    items.append(Item(OK, "rustc", rustc.out.strip().removeprefix("rustc ")))

    targets = sdp.run(["rustc", "--print", "target-list"]).out.split()
    if cfg.rust_target not in targets:
        qnx = [t for t in targets if "qnx" in t or "nto" in t]
        items.append(Item(FAIL, "Rust target", f"{cfg.rust_target} is not known to this rustc",
                          f"This rustc knows: {', '.join(qnx) or 'no QNX target'}. Set [sdp] rust_target in rustify.toml."))
    else:
        items.append(Item(OK, "Rust target", cfg.rust_target))
    if DOCUMENTED_TARGET not in targets and cfg.rust_target != DOCUMENTED_TARGET:
        items.append(Item(NOTE, "target name", f"{DOCUMENTED_TARGET} is not accepted by this rustc",
                          f"Guides written for upstream Rust use {DOCUMENTED_TARGET}. With the rustc from the SDP "
                          f"pass --target {cfg.rust_target}; in code test cfg(target_os = \"qnx\") as well as \"nto\"."))

    sysroot = Path(sdp.run(["rustc", "--print", "sysroot"]).out.strip())
    std = sysroot / "lib" / "rustlib" / cfg.rust_target / "lib"
    items.append(Item(OK if std.is_dir() else FAIL, "std for the target", str(std) if std.is_dir() else "missing",
                      "" if std.is_dir() else "The Rust package of the SDP is incomplete; reinstall it."))
    host = re.search(r"^host: (\S+)", sdp.run(["rustc", "-vV"]).out, re.M)
    if host and not (sysroot / "lib" / "rustlib" / host.group(1) / "lib").is_dir():
        items.append(Item(NOTE, "std for the host", f"none for {host.group(1)}",
                          "Build scripts and proc macros cannot be compiled, so crates that need them (libc, bindgen, "
                          "serde_derive) will not build. qnx-ipc declares the kernel calls it uses itself for this reason."))

    cargo = sdp.run(["cargo", "-V"])
    if cargo.ok:
        items.append(Item(OK, "cargo", cargo.out.strip().removeprefix("cargo ")))
    else:
        items.append(Item(NOTE, "cargo", "did not start: " + (cargo.text.splitlines() or ["no output"])[0][:110],
                          "Often an application-control policy (Windows Smart App Control or WDAC) that blocks cargo.exe "
                          "while allowing rustc.exe. qnx-rustify drives rustc directly and does not need cargo."))

    probe = BUILD / "doctor"
    probe.mkdir(parents=True, exist_ok=True)
    (probe / "hello.rs").write_text('fn main() { println!("hello from Rust on QNX"); }\n', encoding="utf-8")
    built = sdp.run(["rustc", "--edition", "2021", "--target", cfg.rust_target,
                     (probe / "hello.rs").relative_to(ROOT).as_posix(), "-o", (probe / "hello").relative_to(ROOT).as_posix()])
    if built.ok:
        items.append(Item(OK, "compile and link", "a Rust hello world links for the target"))
    else:
        first = next((l for l in built.text.splitlines() if l.startswith("error")), built.text[:160])
        items.append(Item(FAIL, "compile and link", first,
                          "rustc links through qcc: run it inside the SDP environment (qnxsdp-env), and keep every "
                          "path free of spaces."))
    return items, sdp


def check_target(cfg: Config, hello: Path) -> list[Item]:
    items = []
    if not shutil.which("ssh"):
        return [Item(FAIL, "ssh", "no ssh client on PATH", "Install OpenSSH (Windows: Settings, Optional features).")]
    if not cfg.key.exists():
        items.append(Item(FAIL, "SSH key", f"{cfg.key} does not exist", "Set [target] key in rustify.toml to the private key "
                                                                        "of the target's root user (mkqnximage writes one)."))
        return items
    target = Target(cfg)
    uname = target.sh("uname -sr")
    if not uname.ok:
        return items + [Item(FAIL, "target", f"no SSH connection to {cfg.remote}: {(uname.text or 'timed out')[:120]}",
                             "Start the QNX target and check [target] host in rustify.toml (mkqnximage --getip prints the "
                             f"address). If your own ssh ends with \"Corrupted MAC on input\", add  -o MACs={SSH_MACS}  "
                             "(qnx-rustify always passes it).")]
    system = uname.out.strip()
    is_qnx8 = system.startswith("QNX") and " 8." in f" {system}"
    items.append(Item(OK if is_qnx8 else FAIL, "target", f"{system} at {cfg.host}",
                      "" if is_qnx8 else "This project was built and checked on QNX 8.0 only."))

    probe = target.script("\n".join([
        "df -k /tmp | tail -1",
        "for t in pidin on tar; do command -v $t >/dev/null 2>&1 && echo have-$t; done",
        "pidin -F '%n' 2>/dev/null | grep -q dumper && echo have-dumper",
        "",
    ]), timeout=30)
    free = re.search(r"\s(\d+)\s+\d+%", probe.out)
    free_mb = int(free.group(1)) // 1024 if free else None
    if free_mb is None:
        items.append(Item(NOTE, "space on the target", "could not read df", ""))
    else:
        low = free_mb < 20
        items.append(Item(FAIL if low else OK, "space on the target", f"{free_mb} MB free in /tmp",
                          "The run needs about 10 MB. On the stock VM image /tmp is on disk: remove old files there."
                          if low else ""))
    for tool, why in (("pidin", "shows the REPLY-blocked client in the fault evidence"),
                      ("on", "runs the client at another priority for the priority cases"),
                      ("tar", "is how files are copied in and out")):
        have = f"have-{tool}" in probe.out
        items.append(Item(OK if have else FAIL, tool, "present" if have else "missing",
                          "" if have else f"`{tool}` {why}. Add it to the target image."))
    dumper = "have-dumper" in probe.out
    items.append(Item(OK if dumper else NOTE, "dumper", "running" if dumper else "not running",
                      "" if dumper else "Without dumper the crash evidence has no core file line. Start `dumper` on the target."))

    if hello.exists():
        from .target import Upload
        pushed = target.push([Upload.binary(hello, "doctor_hello")])
        ran = target.sh(f"cd {cfg.remote_dir} && ./doctor_hello; rm -f doctor_hello; rmdir {cfg.remote_dir} 2>/dev/null")
        good = pushed.ok and "hello from Rust on QNX" in ran.out
        items.append(Item(OK if good else FAIL, "run on the target", ran.out.strip() or ran.text[:120],
                          "" if good else "The binary built for the target did not run there. Check that the target's "
                                          "architecture matches [sdp] rust_target."))
    return items


def check_optional(cfg: Config) -> list[Item]:
    rcheck = cfg.sdp_root / "target" / "qnx" / "x86_64" / "usr" / "lib" / "librcheck.so.1"
    return [Item(OK if rcheck.exists() else NOTE, "librcheck", "found in the SDP" if rcheck.exists() else "not in the SDP",
                 "" if rcheck.exists() else "Without it a crash of the C original is reported by exit code and core "
                                             "file only, not with the function that wrote out of bounds.")]


def run(cfg: Config) -> int:
    print("QNX Rustify doctor\n")
    items = check_host(cfg)
    sdp_items, sdp = check_sdp(cfg)
    items += sdp_items
    if sdp:
        items += check_target(cfg, BUILD / "doctor" / "hello")
        items += check_optional(cfg)
    width = max(len(i.title) for i in items)
    for item in items:
        print(f"  {item.state:<4}  {item.title:<{width}}  {item.detail}")
        if item.fix:
            print(f"  {'':<4}  {'':<{width}}  fix: {item.fix}" if item.state == FAIL else
                  f"  {'':<4}  {'':<{width}}  {item.fix}")
    failed = sum(i.state == FAIL for i in items)
    notes = sum(i.state == NOTE for i in items)
    print(f"\n  {len(items) - failed - notes} ok, {notes} notes, {failed} to fix")
    return 1 if failed else 0
