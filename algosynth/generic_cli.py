"""Native search for user-defined typed Lean grammars and checked certificates."""

import json
import math
import os
from pathlib import Path
import platform
import re
import statistics
import subprocess
import tempfile
import time

from .inputs import read_json, unique_object
from .process import run as run_process
from .proof import (ROOT, axiom_audit, check_certificate, ensure_lean,
                    lake_command, source_parts)


PROTOCOL = "algosynth.generic.v1"
MODEL_FILES = ("AlgSynth/Model.lean", "AlgSynth/Structured.lean", "AlgSynth/Generic.lean",
               "AlgSynth/SearchPolicy.lean", "AlgSynth/Audit.lean", "AlgSynth.lean", "lean-toolchain")
RESULT_FILES = ("Problem.lean", "candidate.json", "Certificate.lean",
                "Candidate.lean", "candidate.s", "proof.log")
DEFAULT_TACTICS = ["rfl", "decide +kernel", "simp_all", "first | omega | bv_decide"]
_static_built = False


def declaration(value):
    if not isinstance(value, str) or not re.fullmatch(
            r"[^\W\d][\w']*(?:\.[^\W\d][\w']*)*", value):
        raise ValueError("expected a fully qualified Lean declaration name")
    if "AlgSynthCertificate" in value or value.startswith("_root_."):
        raise ValueError("generated names must not use the reserved certificate namespace")
    return value


def natural(value, field):
    if type(value) is not int or value < 0:
        raise ValueError(f"{field} must be a nonnegative integer")
    return value


def _prefix(source):
    imports, body = source_parts(source)
    imports = list(dict.fromkeys(["import AlgSynth", "import AlgSynth.Generic",
                                 "import Lean.Elab.Command", *imports]))
    return ("\n".join(imports) + "\n\n" + body + "\n\n"
            "set_option debug.skipKernelTC false\n"
            "set_option maxRecDepth 100000\n"
            "set_option maxHeartbeats 8000000\n")


def validate_metadata(metadata):
    if not isinstance(metadata, dict) or set(metadata) != {
            "type", "protocol", "mode", "sample_count", "proof_names", "budget"}:
        raise ValueError("invalid generic search metadata")
    if metadata["type"] != "metadata" or metadata["protocol"] != PROTOCOL:
        raise ValueError("unsupported generic search protocol")
    if metadata["mode"] not in ("reference", "examples"):
        raise ValueError("unknown generic specification mode")
    if natural(metadata["sample_count"], "sample_count") == 0:
        raise ValueError("generic search requires at least one sample")
    names = metadata["proof_names"]
    required = {"input_type", "output_type", "candidate_type", "evaluate", "examples", "reference"}
    if not isinstance(names, dict) or set(names) != required:
        raise ValueError("generic metadata has incomplete proof declaration names")
    for key in required - {"reference"}:
        declaration(names[key])
    if metadata["mode"] == "reference":
        declaration(names["reference"])
    elif names["reference"] is not None:
        raise ValueError("examples-only metadata must not claim a reference function")
    budget = metadata["budget"]
    if not isinstance(budget, dict) or set(budget) != {
            "max_size", "max_candidates", "timeout_ms", "max_matches"}:
        raise ValueError("invalid generic search budget metadata")
    for name, value in budget.items():
        natural(value, name)
    return metadata


def validate_match(candidate, metadata):
    if not isinstance(candidate, dict) or set(candidate) != {"type", "term", "size", "index", "tested"}:
        raise ValueError("invalid generic candidate record")
    if candidate["type"] != "match" or not isinstance(candidate["term"], str) or not candidate["term"].strip():
        raise ValueError("generic candidate must contain a Lean term")
    for key in ("size", "index", "tested"):
        natural(candidate[key], key)
    if not 1 <= candidate["tested"] <= metadata["budget"]["max_candidates"]:
        raise ValueError("candidate exceeds the declared search budget")
    if candidate["size"] > metadata["budget"]["max_size"]:
        raise ValueError("candidate exceeds the declared grammar size")
    return candidate


