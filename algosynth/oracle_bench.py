"""Measure oracle and generated assembly through the same text protocol."""

from __future__ import annotations

import math
import os
from pathlib import Path
import platform
import re
import shutil
import statistics
import subprocess

from .process import run as run_process
import time

from .inputs import oracle_command, uint64
from .model import emit_assembly, evaluate


_MAX_PAYLOAD = 16 * 1024 * 1024
_DRIVER = r"""
#include <inttypes.h>
#include <stdint.h>
#include <stdio.h>

extern uint64_t algorithm(uint64_t, uint64_t);

int main(void) {
    uint64_t x, y;
    int parsed;
    while ((parsed = scanf("%" SCNu64 " %" SCNu64, &x, &y)) == 2) {
        if (printf("%" PRIu64 "\n", algorithm(x, y)) < 0) return 2;
    }
    if (parsed != EOF || ferror(stdin)) return 3;
    return fflush(stdout) == 0 ? 0 : 4;
}
"""


def _compile_candidate(program, directory):
    if platform.system() != "Linux" or platform.machine().lower() not in ("x86_64", "amd64"):
        raise ValueError("oracle assembly benchmarking requires Linux x86-64")
    compiler = shutil.which("cc")
    if compiler is None:
        raise ValueError("oracle assembly benchmarking requires a C compiler named cc")
    directory = Path(directory).resolve()
    assembly = directory / "oracle-candidate.s"
    driver = directory / "oracle-driver.c"
    executable = directory / "oracle-candidate"
    try:
        directory.mkdir(parents=True, exist_ok=True)
        assembly.write_text(emit_assembly(program, "algorithm"), encoding="utf-8")
        driver.write_text(_DRIVER, encoding="utf-8")
        result = run_process(
            [compiler, "-std=c11", "-O3", "-Wall", "-Wextra", "-Werror",
             "-Wl,-z,noexecstack", str(driver), str(assembly), "-o", str(executable)],
            capture_output=True, text=True, timeout=30, check=False)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ValueError(f"oracle candidate compilation did not complete: {error}") from error
    if result.returncode:
        message = (result.stderr or result.stdout)[-3000:].strip()
        raise ValueError(f"oracle candidate compilation failed ({result.returncode}): {message}")
    return executable, assembly, driver


def _validate_output(output, expected, calls, label):
    if len(output) > calls * 24:
        raise ValueError(f"{label} returned excessive output for {calls} inputs")
    lines = output.splitlines()
    if len(lines) != calls:
        raise ValueError(f"{label} returned {len(lines)} rows for {calls} inputs")
    for index, line in enumerate(lines):
        try:
            word = line.decode("ascii").strip()
            if re.fullmatch(r"[0-9]+", word) is None:
                raise ValueError("expected one unsigned decimal word per line")
            actual = uint64(word)
        except (UnicodeError, ValueError) as error:
            raise ValueError(f"{label} has invalid output at row {index + 1}: {error}") from error
        wanted = expected[index % len(expected)]
        if actual != wanted:
            raise ValueError(f"{label} output mismatch at row {index + 1}: "
                             f"expected {wanted}, received {actual}")


def _measure(command, payload, expected, calls, timeout, label):
    start = time.perf_counter_ns()
    try:
        result = run_process(command, input=payload, capture_output=True,
                                timeout=timeout, check=False)
    except subprocess.TimeoutExpired as error:
        raise ValueError(f"{label} exceeded the {timeout:g} second per-process timeout") from error
    except OSError as error:
        raise ValueError(f"{label} could not start: {error}") from error
    elapsed = time.perf_counter_ns() - start
    if result.returncode:
        diagnostic = result.stderr[-1500:].decode("utf-8", errors="replace").strip()
        raise ValueError(f"{label} exited {result.returncode}: {diagnostic}")
    _validate_output(result.stdout, expected, calls, label)
    return elapsed / calls


