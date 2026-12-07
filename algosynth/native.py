"""Compile modeled functions and measure exact reference assembly on Linux x86-64."""

from __future__ import annotations

import ctypes
import hashlib
import os
from pathlib import Path
import platform
import re
import shutil
import statistics
import subprocess

from .process import run as run_process
from typing import Sequence

from .model import MASK, Op, emit_assembly, evaluate, parse_assembly


_DRIVER = r"""
#define _POSIX_C_SOURCE 200809L
#include <errno.h>
#include <stddef.h>
#include <stdint.h>
#include <time.h>

extern uint64_t algosynth_reference(uint64_t, uint64_t);
extern uint64_t algosynth_candidate(uint64_t, uint64_t);

#define DEFINE_BENCHMARK(name, target) \
int name(const uint64_t *xs, const uint64_t *ys, size_t count, \
         uint64_t iterations, uint64_t *elapsed, uint64_t *digest) { \
    if (!xs || !ys || !count || !iterations || !elapsed || !digest) { \
        errno = EINVAL; \
        return -1; \
    } \
    struct timespec start, end; \
    if (clock_gettime(CLOCK_MONOTONIC, &start) != 0) return -1; \
    uint64_t total = 0; \
    uint64_t remaining = iterations; \
    while (remaining) { \
        size_t batch = remaining < count ? (size_t)remaining : count; \
        for (size_t index = 0; index < batch; ++index) \
            total += target(xs[index], ys[index]); \
        remaining -= batch; \
    } \
    if (clock_gettime(CLOCK_MONOTONIC, &end) != 0) return -1; \
    uint64_t start_ns = (uint64_t)start.tv_sec * UINT64_C(1000000000) + (uint64_t)start.tv_nsec; \
    uint64_t end_ns = (uint64_t)end.tv_sec * UINT64_C(1000000000) + (uint64_t)end.tv_nsec; \
    *elapsed = end_ns - start_ns; \
    *digest = total; \
    return 0; \
}

DEFINE_BENCHMARK(algosynth_time_reference, algosynth_reference)
DEFINE_BENCHMARK(algosynth_time_candidate, algosynth_candidate)
"""


def _word(value: object, description: str) -> int:
    if type(value) is not int or not 0 <= value <= MASK:
        raise ValueError(f"{description} must be an unsigned 64-bit integer")
    return value


def _directory(directory: Path) -> Path:
    path = Path(directory)
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        raise ValueError(f"cannot create native artifact directory: {error}") from error
    return path.resolve()


def _write(path: Path, source: str) -> None:
    try:
        path.write_text(source, encoding="utf-8")
    except OSError as error:
        raise ValueError(f"cannot write native source {path.name}: {error}") from error