def validate_record(record):
    if not isinstance(record, dict) or set(record) != {"protocol", "problem", "metadata", "candidate", "tactic"}:
        raise ValueError("invalid generic candidate artifact")
    if record["protocol"] != PROTOCOL:
        raise ValueError("unsupported generic candidate artifact")
    declaration(record["problem"])
    validate_metadata(record["metadata"])
    validate_match(record["candidate"], record["metadata"])
    if not isinstance(record["tactic"], str) or not record["tactic"].strip():
        raise ValueError("a generic certificate needs a proof tactic")
    return record


def _candidate_definition(record):
    names = record["metadata"]["proof_names"]
    return ("namespace AlgSynthCertificate\n"
            f"def declaredProblem : _root_.AlgSynth.Generic.Problem _root_.{names['input_type']} "
            f"_root_.{names['output_type']} _root_.{names['candidate_type']} := _root_.{record['problem']}\n"
            f"def candidate : _root_.{names['candidate_type']} := {record['candidate']['term']}\n")


def candidate_source(source, record):
    validate_record(record)
    names = record["metadata"]["proof_names"]
    return (_prefix(source) + _candidate_definition(record) +
            "@[export algosynth_synthesized]\n"
            f"def synthesized (input : _root_.{names['input_type']}) : _root_.{names['output_type']} :=\n"
            f"  (_root_.{record['problem']}).evaluate _root_.AlgSynthCertificate.candidate input\n"
            "end AlgSynthCertificate\n")


def certificate_source(source, record):
    validate_record(record)
    names = record["metadata"]["proof_names"]
    candidate = record["candidate"]
    problem = f"_root_.{record['problem']}"
    term = "_root_.AlgSynthCertificate.candidate"
    mode = record["metadata"]["mode"]
    text = _prefix(source) + _candidate_definition(record)
    text += ("theorem index_in_layer :\n"
             f"    {candidate['index']} < (({problem}).grammar.layer {candidate['size']}).count := by\n"
             "  decide +kernel\n")
    text += ("theorem enumeration_rank :\n"
             f"    {candidate['tested']} = ((_root_.List.range {candidate['size']}).foldl\n"
             f"      (fun total layer => total + (({problem}).grammar.layer layer).count) 0) +\n"
             f"      {candidate['index']} + 1 := by\n"
             "  decide +kernel\n")
    text += ("theorem enumerated_candidate :\n"
             f"    (({problem}).grammar.layer {candidate['size']}).candidateAt {candidate['index']} =\n"
             f"      some {term} := by rfl\n")
    # Bind the reported scope and sample count to the actual specification constructor.
    text += ("theorem specification_matches :\n"
             f"    (match ({problem}).specification with\n"
             '     | .examples rows => ("examples", rows.length)\n'
             '     | .reference _ inputs => ("reference", inputs.length)) =\n'
             f'      ("{mode}", {record["metadata"]["sample_count"]}) := by rfl\n')
    text += ("theorem candidate_correct :\n"
             f"    _root_.AlgSynth.Generic.Correct ({problem}) {term} := by\n")
    if mode == "reference":
        statement = (f"∀ input : _root_.{names['input_type']}, "
                     f"_root_.{names['evaluate']} {term} input = _root_.{names['reference']} input")
        scope = "all_inputs"
    else:
        statement = (f"∀ row : (_root_.{names['input_type']} × _root_.{names['output_type']}), "
                     f"row ∈ _root_.{names['examples']} → "
                     f"_root_.{names['evaluate']} {term} row.1 = row.2")
        scope = "examples"
    text += f"  change {statement}\n"
    text += "\n".join("  " + line for line in record["tactic"].splitlines()) + "\n"
    text += "end AlgSynthCertificate\n"
    for name in ("index_in_layer", "enumeration_rank", "enumerated_candidate", "specification_matches", "candidate_correct"):
        text += axiom_audit("AlgSynthCertificate." + name)
    return text, scope


