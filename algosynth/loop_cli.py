"""Search, prove and measure structured programs over arbitrary-length slices."""

import json
import math
from pathlib import Path
import statistics
import tempfile

from . import structured as model
from .cli import digest, new_output, strip_paths, write_report
from .inputs import read_json
from .proof import ROOT, check_certificate, ensure_lean
from .structured_proof import certificate_source


MODEL_FILES = ("AlgSynth/Model.lean", "AlgSynth/Structured.lean", "AlgSynth/Audit.lean")


def _problem_json(machine, grammar, samples):
    return {"machine": model.machine_to_json(machine),
            "grammar": [model.instruction_to_json(instruction) for instruction in grammar],
            "examples": samples}


def _verify_benchmark(report, samples, has_reference):
    benchmark = report.get("benchmark")
    if not has_reference:
        if benchmark is not None or report["status"] != "verified_candidate":
            raise ValueError("examples-only loop results cannot claim a reference benchmark or improvement")
        return
    if benchmark == {"measured_faster": None, "reason": "disabled"}:
        if report["status"] != "verified_candidate":
            raise ValueError("disabled loop benchmarks cannot claim an improvement")
        return
    if not isinstance(benchmark, dict) or benchmark.get("mode") != "native_structured_function_calls" or benchmark.get("abi") != model.ABI:
        raise ValueError("invalid loop benchmark mode or ABI")

    def integer(field, minimum, maximum):
        value = benchmark.get(field)
        if type(value) is not int or not minimum <= value <= maximum:
            raise ValueError(f"invalid loop benchmark {field}")
        return value

    iterations = integer("iterations", 1, (1 << 63) - 1)
    runs = integer("runs", 1, 31)
    sample_count = integer("sample_count", 1, 4096)
    array_lengths = benchmark.get("array_lengths")
    if (sample_count != len(samples) or not isinstance(array_lengths, list) or
            any(type(length) is not int for length in array_lengths) or
            array_lengths != [len(row["values"]) for row in samples]):
        raise ValueError("loop benchmark input distribution differs from the recorded problem")
    if (integer("measured_calls_per_implementation", 1, ((1 << 63) - 1) * 31) != iterations * runs or
            integer("warmup_iterations", 1, (1 << 63) - 1) != min(iterations, 10000)):
        raise ValueError("loop benchmark call or warmup counts differ from the recorded rounds")
    outputs = [row["output"] for row in samples]
    cycles, tail = divmod(iterations, sample_count)
    expected_digest = (sum(outputs) * cycles + sum(outputs[:tail])) & model.MASK
    if integer("expected_digest", 0, model.MASK) != expected_digest:
        raise ValueError("loop benchmark digest differs from the recorded input/output distribution")
    for field in ("baseline_ns_per_call", "candidate_ns_per_call"):
        values = benchmark.get(field)
        if (not isinstance(values, list) or len(values) != runs or
                any(type(value) not in (int, float) or not math.isfinite(value) or value <= 0 for value in values)):
            raise ValueError("loop benchmark requires positive finite times for every recorded round")
    baseline = statistics.median(benchmark["baseline_ns_per_call"])
    candidate = statistics.median(benchmark["candidate_ns_per_call"])
    paired = sum(after < before for before, after in zip(benchmark["baseline_ns_per_call"],
                                                       benchmark["candidate_ns_per_call"]))
    for field, expected in (("baseline_median_ns", baseline), ("candidate_median_ns", candidate),
                            ("speedup", baseline / candidate)):
        observed = benchmark.get(field)
        if type(observed) not in (int, float) or not math.isfinite(observed) or observed != expected:
            raise ValueError(f"loop benchmark {field} differs from its recorded raw rounds")
    if integer("paired_faster_runs", 0, runs) != paired:
        raise ValueError("loop benchmark paired wins differ from its recorded raw rounds")
    measured_faster = candidate <= baseline * 0.97 and paired > runs / 2
    if benchmark.get("measured_faster") is not measured_faster or ("faster" in benchmark and benchmark["faster"] is not measured_faster):
        raise ValueError("loop benchmark improvement flag differs from its recorded raw rounds")
    if (report["status"] == "measured_improvement") != measured_faster:
        raise ValueError("reported loop improvement is not supported by its recorded benchmark")


