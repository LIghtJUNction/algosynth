import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

from .process import run as run_process

from .inputs import uint64

ROOT = Path(__file__).resolve().parents[1]
LEAN_DEFS = "_root_.AlgSynth.run, _root_.AlgSynth.runFrom, _root_.AlgSynth.step, _root_.AlgSynth.rol, _root_.AlgSynth.ror"
_built = False


def lake_command():
    selected = os.environ.get("ALGOSYNTH_LAKE") or os.environ.get("LAKE") or "lake"
    found = shutil.which(selected)
    if not found:
        raise ValueError("Lean/Lake is required: install the pinned lean-toolchain, or set ALGOSYNTH_LAKE to lake")
    return found


def ensure_lean():
    global _built
    if _built:
        return
    result = run_process([lake_command(), "build"], cwd=ROOT,
                            capture_output=True, text=True, timeout=180, check=False)
    if result.returncode:
        raise ValueError("Lean model build failed:\n" + (result.stdout + result.stderr)[-5000:])
    _built = True


def program_term(program):
    return "[" + ", ".join(f"⟨{op.code}, {op.arg}⟩" for op in program) + "]"


def source_parts(text):
    if "AlgSynthCertificate" in text:
        raise ValueError("AlgSynthCertificate is a reserved certificate namespace")
    imports = []
    body = []
    for line in text.splitlines():
        if re.match(r"^\s*import\s+", line):
            imports.append(line.strip())
        else:
            body.append(line)
    return imports, "\n".join(body)


def axiom_audit(name):
    return f"\nrun_cmd _root_.AlgSynth.auditTheorem `{name}\n"


def certificate_source(program, samples, reference_program=None, spec_text=None):
    imports = ["import AlgSynth", "import Lean.Elab.Command"]
    body = ""
    if spec_text is not None:
        extra, body = source_parts(spec_text)
        imports.extend(extra)
    prefix = "\n".join(dict.fromkeys(imports)) + "\n\n" + body + "\n\n"
    prefix += "set_option debug.skipKernelTC false\nset_option maxRecDepth 100000\nset_option maxHeartbeats 8000000\n"
    prefix += "namespace AlgSynthCertificate\nopen AlgSynth\n"
    prefix += f"def candidate : _root_.AlgSynth.Program := {program_term(program)}\n"
    if reference_program is not None:
        prefix += f"def original : _root_.AlgSynth.Program := {program_term(reference_program)}\n"
        statement = "∀ x y : _root_.AlgSynth.Word, _root_.AlgSynth.run _root_.AlgSynthCertificate.candidate x y = _root_.AlgSynth.run _root_.AlgSynthCertificate.original x y"
        defs = LEAN_DEFS + ", _root_.AlgSynthCertificate.candidate, _root_.AlgSynthCertificate.original"
        scope = "all_inputs"
    elif spec_text is not None:
        statement = "∀ x y : _root_.AlgSynth.Word, _root_.AlgSynth.run _root_.AlgSynthCertificate.candidate x y = _root_.reference x y"
        defs = LEAN_DEFS + ", _root_.AlgSynthCertificate.candidate, _root_.reference"
        scope = "all_inputs"
    else:
        rows = ", ".join(f"({x}, {y}, {out})" for x, y, out in samples)
        prefix += f"def samples : List (_root_.AlgSynth.Word × _root_.AlgSynth.Word × _root_.AlgSynth.Word) := [{rows}]\n"
        statement = "_root_.AlgSynthCertificate.samples.all (fun row => _root_.AlgSynth.run _root_.AlgSynthCertificate.candidate row.1 row.2.1 == row.2.2) = true"
        scope = "examples"
    prefix += f"theorem candidate_correct : {statement} := by\n"
    if scope == "examples":
        prefix += "  decide +kernel\n"
    else:
        prefix += "  intro x y\n"
        prefix += f"  simp only [{defs}] <;> (first | rfl | omega | bv_decide)\n"
    if reference_program is not None and spec_text is not None:
        prefix += "theorem reference_matches_spec : ∀ x y : _root_.AlgSynth.Word, _root_.AlgSynth.run _root_.AlgSynthCertificate.original x y = _root_.reference x y := by\n"
        prefix += "  intro x y\n"
        prefix += f"  simp only [{LEAN_DEFS}, _root_.AlgSynthCertificate.original, _root_.reference] <;> (first | rfl | omega | bv_decide)\n"
    prefix += "end AlgSynthCertificate\n"
    prefix += axiom_audit("AlgSynthCertificate.candidate_correct")
    if reference_program is not None and spec_text is not None:
        prefix += axiom_audit("AlgSynthCertificate.reference_matches_spec")
    return prefix, scope