def runner_source(source, problem):
    declaration(problem)
    return (_prefix(source) + "def main (args : List String) : IO UInt32 :=\n"
            f"  _root_.AlgSynth.Generic.runCli _root_.{problem} args\n")


def benchmark_source(source, record, iterations, runs):
    validate_record(record)
    return (_prefix(source) + _candidate_definition(record) + "end AlgSynthCertificate\n"
            "def main : IO UInt32 :=\n"
            f"  _root_.AlgSynth.Generic.benchmark _root_.{record['problem']} "
            f"_root_.AlgSynthCertificate.candidate {iterations} {runs}\n")


def compile_native(source, directory, stem, timeout, *, assembly=False):
    """Compile Lean through its native C backend, retaining no executable in reports."""
    global _static_built
    ensure_lean()
    directory = Path(directory).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    lean = directory / f"{stem}.lean"
    c_file = directory / f"{stem}.c"
    output = directory / ("candidate.s" if assembly else stem.lower())
    lean.write_text(source)
    lake = lake_command()
    commands = []
    if not assembly and not _static_built:
        commands.append([lake, "build", "AlgSynth:static"])
    commands.append([lake, "env", "lean", "-DwarningAsError=true", "--root=" + str(directory),
                     "-c", str(c_file), str(lean)])
    compiler = [lake, "env", "leanc", "-O3", "-g0",
                "-ffile-prefix-map=" + str(directory) + "=."]
    if assembly:
        compiler.extend(["-S", "-o", str(output), str(c_file)])
    else:
        compiler.extend(["-o", str(output), str(c_file),
                         str(ROOT / ".lake/build/lib/libalgosynth_AlgSynth.a")])
    commands.append(compiler)
    for command in commands:
        completed = run_process(command, cwd=ROOT, text=True, capture_output=True,
                                timeout=max(30, timeout), check=False)
        if completed.returncode:
            raise ValueError("native generic Lean build failed:\n" +
                             (completed.stdout + completed.stderr)[-5000:])
        if command[1:3] == ["build", "AlgSynth:static"]:
            _static_built = True
    return output


def _text(value):
    return value.decode(errors="replace") if isinstance(value, bytes) else value or ""


def parse_search_output(output, *, expected_budget=None, timed_out=False):
    metadata = None
    candidates = []
    done = None
    lines = output.splitlines()
    for index, line in enumerate(lines):
        if not line.strip():
            continue
        try:
            record = json.loads(line, object_pairs_hook=unique_object)
        except (ValueError, json.JSONDecodeError):
            if timed_out and index == len(lines) - 1 and not output.endswith("\n"):
                break
            raise ValueError("native generic runner emitted invalid JSON") from None
        if not isinstance(record, dict):
            raise ValueError("native generic runner emitted a non-object record")
        if done is not None:
            raise ValueError("generic runner emitted output after its completion record")
        if record.get("type") == "metadata":
            if metadata is not None or candidates:
                raise ValueError("generic runner emitted duplicate or late metadata")
            metadata = validate_metadata(record)
            if expected_budget is not None and metadata["budget"] != expected_budget:
                raise ValueError("native generic runner did not use the requested budget")
        elif record.get("type") == "match":
            if metadata is None:
                raise ValueError("generic runner emitted a candidate before metadata")
            validate_match(record, metadata)
            if candidates and (record["tested"] <= candidates[-1]["tested"] or
                               (record["size"], record["index"]) <=
                               (candidates[-1]["size"], candidates[-1]["index"])):
                raise ValueError("generic candidates are not in enumeration order")
            candidates.append(record)
            if len(candidates) > metadata["budget"]["max_matches"]:
                raise ValueError("generic runner exceeded the match budget")
        elif record.get("type") == "done":
            if metadata is None or set(record) != {"type", "reason", "tested", "matches", "elapsed_ms"}:
                raise ValueError("invalid generic completion record")
            if record["reason"] not in ("exhausted", "candidate_limit", "timeout", "match_limit"):
                raise ValueError("unknown generic termination reason")
            for key in ("tested", "matches", "elapsed_ms"):
                natural(record[key], key)
            if (record["matches"] != len(candidates) or
                    record["tested"] > metadata["budget"]["max_candidates"] or
                    (candidates and record["tested"] < candidates[-1]["tested"])):
                raise ValueError("generic completion counts disagree with candidate records")
            done = record
        elif record.get("type") == "error":
            raise ValueError("generic runner failed: " + str(record.get("error", "unknown error")))
        else:
            raise ValueError("unknown generic runner record")
    if done is None:
        if not timed_out:
            raise ValueError("generic runner did not emit a completion record")
        done = {"type": "done", "reason": "parent_timeout", "tested": None,
                "matches": len(candidates), "elapsed_ms": None,
                "last_match_tested": candidates[-1]["tested"] if candidates else None}
    return metadata, candidates, done


