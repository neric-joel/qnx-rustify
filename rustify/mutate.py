"""Mutation check: does the checker notice a port that is wrong?

Each entry of a program's mutations.toml is one small, deliberate fault. It is
applied to a copy of the Rust source (the real file is never touched), built
with the SDP and run on the target against the unchanged C client. A mutation
is "flagged" when at least one case gives a different result from the C
original. One that is not flagged is a gap in the cases, and the report says so.
"""

from __future__ import annotations

import re
import tomllib

from .config import BIN, BUILD, ROOT, rel
from .target import Upload

WINDOW = 6      # lines above a `// C:n` marker that still belong to that site


def apply(text: str, mutation: dict) -> tuple[str, dict] | None:
    """Returns the mutated text and what changed, or None if the mutation does
    not fit this file. With `at`, the search starts on the line that carries
    the `// C:n` marker and widens upwards one line at a time, so the nearest
    match wins."""
    lines = text.split("\n")
    spans = [(0, len(lines))]
    if mutation.get("at"):
        marker = re.compile(rf"\bC:{mutation['at']}\b")
        hit = next((i for i, line in enumerate(lines) if marker.search(line)), None)
        if hit is None:
            return None
        spans = [(max(0, hit - back), hit + 1) for back in range(WINDOW + 1)]
    for start, end in spans:
        region = "\n".join(lines[start:end])
        found = re.search(mutation["find"], region)
        if not found:
            continue
        changed = region[:found.start()] + found.expand(mutation["replace"]) + region[found.end():]
        line_no = start + region.count("\n", 0, found.start()) + 1
        mutated = lines[:start] + changed.split("\n") + lines[end:]
        return "\n".join(mutated), {"line": line_no, "before": lines[line_no - 1].strip(),
                                    "after": mutated[line_no - 1].strip()}
    return None


def mutation_check(checker, p, report: dict) -> dict:
    from .checker import first_differences, same_outcome

    spec = tomllib.loads(p.mutations.read_text(encoding="utf-8")).get("mutation", [])
    # Cases the C original fails itself have no baseline to compare with.
    cases = [c for c in p.cases if not c.c_fault]
    baseline = {c["id"]: c["c"] for c in report["cases"]}
    libraries = {lib.source.resolve(): lib for lib in checker.suite.libraries}
    sdp, target = checker.sdp, checker.target
    items, runnable = [], []

    with checker.events.stage(f"mutate:{p.id}", f"{p.title}: mutation check") as st:
        for n, m in enumerate(spec, 1):
            source = (ROOT / m["file"]) if m.get("file") else p.rust
            item = {"id": f"M{n}", "title": m["title"], "what": m.get("what", ""), "file": rel(source),
                    "state": "", "flagged_by": [], "cases": len(cases), "first": None, "note": ""}
            items.append(item)
            applied = apply(source.read_text(encoding="utf-8"), m)
            if applied is None:
                item["state"] = "not applicable"
                item["note"] = "the text this fault changes was not found in the source"
                continue
            mutated, change = applied
            item.update(change)
            work = BUILD / "mut" / f"{p.id}_m{n}"
            work.mkdir(parents=True, exist_ok=True)
            copy = work / source.name
            copy.write_text(mutated, encoding="utf-8", newline="\n")
            name = f"{p.id}_m{n}"
            lib = libraries.get(source.resolve())
            if lib:
                built = sdp.rust_lib(lib.name, copy, lib.deps, out_dir=work)
                if built.ok:
                    built = sdp.rust_bin(p.rust, name, deps=p.deps, replaced={lib.name: work / f"lib{lib.name}.rlib"})
            else:
                built = sdp.rust_bin(copy, name, deps=p.deps)
            checker.events.log(f"{'built' if built.ok else 'refused'} {name}: {m['title']}", stage=f"mutate:{p.id}")
            if not built.ok:
                item["state"] = "refused by the compiler"
                item["note"] = _first_error(built.text)
                continue
            runnable.append((n, name, item))

        if runnable:
            names = [name for _, name, _ in runnable]
            sdp.strip(names)
            pushed = target.push([Upload.binary(BIN / name) for name in names])
            if not pushed.ok:
                raise RuntimeError(f"copy to the target failed: {pushed.text}")
            lines = [f"export HOLD_CLIENT=./{p.client('c')}"]
            lines += [checker._serve_line(p, case, "cr", 1, server=name, tag=f"{p.id}.{case.id}.m{n}.1")
                      for n, name, _ in runnable for case in cases]
            checker._job(lines, f"mutate:{p.id}")
            files = target.fetch()
            target.sh(f"cd {checker.cfg.remote_dir} && rm -f {' '.join(names)}")
            for n, name, item in runnable:
                for case in cases:
                    side = checker._side(files, p, case, f"m{n}", runs=1)
                    if same_outcome(side, baseline[case.id]):
                        continue
                    item["flagged_by"].append(case.id)
                    if item["first"] is None:
                        item["first"] = _first(case.id, baseline[case.id], side, first_differences)
                item["state"] = "flagged" if item["flagged_by"] else "not flagged"
                if not item["flagged_by"]:
                    item["note"] = "no case gave a different result: the cases do not cover this fault"
                checker.events.emit("mutation", program=p.id, id=item["id"], state=item["state"])

        counted = [i for i in items if i["state"] != "not applicable"]
        caught = [i for i in counted if i["state"] in ("flagged", "refused by the compiler")]
        st["detail"] = f"{len(caught)} of {len(counted)} seeded faults caught"
        if len(caught) < len(counted) or len(counted) < len(items):
            st["state"] = "warn"
    return {"total": len(counted), "caught": len(caught),
            "flagged": sum(i["state"] == "flagged" for i in items),
            "refused": sum(i["state"] == "refused by the compiler" for i in items),
            "missed": sum(i["state"] == "not flagged" for i in items),
            "skipped": len(items) - len(counted), "cases": len(cases), "items": items}


def _first(case_id: str, c: dict, mutated: dict, first_differences) -> dict:
    """The first visible difference, for the report."""
    if c["status"] != mutated["status"]:
        return {"case": case_id, "c": f"client {c['status']}", "rust": f"client {mutated['status']}", "line": 0}
    diff = first_differences(c["transcript"], mutated["transcript"], 1)
    if diff:
        return {"case": case_id, **diff[0]}
    if c["exit"] != mutated["exit"]:
        return {"case": case_id, "c": f"client exit {c['exit']}", "rust": f"client exit {mutated['exit']}", "line": 0}
    return {"case": case_id, "c": f"server exit {c['server_exit']}", "rust": f"server exit {mutated['server_exit']}", "line": 0}


def _first_error(log: str) -> str:
    for line in log.splitlines():
        if line.startswith("error"):
            return line.strip()
    return log.strip().splitlines()[0] if log.strip() else "build failed"
