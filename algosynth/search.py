import json
import os
from pathlib import Path
import subprocess

from .process import run as run_process

ROOT = Path(__file__).resolve().parents[1]


def build_search():
    source = ROOT / "native/search.c"
    target = ROOT / "build/algosynth-search"
    if not target.exists() or target.stat().st_mtime_ns < source.stat().st_mtime_ns:
        target.parent.mkdir(parents=True, exist_ok=True)
        result = run_process([os.environ.get("CC", "cc"), "-std=c11", "-O3",
                                 "-Wall", "-Wextra", "-Werror", str(source),
                                 "-o", str(target)], capture_output=True, text=True,
                                timeout=120, check=False)
        if result.returncode:
            raise ValueError(f"native search build failed: {result.stderr[-3000:]}")
    return target


def search(grammar, samples, max_length, max_candidates, timeout, max_matches):
    header = f"{max_length} {max_candidates} {int(timeout * 1000)} {max_matches} {len(grammar)} {len(samples)}"
    data = [header]
    data.extend(f"{op.code} {op.arg}" for op in grammar)
    data.extend(f"{x} {y} {out}" for x, y, out in samples)
    result = run_process([str(build_search())], input="\n".join(data) + "\n",
                            capture_output=True, text=True, timeout=timeout + 10,
                            check=False)
    if result.returncode:
        raise ValueError(f"native search failed: {result.stderr[-2000:]}")
    records = [json.loads(line) for line in result.stdout.splitlines()]
    if not records or records[-1].get("type") != "done":
        raise ValueError("native search omitted its terminal record")
    matches = []
    for record in records[:-1]:
        if record.get("type") != "match":
            raise ValueError("unexpected native search record")
        program = [grammar[index] for index in record["indices"]]
        matches.append((program, record))
    return matches, records[-1]