def execute_search(executable, args):
    budget = {"max_size": args.max_size, "max_candidates": args.max_candidates,
              "timeout_ms": int(args.timeout * 1000), "max_matches": args.max_matches}
    command = [str(executable)]
    for key, value in budget.items():
        command.extend(["--" + key.replace("_", "-"), str(value)])
    # The extra second covers process startup; user evaluations remain bounded even
    # if they fail to return to the runner's cooperative clock checks.
    hard_timeout = args.timeout + 1
    try:
        completed = run_process(command, cwd=executable.parent, capture_output=True,
                                text=True, timeout=hard_timeout, check=False)
        metadata, candidates, done = parse_search_output(
            completed.stdout, expected_budget=budget)
        if completed.returncode:
            raise ValueError(f"generic runner exited {completed.returncode}: {completed.stderr[-3000:]}")
    except subprocess.TimeoutExpired as error:
        metadata, candidates, done = parse_search_output(
            _text(error.stdout), expected_budget=budget, timed_out=True)
    done["parent_timeout_seconds"] = hard_timeout
    return metadata, candidates, done


def summarize_benchmark(raw):
    if not isinstance(raw, dict) or raw.get("type") != "benchmark" or raw.get("protocol") != PROTOCOL:
        raise ValueError("invalid native generic benchmark result")
    if (raw.get("mode") != "native_generic_evaluators" or
            raw.get("timing_scope") != "evaluator_and_identical_input_selection_equality_loop"):
        raise ValueError("unknown generic benchmark timing scope")
    iterations = natural(raw.get("iterations"), "benchmark iterations")
    runs = natural(raw.get("runs"), "benchmark runs")
    if iterations < 1 or not 1 <= runs <= 31 or natural(raw.get("sample_count"), "sample_count") < 1:
        raise ValueError("invalid generic benchmark limits")
    if natural(raw.get("warmup_iterations"), "warmup_iterations") < 1:
        raise ValueError("generic benchmark is missing its warmup")
    for key in ("reference_ns", "candidate_ns"):
        values = raw.get(key)
        if not isinstance(values, list) or len(values) != runs or any(type(value) is not int or value <= 0 for value in values):
            raise ValueError("generic benchmark requires positive raw times for every run")
    baseline = statistics.median(raw["reference_ns"])
    candidate = statistics.median(raw["candidate_ns"])
    wins = sum(after < before for before, after in zip(raw["reference_ns"], raw["candidate_ns"]))
    measured_faster = candidate <= baseline * 0.97 and wins > runs // 2
    return {**raw, "reference_ns_per_call": baseline / iterations,
            "candidate_ns_per_call": candidate / iterations,
            "speedup": baseline / candidate, "paired_wins": wins,
            "faster": measured_faster, "measured_faster": measured_faster,
            "minimum_speedup": 1 / 0.97, "minimum_time_reduction_fraction": 0.03,
            "comparison": "median_and_strict_paired_majority"}


