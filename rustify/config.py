"""Settings from rustify.toml, with environment overrides for CI."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BUILD = ROOT / "build"
BIN = BUILD / "bin"
RLIB = BUILD / "rust"
LOCAL = ROOT / "local"          # fetched or generated files that are not redistributed
REPORT = ROOT / "report"

# Windows OpenSSH negotiates a umac MAC that fails against the QNX sshd
# ("Corrupted MAC on input"), so the MAC list is always pinned.
SSH_MACS = "hmac-sha2-512-etm@openssh.com,hmac-sha2-256-etm@openssh.com,hmac-sha2-256"


@dataclass(frozen=True)
class Config:
    sdp_root: Path
    qcc_variant: str
    rust_target: str
    host: str
    user: str
    key: Path
    remote_dir: str

    @property
    def remote(self) -> str:
        return f"{self.user}@{self.host}"


def load(path: Path | None = None) -> Config:
    path = path or ROOT / "rustify.toml"
    data = tomllib.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    sdp = data.get("sdp", {})
    target = data.get("target", {})
    env = os.environ
    return Config(
        sdp_root=Path(env.get("RUSTIFY_SDP") or sdp.get("root", "D:/qnx800")),
        qcc_variant=sdp.get("qcc_variant", "gcc_ntox86_64"),
        rust_target=sdp.get("rust_target", "x86_64-pc-qnx"),
        host=env.get("RUSTIFY_HOST") or target.get("host", "192.168.56.101"),
        user=target.get("user", "root"),
        key=Path(env.get("RUSTIFY_KEY") or target.get("key", "D:/qnxvm/key/qnxvm_key")),
        remote_dir=target.get("dir", "/tmp/rustify"),
    )


def rel(path: Path) -> str:
    """A repo-relative path with forward slashes, for commands and reports."""
    try:
        return path.resolve().relative_to(ROOT).as_posix()
    except ValueError:
        return path.as_posix()
