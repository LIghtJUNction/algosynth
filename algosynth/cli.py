import argparse
import hashlib
import itertools
import json
import math
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import time

from . import __version__
from .inputs import (evaluate_oracle, load_samples, read_json, sample_inputs,
                     write_samples)
from .model import (MASK, emit_assembly, evaluate, instruction_count, make_grammar,
                    parse_assembly, program_from_json, program_json)
from .native import benchmark_assembly, check_native
from .oracle_bench import benchmark_oracle
from .proof import (ROOT, certificate_source, check_certificate, ensure_lean,
                    evaluate_spec, theorem_source, compile_spec_oracle)
from .search import search


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def write_report(directory, report, files=()):
    report["version"] = __version__
    report["model_sha256"] = digest(ROOT / "AlgSynth/Model.lean")
    report["files"] = {name: digest(directory / name) for name in files}
    (directory / "report.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))


def new_output(path):
    directory = Path(path).resolve()
    if directory.exists() and any(directory.iterdir()):
        raise ValueError(f"output directory is not empty: {directory}; choose a new --out")
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def numbers(text, signed=False):
    result = []
    for item in text.split(","):
        value = int(item.strip(), 0)
        if signed:
            if not -(1 << 63) <= value <= MASK:
                raise ValueError("constant is outside the 64-bit range")
            value &= MASK
        elif not 0 <= value <= MASK:
            raise ValueError("shift is outside the unsigned 64-bit range")
        result.append(value)
    return result


def strip_paths(record):
    return {key: value for key, value in record.items()
            if key not in {"source", "library", "reference_source", "candidate_source", "driver_source", "executable"}}


def run_search(args):
    directory = new_output(args.out)
    reference_program = None
    reference_text = None
    spec_text = Path(args.spec).read_text() if args.spec else None
    kind = "examples"
    inputs = sample_inputs()
    files = ["examples.json"]
    with tempfile.TemporaryDirectory(prefix=".work-", dir=directory) as work_name:
        work = Path(work_name)
        if args.command == "synth":
            samples = load_samples(args.input)
            if spec_text is not None:
                spec_samples = evaluate_spec(spec_text, [(x, y) for x, y, _ in samples], work, args.proof_timeout)
                if spec_samples != samples:
                    raise ValueError("examples disagree with the supplied Lean reference")
        else:
            kind = args.format or ("asm" if Path(args.input).suffix in (".s", ".S")
                                   else "lean" if Path(args.input).suffix == ".lean" else "oracle")
            if kind == "asm":
                reference_text = Path(args.input).read_text()
                reference_program = parse_assembly(reference_text)
                samples = [(x, y, evaluate(reference_program, x, y)) for x, y in inputs]
                (directory / "reference.s").write_text(reference_text)
                files.append("reference.s")
            elif kind == "lean":
                if spec_text is not None:
                    raise ValueError("a Lean input already provides the reference; omit --spec")
                spec_text = Path(args.input).read_text()
                samples = evaluate_spec(spec_text, inputs, work, args.proof_timeout)
            else:
                samples = evaluate_oracle(args.input, inputs, args.oracle_timeout)
            if spec_text is not None and kind != "lean":
                modeled = evaluate_spec(spec_text, inputs, work, args.proof_timeout)
                if modeled != samples:
                    raise ValueError("reference outputs disagree with the supplied Lean specification")
        if spec_text is not None:
            (directory / "Reference.lean").write_text(spec_text)
            files.append("Reference.lean")
        write_samples(directory / "examples.json", samples)
        grammar = (program_from_json(read_json(args.grammar)) if args.grammar else
                   make_grammar(numbers(args.constants, True), numbers(args.shifts),
                                args.operations.split(",") if args.operations else None))
        if not grammar:
            raise ValueError("candidate grammar is empty")
        ensure_lean()
        matches, terminal = search(grammar, samples, args.max_length, args.max_candidates,
                                   args.timeout, args.max_matches, backend=args.backend,
                                   plan=read_json(args.search_plan) if args.search_plan else None)
        report = {
            "mode": args.command, "reference_kind": kind, "status": "no_verified_candidate",
            "has_spec": spec_text is not None,
            "search": {**terminal, "grammar": program_json(grammar),
                       "max_length": args.max_length, "max_candidates": args.max_candidates,
                       "timeout_seconds": args.timeout, "max_matches": args.max_matches,
                       "max_proofs": args.max_proofs, "order": "length_then_pool_order",
                       "pruning": "none"},
            "proof_attempts": [], "abi": "linux-x86_64-sysv-uint64-x-y-return",
        }
        if kind == "oracle":
            report["reference"] = {"path": str(Path(args.input).resolve()),
                                   "sha256": digest(args.input),
                                   "relation_to_spec": "sample_checked" if spec_text else "not_supplied"}
        matches.sort(key=lambda pair: instruction_count(pair[0]))
        chosen = None
        oracle_path = Path(args.input).resolve() if kind == "oracle" else None
        if kind == "lean" and not args.no_benchmark and matches:
            oracle_path = compile_spec_oracle(spec_text, work, args.proof_timeout)
        for index, (program, match) in enumerate(matches[:args.max_proofs]):
            text, scope = certificate_source(program, samples, reference_program, spec_text)
            checked = check_certificate(text, work / "Attempt.lean", args.proof_timeout)
            attempt = {"candidate": program_json(program), "verified": checked["verified"],
                       "search_index": match["tested"]}
            if not checked["verified"]:
                attempt["reason"] = checked["reason"]
                attempt["diagnostic"] = checked["log"][-1200:]
                report["proof_attempts"].append(attempt)
                continue
            native = strip_paths(check_native(program, samples, work / f"native-{index}"))
            benchmark = None
            if reference_text is not None and not args.no_benchmark:
                benchmark = strip_paths(benchmark_assembly(reference_text, program,
                             [(x, y) for x, y, _ in samples], work / f"bench-{index}",
                             iterations=args.benchmark_iterations, runs=args.benchmark_runs))
                benchmark["mode"] = "native_function_calls"
            elif oracle_path is not None and not args.no_benchmark:
                benchmark = strip_paths(benchmark_oracle(oracle_path, program,
                            [(x, y) for x, y, _ in samples], work / f"bench-{index}",
                            repeats=args.oracle_repeats, runs=args.benchmark_runs,
                            timeout=args.oracle_timeout))
            attempt["scope"] = scope
            if benchmark:
                attempt["speedup"] = benchmark["speedup"]
            report["proof_attempts"].append(attempt)
            entry = (program, text, scope, checked, native, benchmark)
            if chosen is None or (benchmark and benchmark["speedup"] > chosen[5]["speedup"]):
                chosen = entry
            if args.command == "synth" or benchmark is None or benchmark["measured_faster"]:
                break
        if chosen is None:
            report["remaining_matches"] = max(0, len(matches) - args.max_proofs)
            write_report(directory, report, files)
            return 1
        program, text, scope, checked, native, benchmark = chosen
        (directory / "candidate.s").write_text(emit_assembly(program))
        (directory / "Certificate.lean").write_text(text)
        (directory / "proof.log").write_text(checked["log"])
        files.extend(("candidate.s", "Certificate.lean", "proof.log"))
        report.update({"status": "verified_candidate", "candidate_program": program_json(program),
                       "candidate_instructions": instruction_count(program),
                       "proof": {key: value for key, value in checked.items() if key != "log"},
                       "native_check": native})
        report["proof"]["scope"] = scope
        if reference_program is not None:
            report["reference_program"] = program_json(reference_program)
            report["reference_semantics"] = "return_value_of_supported_assembly"
        if kind == "oracle" and spec_text is not None:
            report["proof"]["reference_relation"] = "universal_to_lean_spec_oracle_sample_checked"
        if benchmark is not None:
            report["benchmark"] = benchmark
            report["status"] = "measured_improvement" if benchmark["measured_faster"] else "verified_candidate"
        elif args.command == "optimize":
            report["benchmark"] = {"measured_faster": None,
                                   "reason": "disabled" if args.no_benchmark else "native_assembly_reference_required"}
        write_report(directory, report, files)
        return 0


def run_prove(args):
    directory = new_output(args.out)
    spec = Path(args.input).read_text()
    (directory / "Reference.lean").write_text(spec)
    ensure_lean()
    from .lean_environment import describe_project
    external_environment = describe_project(args.lean_project)
    start = time.monotonic()
    atoms = (read_json(args.tactics) if args.tactics else
             ["rfl", "simp_all", "omega", "decide +kernel", "bv_decide", "intros", "constructor", "assumption"])
    if not isinstance(atoms, list) or not atoms or len(atoms) > 256 or any(
            not isinstance(atom, str) or not atom.strip() or len(atom) > 8192 for atom in atoms):
        raise ValueError("tactic grammar must be a JSON array of 1..256 nonempty tactic strings")
    for lemma in args.lemma:
        if not re.fullmatch(r"[A-Za-z_][\w']*(?:\.[A-Za-z_][\w']*)*", lemma):
            raise ValueError("lemma must be a Lean declaration name")
        atoms.extend([f"exact {lemma}", f"apply {lemma}", f"simp only [{lemma}]"])
    report = {"mode": "prove", "status": "unknown", "goal": args.goal,
              "max_depth": args.max_depth, "max_attempts": args.max_attempts,
              "timeout_seconds": args.timeout, "tactic_grammar": atoms,
              "attempts": [], "reason": "exhausted_tactic_space"}
    if external_environment is not None:
        report["lean_environment"] = external_environment
    with tempfile.TemporaryDirectory(prefix=".work-", dir=directory) as work_name:
        work = Path(work_name)
        for depth in range(1, args.max_depth + 1):
            for parts in itertools.product(atoms, repeat=depth):
                remaining = args.timeout - (time.monotonic() - start)
                if remaining <= 0:
                    report["reason"] = "timeout"
                    break
                if len(report["attempts"]) >= args.max_attempts:
                    report["reason"] = "attempt_limit"
                    break
                tactic = " <;> ".join(f"({part})" for part in parts)
                text = theorem_source(spec, args.goal, tactic)
                proof = check_certificate(text, work / "Attempt.lean", min(args.proof_timeout, remaining), args.lean_project)
                report["attempts"].append({"tactic": tactic, "verified": proof["verified"],
                                            "reason": proof.get("reason")})
                if proof["verified"]:
                    (directory / "Certificate.lean").write_text(text)
                    (directory / "proof.log").write_text(proof["log"])
                    report.update({"status": "proved", "tactic": tactic,
                                   "proof": {key: value for key, value in proof.items() if key != "log"},
                                   "elapsed_seconds": time.monotonic() - start})
                    report.pop("reason", None)
                    write_report(directory, report, ("Reference.lean", "Certificate.lean", "proof.log"))
                    return 0
            else:
                continue
            break
    report["elapsed_seconds"] = time.monotonic() - start
    write_report(directory, report, ("Reference.lean",))
    return 1


def run_verify(args):
    directory = Path(args.directory).resolve()
    report = read_json(directory / "report.json")
    if report.get("status") not in ("verified_candidate", "measured_improvement", "proved"):
        raise ValueError("this report does not contain a verified result")
    if report.get("mode") == "solve-calculus":
        from .calculus_cli import verify
        return verify(directory, report, args.proof_timeout, args.lean_project)
    if report.get("mode") == "solve-math":
        from .math_search import verify
        return verify(directory, report, args.proof_timeout)
    if report.get("mode") in ("synth-loop", "optimize-loop"):
        from .loop_cli import verify
        return verify(directory, report, args.proof_timeout)
    if report.get("mode") == "search-lean":
        from .generic_cli import verify
        return verify(directory, report, args.proof_timeout)
    if report.get("mode") not in ("synth", "optimize", "prove"):
        raise ValueError("unknown report mode")
    from .lean_environment import describe_project
    if report.get("lean_environment") != describe_project(args.lean_project):
        raise ValueError("proof environment differs; supply the original --lean-project environment")
    if report.get("model_sha256") != digest(ROOT / "AlgSynth/Model.lean"):
        raise ValueError("Lean model differs from the model used for the certificate")
    allowed_files = {"Reference.lean", "reference.s", "Certificate.lean", "candidate.s", "examples.json", "proof.log"}
    required_files = {"Reference.lean", "Certificate.lean", "proof.log"} if report.get("mode") == "prove" else {"candidate.s", "Certificate.lean", "examples.json", "proof.log"}
    if report.get("mode") == "optimize":
        if report.get("reference_kind") not in ("asm", "lean", "oracle"):
            raise ValueError("unknown reference kind")
        if report["reference_kind"] == "asm":
            required_files.add("reference.s")
        if report["reference_kind"] == "lean":
            required_files.add("Reference.lean")
    if report.get("has_spec") or (report.get("proof", {}).get("scope") == "all_inputs" and report.get("reference_kind") != "asm"):
        required_files.add("Reference.lean")
    if not isinstance(report.get("files"), dict) or not required_files.issubset(report["files"]):
        raise ValueError("artifact manifest is missing required files")
    for name, expected in report.get("files", {}).items():
        if name not in allowed_files or digest(directory / name) != expected:
            raise ValueError(f"artifact changed: {name}")
    spec = (directory / "Reference.lean").read_text() if "Reference.lean" in report["files"] else None
    program = None
    if report["mode"] == "prove":
        expected = theorem_source(spec, report["goal"], report["tactic"])
        scope = "theorem"
    else:
        program = program_from_json(report["candidate_program"])
        samples = load_samples(directory / "examples.json")
        reference = (parse_assembly((directory / "reference.s").read_text())
                     if "reference.s" in report["files"] else None)
        expected, scope = certificate_source(program, samples, reference, spec)
        if scope != report.get("proof", {}).get("scope"):
            raise ValueError("reported proof scope differs from the certified statement")
        if reference is not None and program_json(reference) != report.get("reference_program"):
            raise ValueError("reported reference program differs from the assembly")
        if (directory / "candidate.s").read_text() != emit_assembly(program):
            raise ValueError("assembly does not encode the certified candidate")
    if (directory / "Certificate.lean").read_text() != expected:
        raise ValueError("certificate statement does not match the recorded artifacts")
    with tempfile.TemporaryDirectory(prefix="algosynth-verify-") as work_name:
        work = Path(work_name)
        proof = check_certificate(expected, work / "Certificate.lean", args.proof_timeout, args.lean_project)
        if not proof["verified"]:
            raise ValueError("Lean rejected the certificate:\n" + proof["log"])
        native = strip_paths(check_native(program, samples, work / "native")) if program is not None else None
    print(json.dumps({"status": "verified", "directory": str(directory),
                      "scope": scope,
                      "proof": {key: value for key, value in proof.items() if key != "log"},
                      "native_check": native}, indent=2))
    return 0


def parser():
    result = argparse.ArgumentParser(description="GPU-first bounded program synthesis with Lean certificates.")
    result.add_argument("--version", action="version", version=__version__)
    sub = result.add_subparsers(dest="command", required=True)
    for command in ("synth", "optimize"):
        item = sub.add_parser(command)
        item.add_argument("input")
        item.add_argument("--out", required=True)
        item.add_argument("--spec", help="Lean source defining reference (x y : BitVec 64)")
        item.add_argument("--max-length", type=int, default=3)
        item.add_argument("--max-candidates", type=int, default=1000000)
        item.add_argument("--timeout", type=float, default=30)
        item.add_argument("--max-matches", type=int, default=32)
        item.add_argument("--max-proofs", type=int, default=16)
        item.add_argument("--backend", choices=("auto", "cuda", "cpu"), default="auto",
                          help="prefer CUDA automatically; explicit cuda never silently falls back")
        item.add_argument("--search-plan", help="CUDA strategy JSON produced by self-search")
        item.add_argument("--proof-timeout", type=float, default=30)
        item.add_argument("--constants", default="0,1,2,3,7,8,16,63,255,-1")
        item.add_argument("--shifts", default="1,2,3,4,8,16,32,63")
        item.add_argument("--operations", help="comma-separated opcode names or families")
        item.add_argument("--grammar", help="JSON array of explicit {code,arg} operations")
        item.add_argument("--no-benchmark", action="store_true")
        item.add_argument("--benchmark-iterations", type=int, default=1000000)
        item.add_argument("--benchmark-runs", type=int, default=7)
        item.add_argument("--oracle-timeout", type=float, default=10)
        item.add_argument("--oracle-repeats", type=int, default=128)
        if command == "optimize":
            item.add_argument("--format", choices=("asm", "oracle", "lean"))
    for command in ("synth-loop", "optimize-loop", "search-lean"):
        item = sub.add_parser(command)
        item.add_argument("input")
        item.add_argument("--out", required=True)
        item.add_argument("--max-candidates", type=int, default=1000000)
        item.add_argument("--max-matches", type=int, default=32)
        item.add_argument("--max-proofs", type=int, default=16)
        item.add_argument("--timeout", type=float, default=30)
        item.add_argument("--proof-timeout", type=float, default=30)
        item.add_argument("--no-benchmark", action="store_true")
        item.add_argument("--benchmark-iterations", type=int, default=100000)
        item.add_argument("--benchmark-runs", type=int, default=7)
        if command == "search-lean":
            item.add_argument("--problem", default="problem", help="Lean declaration containing the typed problem")
            item.add_argument("--max-size", type=int, default=4)
            item.add_argument("--tactics", help="JSON array of complete tactics to try on the generated statement")
        else:
            item.add_argument("--max-length", type=int, default=3)
            item.add_argument("--backend", choices=("auto", "cuda", "cpu"), default="auto")
    symbolic = sub.add_parser("solve-math", help="search an antiderivative with exact symbolic verification")
    symbolic.add_argument("input", help="integrand expression, or a text file with --file")
    symbolic.add_argument("--file", action="store_true", help="read the integrand from the input file")
    symbolic.add_argument("--variable", default="x")
    symbolic.add_argument("--out", required=True)
    symbolic.add_argument("--backend", choices=("auto", "cuda", "cpu"), default="auto")
    symbolic.add_argument("--max-degree", type=int, default=12)
    symbolic.add_argument("--max-numerator", type=int, default=128)
    symbolic.add_argument("--max-denominator", type=int, default=128)
    symbolic.add_argument("--max-candidates", type=int, default=1000000)
    symbolic.add_argument("--timeout", type=float, default=30)
    symbolic.add_argument("--proof-timeout", type=float, default=30)
    meta = sub.add_parser("self-search", help="search and benchmark the CUDA searcher's own strategies")
    destination = meta.add_mutually_exclusive_group(required=True)
    destination.add_argument("--out", help="new output directory for the resumable experiment")
    destination.add_argument("--resume", help="resume an existing self-search output directory")
    meta.add_argument("--rounds", type=int, default=1)
    meta.add_argument("--max-trials", type=int, default=8)
    meta.add_argument("--timeout", type=float, default=300)
    meta.add_argument("--runs", type=int, default=3)
    meta.add_argument("--candidates", type=int, default=100000000)
    meta.add_argument("--proof-timeout", type=float, default=30)
    prove = sub.add_parser("prove")
    prove.add_argument("input")
    prove.add_argument("--goal", required=True)
    prove.add_argument("--out", required=True)
    prove.add_argument("--max-depth", type=int, default=2)
    prove.add_argument("--max-attempts", type=int, default=100)
    prove.add_argument("--tactics", help="JSON array of Lean tactic atoms, including induction or domain lemmas")
    prove.add_argument("--lemma", action="append", default=[], help="add exact/apply/simp forms for a named lemma")
    prove.add_argument("--timeout", type=float, default=30)
    prove.add_argument("--proof-timeout", type=float, default=10)
    prove.add_argument("--lean-project", help="optional Lake project containing additional proof libraries")
    calculus = sub.add_parser("solve-calculus", help="search primitive coefficients and prove a real calculus solution")
    calculus.add_argument("input")
    calculus.add_argument("--out", required=True)
    calculus.add_argument("--backend", choices=("auto", "cuda", "cpu"), default="auto")
    calculus.add_argument("--max-degree", type=int)
    calculus.add_argument("--numerator-bound", type=int, default=8)
    calculus.add_argument("--denominator", type=int, default=1)
    calculus.add_argument("--max-candidates", type=int, default=1000000)
    calculus.add_argument("--max-matches", type=int, default=16)
    calculus.add_argument("--max-proofs", type=int, default=16)
    calculus.add_argument("--timeout", type=float, default=30)
    calculus.add_argument("--proof-timeout", type=float, default=240)
    calculus.add_argument("--lean-project", help="Mathlib v4.36.0 Lake project")
    calculus.add_argument("--search-only", action="store_true", help="write unverified candidates for a later certify-calculus step")
    certify = sub.add_parser("certify-calculus", help="prove previously searched calculus candidates using Mathlib")
    certify.add_argument("directory")
    certify.add_argument("--lean-project", required=True)
    certify.add_argument("--max-proofs", type=int, default=16)
    certify.add_argument("--proof-timeout", type=float, default=240)
    verify = sub.add_parser("verify")
    verify.add_argument("directory")
    verify.add_argument("--proof-timeout", type=float, default=30)
    verify.add_argument("--lean-project", help="external Lean project used by the original certificate")
    return result


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        if not math.isfinite(args.proof_timeout) or args.proof_timeout <= 0:
            raise ValueError("proof timeout must be positive")
        if args.command in ("solve-calculus", "certify-calculus"):
            if not 0 <= args.max_proofs <= 64:
                raise ValueError("calculus proof budget must be in 0..64")
            from .calculus_cli import run, certify
            return run(args) if args.command == "solve-calculus" else certify(args)
        if args.command == "solve-math":
            from .math_search import run
            return run(args)
        if args.command == "self-search":
            if not 1 <= args.rounds <= 16 or args.max_trials < 0:
                raise ValueError("self-search requires 1..16 rounds and a nonnegative trial budget")
            if not 1 <= args.candidates <= MASK or not 3 <= args.runs <= 31:
                raise ValueError("self-search needs positive uint64 candidates and 3..31 measurement runs")
            if not math.isfinite(args.timeout) or args.timeout < 0:
                raise ValueError("self-search timeout must be finite and nonnegative")
            from .meta_search import run
            return run(args)
        if args.command in ("synth", "optimize"):
            if not 0 <= args.max_length <= 16:
                raise ValueError("max-length must be in 0..16")
            if any(getattr(args, name) < 0 for name in ("max_candidates", "timeout", "max_matches", "max_proofs")):
                raise ValueError("search limits must be nonnegative")
            if not math.isfinite(args.timeout) or not math.isfinite(args.oracle_timeout) or args.oracle_timeout <= 0:
                raise ValueError("timeouts must be finite, oracle timeout must be positive")
            if not 1 <= args.benchmark_runs <= 31 or args.benchmark_iterations < 1 or not 1 <= args.oracle_repeats <= 4096:
                raise ValueError("invalid benchmark limits")
            return run_search(args)
        if args.command == "prove":
            if not 1 <= args.max_depth <= 8 or args.max_attempts < 0 or not math.isfinite(args.timeout) or args.timeout < 0:
                raise ValueError("invalid proof search limits")
            return run_prove(args)
        if args.command in ("synth-loop", "optimize-loop", "search-lean"):
            if any(not 0 <= getattr(args, name) <= MASK for name in ("max_candidates", "max_matches", "max_proofs")):
                raise ValueError("candidate, match and proof limits must be nonnegative uint64 values")
            if not math.isfinite(args.timeout) or not 0 <= args.timeout <= MASK / 1000:
                raise ValueError("invalid search timeout")
            if not 1 <= args.benchmark_runs <= 31 or not 1 <= args.benchmark_iterations < (1 << 63):
                raise ValueError("invalid benchmark limits")
            if args.command == "search-lean":
                if not 0 <= args.max_size <= 10000:
                    raise ValueError("max-size must be in 0..10000")
                from .generic_cli import run
            else:
                if not 0 <= args.max_length <= 16:
                    raise ValueError("max-length must be in 0..16")
                from .loop_cli import run
            return run(args)
        return run_verify(args)
    except (ValueError, OSError, subprocess.SubprocessError, KeyError, TypeError) as error:
        print(json.dumps({"status": "error", "error": str(error)}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
