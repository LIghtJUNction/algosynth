import json
import random
import re
import subprocess

from .process import run as run_process
import sys
from pathlib import Path

MASK = (1 << 64) - 1


def uint64(value):
    if isinstance(value, bool):
        raise ValueError("a boolean is not an unsigned integer")
    if isinstance(value, str):
        if re.fullmatch(r"[0-9]+", value):
            value = int(value, 10)
        elif re.fullmatch(r"0[xX][0-9a-fA-F]+", value):
            value = int(value, 16)
        else:
            raise ValueError("expected a decimal or hexadecimal uint64")
    if not isinstance(value, int) or not 0 <= value <= MASK:
        raise ValueError("expected an integer in 0..2^64-1")
    return value


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON field: {key}")
        result[key] = value
    return result


def read_json(path):
    return json.loads(Path(path).read_text(), object_pairs_hook=unique_object)


def load_samples(path):
    rows = read_json(path)
    if not isinstance(rows, list) or not rows or len(rows) > 4096:
        raise ValueError("examples must be a JSON array of 1..4096 rows")
    known = {}
    samples = []
    for index, row in enumerate(rows):
        if not isinstance(row, dict) or set(row) != {"x", "y", "out"}:
            raise ValueError(f"example {index}: expected exactly x, y, out")
        x, y, out = (uint64(row[key]) for key in ("x", "y", "out"))
        if (x, y) in known:
            if known[x, y] != out:
                raise ValueError(f"conflicting outputs for ({x}, {y})")
            continue
        known[x, y] = out
        samples.append((x, y, out))
    return samples


def sample_inputs():
    edges = (0, 1, 2, 63, 64, 1 << 63, (1 << 63) - 1, MASK)
    pairs = [(x, y) for x in edges for y in edges]
    rng = random.Random(0xA1605)
    pairs.extend((rng.getrandbits(64), rng.getrandbits(64)) for _ in range(32))
    return pairs


def oracle_command(path):
    path = Path(path).resolve(strict=True)
    if path.suffix == ".py":
        return [sys.executable, str(path)]
    return [str(path)]


def evaluate_oracle(path, pairs, timeout):
    data = "".join(f"{x} {y}\n" for x, y in pairs)
    result = run_process(oracle_command(path), input=data, text=True,
                            capture_output=True, timeout=timeout, check=False)
    if result.returncode:
        raise ValueError(f"oracle exited {result.returncode}: {result.stderr[-1500:]}")
    lines = result.stdout.splitlines()
    if len(lines) != len(pairs):
        raise ValueError(f"oracle returned {len(lines)} rows for {len(pairs)} inputs")
    return [(x, y, uint64(line.strip())) for (x, y), line in zip(pairs, lines)]


def write_samples(path, samples):
    Path(path).write_text(json.dumps([
        {"x": str(x), "y": str(y), "out": str(out)} for x, y, out in samples
    ], indent=2) + "\n")
