"""The QNX SDP 8.0 host tools: qcc for C, rustc (Ferrocene) for Rust.

rustc is driven directly rather than through cargo. The harness then needs
nothing but the two compilers, and every build command it runs is short enough
to print in the report.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

from .config import BIN, RLIB, ROOT, Config, rel


@dataclass
class Proc:
    argv: list[str]
    rc: int
    out: str
    err: str

    @property
    def ok(self) -> bool:
        return self.rc == 0

    @property
    def command(self) -> str:
        return " ".join(self.argv)

    @property
    def text(self) -> str:
        return (self.out + self.err).strip()


class SdpError(RuntimeError):
    pass


@dataclass
class Sdp:
    cfg: Config
    _env: dict[str, str] | None = field(default=None, repr=False)

    def env(self) -> dict[str, str]:
        """The environment after the SDP's own setup script has run."""
        if self._env is not None:
            return self._env
        root = self.cfg.sdp_root
        if sys.platform == "win32":
            script = root / "qnxsdp-env.bat"
            # A plain string: cmd.exe does not understand the quoting that
            # subprocess applies to argument lists.
            argv = f"cmd.exe /d /c call {script} >nul 2>&1 & set"
        else:
            script = root / "qnxsdp-env.sh"
            argv = ["bash", "-c", f'. "{script}" >/dev/null 2>&1 && env']
        if not script.exists():
            raise SdpError(f"QNX SDP not found: {script} is missing (set [sdp] root in rustify.toml)")
        dump = subprocess.run(argv, capture_output=True, text=True, check=False).stdout
        env = dict(os.environ)
        for line in dump.splitlines():
            key, sep, value = line.partition("=")
            if sep and key and not key.startswith("="):
                env[key] = value
        if "QNX_HOST" not in env:
            raise SdpError(f"{script} did not set QNX_HOST")
        self._env = env
        return env

    def which(self, tool: str) -> str | None:
        return shutil.which(tool, path=self.env().get("PATH") or self.env().get("Path"))

    def run(self, argv: list[str], timeout: int = 600) -> Proc:
        """Runs an SDP tool from the repository root."""
        exe = self.which(argv[0])
        if exe is None:
            return Proc(argv, 127, "", f"{argv[0]}: not found in the SDP environment")
        try:
            done = subprocess.run([exe, *argv[1:]], cwd=ROOT, env=self.env(), capture_output=True,
                                  text=True, encoding="utf-8", errors="replace", timeout=timeout, check=False)
        except subprocess.TimeoutExpired:
            return Proc(argv, 124, "", f"{argv[0]}: timed out after {timeout} s")
        except OSError as exc:
            # For example an application-control policy refusing to start the tool.
            return Proc(argv, 126, "", f"{argv[0]}: {exc}")
        return Proc(argv, done.returncode, done.stdout, done.stderr)

    # -- C ---------------------------------------------------------------

    def qcc(self, source: Path, output: str, flags: tuple[str, ...] = ()) -> Proc:
        BIN.mkdir(parents=True, exist_ok=True)
        return self.run(["qcc", f"-V{self.cfg.qcc_variant}", "-Wall", *flags, rel(source), "-o", rel(BIN / output)])

    # -- Rust ------------------------------------------------------------

    def _rustc(self, *args: str) -> list[str]:
        return ["rustc", "--edition", "2021", "--target", self.cfg.rust_target, "-O", *args]

    def rust_lib(self, name: str, source: Path, deps: tuple[str, ...] = (), out_dir: Path | None = None) -> Proc:
        out_dir = out_dir or RLIB
        out_dir.mkdir(parents=True, exist_ok=True)
        return self.run(self._rustc("--crate-type", "rlib", "--crate-name", name, *self._externs(deps),
                                    rel(source), "--out-dir", rel(out_dir)))

    def rust_bin(self, source: Path, output: str, deps: tuple[str, ...] = (), test: bool = False,
                 crate_name: str | None = None, replaced: dict[str, Path] | None = None) -> Proc:
        """`replaced` maps a dependency to another build of it (the mutation check uses this)."""
        BIN.mkdir(parents=True, exist_ok=True)
        extra = ["--test"] if test else []
        if crate_name:
            extra += ["--crate-name", crate_name]
        return self.run(self._rustc(*extra, *self._externs(deps, replaced), rel(source), "-o", rel(BIN / output)))

    def _externs(self, deps: tuple[str, ...], replaced: dict[str, Path] | None = None) -> list[str]:
        args = ["-L", f"dependency={rel(RLIB)}"] if deps else []
        for dep in deps:
            rlib = (replaced or {}).get(dep, RLIB / f"lib{dep}.rlib")
            args += ["--extern", f"{dep}={rel(rlib)}"]
        return args

    def strip(self, names: list[str]) -> Proc:
        """Rust binaries carry symbols by default; the target's /tmp is small."""
        tool = "ntox86_64-strip" if "x86_64" in self.cfg.rust_target else "ntoaarch64-strip"
        return self.run([tool, *[rel(BIN / n) for n in names]])

    def version(self, tool: str) -> str:
        proc = self.run([tool, "-V"] if tool != "qcc" else ["qcc", "-V"])
        return proc.text