def run(args):
    machine, grammar, samples = model.load_problem(Path(args.input))
    reference = machine if args.command == "optimize-loop" else None
    if reference is None and machine.body:
        raise ValueError("synth-loop requires an empty template body; use optimize-loop for a reference")
    if reference is not None and any(model.evaluate(reference, row["values"], row["parameters"]) != row["output"]
                                     for row in samples):
        raise ValueError("loop examples disagree with the reference program")
    directory = new_output(args.out)
    problem = _problem_json(machine, grammar, samples)
    (directory / "problem.json").write_text(json.dumps(problem, indent=2) + "\n")
    files = ["problem.json"]
    if reference is not None:
        (directory / "reference.json").write_text(json.dumps(model.machine_to_json(reference), indent=2) + "\n")
        (directory / "reference.s").write_text(model.emit_assembly(reference))
        files.extend(("reference.json", "reference.s"))
    ensure_lean()
    matches, terminal = model.search(machine, grammar, samples, args.max_length,
                                     args.max_candidates, args.timeout, args.max_matches,
                                     backend=args.backend)
    report = {"mode": args.command, "status": "no_verified_candidate", "abi": model.ABI,
              "model_files": {name: digest(ROOT / name) for name in MODEL_FILES},
              "search": {**terminal, "max_length": args.max_length,
                         "max_candidates": args.max_candidates, "max_matches": args.max_matches,
                         "timeout_seconds": args.timeout, "max_proofs": args.max_proofs,
                         "order": "length_then_pool_order", "pruning": "none"},
              "proof_attempts": []}
    chosen = None
    matches.sort(key=lambda pair: model.instruction_count(pair[0]))
    with tempfile.TemporaryDirectory(prefix=".work-", dir=directory) as work_name:
        work = Path(work_name)
        for index, (candidate, match) in enumerate(matches[:args.max_proofs]):
            text, scope = certificate_source(candidate, samples, reference)
            checked = check_certificate(text, work / "Attempt.lean", args.proof_timeout)
            attempt = {"candidate": model.machine_to_json(candidate), "search_index": match["tested"],
                       "verified": checked["verified"], "scope": scope}
            if not checked["verified"]:
                attempt.update(reason=checked["reason"], diagnostic=checked["log"][-1600:])
                report["proof_attempts"].append(attempt)
                continue
            native = strip_paths(model.check_native(candidate, samples, work / f"native-{index}"))
            benchmark = None
            if reference is not None and not args.no_benchmark:
                benchmark = strip_paths(model.benchmark(reference, candidate, samples,
                    work / f"benchmark-{index}", iterations=args.benchmark_iterations,
                    runs=args.benchmark_runs))
                attempt["speedup"] = benchmark["speedup"]
            report["proof_attempts"].append(attempt)
            entry = candidate, text, scope, checked, native, benchmark
            if chosen is None or (benchmark and benchmark["speedup"] > chosen[5]["speedup"]):
                chosen = entry
            if reference is None or benchmark is None or benchmark["measured_faster"]:
                break
    if chosen is None:
        report["remaining_matches"] = max(0, len(matches) - args.max_proofs)
        write_report(directory, report, files)
        return 1
    candidate, text, scope, checked, native, benchmark = chosen
    (directory / "candidate.json").write_text(json.dumps(model.machine_to_json(candidate), indent=2) + "\n")
    (directory / "candidate.s").write_text(model.emit_assembly(candidate))
    (directory / "Certificate.lean").write_text(text)
    (directory / "proof.log").write_text(checked["log"])
    files.extend(("candidate.json", "candidate.s", "Certificate.lean", "proof.log"))
    report.update(status="verified_candidate", candidate_body_instructions=model.instruction_count(candidate),
                  native_check=native,
                  proof={**{key: value for key, value in checked.items() if key != "log"},
                         "scope": scope,
                         "domain": "every finite Word list and every scalar parameter vector"
                                   if reference is not None else "the supplied finite examples",
                         "native_relation": "modeled IR proved; x86 lowering checked on examples"})
    if benchmark:
        report["benchmark"] = benchmark
        if benchmark["measured_faster"]:
            report["status"] = "measured_improvement"
    elif reference is not None:
        report["benchmark"] = {"measured_faster": None, "reason": "disabled"}
    write_report(directory, report, files)
    return 0


def verify(directory, report, timeout):
    if report.get("mode") not in ("synth-loop", "optimize-loop") or report.get("status") not in ("verified_candidate", "measured_improvement"):
        raise ValueError("this report has no verified loop result")
    required = {"problem.json", "candidate.json", "candidate.s", "Certificate.lean", "proof.log"}
    if report["mode"] == "optimize-loop":
        required |= {"reference.json", "reference.s"}
    if not isinstance(report.get("files"), dict) or set(report["files"]) != required:
        raise ValueError("loop artifact manifest differs from the required files")
    if report.get("model_files") != {name: digest(ROOT / name) for name in MODEL_FILES}:
        raise ValueError("structured Lean model differs from the certified model")
    for name in required:
        if digest(directory / name) != report["files"][name]:
            raise ValueError(f"artifact changed: {name}")
    template, grammar, samples = model.load_problem(directory / "problem.json")
    candidate = model.machine_from_json(read_json(directory / "candidate.json"))
    if candidate.initial != template.initial or candidate.parameters != template.parameters or candidate.result != template.result:
        raise ValueError("candidate changed the recorded program interface or initial state")
    if len(candidate.body) > report["search"]["max_length"] or any(instruction not in grammar for instruction in candidate.body):
        raise ValueError("candidate is outside the recorded grammar")
    reference = None
    if report["mode"] == "optimize-loop":
        reference = model.machine_from_json(read_json(directory / "reference.json"))
        if reference != template or (directory / "reference.s").read_text() != model.emit_assembly(reference):
            raise ValueError("reference differs from the original loop problem")
    elif template.body:
        raise ValueError("sample synthesis template has a nonempty reference body")
    _verify_benchmark(report, samples, reference is not None)
    expected, scope = certificate_source(candidate, samples, reference)
    if report.get("proof", {}).get("scope") != scope or report.get("proof", {}).get("verified") is not True:
        raise ValueError("reported loop proof scope differs from the certified statement")
    if (directory / "candidate.s").read_text() != model.emit_assembly(candidate):
        raise ValueError("assembly does not encode the certified loop")
    if (directory / "Certificate.lean").read_text() != expected:
        raise ValueError("loop certificate differs from the recorded problem")
    with tempfile.TemporaryDirectory(prefix="algosynth-loop-verify-") as work_name:
        work = Path(work_name)
        proof = check_certificate(expected, work / "Certificate.lean", timeout)
        if not proof["verified"]:
            raise ValueError("Lean rejected the loop certificate:\n" + proof["log"])
        if any(report["proof"].get(key) != proof[key] for key in ("axioms", "trust")):
            raise ValueError("reported proof trust differs from the checked loop theorem")
        native = strip_paths(model.check_native(candidate, samples, work / "native"))
    print(json.dumps({"status": "verified", "directory": str(directory), "scope": scope,
                      "proof": {key: value for key, value in proof.items() if key != "log"},
                      "native_check": native, "benchmark_remeasured": False}, indent=2))
    return 0
