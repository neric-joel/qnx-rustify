"""The QNX target, reached over SSH. Nothing is installed on it: binaries and
test inputs are streamed into a scratch directory and removed afterwards."""

from __future__ import annotations

import io
import subprocess
import tarfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from .config import BUILD, SSH_MACS, Config
from .sdp import Proc


@dataclass
class Upload:
    name: str                   # file name inside the remote directory
    data: bytes
    mode: int = 0o644

    @classmethod
    def binary(cls, path: Path, name: str | None = None) -> "Upload":
        return cls(name or path.name, path.read_bytes(), 0o755)

    @classmethod
    def text(cls, name: str, text: str, mode: int = 0o644) -> "Upload":
        return cls(name, text.replace("\r\n", "\n").encode("utf-8"), mode)


class Target:
    def __init__(self, cfg: Config):
        self.cfg = cfg

    def _ssh(self, command: str) -> list[str]:
        BUILD.mkdir(parents=True, exist_ok=True)
        return [
            "ssh", "-i", str(self.cfg.key),
            "-o", "BatchMode=yes",
            "-o", "StrictHostKeyChecking=no",
            "-o", f"UserKnownHostsFile={(BUILD / 'known_hosts').as_posix()}",
            "-o", "ConnectTimeout=8",
            "-o", "LogLevel=ERROR",
            "-o", f"MACs={SSH_MACS}",
            self.cfg.remote, command,
        ]

    def _exec(self, command: str, stdin: bytes | None, timeout: int) -> Proc:
        argv = self._ssh(command)
        try:
            done = subprocess.run(argv, input=stdin, capture_output=True, timeout=timeout, check=False)
        except subprocess.TimeoutExpired:
            return Proc(argv, 124, "", f"ssh: no answer from {self.cfg.host} within {timeout} s")
        except OSError as exc:
            return Proc(argv, 127, "", f"ssh: {exc}")
        return Proc(argv, done.returncode, done.stdout.decode("utf-8", "replace"), done.stderr.decode("utf-8", "replace"))

    def sh(self, command: str, timeout: int = 30) -> Proc:
        """Runs one short command line."""
        return self._exec(command, None, timeout)

    def script(self, text: str, timeout: int = 300) -> Proc:
        """Runs a multi-line shell script. It is written to the target first,
        so programs it starts cannot read the script itself as their stdin."""
        d = self.cfg.remote_dir
        body = text.replace("\r\n", "\n").encode("utf-8")
        return self._exec(f"mkdir -p {d} && cat > {d}/.job.sh && cd {d} && sh ./.job.sh", body, timeout)

    def stream(self, text: str, on_line, timeout: int = 900) -> Proc:
        """Like `script`, but hands each output line to `on_line` as it arrives."""
        d = self.cfg.remote_dir
        argv = self._ssh(f"mkdir -p {d} && cat > {d}/.job.sh && cd {d} && sh ./.job.sh")
        try:
            proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        except OSError as exc:
            return Proc(argv, 127, "", f"ssh: {exc}")
        killer = threading.Timer(timeout, proc.kill)
        killer.start()
        try:
            proc.stdin.write(text.replace("\r\n", "\n").encode("utf-8"))
            proc.stdin.close()
            lines = []
            for raw in proc.stdout:
                line = raw.decode("utf-8", "replace").rstrip("\r\n")
                lines.append(line)
                on_line(line)
            rc = proc.wait()
        finally:
            killer.cancel()
        return Proc(argv, rc, "\n".join(lines), "")

    def fetch(self, subdir: str = "out", timeout: int = 120) -> dict[str, str]:
        """Reads every file of a remote subdirectory back as text."""
        argv = self._ssh(f"cd {self.cfg.remote_dir} && tar -cf - {subdir}")
        done = subprocess.run(argv, capture_output=True, timeout=timeout, check=False)
        files: dict[str, str] = {}
        if done.returncode != 0 or not done.stdout:
            return files
        with tarfile.open(fileobj=io.BytesIO(done.stdout)) as tar:
            for member in tar.getmembers():
                if member.isfile():
                    data = tar.extractfile(member).read()
                    files[member.name.split("/", 1)[-1]] = data.decode("utf-8", "replace")
        return files

    def push(self, files: list[Upload], subdir: str = "", timeout: int = 120) -> Proc:
        """Streams files into the remote directory as one tar archive."""
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as tar:
            for f in files:
                info = tarfile.TarInfo(f.name)
                info.size = len(f.data)
                info.mode = f.mode
                info.mtime = int(time.time())
                tar.addfile(info, io.BytesIO(f.data))
        d = f"{self.cfg.remote_dir}/{subdir}".rstrip("/")
        return self._exec(f"mkdir -p {d} && cd {d} && tar -xf -", buf.getvalue(), timeout)

    def reset(self) -> Proc:
        d = self.cfg.remote_dir
        return self.sh(f"rm -rf {d} && mkdir -p {d} && echo ready")

    def cleanup(self) -> Proc:
        return self.sh(f"rm -rf {self.cfg.remote_dir}")