def run_benchmark(source, record, args, work):
    source = benchmark_source(source, record, args.benchmark_iterations, args.benchmark_runs)
    executable = compile_native(source, work / "benchmark", "Benchmark", args.proof_timeout)
    original_affinity = None
    selected_cpu = None
    try:
        if hasattr(os, "sched_getaffinity") and hasattr(os, "sched_setaffinity"):
            try:
                available = os.sched_getaffinity(0)
                selected_cpu = min(available)
                os.sched_setaffinity(0, {selected_cpu})
                original_affinity = available
            except (OSError, ValueError):
                selected_cpu = None
        completed = run_process([str(executable)], cwd=executable.parent,
                                text=True, capture_output=True,
                                timeout=max(30, args.proof_timeout), check=False)
    finally:
        if original_affinity is not None:
            os.sched_setaffinity(0, original_affinity)
    if completed.returncode:
        raise ValueError("native generic benchmark failed:\n" +
                         (completed.stdout + completed.stderr)[-3000:])
    lines = [line for line in completed.stdout.splitlines() if line.strip()]
    if len(lines) != 1:
        raise ValueError("generic benchmark did not emit exactly one result")
    raw = json.loads(lines[0], object_pairs_hook=unique_object)
    summarized = summarize_benchmark(raw)
    if (raw.get("iterations") != args.benchmark_iterations or raw.get("runs") != args.benchmark_runs or
            raw.get("sample_count") != record["metadata"]["sample_count"]):
        raise ValueError("generic benchmark changed the requested run or input distribution")
    return {**summarized, "cpu_affinity": selected_cpu,
            "platform": platform.platform(), "machine": platform.machine()}


def _tactics(path):
    tactics = read_json(path) if path else list(DEFAULT_TACTICS)
    if not isinstance(tactics, list) or not tactics or any(not isinstance(item, str) or not item.strip() for item in tactics):
        raise ValueError("tactics must be a nonempty JSON array of complete Lean proof tactics")
    return tactics


def _validate_arguments(args):
    declaration(args.problem)
    for name in ("max_size", "max_candidates", "max_matches", "max_proofs"):
        natural(getattr(args, name), name)
        if getattr(args, name) > (1 << 64) - 1:
            raise ValueError(f"{name} exceeds the unsigned 64-bit budget range")
    if args.max_size > 10000:
        raise ValueError("max-size must be in 0..10000")
    if not math.isfinite(args.timeout) or not 0 <= args.timeout <= ((1 << 64) - 1) / 1000:
        raise ValueError("search timeout must be finite and nonnegative")
    if not math.isfinite(args.proof_timeout) or args.proof_timeout <= 0:
        raise ValueError("proof timeout must be finite and positive")
    if (type(args.benchmark_runs) is not int or type(args.benchmark_iterations) is not int or
            not 1 <= args.benchmark_runs <= 31 or not 1 <= args.benchmark_iterations < (1 << 63)):
        raise ValueError("invalid benchmark limits")