def theorem_source(spec_text, goal, tactic):
    if not re.fullmatch(r"[A-Za-z_][\w']*(?:\.[A-Za-z_][\w']*)*", goal):
        raise ValueError("goal must be a Lean declaration name")
    imports, body = source_parts(spec_text)
    imports = list(dict.fromkeys(["import AlgSynth", "import Lean.Elab.Command", *imports]))
    text = "\n".join(imports) + "\n\n" + body + "\n\n"
    text += "set_option debug.skipKernelTC false\nset_option maxRecDepth 100000\nset_option maxHeartbeats 8000000\n"
    text += f"theorem AlgSynthCertificate.searched_proof : {goal} := by\n  "
    text += f"unfold {goal}\n  {tactic}\n"
    text += axiom_audit("AlgSynthCertificate.searched_proof")
    return text


def check_certificate(text, path, timeout, lean_project=None):
    ensure_lean()
    path = Path(path).resolve()
    path.write_text(text)
    working_directory = ROOT
    environment = None
    command = [lake_command(), "env", "lean", "-DwarningAsError=true", str(path)]
    if lean_project is not None:
        working_directory = Path(lean_project).resolve()
        if not working_directory.is_dir() or not any((working_directory / name).is_file()
                for name in ("lakefile.toml", "lakefile.lean")):
            raise ValueError("--lean-project must name an existing Lake project")
        toolchain = working_directory / "lean-toolchain"
        if not toolchain.is_file() or toolchain.read_text().strip() != (ROOT / "lean-toolchain").read_text().strip():
            raise ValueError("external Lean project must use the same pinned lean-toolchain")
        local_modules = str(ROOT / ".lake/build/lib/lean")
        # Lake prepends its own package paths to an inherited LEAN_PATH. Insert
        # this model only after `lake env` has constructed the final environment,
        # so an unrelated AlgSynth dependency cannot shadow the audited source.
        prepend_and_exec = (
            "import os,sys; "
            "os.environ['LEAN_PATH']=sys.argv[1]+os.pathsep+os.environ.get('LEAN_PATH',''); "
            "os.execvp('lean',['lean',*sys.argv[2:]])"
        )
        threads_text = os.environ.get("ALGOSYNTH_LEAN_THREADS", "4")
        if not threads_text.isdecimal() or not 1 <= int(threads_text) <= 64:
            raise ValueError("ALGOSYNTH_LEAN_THREADS must be an integer in 1..64")
        command = [lake_command(), "env", sys.executable, "-c", prepend_and_exec,
                   local_modules, "-j" + threads_text, "-DwarningAsError=true", str(path)]
    try:
        result = run_process(command,
                                cwd=working_directory, env=environment, capture_output=True, text=True,
                                timeout=timeout, check=False)
    except subprocess.TimeoutExpired as error:
        def captured(value):
            return value.decode("utf-8", "replace") if isinstance(value, bytes) else value or ""
        partial = captured(error.stdout) + captured(error.stderr)
        return {"verified": False, "reason": "proof_timeout",
                "log": "Lean proof budget expired\n" + partial[-5000:]}
    log = result.stdout + result.stderr
    markers = [line.split("ALGOSYNTH_AXIOMS:", 1)[1] for line in log.splitlines()
               if "ALGOSYNTH_AXIOMS:" in line]
    expected_names = re.findall(r"run_cmd _root_\.AlgSynth\.auditTheorem `([A-Za-z0-9_.]+)", text)
    observed_names = [line.split("ALGOSYNTH_THEOREM:", 1)[1].strip()
                      for line in log.splitlines() if "ALGOSYNTH_THEOREM:" in line]
    if result.returncode or not markers or observed_names != expected_names:
        return {"verified": False, "reason": "proof_rejected", "log": log[-5000:]}
    axioms = sorted({name.strip() for marker in markers for name in marker.split(",") if name.strip()})
    return {"verified": True, "axioms": axioms,
            "trust": "lean_kernel_and_native_compiler" if any("_native" in name for name in axioms) else "lean_kernel",
            "log": log}


