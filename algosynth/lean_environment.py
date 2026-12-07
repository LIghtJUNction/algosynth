"""Record explicit, relocatable identity for optional Lean project environments."""

import hashlib
from pathlib import Path
import subprocess

from .process import run as run_process
from .proof import ROOT

MATHLIB_REVISION = "fc4f59e577feb1a4956671bc04ac18aaaf8cd842"


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def describe_project(path, *, require_mathlib=False):
    if path is None:
        if require_mathlib:
            raise ValueError("calculus proof checking requires --lean-project pointing to Mathlib v4.36.0; see math/README.md")
        return None
    project = Path(path).resolve()
    manifest = project / "lake-manifest.json"
    toolchain = project / "lean-toolchain"
    config = next((project / name for name in ("lakefile.toml", "lakefile.lean")
                   if (project / name).is_file()), None)
    if config is None or not manifest.is_file() or not toolchain.is_file():
        raise ValueError("external Lean project must have a Lake configuration, manifest and lean-toolchain")
    expected_toolchain = (ROOT / "lean-toolchain").read_text().strip()
    if toolchain.read_text().strip() != expected_toolchain:
        raise ValueError("external Lean project must match " + expected_toolchain)
    result = {"toolchain": expected_toolchain, "manifest_sha256": digest(manifest),
              "configuration": config.name, "configuration_sha256": digest(config),
              "scope": "toolchain_and_project_lock_configuration; imported_code_is_trusted"}
    if require_mathlib:
        mathlib = project if (project / "Mathlib.lean").is_file() else project / ".lake/packages/mathlib"
        if not (mathlib / "Mathlib.lean").is_file():
            raise ValueError("Mathlib is not materialized in the external project")
        revision = run_process(["git", "rev-parse", "HEAD"], cwd=mathlib,
                               text=True, capture_output=True, timeout=10, check=True).stdout.strip()
        changes = run_process(["git", "status", "--porcelain", "--untracked-files=no"], cwd=mathlib,
                              text=True, capture_output=True, timeout=10, check=True).stdout.strip()
        if revision != MATHLIB_REVISION or changes:
            raise ValueError("calculus requires an unchanged Mathlib v4.36.0 source checkout")
        result["mathlib_revision"] = revision
    return result