def run(args):
    from .cli import digest, new_output, write_report
    _validate_arguments(args)
    tactics = _tactics(args.tactics)
    source = Path(args.input).read_text()
    source_parts(source)
    directory = new_output(args.out)
    (directory / "Problem.lean").write_text(source)
    started = time.monotonic()
    report = {"mode": "search-lean", "status": "no_verified_candidate", "problem": args.problem,
              "search_backend": "native_lean_enumeration", "grammar": "user_defined_typed_layers",
              "models": {name: digest(ROOT / name) for name in MODEL_FILES},
              "proof_attempts": [], "max_proofs": args.max_proofs,
              "codegen": {"backend": "lean_c_native", "abi": "lean_runtime_typed",
                          "export": "algosynth_synthesized",
                          "trust": "lean_c_backend_and_c_compiler",
                          "machine": platform.machine()},
              "budgets": {"runtime_seconds": args.timeout,
                          "proof_attempt_seconds": args.proof_timeout,
                          "compilation_step_seconds": max(30, args.proof_timeout)}}
    selected = None
    proof_log = []
    with tempfile.TemporaryDirectory(prefix=".work-", dir=directory) as temporary:
        work = Path(temporary)
        executable = compile_native(runner_source(source, args.problem), work / "search",
                                    "Search", args.proof_timeout)
        metadata, candidates, done = execute_search(executable, args)
        report["metadata"] = metadata
        report["search"] = done
        report["reference_kind"] = "generic_lean_reference" if metadata and metadata["mode"] == "reference" else "examples"
        attempts = 0
        for candidate in candidates:
            if attempts >= args.max_proofs:
                break
            for tactic in tactics:
                if attempts >= args.max_proofs:
                    break
                attempts += 1
                record = {"protocol": PROTOCOL, "problem": args.problem, "metadata": metadata,
                          "candidate": candidate, "tactic": tactic}
                certificate, scope = certificate_source(source, record)
                checked = check_certificate(certificate, work / "Certificate.lean", args.proof_timeout)
                proof_log.append(f"=== proof attempt {attempts}; size {candidate['size']}; index {candidate['index']} ===\n" + checked["log"])
                attempt = {"size": candidate["size"], "index": candidate["index"], "tactic": tactic,
                           "verified": checked["verified"]}
                if not checked["verified"]:
                    attempt["reason"] = checked.get("reason", "proof_rejected")
                    report["proof_attempts"].append(attempt)
                    continue
                report["proof_attempts"].append(attempt)
                benchmark = None
                if scope == "all_inputs" and not args.no_benchmark:
                    try:
                        benchmark = run_benchmark(source, record, args, work)
                    except (ValueError, OSError, subprocess.SubprocessError) as error:
                        benchmark = {"status": "failed", "error": str(error),
                                     "faster": False, "measured_faster": False}
                selection = (record, certificate, scope, checked, benchmark)
                if selected is None or (benchmark and benchmark.get("faster") and
                                        (not selected[4] or not selected[4].get("faster") or
                                         benchmark["speedup"] > selected[4]["speedup"])):
                    selected = selection
                break
            if selected is not None and (args.no_benchmark or selected[2] == "examples" or
                                         (selected[4] and selected[4].get("faster"))):
                break
        if selected is not None:
            record, certificate, scope, checked, benchmark = selected
            candidate_text = candidate_source(source, record)
            assembly = compile_native(candidate_text, work / "candidate", "Candidate",
                                      args.proof_timeout, assembly=True)
            (directory / "candidate.json").write_text(json.dumps(record, indent=2, ensure_ascii=False) + "\n")
            (directory / "Certificate.lean").write_text(certificate)
            (directory / "Candidate.lean").write_text(candidate_text)
            (directory / "candidate.s").write_bytes(assembly.read_bytes())
            (directory / "proof.log").write_text("\n\n".join(proof_log) + "\n")
            report["status"] = "measured_improvement" if benchmark and benchmark.get("faster") else "verified_candidate"
            report["candidate"] = record["candidate"]
            report["proof"] = {key: value for key, value in checked.items() if key != "log"}
            report["proof"]["scope"] = scope
            report["benchmark"] = benchmark
            report["benchmark_note"] = ("no reference function; no speed comparison" if scope == "examples" else
                                        "disabled" if args.no_benchmark else "native compiled evaluators on identical inputs")
    report["elapsed_seconds"] = time.monotonic() - started
    write_report(directory, report, RESULT_FILES if selected is not None else ("Problem.lean",))
    return 0 if selected is not None else 1


