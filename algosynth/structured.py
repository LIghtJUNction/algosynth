"""Bounded synthesis of structured loops over a read-only uint64 slice.

The machine has caller-chosen scalar parameters and mutable word registers.
One foreach visits the slice in order, executing a sequential three-address
body. All operands of an instruction read the state before its assignment.
"""

from __future__ import annotations

import ctypes
from dataclasses import dataclass, replace
import json
import math
import os
from pathlib import Path
import platform
import re
import statistics
import subprocess
import sys
from typing import Sequence

from .inputs import read_json, uint64
from .backend import build_cuda, select_backend
from .model import MASK
from .native import _compile, _cpu_name, _directory, _load, _write
from .process import run as run_process


ROOT = Path(__file__).resolve().parents[1]
ABI = "linux-x86_64-sysv-readonly-u64-slice-length-parameter-pointer-return-u64"
MAX_REGISTERS = 32
MAX_PARAMETERS = 32
MAX_SLICE_LENGTH = min(sys.maxsize, MASK // 8)
OP_NAMES = ("mov", "not", "neg", "add", "sub", "mul", "xor", "and", "or",
            "shl", "shr", "rol", "ror", "eq", "ult", "ule", "select")
OP_CODES = {name: index for index, name in enumerate(OP_NAMES)}
ARITY = {name: 1 if index < 3 else 3 if name == "select" else 2
         for index, name in enumerate(OP_NAMES)}
OPERAND_KINDS = ("reg", "param", "const", "item", "index", "length")


@dataclass(frozen=True)
class Operand:
    kind: str
    value: int = 0

    def __post_init__(self):
        if not isinstance(self.kind, str) or self.kind not in OPERAND_KINDS:
            raise ValueError(f"unknown structured operand kind: {self.kind}")
        if type(self.value) is not int or not 0 <= self.value <= MASK:
            raise ValueError("operand value must be an unsigned 64-bit integer")
        if self.kind in ("item", "index", "length") and self.value != 0:
            raise ValueError(f"{self.kind} operand carries no value")


@dataclass(frozen=True)
class Instruction:
    op: str
    dst: int
    args: tuple[Operand, ...]

    def __post_init__(self):
        if not isinstance(self.op, str) or self.op not in ARITY:
            raise ValueError(f"unknown structured operation: {self.op}")
        if type(self.dst) is not int or self.dst < 0:
            raise ValueError("destination must be a nonnegative register index")
        if not isinstance(self.args, tuple) or len(self.args) != ARITY[self.op] or not all(isinstance(arg, Operand) for arg in self.args):
            raise ValueError(f"{self.op} requires {ARITY[self.op]} operand(s)")


def _check_operand(operand: Operand, registers: int, parameters: int, initial: bool = False):
    if operand.kind == "reg" and operand.value >= registers:
        raise ValueError("register operand is outside the machine state")
    if operand.kind == "param" and operand.value >= parameters:
        raise ValueError("parameter operand is outside the scalar parameter list")
    if initial and operand.kind not in ("const", "param", "length"):
        raise ValueError("initial registers may read only const, param, or length")


@dataclass(frozen=True)
class Machine:
    parameters: int
    initial: tuple[Operand, ...]
    body: tuple[Instruction, ...]
    result: int = 0

    def __post_init__(self):
        if type(self.parameters) is not int or not 0 <= self.parameters <= MAX_PARAMETERS:
            raise ValueError(f"parameter count must be in 0..{MAX_PARAMETERS}")
        if not isinstance(self.initial, tuple) or not 1 <= len(self.initial) <= MAX_REGISTERS or not all(isinstance(arg, Operand) for arg in self.initial):
            raise ValueError(f"machine must have 1..{MAX_REGISTERS} initial word registers")
        if not isinstance(self.body, tuple) or len(self.body) > 4096 or not all(isinstance(instr, Instruction) for instr in self.body):
            raise ValueError("body must be a tuple of at most 4096 instructions")
        if type(self.result) is not int or not 0 <= self.result < self.register_count:
            raise ValueError("result must name a machine register")
        for operand in self.initial:
            _check_operand(operand, self.register_count, self.parameters, initial=True)
        for instr in self.body:
            _check_instruction(instr, self)

    @property
    def register_count(self) -> int:
        return len(self.initial)

    def with_body(self, body: Sequence[Instruction]) -> "Machine":
        return replace(self, body=tuple(body))


def _check_instruction(instr: Instruction, machine: Machine):
    if instr.dst >= machine.register_count:
        raise ValueError("destination is outside the machine state")
    for operand in instr.args:
        _check_operand(operand, machine.register_count, machine.parameters)


def operand_from_json(value: object) -> Operand:
    if not isinstance(value, dict) or len(value) != 1:
        raise ValueError("an operand must have exactly one field")
    kind, payload = next(iter(value.items()))
    if kind in ("item", "index", "length"):
        if payload is not True:
            raise ValueError(f"{kind} operand must have the literal value true")
        return Operand(kind)
    if kind not in ("reg", "param", "const"):
        raise ValueError(f"unknown operand field: {kind}")
    if kind in ("reg", "param") and (type(payload) is not int or payload < 0):
        raise ValueError(f"{kind} index must be a nonnegative JSON integer")
    return Operand(kind, uint64(payload))


def operand_to_json(operand: Operand) -> dict:
    return {operand.kind: True if operand.kind in ("item", "index", "length") else operand.value}


def instruction_from_json(value: object, machine: Machine | None = None) -> Instruction:
    if not isinstance(value, dict) or set(value) != {"op", "dst", "args"} or not isinstance(value["args"], list):
        raise ValueError("an instruction must have exactly op, dst, and args fields")
    instr = Instruction(value["op"], value["dst"], tuple(operand_from_json(arg) for arg in value["args"]))
    if machine is not None:
        _check_instruction(instr, machine)
    return instr


def instruction_to_json(instr: Instruction) -> dict:
    return {"op": instr.op, "dst": instr.dst, "args": [operand_to_json(arg) for arg in instr.args]}


def machine_from_json(value: object) -> Machine:
    if not isinstance(value, dict) or set(value) != {"kind", "parameters", "initial", "body", "result"}:
        raise ValueError("machine needs exactly kind, parameters, initial, body, and result")
    if value["kind"] != "foreach-u64" or not isinstance(value["initial"], list) or not isinstance(value["body"], list):
        raise ValueError("expected foreach-u64 machine with initial and body arrays")
    return Machine(value["parameters"], tuple(operand_from_json(arg) for arg in value["initial"]),
                   tuple(instruction_from_json(instr) for instr in value["body"]), value["result"])


def machine_to_json(machine: Machine) -> dict:
    return {"kind": "foreach-u64", "parameters": machine.parameters,
            "initial": [operand_to_json(arg) for arg in machine.initial],
            "body": [instruction_to_json(instr) for instr in machine.body], "result": machine.result}


def grammar_from_json(value: object, machine: Machine) -> list[Instruction]:
    if not isinstance(value, list) or not 1 <= len(value) <= 65536:
        raise ValueError("grammar must contain 1..65536 explicit instructions")
    return [instruction_from_json(instr, machine) for instr in value]


def _resolve(operand: Operand, state: Sequence[int], item: int, index: int,
             length: int, parameters: Sequence[int]) -> int:
    if operand.kind == "reg":
        return state[operand.value]
    if operand.kind == "param":
        return parameters[operand.value]
    if operand.kind == "const":
        return operand.value
    return item if operand.kind == "item" else index & MASK if operand.kind == "index" else length & MASK


def _operation(op: str, args: Sequence[int]) -> int:
    first = args[0]
    if op == "mov":
        return first
    if op == "not":
        return ~first & MASK
    if op == "neg":
        return -first & MASK
    second = args[1]
    if op == "add":
        return (first + second) & MASK
    if op == "sub":
        return (first - second) & MASK
    if op == "mul":
        return (first * second) & MASK
    if op == "xor":
        return first ^ second
    if op == "and":
        return first & second
    if op == "or":
        return first | second
    if op == "eq":
        return int(first == second)
    if op == "ult":
        return int(first < second)
    if op == "ule":
        return int(first <= second)
    if op == "select":
        return second if first else args[2]
    shift = second & 63
    if op == "shl":
        return (first << shift) & MASK
    if op == "shr":
        return first >> shift
    if not shift:
        return first
    if op == "rol":
        return ((first << shift) | (first >> (64 - shift))) & MASK
    return ((first >> shift) | (first << (64 - shift))) & MASK


def _body(machine: Machine, state: list[int], item: int, index: int,
          length: int, parameters: Sequence[int]) -> list[int]:
    for instr in machine.body:
        args = [_resolve(operand, state, item, index, length, parameters) for operand in instr.args]
        state[instr.dst] = _operation(instr.op, args)
    return state


def execute_body(machine: Machine, state: Sequence[int], item: int, index: int,
                 length: int, parameters: Sequence[int]) -> tuple[int, ...]:
    if len(state) != machine.register_count or len(parameters) != machine.parameters:
        raise ValueError("state or parameter count differs from the machine interface")
    words = [uint64(value) for value in state]
    params = [uint64(value) for value in parameters]
    return tuple(_body(machine, words, uint64(item), uint64(index), uint64(length), params))


def evaluate(machine: Machine, values: Sequence[int], parameters: Sequence[int]) -> int:
    if len(values) > MAX_SLICE_LENGTH:
        raise ValueError("slice length exceeds the native ABI addressable range")
    if len(parameters) != machine.parameters:
        raise ValueError("scalar parameter count differs from the machine interface")
    words, params = [uint64(value) for value in values], [uint64(value) for value in parameters]
    state = [_resolve(operand, (), 0, 0, len(words), params) for operand in machine.initial]
    for index, item in enumerate(words):
        _body(machine, state, item, index, len(words), params)
    return state[machine.result]


def samples_from_json(value: object, machine: Machine) -> list[dict]:
    if not isinstance(value, list) or not 1 <= len(value) <= 4096:
        raise ValueError("examples must be a JSON array of 1..4096 rows")
    known, samples = {}, []
    for index, row in enumerate(value):
        if not isinstance(row, dict) or set(row) != {"values", "parameters", "output"}:
            raise ValueError(f"example {index}: expected exactly values, parameters, and output")
        if not isinstance(row["values"], list) or not isinstance(row["parameters"], list):
            raise ValueError(f"example {index}: values and parameters must be arrays")
        if len(row["values"]) > MAX_SLICE_LENGTH or len(row["parameters"]) != machine.parameters:
            raise ValueError(f"example {index}: invalid slice length or scalar parameter count")
        values, params = [uint64(word) for word in row["values"]], [uint64(word) for word in row["parameters"]]
        output = uint64(row["output"])
        key = tuple(values), tuple(params)
        if key in known:
            if known[key] != output:
                raise ValueError(f"example {index}: conflicting outputs for the same slice and parameters")
            continue
        known[key] = output
        samples.append({"values": values, "parameters": params, "output": output})
    return samples


def load_problem(path: Path) -> tuple[Machine, list[Instruction], list[dict]]:
    value = read_json(path)
    if not isinstance(value, dict) or set(value) != {"machine", "grammar", "examples"}:
        raise ValueError("loop problem needs exactly machine, grammar, and examples")
    machine = machine_from_json(value["machine"])
    return machine, grammar_from_json(value["grammar"], machine), samples_from_json(value["examples"], machine)


def _load_operand(operand: Operand, target: str) -> str:
    if operand.kind == "const":
        return f"movabsq ${operand.value:#x}, {target}"
    if operand.kind == "reg":
        return f"movq {operand.value * 8}(%rsp), {target}"
    if operand.kind == "param":
        return f"movq {operand.value * 8}(%rdx), {target}"
    source = {"item": "%r9", "index": "%r8", "length": "%rsi"}[operand.kind]
    return f"movq {source}, {target}"


def _lower_body(machine: Machine) -> list[str]:
    lines = []
    for instr in machine.body:
        lines.append(_load_operand(instr.args[0], "%rax"))
        if len(instr.args) >= 2:
            lines.append(_load_operand(instr.args[1], "%rcx"))
        if instr.op == "select":
            lines.extend((_load_operand(instr.args[2], "%r10"), "testq %rax, %rax",
                          "movq %r10, %rax", "cmovne %rcx, %rax"))
        elif instr.op in ("not", "neg"):
            lines.append(f"{instr.op}q %rax")
        elif instr.op in ("add", "sub", "mul", "xor", "and", "or"):
            mnemonic = "imul" if instr.op == "mul" else instr.op
            lines.append(f"{mnemonic}q %rcx, %rax")
        elif instr.op in ("shl", "shr", "rol", "ror"):
            lines.append(f"{instr.op}q %cl, %rax")
        elif instr.op in ("eq", "ult", "ule"):
            condition = {"eq": "e", "ult": "b", "ule": "be"}[instr.op]
            lines.extend(("cmpq %rcx, %rax", f"set{condition} %al", "movzbq %al, %rax"))
        lines.append(f"movq %rax, {instr.dst * 8}(%rsp)")
    return lines


def emit_assembly(machine: Machine, symbol: str = "algorithm") -> str:
    if not isinstance(symbol, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*", symbol):
        raise ValueError("invalid assembly function symbol")
    frame = (machine.register_count * 8 + 15) // 16 * 16
    lines = [f"subq ${frame}, %rsp"]
    for index, operand in enumerate(machine.initial):
        lines.extend((_load_operand(operand, "%rax"), f"movq %rax, {index * 8}(%rsp)"))
    if machine.body:
        lines.extend(("xorq %r8, %r8", "testq %rsi, %rsi", f"je .L{symbol}_done",
                      f".L{symbol}_loop:", "movq (%rdi,%r8,8), %r9"))
        lines.extend(_lower_body(machine))
        lines.extend(("incq %r8", "cmpq %rsi, %r8", f"jb .L{symbol}_loop", f".L{symbol}_done:"))
    lines.extend((f"movq {machine.result * 8}(%rsp), %rax", f"addq ${frame}, %rsp", "ret"))
    body = "".join(f"{line}\n" if line.endswith(":") else f"    {line}\n" for line in lines)
    return f".text\n.globl {symbol}\n.type {symbol}, @function\n{symbol}:\n{body}.size {symbol}, .-{symbol}\n.section .note.GNU-stack,\"\",@progbits\n"


def instruction_count(machine: Machine) -> int:
    """Count instructions in one emitted loop body, excluding loop control."""
    return len(_lower_body(machine))


def build_search() -> Path:
    source = ROOT / "native/structured_search.c"
    header = ROOT / "native/structured_search.h"
    target = ROOT / "build/algosynth-structured-search"
    if not target.exists() or any(target.stat().st_mtime_ns < path.stat().st_mtime_ns for path in (source, header)):
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            result = run_process([os.environ.get("CC", "cc"), "-std=c11", "-O3", "-Wall", "-Wextra", "-Werror",
                                  str(source), "-o", str(target)], capture_output=True, text=True, timeout=30)
        except (OSError, subprocess.TimeoutExpired) as error:
            raise ValueError(f"native structured search compilation failed: {error}") from error
        if result.returncode:
            raise ValueError(f"native structured search compilation failed: {result.stderr[-3000:]}")
    return target


def search(machine: Machine, grammar: Sequence[Instruction], samples: Sequence[dict],
           max_length: int, max_candidates: int, timeout: float, max_matches: int,
           backend: str = "auto"):
    if type(max_length) is not int or not 0 <= max_length <= 16:
        raise ValueError("max_length must be in 0..16")
    for name, value in (("max_candidates", max_candidates), ("max_matches", max_matches)):
        if type(value) is not int or not 0 <= value <= MASK:
            raise ValueError(f"{name} must be a nonnegative uint64")
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout < 0 or timeout > MASK / 1000000000:
        raise ValueError("timeout must be a nonnegative finite number of seconds")
    if not grammar or len(grammar) > 65536:
        raise ValueError("grammar must contain 1..65536 instructions")
    for instr in grammar:
        _check_instruction(instr, machine)
    samples = samples_from_json(list(samples), machine)
    if sum(len(row["values"]) for row in samples) > 4000000:
        raise ValueError("search samples exceed the 4,000,000-word memory budget")
    data = [f"{machine.register_count} {machine.parameters} {machine.result} {max_length} {max_candidates} {int(timeout * 1000)} {max_matches} {len(grammar)} {len(samples)}"]
    data.extend(f"{OPERAND_KINDS.index(operand.kind)} {operand.value}" for operand in machine.initial)
    for instr in grammar:
        data.append(f"{OP_CODES[instr.op]} {instr.dst} {len(instr.args)} " + " ".join(f"{OPERAND_KINDS.index(arg.kind)} {arg.value}" for arg in instr.args))
    for sample in samples:
        data.append(" ".join(map(str, [len(sample["values"]), *sample["parameters"], *sample["values"], sample["output"]])))
    selection = select_backend(backend)
    if selection["selected"] == "cuda":
        try:
            executable = build_cuda(ROOT / "native/structured_search.cu", ROOT / "build/algosynth-structured-cuda",
                                    dependencies=(ROOT / "native/structured_search.h",))
        except (ValueError, OSError, subprocess.SubprocessError) as error:
            if backend == "cuda":
                raise ValueError(f"requested structured CUDA search cannot be built: {error}") from error
            selection = {**selection, "selected": "cpu", "reason": "structured_cuda_build_failed", "diagnostic": str(error)}
            executable = build_search()
    else:
        executable = build_search()
    try:
        result = run_process([str(executable)], input="\n".join(data) + "\n", capture_output=True,
                             text=True, timeout=timeout + 10)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ValueError(f"native structured search failed: {error}") from error
    if result.returncode:
        raise ValueError(f"native structured search failed: {result.stderr[-3000:]}")
    records = [json.loads(line) for line in result.stdout.splitlines()]
    if not records or records[-1].get("type") != "done":
        raise ValueError("native structured search omitted its terminal record")
    matches = []
    for record in records[:-1]:
        if record.get("type") != "match" or not isinstance(record.get("indices"), list):
            raise ValueError("unexpected native structured search record")
        candidate = machine.with_body([grammar[index] for index in record["indices"]])
        if not all(evaluate(candidate, row["values"], row["parameters"]) == row["output"] for row in samples):
            raise ValueError("native search candidate disagrees with the Python semantics")
        matches.append((candidate, record))
    return matches, {**records[-1], "backend_selection": selection, "pruning": "none"}


def _native_function(library, name):
    function = getattr(library, name)
    function.argtypes = (ctypes.POINTER(ctypes.c_uint64), ctypes.c_size_t, ctypes.POINTER(ctypes.c_uint64))
    function.restype = ctypes.c_uint64
    return function


def _buffers(sample: dict):
    words = sample["values"]
    params = sample["parameters"]
    return ((ctypes.c_uint64 * max(1, len(words)))(*words),
            (ctypes.c_uint64 * max(1, len(params)))(*params))


def check_native(machine: Machine, samples: Sequence[dict], directory: Path) -> dict:
    samples = samples_from_json(list(samples), machine)
    directory = _directory(directory)
    source = directory / "structured-candidate.s"
    _write(source, emit_assembly(machine))
    library_path = _compile([source], directory, "structured-candidate")
    library = _load(library_path)
    function = _native_function(library, "algorithm")
    for index, sample in enumerate(samples):
        words, params = _buffers(sample)
        before_words, before_params = list(words), list(params)
        actual = function(words, len(sample["values"]), params)
        modeled = evaluate(machine, sample["values"], sample["parameters"])
        if actual != sample["output"] or modeled != sample["output"]:
            raise ValueError(f"structured native mismatch at example {index}: expected {sample['output']}, model {modeled}, native {actual}")
        if list(words) != before_words or list(params) != before_params:
            raise ValueError("structured native function modified read-only inputs")
    return {"checked_samples": len(samples), "array_lengths": [len(row["values"]) for row in samples],
            "abi": ABI, "source": str(source), "library": str(library_path)}


_BENCHMARK_DRIVER = r"""
#define _POSIX_C_SOURCE 200809L
#include <errno.h>
#include <stdint.h>
#include <stddef.h>
#include <time.h>
typedef struct { const uint64_t *data; size_t length; const uint64_t *parameters; } Case;
extern uint64_t algosynth_structured_reference(const uint64_t *, size_t, const uint64_t *);
extern uint64_t algosynth_structured_candidate(const uint64_t *, size_t, const uint64_t *);
#define TIMER(name, target) \
int name(const Case *cases, size_t count, uint64_t iterations, uint64_t *elapsed, uint64_t *digest) { \
    if (!cases || !count || !iterations || !elapsed || !digest) { errno = EINVAL; return -1; } \
    struct timespec start, end; \
    if (clock_gettime(CLOCK_MONOTONIC, &start)) return -1; \
    uint64_t total = 0, remaining = iterations; \
    while (remaining) { \
        size_t batch = remaining < count ? (size_t)remaining : count; \
        for (size_t index = 0; index < batch; ++index) \
            total += target(cases[index].data, cases[index].length, cases[index].parameters); \
        remaining -= batch; \
    } \
    if (clock_gettime(CLOCK_MONOTONIC, &end)) return -1; \
    *elapsed = ((uint64_t)end.tv_sec * UINT64_C(1000000000) + (uint64_t)end.tv_nsec) \
             - ((uint64_t)start.tv_sec * UINT64_C(1000000000) + (uint64_t)start.tv_nsec); \
    *digest = total; \
    return 0; \
}
TIMER(algosynth_time_reference, algosynth_structured_reference)
TIMER(algosynth_time_candidate, algosynth_structured_candidate)
"""


class _Case(ctypes.Structure):
    _fields_ = [("data", ctypes.POINTER(ctypes.c_uint64)), ("length", ctypes.c_size_t),
                ("parameters", ctypes.POINTER(ctypes.c_uint64))]


def benchmark(reference: Machine, candidate: Machine, samples: Sequence[dict],
              directory: Path, iterations: int = 100000, runs: int = 7) -> dict:
    if type(iterations) is not int or not 1 <= iterations < (1 << 63):
        raise ValueError("benchmark iterations must be in 1..2^63-1")
    if type(runs) is not int or not 1 <= runs <= 1000:
        raise ValueError("benchmark runs must be in 1..1000")
    if reference.parameters != candidate.parameters:
        raise ValueError("reference and candidate must have the same scalar parameter interface")
    samples = samples_from_json(list(samples), reference)
    directory = _directory(directory)
    reference_path, candidate_path, driver_path = (directory / name for name in ("structured-reference.s", "structured-benchmark-candidate.s", "structured-benchmark.c"))
    _write(reference_path, emit_assembly(reference, "algosynth_structured_reference"))
    _write(candidate_path, emit_assembly(candidate, "algosynth_structured_candidate"))
    _write(driver_path, _BENCHMARK_DRIVER)
    library_path = _compile([reference_path, candidate_path, driver_path], directory, "structured-benchmark")
    library = _load(library_path)
    reference_function = _native_function(library, "algosynth_structured_reference")
    candidate_function = _native_function(library, "algosynth_structured_candidate")
    storage = [_buffers(row) for row in samples]
    cases = (_Case * len(samples))(*(_Case(words, len(row["values"]), params) for row, (words, params) in zip(samples, storage)))
    outputs = []
    for index, (row, (words, params)) in enumerate(zip(samples, storage)):
        expected = row["output"]
        actual = (evaluate(reference, row["values"], row["parameters"]), evaluate(candidate, row["values"], row["parameters"]),
                  reference_function(words, len(row["values"]), params), candidate_function(words, len(row["values"]), params))
        if any(value != expected for value in actual):
            raise ValueError(f"structured benchmark equality failure at example {index}: {actual} != {expected}")
        if list(words)[:len(row["values"])] != row["values"] or list(params)[:len(row["parameters"])] != row["parameters"]:
            raise ValueError("structured benchmark modified read-only inputs")
        outputs.append(expected)
    timers = []
    for name in ("algosynth_time_reference", "algosynth_time_candidate"):
        timer = getattr(library, name)
        timer.argtypes = (ctypes.POINTER(_Case), ctypes.c_size_t, ctypes.c_uint64,
                          ctypes.POINTER(ctypes.c_uint64), ctypes.POINTER(ctypes.c_uint64))
        timer.restype = ctypes.c_int
        timers.append(timer)

    def digest(count):
        cycles, tail = divmod(count, len(outputs))
        return (sum(outputs) * cycles + sum(outputs[:tail])) & MASK

    def measure(timer, count):
        elapsed, actual_digest = ctypes.c_uint64(), ctypes.c_uint64()
        if timer(cases, len(samples), count, ctypes.byref(elapsed), ctypes.byref(actual_digest)):
            raise ValueError(f"structured native timer failed: {os.strerror(ctypes.get_errno())}")
        if actual_digest.value != digest(count):
            raise ValueError("structured native benchmark digest mismatch")
        return elapsed.value / count

    baseline_times, candidate_times = [], []
    old_affinity, affinity_cpu, affinity_status = None, None, "unavailable"
    warmup = min(iterations, 10000)
    try:
        if hasattr(os, "sched_getaffinity") and hasattr(os, "sched_setaffinity"):
            try:
                original = os.sched_getaffinity(0)
                if original:
                    affinity_cpu = min(original)
                    os.sched_setaffinity(0, {affinity_cpu})
                    old_affinity, affinity_status = original, "pinned"
            except OSError as error:
                affinity_cpu, affinity_status = None, f"unavailable: {error}"
        for timer in timers:
            measure(timer, warmup)
        for run in range(runs):
            values = [0.0, 0.0]
            for index in ((0, 1) if run % 2 == 0 else (1, 0)):
                values[index] = measure(timers[index], iterations)
            baseline_times.append(values[0])
            candidate_times.append(values[1])
    finally:
        if old_affinity is not None:
            os.sched_setaffinity(0, old_affinity)
    baseline, candidate_time = statistics.median(baseline_times), statistics.median(candidate_times)
    paired = sum(cand < base for base, cand in zip(baseline_times, candidate_times))
    return {"mode": "native_structured_function_calls", "baseline_ns_per_call": baseline_times,
            "candidate_ns_per_call": candidate_times, "baseline_median_ns": baseline, "candidate_median_ns": candidate_time,
            "speedup": baseline / candidate_time if candidate_time else None,
            "measured_faster": candidate_time <= baseline * 0.97 and paired > runs / 2,
            "paired_faster_runs": paired, "iterations": iterations, "runs": runs, "sample_count": len(samples),
            "array_lengths": [len(row["values"]) for row in samples], "expected_digest": digest(iterations),
            "measured_calls_per_implementation": iterations * runs, "warmup_iterations": warmup,
            "affinity_cpu": affinity_cpu, "affinity_status": affinity_status, "cpu": _cpu_name(),
            "platform": platform.platform(), "abi": ABI, "source": str(reference_path),
            "candidate_source": str(candidate_path), "library": str(library_path)}
