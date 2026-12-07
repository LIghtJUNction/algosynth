import json
import os
from pathlib import Path
import subprocess

from .process import run as run_process
from .backend import build_cuda, select_backend
from .search_plan import DEFAULT_PLAN, SearchPlan, plan_from_json, plan_json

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


def search(grammar, samples, max_length, max_candidates, timeout, max_matches, backend="auto", plan=None):
    explicit_plan = plan is not None
    selected_plan = (DEFAULT_PLAN if plan is None else
                     plan_from_json(plan_json(plan) if isinstance(plan, SearchPlan) else plan))
    if explicit_plan and backend == "cpu":
        raise ValueError("an explicit search plan requires the CUDA backend; CPU execution is unsupported")
    selection = select_backend(backend)
    if explicit_plan and selection["selected"] != "cuda":
        detail = selection.get("diagnostic", selection.get("reason", "CUDA unavailable"))
        raise ValueError(f"an explicit search plan requires CUDA; automatic CPU fallback is disabled: {detail}")
    binary = (build_cuda(ROOT / "native/search_cuda.cu", ROOT / "build/algosynth-search-cuda")
              if selection["selected"] == "cuda" else build_search())
    command = [str(binary)]
    if selection["selected"] == "cuda":
        command.extend([
            "--plan-version", str(selected_plan.version),
            "--batch-size", str(selected_plan.batch_size),
            "--threads", str(selected_plan.threads),
            "--check-mode", selected_plan.check_mode,
            "--sample-order", selected_plan.sample_order,
        ])
    header = f"{max_length} {max_candidates} {int(timeout * 1000)} {max_matches} {len(grammar)} {len(samples)}"
    data = [header]
    data.extend(f"{op.code} {op.arg}" for op in grammar)
    data.extend(f"{x} {y} {out}" for x, y, out in samples)
    result = run_process(command, input="\n".join(data) + "\n",
                            capture_output=True, text=True, timeout=timeout + 10,
                            check=False)
    if result.returncode:
        raise ValueError(f"native search failed: {result.stderr[-2000:]}")
    records = [json.loads(line) for line in result.stdout.splitlines()]
    if not records or records[-1].get("type") != "done":
        raise ValueError("native search omitted its terminal record")
    if selection["selected"] == "cuda":
        returned_plan = plan_from_json(records[-1].get("selected_plan"))
        if returned_plan != selected_plan:
            raise ValueError("native CUDA search reported a different execution plan")
    else:
        records[-1]["selected_plan"] = None
    matches = []
    for record in records[:-1]:
        if record.get("type") != "match":
            raise ValueError("unexpected native search record")
        program = [grammar[index] for index in record["indices"]]
        matches.append((program, record))
    records[-1]["backend_selection"] = selection
    return matches, records[-1]