def _compile(sources: Sequence[Path], directory: Path, name: str) -> Path:
    if platform.system() != "Linux" or platform.machine().lower() not in ("x86_64", "amd64"):
        raise ValueError("native assembly execution requires Linux x86-64")
    compiler = shutil.which("cc")
    if compiler is None:
        raise ValueError("native assembly execution requires a C compiler named cc")
    identity = hashlib.sha256()
    for source in sources:
        identity.update(source.read_bytes())
        identity.update(b"\0")
    library = directory / f"{name}-{identity.hexdigest()}.so"
    command = [compiler, "-O3", "-std=c11", "-Wall", "-Wextra", "-Werror",
               "-shared", "-fPIC", "-Wl,-Bsymbolic-functions", "-Wl,-z,noexecstack",
               *(str(source) for source in sources), "-o", str(library)]
    try:
        completed = run_process(command, check=False, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ValueError(f"native compiler did not complete: {error}") from error
    if completed.returncode:
        message = (completed.stderr or completed.stdout).strip()
        raise ValueError(f"native compilation failed ({completed.returncode}): {message}")
    return library


def _load(path: Path) -> ctypes.CDLL:
    try:
        return ctypes.CDLL(str(path), use_errno=True)
    except OSError as error:
        raise ValueError(f"cannot load compiled native library: {error}") from error


def _function(library: ctypes.CDLL, name: str):
    try:
        function = getattr(library, name)
    except AttributeError as error:
        raise ValueError(f"compiled native library has no {name} function") from error
    function.argtypes = (ctypes.c_uint64, ctypes.c_uint64)
    function.restype = ctypes.c_uint64
    return function


def check_native(program: Sequence[Op], samples: Sequence[tuple[int, int, int]],
                 directory: Path) -> dict:
    if not samples:
        raise ValueError("native validation needs at least one sample")
    validated = []
    for index, sample in enumerate(samples):
        if not isinstance(sample, (tuple, list)) or len(sample) != 3:
            raise ValueError(f"sample {index} must contain x, y, and expected output")
        validated.append(tuple(_word(value, f"sample {index} field {field}")
                               for field, value in enumerate(sample)))
    directory = _directory(directory)
    source = directory / "native-candidate.s"
    _write(source, emit_assembly(program, "algorithm"))
    library_path = _compile([source], directory, "native-candidate")
    library = _load(library_path)
    function = _function(library, "algorithm")
    for index, (x, y, expected) in enumerate(validated):
        modeled = evaluate(program, x, y)
        actual = function(x, y)
        if modeled != expected or actual != expected:
            raise ValueError(
                f"native validation failed at sample {index}: expected {expected}, "
                f"model {modeled}, native {actual}"
            )
    return {"checked_samples": len(validated), "source": str(source), "library": str(library_path)}


def _reference_source(text: str) -> tuple[str, list[Op]]:
    program = parse_assembly(text)
    name = None
    for raw in text.splitlines():
        code = raw.split("#", 1)[0].strip()
        if code.endswith(":"):
            name = code[:-1].strip()
            break
    header = ".text\n.globl algosynth_reference\n.type algosynth_reference, @function\n"
    if name is None:
        return header + "algosynth_reference:\n" + text.rstrip("\n") + "\n", program
    pattern = re.compile(r"(?<![A-Za-z_0-9])" + re.escape(name) + r"(?![A-Za-z_0-9])")
    result = []
    for raw in text.splitlines(keepends=True):
        code, marker, comment = raw.partition("#")
        stripped = code.strip()
        if stripped.endswith(":") or re.match(r"\.(?:globl|global|type|size)\b", stripped):
            code = pattern.sub("algosynth_reference", code)
        result.append(code + marker + comment)
    return header + "".join(result).rstrip("\n") + "\n", program


def _cpu_name() -> str:
    try:
        with Path("/proc/cpuinfo").open(encoding="utf-8") as stream:
            for line in stream:
                if line.startswith("model name"):
                    return line.partition(":")[2].strip()
    except OSError:
        pass
    return platform.processor() or platform.machine()


def _digest(outputs: Sequence[int], iterations: int) -> int:
    repeats, tail = divmod(iterations, len(outputs))
    return (sum(outputs) * repeats + sum(outputs[:tail])) & MASK


def benchmark_assembly(reference_text: str, candidate_program: Sequence[Op],
                       inputs: list[tuple[int, int]], directory: Path,
                       iterations: int = 1000000, runs: int = 7) -> dict:
    """Measure direct native calls over identical cyclic input distributions.

    Reference instructions and NOPs are preserved. Each measured invocation
    contributes to a checked uint64 digest. Timings include the same native
    loop/call overhead for both functions; they do not include compilation or
    Python/ctypes overhead. CPU affinity is restored before returning.
    """
    if type(iterations) is not int or not 1 <= iterations <= (1 << 63) - 1:
        raise ValueError("iterations must be a positive integer below 2**63")
    if type(runs) is not int or not 1 <= runs <= 1000:
        raise ValueError("runs must be an integer from 1 to 1000")
    if not inputs:
        raise ValueError("native benchmarking needs at least one input pair")
    pairs = []
    for index, pair in enumerate(inputs):
        if not isinstance(pair, (tuple, list)) or len(pair) != 2:
            raise ValueError(f"input {index} must contain x and y")
        pairs.append((_word(pair[0], f"input {index} x"), _word(pair[1], f"input {index} y")))
    reference_source, reference_program = _reference_source(reference_text)
    directory = _directory(directory)
    reference_path = directory / "native-reference.s"
    candidate_path = directory / "native-benchmark-candidate.s"
    driver_path = directory / "native-benchmark.c"
    _write(reference_path, reference_source)
    _write(candidate_path, emit_assembly(candidate_program, "algosynth_candidate"))
    _write(driver_path, _DRIVER)
    library_path = _compile([reference_path, candidate_path, driver_path], directory, "native-benchmark")
    library = _load(library_path)
    reference = _function(library, "algosynth_reference")
    candidate = _function(library, "algosynth_candidate")
    outputs = []
    for index, (x, y) in enumerate(pairs):
        expected = evaluate(reference_program, x, y)
        actual_reference = reference(x, y)
        actual_candidate = candidate(x, y)
        modeled_candidate = evaluate(candidate_program, x, y)
        if actual_reference != expected or actual_candidate != expected or modeled_candidate != expected:
            raise ValueError(
                f"benchmark equality check failed at input {index}: "
                f"reference model {expected}, reference native {actual_reference}, "
                f"candidate model {modeled_candidate}, candidate native {actual_candidate}"
            )
        outputs.append(expected)
    xs = (ctypes.c_uint64 * len(pairs))(*(pair[0] for pair in pairs))
    ys = (ctypes.c_uint64 * len(pairs))(*(pair[1] for pair in pairs))
    expected_digest = _digest(outputs, iterations)
    timers = []
    for name in ("algosynth_time_reference", "algosynth_time_candidate"):
        timer = getattr(library, name)
        timer.argtypes = (ctypes.POINTER(ctypes.c_uint64), ctypes.POINTER(ctypes.c_uint64),
                          ctypes.c_size_t, ctypes.c_uint64,
                          ctypes.POINTER(ctypes.c_uint64), ctypes.POINTER(ctypes.c_uint64))
        timer.restype = ctypes.c_int
        timers.append(timer)

    def measure(timer, count: int, expected: int) -> float:
        elapsed, digest = ctypes.c_uint64(), ctypes.c_uint64()
        if timer(xs, ys, len(pairs), count, ctypes.byref(elapsed), ctypes.byref(digest)):
            error = ctypes.get_errno()
            raise ValueError(f"native monotonic timer failed: {os.strerror(error)}")
        if digest.value != expected:
            raise ValueError(f"native benchmark digest mismatch: {digest.value} != {expected}")
        return elapsed.value / count

    baseline_times: list[float] = []
    candidate_times: list[float] = []
    old_affinity = None
    affinity_cpu = None
    affinity_status = "unavailable"
    warmup_iterations = min(iterations, max(10000, len(pairs) * 4))
    try:
        if hasattr(os, "sched_getaffinity") and hasattr(os, "sched_setaffinity"):
            try:
                original = os.sched_getaffinity(0)
                if original:
                    affinity_cpu = min(original)
                    os.sched_setaffinity(0, {affinity_cpu})
                    old_affinity = original
                    affinity_status = "pinned"
            except OSError as error:
                affinity_cpu = None
                affinity_status = f"unavailable: {error.strerror or str(error)}"
        warmup_digest = _digest(outputs, warmup_iterations)
        for timer in timers:
            measure(timer, warmup_iterations, warmup_digest)
        for run in range(runs):
            values = [0.0, 0.0]
            for index in ((0, 1) if run % 2 == 0 else (1, 0)):
                values[index] = measure(timers[index], iterations, expected_digest)
            baseline_times.append(values[0])
            candidate_times.append(values[1])
    finally:
        if old_affinity is not None:
            try:
                os.sched_setaffinity(0, old_affinity)
            except OSError as error:
                raise ValueError(f"could not restore native benchmark CPU affinity: {error}") from error
    baseline_median = statistics.median(baseline_times)
    candidate_median = statistics.median(candidate_times)
    paired_faster = sum(candidate < baseline for baseline, candidate in zip(baseline_times, candidate_times))
    return {
        "baseline_ns_per_call": baseline_times,
        "candidate_ns_per_call": candidate_times,
        "baseline_median_ns": baseline_median,
        "candidate_median_ns": candidate_median,
        "speedup": baseline_median / candidate_median if candidate_median else None,
        "measured_faster": candidate_median <= baseline_median * 0.97 and paired_faster > runs / 2,
        "paired_faster_runs": paired_faster,
        "iterations": iterations,
        "runs": runs,
        "sample_count": len(pairs),
        "expected_digest": expected_digest,
        "measured_calls_per_implementation": iterations * runs,
        "warmup_iterations": warmup_iterations,
        "affinity_cpu": affinity_cpu,
        "affinity_status": affinity_status,
        "cpu": _cpu_name(),
        "platform": platform.platform(),
        "source": str(reference_path),
        "candidate_source": str(candidate_path),
        "library": str(library_path),
    }