def verify(directory, report, timeout):
    from .cli import digest
    directory = Path(directory).resolve()
    if not isinstance(report, dict) or report.get("mode") != "search-lean" or report.get("status") not in ("verified_candidate", "measured_improvement"):
        raise ValueError("this report has no verified generic result")
    if report.get("model_sha256") != digest(ROOT / "AlgSynth/Model.lean"):
        raise ValueError("Lean model differs from the model used for the certificate")
    if report.get("models") != {name: digest(ROOT / name) for name in MODEL_FILES}:
        raise ValueError("generic Lean model, axiom audit or toolchain pin changed")
    manifest = report.get("files")
    if not isinstance(manifest, dict) or set(manifest) != set(RESULT_FILES):
        raise ValueError("generic artifact manifest is missing required files")
    for name in RESULT_FILES:
        if digest(directory / name) != manifest[name]:
            raise ValueError(f"artifact changed: {name}")
    record = validate_record(read_json(directory / "candidate.json"))
    if any(report.get(key) != record[key] for key in ("problem", "metadata", "candidate")):
        raise ValueError("reported generic problem or candidate differs from the certified artifact")
    reference_kind = "generic_lean_reference" if record["metadata"]["mode"] == "reference" else "examples"
    if report.get("reference_kind") != reference_kind:
        raise ValueError("reported generic reference kind differs from its specification")
    source = (directory / "Problem.lean").read_text()
    certificate, scope = certificate_source(source, record)
    stored_proof = report.get("proof")
    if not isinstance(stored_proof, dict) or stored_proof.get("scope") != scope or stored_proof.get("verified") is not True:
        raise ValueError("reported proof scope differs from the actual generic specification")
    if (directory / "Certificate.lean").read_text() != certificate:
        raise ValueError("generic certificate does not bind the recorded candidate and problem")
    candidate_text = candidate_source(source, record)
    if (directory / "Candidate.lean").read_text() != candidate_text:
        raise ValueError("native candidate source differs from the certified evaluator")
    codegen = report.get("codegen", {})
    if (not isinstance(codegen, dict) or codegen.get("abi") != "lean_runtime_typed" or codegen.get("backend") != "lean_c_native" or
            codegen.get("export") != "algosynth_synthesized" or codegen.get("trust") != "lean_c_backend_and_c_compiler"):
        raise ValueError("unsupported or incorrectly reported generic code generation")
    benchmark = report.get("benchmark")
    if benchmark is not None and not isinstance(benchmark, dict):
        raise ValueError("invalid generic benchmark record")
    if scope == "examples" and benchmark is not None:
        raise ValueError("examples-only results cannot claim a reference benchmark")
    if isinstance(benchmark, dict) and benchmark.get("status") != "failed":
        recomputed = summarize_benchmark(benchmark)
        if any(benchmark.get(key) != value for key, value in recomputed.items()):
            raise ValueError("generic benchmark summary differs from its recorded raw rounds")
        if benchmark.get("sample_count") != record["metadata"]["sample_count"]:
            raise ValueError("generic benchmark used a different input distribution")
    elif isinstance(benchmark, dict) and (benchmark.get("faster") is not False or
                                        benchmark.get("measured_faster") is not False):
        raise ValueError("failed benchmarks cannot claim an improvement")
    if (report["status"] == "measured_improvement") != bool(benchmark and benchmark.get("faster")):
        raise ValueError("reported improvement is not supported by the recorded benchmark")
    with tempfile.TemporaryDirectory(prefix="algosynth-generic-verify-") as temporary:
        work = Path(temporary)
        checked = check_certificate(certificate, work / "Certificate.lean", timeout)
        if not checked["verified"]:
            raise ValueError("Lean rejected the generic certificate:\n" + checked["log"])
        if any(report["proof"].get(key) != checked[key] for key in ("axioms", "trust")):
            raise ValueError("reported proof trust differs from the checked theorem dependencies")
        assembly = compile_native(candidate_text, work / "candidate", "Candidate", timeout, assembly=True)
        if assembly.read_bytes() != (directory / "candidate.s").read_bytes():
            raise ValueError("assembly differs from the certified candidate under the current compiler")
    print(json.dumps({"status": "verified", "directory": str(directory), "scope": scope,
                      "proof": {key: value for key, value in checked.items() if key != "log"},
                      "native_check": {"assembly_recompiled": True, "abi": "lean_runtime_typed",
                                       "trust": "lean_c_backend_and_c_compiler"},
                      "benchmark_remeasured": False}, indent=2))
    return 0
