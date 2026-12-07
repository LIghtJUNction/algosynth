#!/usr/bin/env python3
"""Compare CPU and CUDA enumeration using the same finite candidate prefix.

The stress grammar cannot read y while expected results depend on y. This makes
the workload unsatisfiable and prevents a lucky early match from skewing timings.
It measures search throughput, not the speed of a synthesized algorithm.
"""

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import statistics
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from algosynth.backend import select_backend
from algosynth.inputs import sample_inputs
from algosynth.model import Op, program_json
from algosynth.search import search


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidates", type=int, default=5000000)
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--timeout", type=float, default=60)
    parser.add_argument("--out")
    args = parser.parse_args()
    if not 1 <= args.candidates < (1 << 64) or not 1 <= args.runs <= 31:
        parser.error("positive uint64 candidates and 1..31 runs required")
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        parser.error("timeout must be positive and finite")
    device = select_backend("cuda")
    pool = [Op(code, constant) for code in (5, 11, 14, 25)
            for constant in (1, 3, 5, 7, 11, 13, 17, 31)]
    samples = [(x, y, x ^ y ^ 0xA5A55A5A01234567) for x, y in sample_inputs()]
    # Build and warm each executable before measuring. Every measured run remains
    # a fresh process, so wall time includes device initialization and transfer.
    for backend in ("cpu", "cuda"):
        search(pool, samples, 8, min(args.candidates, 10000), args.timeout, 1,
               backend=backend)
    measurements = {"cpu": [], "cuda": []}
    original_affinity, affinity_cpu = None, None
    try:
        if hasattr(os, "sched_getaffinity") and hasattr(os, "sched_setaffinity"):
            try:
                available = os.sched_getaffinity(0)
                affinity_cpu = min(available)
                os.sched_setaffinity(0, {affinity_cpu})
                original_affinity = available
            except (OSError, ValueError):
                affinity_cpu = None
        for run in range(args.runs):
            for backend in (("cpu", "cuda") if run % 2 == 0 else ("cuda", "cpu")):
                start = time.perf_counter()
                matches, terminal = search(pool, samples, 8, args.candidates,
                                            args.timeout, 1, backend=backend)
                wall = time.perf_counter() - start
                if matches or terminal["tested"] != args.candidates or terminal["reason"] != "candidate_limit":
                    raise ValueError(f"incomparable incomplete workload: {backend}: {terminal}")
                measurements[backend].append({"wall_seconds": wall,
                    "enumeration_ms": terminal["elapsed_ms"],
                    "kernel_ms": terminal.get("kernel_ms"), "tested": terminal["tested"],
                    "sample_evaluations": terminal.get("sample_evaluations"),
                    "candidates_per_wall_second": terminal["tested"] / wall})
    finally:
        if original_affinity is not None:
            os.sched_setaffinity(0, original_affinity)
    cpu = statistics.median(row["wall_seconds"] for row in measurements["cpu"])
    gpu = statistics.median(row["wall_seconds"] for row in measurements["cuda"])
    report = {"workload": "no_solution_y_dependent_target_with_y_independent_grammar",
              "timing_scope": "backend detection, fresh search process, device initialization, transfers and enumeration; excludes compilation",
              "order": "alternating_cpu_cuda_then_cuda_cpu", "candidates_per_run": args.candidates,
              "max_length": 8, "sample_count": len(samples), "grammar": program_json(pool),
              "runs": args.runs, "device": device["device"], "measurements": measurements,
              "cpu_median_wall_seconds": cpu, "cuda_median_wall_seconds": gpu,
              "wall_speedup": cpu / gpu, "affinity_cpu": affinity_cpu,
              "platform": platform.platform(),
              "source_sha256": {name: hashlib.sha256((Path(__file__).resolve().parents[1] / name).read_bytes()).hexdigest()
                  for name in ("native/search.c", "native/search_cuda.cu", "algosynth/search.py", "algosynth/backend.py")}}
    text = json.dumps(report, indent=2) + "\n"
    if args.out:
        path = Path(args.out)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    print(text, end="")


if __name__ == "__main__":
    main()
