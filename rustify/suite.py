"""The corpus: which programs exist, how they are built and which cases run."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from .config import ROOT


@dataclass
class Case:
    id: str
    title: str
    group: str = "cases"        # "cases" or "robustness"
    vector: str = ""            # server programs: commands for the client
    input: str = ""             # filter programs: file fed to stdin
    launcher: str = ""          # prefix for the client command, e.g. "on -p 40"
    expect: str = ""            # text both transcripts must contain
    hold: str = ""              # vector for a client that is killed while blocked
    limit: int = 8              # seconds before a client counts as hung
    c_fault: str = ""           # the C original is known to fail this case
    covers: str = ""


@dataclass
class Library:
    name: str
    source: Path
    deps: tuple[str, ...] = ()


@dataclass
class Program:
    id: str
    title: str
    kind: str                   # "server" or "filter"
    c: Path
    rust: Path
    cases_file: Path
    blurb: str = ""
    name: str = ""              # registered name of a server
    headers: list[Path] = field(default_factory=list)
    deps: tuple[str, ...] = ()
    client_c: Path | None = None
    client_rust: Path | None = None
    mutations: Path | None = None
    context: list[Path] = field(default_factory=list)
    redistributable: bool = True
    fetch: str = ""
    cases: list[Case] = field(default_factory=list)

    @property
    def cases_dir(self) -> Path:
        return self.cases_file.parent

    def bin(self, side: str) -> str:
        """Name of the built program: side is "c" or "rs"."""
        return f"{self.id}_{side}"

    def client(self, side: str) -> str:
        return f"{self.id}_client_{side}"


@dataclass
class Suite:
    libraries: list[Library]
    programs: list[Program]
    crate_tests: list[Path]
    probe_c: Path | None
    probe_rust: Path | None
    probe_deps: tuple[str, ...]

    def program(self, program_id: str) -> Program:
        for p in self.programs:
            if p.id == program_id:
                return p
        raise KeyError(f"no program called {program_id!r} in suite.toml")


def _path(value: str | None) -> Path | None:
    return ROOT / value if value else None


def load_cases(path: Path) -> list[Case]:
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    cases: list[Case] = []
    for raw in data.get("case", []):
        raw = dict(raw)
        pattern = raw.pop("glob", None)
        if pattern:
            for file in sorted(path.parent.glob(pattern)):
                cases.append(Case(id=file.stem, input=file.name, **raw))
        else:
            cases.append(Case(**raw))
    return cases


def load(path: Path | None = None) -> Suite:
    path = path or ROOT / "suite.toml"
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    crate = data.get("crate", {})
    libraries = [Library(l["name"], ROOT / l["source"], tuple(l.get("deps", ()))) for l in data.get("library", [])]
    programs = []
    for p in data.get("program", []):
        program = Program(
            id=p["id"], title=p["title"], kind=p["kind"],
            c=ROOT / p["c"], rust=ROOT / p["rust"], cases_file=ROOT / p["cases"],
            blurb=p.get("blurb", ""), name=p.get("name", ""),
            headers=[ROOT / h for h in p.get("headers", [])],
            deps=tuple(p.get("deps", ())),
            client_c=_path(p.get("client_c")), client_rust=_path(p.get("client_rust")),
            mutations=_path(p.get("mutations")),
            context=[ROOT / c for c in p.get("context", [])],
            redistributable=p.get("redistributable", True), fetch=p.get("fetch", ""),
        )
        if program.cases_file.exists():
            program.cases = load_cases(program.cases_file)
        programs.append(program)
    return Suite(
        libraries=libraries, programs=programs,
        crate_tests=[ROOT / t for t in crate.get("tests", [])],
        probe_c=_path(crate.get("probe_c")), probe_rust=_path(crate.get("probe_rust")),
        probe_deps=tuple(crate.get("probe_deps", ())),
    )