def benchmark_oracle(oracle_path, program, inputs, directory: Path,
                     repeats=128, runs=5, timeout=10) -> dict:
    """Time fresh processes, including startup and all stdin/stdout transport.

    Both implementations receive the same cyclic input sequence. Output parsing
    and correctness checks run after the timer, for every warmup and measured
    process. Compilation is excluded. The caller's CPU affinity is restored.
    """
    if type(repeats) is not int or not 1 <= repeats <= 4096:
        raise ValueError("repeats must be an integer from 1 to 4096")
    if type(runs) is not int or not 1 <= runs <= 31:
        raise ValueError("runs must be an integer from 1 to 31")
    if type(timeout) not in (int, float) or not 0 < timeout <= 300 or not math.isfinite(timeout):
        raise ValueError("timeout must be a finite number in (0, 300] seconds")
    if not isinstance(inputs, (list, tuple)) or not 1 <= len(inputs) <= 4096:
        raise ValueError("oracle benchmarking requires 1..4096 input pairs")
    calls = len(inputs) * repeats
    if calls > 1000000:
        raise ValueError("oracle benchmarking allows at most 1000000 calls per run")
    pairs = []
    for index, pair in enumerate(inputs):
        if not isinstance(pair, (tuple, list)) or len(pair) != 2:
            raise ValueError(f"input {index} must contain x and y")
        try:
            pairs.append((uint64(pair[0]), uint64(pair[1])))
        except ValueError as error:
            raise ValueError(f"input {index}: {error}") from error
    base_payload = "".join(f"{x} {y}\n" for x, y in pairs).encode("ascii")
    if len(base_payload) * repeats > _MAX_PAYLOAD:
        raise ValueError("oracle benchmarking input payload exceeds 16 MiB per run")
    payload = base_payload * repeats
    expected = [evaluate(program, x, y) for x, y in pairs]
    try:
        baseline_command = oracle_command(oracle_path)
    except OSError as error:
        raise ValueError(f"cannot locate reference oracle: {error}") from error
    executable, assembly, driver = _compile_candidate(program, directory)
    commands = (baseline_command, [str(executable)])
    labels = ("reference oracle", "assembly candidate")
    times = ([], [])
    original_affinity = None
    affinity_cpu = None
    affinity_status = "unavailable"
    orders = []
    try:
        if hasattr(os, "sched_getaffinity") and hasattr(os, "sched_setaffinity"):
            try:
                available = os.sched_getaffinity(0)
                if available:
                    selected = min(available)
                    os.sched_setaffinity(0, {selected})
                    original_affinity = available
                    affinity_cpu = selected
                    affinity_status = "pinned"
            except OSError as error:
                affinity_status = f"unavailable: {error.strerror or str(error)}"
        for command, label in zip(commands, labels):
            _measure(command, payload, expected, calls, timeout, f"{label} warmup")
        for run in range(runs):
            order = (0, 1) if run % 2 == 0 else (1, 0)
            orders.append(["baseline" if index == 0 else "candidate" for index in order])
            values = [0.0, 0.0]
            for index in order:
                values[index] = _measure(commands[index], payload, expected, calls, timeout,
                                         f"{labels[index]} run {run + 1}")
            for index, value in enumerate(values):
                times[index].append(value)
    finally:
        if original_affinity is not None:
            try:
                os.sched_setaffinity(0, original_affinity)
            except OSError as error:
                raise ValueError(f"could not restore benchmark CPU affinity: {error}") from error
    baseline_median = statistics.median(times[0])
    candidate_median = statistics.median(times[1])
    paired_faster = sum(candidate < baseline for baseline, candidate in zip(*times))
    return {
        "mode": "end_to_end_stdio",
        "timing_scope": "process startup, stdin transfer, algorithm execution, and stdout capture",
        "baseline_ns_per_call": times[0],
        "candidate_ns_per_call": times[1],
        "baseline_median_ns": baseline_median,
        "candidate_median_ns": candidate_median,
        "speedup": baseline_median / candidate_median if candidate_median else None,
        "measured_faster": candidate_median <= baseline_median * 0.97 and paired_faster > runs / 2,
        "paired_faster_runs": paired_faster,
        "repeats": repeats,
        "runs": runs,
        "sample_count": len(pairs),
        "calls_per_run": calls,
        "payload_bytes_per_run": len(payload),
        "measured_calls_per_implementation": calls * runs,
        "warmup_runs_per_implementation": 1,
        "warmup_calls_per_implementation": calls,
        "run_order": orders,
        "per_process_timeout_seconds": timeout,
        "affinity_cpu": affinity_cpu,
        "affinity_status": affinity_status,
        "platform": platform.platform(),
        "source": str(Path(oracle_path).resolve()),
        "candidate_source": str(assembly),
        "driver_source": str(driver),
        "executable": str(executable),
    }
