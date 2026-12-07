"""Select a CUDA device explicitly, with an observable CPU fallback."""

import json
import os
from pathlib import Path
import shutil
import subprocess

from .process import run as run_process

ROOT = Path(__file__).resolve().parents[1]


def nvcc_command():
    requested = os.environ.get("NVCC", "nvcc")
    found = shutil.which(requested)
    if not found and requested == "nvcc":
        found = next((str(path) for path in (Path("/opt/cuda/bin/nvcc"),
                     Path("/usr/local/cuda/bin/nvcc")) if path.is_file()), None)
    if not found:
        raise ValueError("CUDA compiler nvcc is unavailable; set NVCC or install CUDA")
    return found


def build_cuda(source, target, dependencies=()):
    source, target = Path(source).resolve(), Path(target).resolve()
    sources = [source, *(Path(path).resolve() for path in dependencies)]
    if not target.exists() or any(target.stat().st_mtime_ns < path.stat().st_mtime_ns
                                  for path in sources):
        target.parent.mkdir(parents=True, exist_ok=True)
        result = run_process([nvcc_command(), "-std=c++17", "-O3", "-arch=native",
                              str(source), "-o", str(target)],
                             capture_output=True, text=True, timeout=180)
        if result.returncode:
            raise ValueError("CUDA build failed:\n" + (result.stdout + result.stderr)[-4000:])
    return target


def select_backend(requested="auto"):
    if requested not in ("auto", "cuda", "cpu"):
        raise ValueError("backend must be auto, cuda, or cpu")
    if requested == "cpu":
        return {"requested": requested, "selected": "cpu", "reason": "explicit_cpu"}
    try:
        binary = build_cuda(ROOT / "native/cuda_probe.cu", ROOT / "build/cuda-probe")
        result = run_process([str(binary)], capture_output=True, text=True, timeout=20)
        if result.returncode:
            raise ValueError((result.stderr or result.stdout)[-1500:].strip())
        device = json.loads(result.stdout)
        if device.get("available") is not True:
            raise ValueError("CUDA probe did not find a usable device")
        return {"requested": requested, "selected": "cuda", "device": device,
                "reason": "available_gpu_preferred"}
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        if requested == "cuda":
            raise ValueError(f"requested CUDA backend is unavailable: {error}") from error
        return {"requested": requested, "selected": "cpu",
                "reason": "cuda_unavailable", "diagnostic": str(error)}
