"""Exact, bounded coefficient enumeration for calculus candidate generation.

The backend solves a finite integer matrix equation by enumeration. It does not
integrate the input or solve the linear system before the search. A survivor is
only a proposed primitive; the separate Mathlib certificate proves the calculus.
"""

import json
import math
from pathlib import Path
import shutil
import time

from .backend import build_cuda, select_backend
from .inputs import unique_object
from .model import MASK
from .process import run as run_process

ROOT = Path(__file__).resolve().parents[1]
INT64_MAX = (1 << 63) - 1


def decode_rank(rank, columns, bound):
    if type(rank) is not int or rank < 1:
        raise ValueError("candidate rank must be a positive integer")
    index = rank - 1
    result = []
    for _ in range(columns):
        digit = index % (2 * bound + 1)
        result.append((digit + 1) // 2 if digit % 2 else -(digit // 2))
        index //= 2 * bound + 1
    if index:
        raise ValueError("candidate rank exceeds the finite coefficient space")
    return result


def validate_system(matrix, target, bound, columns=None):
    if type(bound) is not int or not 0 <= bound <= 65536:
        raise ValueError("coefficient numerator bound must be in 0..65536")
    if not isinstance(matrix, (list, tuple)) or not isinstance(target, (list, tuple)):
        raise ValueError("matrix and target must be sequences")
    if len(matrix) != len(target) or len(matrix) > 64:
        raise ValueError("the integer system must have at most 64 matching rows")
    if columns is None:
        columns = len(matrix[0]) if matrix else 0
    if type(columns) is not int or not 0 <= columns <= 12:
        raise ValueError("the integer system must have at most 12 columns")
    for row, value in zip(matrix, target):
        if not isinstance(row, (list, tuple)) or len(row) != columns:
            raise ValueError("integer matrix rows must have the declared width")
        if any(type(item) is not int or abs(item) > INT64_MAX for item in (*row, value)):
            raise ValueError("integer coefficients must fit signed int64 without INT64_MIN")
        if sum(abs(item) for item in row) * bound + abs(value) > INT64_MAX:
            raise ValueError("the search bound could overflow exact int64 arithmetic")
    return columns


def build_cpu():
    source, header = ROOT / "native/linear_search.c", ROOT / "native/linear_search.h"
    binary = ROOT / "build/algosynth-linear-search"
    if not binary.exists() or any(path.stat().st_mtime_ns > binary.stat().st_mtime_ns
                                  for path in (source, header)):
        compiler = shutil.which("cc")
        if not compiler:
            raise ValueError("a C compiler is required for coefficient search")
        binary.parent.mkdir(parents=True, exist_ok=True)
        result = run_process([compiler, "-std=c11", "-O3", "-Wall", "-Wextra", "-Werror",
                              str(source), "-o", str(binary)],
                             text=True, capture_output=True, timeout=180)
        if result.returncode:
            raise ValueError("coefficient search build failed:\n" + (result.stdout + result.stderr)[-4000:])
    return binary


def _validated_limits(max_candidates, max_matches, timeout):
    if type(max_candidates) is not int or not 0 <= max_candidates <= MASK:
        raise ValueError("candidate budget must be a nonnegative uint64")
    if type(max_matches) is not int or not 0 <= max_matches <= 64:
        raise ValueError("match budget must be in 0..64")
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or not 0 <= timeout <= MASK / 1000:
        raise ValueError("search timeout must be finite and nonnegative")
    timeout_ms = int(timeout * 1000)
    if timeout_ms > MASK:
        raise ValueError("search timeout exceeds the uint64 millisecond protocol")
    return timeout_ms


def validate_search_evidence(matches, terminal, *, columns, bound, max_candidates,
                             max_matches, timeout, backend):
    """Validate live or saved evidence; return the exact finite search-space size."""
    validate_system((), (), bound, columns)
    timeout_ms = _validated_limits(max_candidates, max_matches, timeout)
    if backend not in ("cpu", "cuda") or not isinstance(matches, list):
        raise ValueError("invalid coefficient backend or candidate list")
    previous = 0
    for record in matches:
        if not isinstance(record, dict) or set(record) != {"rank", "numerators"}:
            raise ValueError("invalid coefficient candidate record")
        rank, numerators = record["rank"], record["numerators"]
        if (type(rank) is not int or not previous < rank <= max_candidates or
                not isinstance(numerators, list) or any(type(value) is not int for value in numerators) or
                numerators != decode_rank(rank, columns, bound)):
            raise ValueError("backend emitted an invalid candidate or enumeration rank")
        previous = rank
    if not isinstance(terminal, dict) or terminal.get("type") != "done" or len(matches) > max_matches:
        raise ValueError("coefficient search omitted a valid terminal record")
    tested, consumed = terminal.get("tested"), terminal.get("consumed")
    speculative = terminal.get("speculative_evaluations")
    space_size = (2 * bound + 1) ** columns
    if (type(tested) is not int or type(consumed) is not int
            or type(speculative) is not int
            or not 0 <= consumed <= tested <= min(max_candidates, space_size)
            or speculative != tested - consumed
            or terminal.get("backend") != backend
            or any(match["rank"] > consumed for match in matches)):
        raise ValueError("coefficient backend counters violate the hard candidate budget")
    reason = terminal.get("reason")
    if reason not in ("budget", "exhausted", "timeout", "matches"):
        raise ValueError("invalid coefficient search termination reason")
    if backend == "cpu" and tested != consumed:
        raise ValueError("CPU coefficient search cannot report speculative evaluations")
    if max_matches == 0:
        valid_termination = reason == "matches" and tested == consumed == 0 and not matches
    elif timeout_ms == 0:
        # The native runners check match limit, then timeout, before examining
        # a zero candidate budget. Keep exactly that observable precedence.
        valid_termination = reason == "timeout" and tested == consumed == 0 and not matches
    elif reason == "matches":
        valid_termination = len(matches) == max_matches and matches[-1]["rank"] == consumed
    else:
        valid_termination = tested == consumed and len(matches) < max_matches
        if reason == "exhausted":
            valid_termination = valid_termination and space_size <= max_candidates and tested == space_size
        elif reason == "budget":
            # If the native space counter saturates at UINT64_MAX, the true
            # arbitrary-precision space still exceeds every legal budget.
            valid_termination = valid_termination and max_candidates < space_size and tested == max_candidates
        else:
            valid_termination = valid_termination and tested < min(max_candidates, space_size)
    if not valid_termination:
        raise ValueError("coefficient backend termination reason disagrees with its counts or limits")
    for field in ("elapsed_ms", "setup_ms", "kernel_ms"):
        value = terminal.get(field)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
            raise ValueError("invalid coefficient search timing")
    return space_size


def search_linear(matrix, target, bound, *, columns=None, max_candidates=1000000,
                  timeout=30.0, max_matches=16, backend="auto"):
    columns = validate_system(matrix, target, bound, columns)
    timeout_ms = _validated_limits(max_candidates, max_matches, timeout)
    started = time.perf_counter()
    selected = select_backend(backend)
    if selected["selected"] == "cuda":
        binary = build_cuda(ROOT / "native/linear_search.cu", ROOT / "build/algosynth-linear-cuda",
                            (ROOT / "native/linear_search.h",))
    else:
        binary = build_cpu()
    setup_seconds = time.perf_counter() - started
    payload = f"{len(matrix)} {columns} {bound} {max_candidates} {timeout_ms} {max_matches}\n"
    payload += "".join(" ".join(str(item) for item in (value, *row)) + "\n"
                       for row, value in zip(matrix, target))
    result = run_process([str(binary)], input=payload, text=True, capture_output=True,
                         timeout=timeout + 30)
    if result.returncode:
        raise ValueError("coefficient search failed:\n" + (result.stderr + result.stdout)[-4000:])
    matches, terminal = [], None
    for line in result.stdout.splitlines():
        record = json.loads(line, object_pairs_hook=unique_object)
        if not isinstance(record, dict):
            raise ValueError("coefficient backend records must be JSON objects")
        if record.get("type") == "match" and terminal is None:
            matches.append({"rank": record.get("rank"), "numerators": record.get("numerators")})
        elif record.get("type") == "done" and terminal is None:
            terminal = record
        else:
            raise ValueError("invalid coefficient backend output sequence")
    space_size = validate_search_evidence(matches, terminal, columns=columns, bound=bound,
                                          max_candidates=max_candidates, max_matches=max_matches,
                                          timeout=timeout, backend=selected["selected"])
    for match in matches:
        if any(sum(a * n for a, n in zip(row, match["numerators"])) != value
               for row, value in zip(matrix, target)):
            raise ValueError("backend survivor failed exact host verification")
    terminal.update({"backend_info": selected, "backend_prepare_seconds": setup_seconds,
                     "wall_seconds": time.perf_counter() - started,
                     "space_size": space_size,
                     "arithmetic": "signed_int64_with_validated_bounds",
                     "candidate_order": "mixed_radix_first_coefficient_fastest_digits_0_1_neg1_2_neg2"})
    return matches, terminal