def evaluate_spec(text, pairs, directory, timeout):
    ensure_lean()
    imports, body = source_parts(text)
    rows = ", ".join(f"({x}, {y})" for x, y in pairs)
    source = "\n".join(dict.fromkeys(["import AlgSynth", *imports])) + "\n" + body + "\n"
    source += f"def main : IO Unit := do\n  let inputs : List (BitVec 64 × BitVec 64) := [{rows}]\n"
    source += '  for (x, y) in inputs do\n    IO.println s!"ALGOSYNTH_VALUE {(reference x y).toNat}"\n'
    path = Path(directory) / "ReferenceRun.lean"
    path.write_text(source)
    result = run_process([lake_command(), "env", "lean", "--run", str(path.resolve())],
                            cwd=ROOT, capture_output=True, text=True, timeout=timeout, check=False)
    if result.returncode:
        raise ValueError("Lean reference evaluation failed:\n" + (result.stdout + result.stderr)[-3000:])
    values = [uint64(line.removeprefix("ALGOSYNTH_VALUE "))
              for line in result.stdout.splitlines() if line.startswith("ALGOSYNTH_VALUE ")]
    if len(values) != len(pairs):
        raise ValueError("Lean reference did not produce one result per input")
    return [(x, y, out) for (x, y), out in zip(pairs, values)]


def compile_spec_oracle(text, directory, timeout):
    ensure_lean()
    directory = Path(directory).resolve()
    imports, body = source_parts(text)
    source = "\n".join(dict.fromkeys(["import AlgSynth", *imports])) + "\n" + body + "\n"
    source += '''
set_option debug.skipKernelTC false
def main : IO UInt32 := do
  let input ← IO.getStdin
  let output ← IO.getStdout
  repeat
    let line ← input.getLine
    if line.isEmpty then break
    let fields := line.trimAscii.toString.splitOn " " |>.filter (· != "")
    match fields with
    | [left, right] =>
      match left.toNat?, right.toNat? with
      | some x, some y =>
        if x >= 18446744073709551616 || y >= 18446744073709551616 then return 2
        let result := _root_.reference (BitVec.ofNat 64 x) (BitVec.ofNat 64 y)
        output.putStrLn (toString result.toNat)
      | _, _ => return 2
    | _ => return 2
  return 0
'''
    lean_path = directory / "LeanOracle.lean"
    c_path = directory / "LeanOracle.c"
    executable = directory / "lean-oracle"
    lean_path.write_text(source)
    commands = [
        [lake_command(), "build", "AlgSynth:static"],
        [lake_command(), "env", "lean", "--root=" + str(directory), "-c", str(c_path), str(lean_path)],
        [lake_command(), "env", "leanc", "-O3", "-o", str(executable), str(c_path),
         str(ROOT / ".lake/build/lib/libalgosynth_AlgSynth.a")],
    ]
    for command in commands:
        result = run_process(command, cwd=ROOT, capture_output=True, text=True,
                                timeout=max(30, timeout), check=False)
        if result.returncode:
            raise ValueError("native Lean reference build failed:\n" + (result.stdout + result.stderr)[-4000:])
    return executable
