"""Search an unknown primitive, then certify its real calculus meaning."""

import hashlib
import json
from pathlib import Path
import tempfile

from .calculus import (candidate_terms, derivative_terms, parse_problem,
                       prepare_system, pretty_expression, pretty_result,
                       validate_numerator_bound)
from .calculus_proof import certificate_source, THEOREMS
from .calculus_search import (decode_rank, search_linear, validate_system,
                              validate_search_evidence)
from .inputs import read_json
from .lean_environment import describe_project
from .proof import ROOT, check_certificate

BASE_FILES = ("problem.json", "system.json", "candidates.json")
PROOF_FILES = ("Certificate.lean", "proof.log", "solution.txt")
SOURCE_FILES = ("algosynth/calculus.py", "algosynth/calculus_proof.py",
                "algosynth/calculus_search.py", "algosynth/calculus_cli.py",
                "algosynth/proof.py", "algosynth/lean_environment.py",
                "AlgSynth/Audit.lean", "native/linear_search.h",
                "native/linear_search.c", "native/linear_search.cu", "lean-toolchain")


def _digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def source_identity():
    return {name: _digest(ROOT / name) for name in SOURCE_FILES}


def _write_json(path, value):
    Path(path).write_text(json.dumps(value, indent=2, allow_nan=False) + "\n")


def _write_report(directory, report):
    from .cli import write_report
    files = BASE_FILES + (PROOF_FILES if report["status"] == "proved" else ())
    write_report(directory, report, files)


def _load(directory, report):
    if report.get("mode") != "solve-calculus" or report.get("source_sha256") != source_identity():
        raise ValueError("calculus report mode or source identity differs")
    expected_files = set(BASE_FILES + (PROOF_FILES if report.get("status") == "proved" else ()))
    if not isinstance(report.get("files"), dict) or set(report["files"]) != expected_files:
        raise ValueError("calculus artifact manifest has missing or unexpected files")
    for name, digest in report["files"].items():
        if _digest(directory / name) != digest:
            raise ValueError("calculus artifact changed: " + name)
    problem = parse_problem(read_json(directory / "problem.json"))
    config = report["search_configuration"]
    if set(config) != {"max_degree", "denominator", "numerator_bound", "max_candidates", "max_matches", "timeout_seconds"}:
        raise ValueError("calculus search configuration has missing or unexpected fields")
    system = prepare_system(problem, config["max_degree"], config["denominator"])
    validate_numerator_bound(system, config["numerator_bound"])
    validate_system(system.matrix, system.target, config["numerator_bound"], len(system.basis))
    if read_json(directory / "system.json") != system.to_json():
        raise ValueError("recorded derivative matrix differs from the input problem")
    candidates = read_json(directory / "candidates.json")
    terminal = report.get("search")
    if not isinstance(terminal, dict):
        raise ValueError("calculus report has no search evidence")
    space_size = validate_search_evidence(
        candidates, terminal, columns=len(system.basis), bound=config["numerator_bound"],
        max_candidates=config["max_candidates"], max_matches=config["max_matches"],
        timeout=config["timeout_seconds"], backend=terminal.get("backend"))
    if (type(report.get("candidate_count")) is not int or report["candidate_count"] != len(candidates)
            or type(terminal.get("space_size")) is not int or terminal["space_size"] != space_size
            or terminal.get("backend_info", {}).get("selected") != terminal["backend"]
            or terminal.get("arithmetic") != "signed_int64_with_validated_bounds"):
        raise ValueError("calculus report summary differs from the validated search evidence")
    previous = 0
    for candidate in candidates:
        if not isinstance(candidate, dict) or set(candidate) != {"rank", "numerators"}:
            raise ValueError("invalid calculus candidate record")
        rank = candidate["rank"]
        if type(rank) is not int or not previous < rank <= config["max_candidates"]:
            raise ValueError("candidate rank violates the recorded order or budget")
        if candidate["numerators"] != decode_rank(rank, len(system.basis), config["numerator_bound"]):
            raise ValueError("candidate coefficients differ from their enumeration rank")
        terms = candidate_terms(system, candidate["numerators"], config["denominator"])
        if derivative_terms(terms) != problem.integrand:
            raise ValueError("candidate does not satisfy the input's exact derivative identity")
        previous = rank
    return problem, system, candidates


def _solution(problem, system, candidate):
    terms = candidate_terms(system, candidate["numerators"], system.denominator)
    return {"rank": candidate["rank"], "numerators": candidate["numerators"],
            "denominator": system.denominator, "primitive": pretty_expression(terms),
            "answer": pretty_result(problem, terms),
            "input_expression": pretty_expression(problem.integrand),
            "kind": problem.kind}


def _solution_text(problem, solution):
    text = (f"Input: {solution['input_expression']}\n"
            f"Problem: {problem.kind}\n"
            f"Searched primitive: {solution['primitive']}\n"
            f"Answer: {solution['answer']}\n"
            f"Candidate rank: {solution['rank']}\n"
            "Method: enumerate bounded rational coefficient vectors; check their exact derivative coefficients; "
            "prove the derivative for every real input in Lean.\n")
    if problem.kind == "definite-integral":
        text += f"Interval: [{problem.lower}, {problem.upper}]\nApply the fundamental theorem of calculus and evaluate both endpoints exactly.\n"
    return text + "Lean accepted both audited theorems. Search completeness is limited to the recorded finite basis and budget.\n"


def _certify(directory, report, lean_project, max_proofs, proof_timeout):
    environment = describe_project(lean_project, require_mathlib=True)
    problem, system, candidates = _load(directory, report)
    report["lean_environment"] = environment
    report["proof_attempts"] = []
    for candidate in candidates[:max_proofs]:
        source = certificate_source(problem, system, candidate["numerators"], system.denominator)
        with tempfile.TemporaryDirectory(prefix=".proof-", dir=directory) as temporary:
            proof = check_certificate(source, Path(temporary) / "Certificate.lean", proof_timeout, lean_project)
        attempt = {"rank": candidate["rank"], "verified": proof["verified"], "reason": proof.get("reason")}
        if not proof["verified"]:
            attempt["diagnostic"] = proof["log"][-4000:]
        report["proof_attempts"].append(attempt)
        if proof["verified"]:
            solution = _solution(problem, system, candidate)
            (directory / "Certificate.lean").write_text(source)
            (directory / "proof.log").write_text(proof["log"])
            (directory / "solution.txt").write_text(_solution_text(problem, solution))
            report.update(status="proved", solution=solution,
                          proof={**{key: value for key, value in proof.items() if key != "log"},
                                 "scope": "real_antiderivative_for_all_inputs_and_exact_integral" if problem.kind == "definite-integral" else "real_antiderivative_for_all_inputs",
                                 "theorems": list(THEOREMS)})
            report.pop("reason", None)
            _write_report(directory, report)
            return 0
    report["status"] = "candidate_unverified" if candidates else "unknown"
    report["reason"] = "proof_budget_or_tactics_exhausted" if candidates else "no_candidate_in_completed_search"
    _write_report(directory, report)
    return 1


def run(args):
    from .cli import new_output
    problem = parse_problem(read_json(args.input))
    system = prepare_system(problem, args.max_degree, args.denominator)
    validate_numerator_bound(system, args.numerator_bound)
    if not args.search_only:
        describe_project(args.lean_project, require_mathlib=True)
    directory = new_output(args.out)
    _write_json(directory / "problem.json", problem.to_json())
    _write_json(directory / "system.json", system.to_json())
    candidates, search = search_linear(system.matrix, system.target, args.numerator_bound,
                                       columns=len(system.basis), max_candidates=args.max_candidates,
                                       timeout=args.timeout, max_matches=args.max_matches, backend=args.backend)
    _write_json(directory / "candidates.json", candidates)
    report = {"mode": "solve-calculus", "status": "candidate_unverified" if candidates else "unknown",
              "source_sha256": source_identity(), "search": search,
              "search_configuration": {"max_degree": args.max_degree, "denominator": args.denominator,
                                       "numerator_bound": args.numerator_bound, "max_candidates": args.max_candidates,
                                       "max_matches": args.max_matches, "timeout_seconds": args.timeout},
              "candidate_count": len(candidates), "proof_attempts": [],
              "search_method": "exhaustive_integer_coefficient_enumeration_without_solving_the_system_first",
              "search_scope": "finite_polynomial_exponential_sine_cosine_basis_with_fixed_denominator",
              "input_contains_solution": False,
              "unknown_means": "no certified solution found within these bounds; not a proof of impossibility"}
    _write_report(directory, report)
    if args.search_only or not candidates:
        return 0 if candidates and args.search_only else 1
    return _certify(directory, report, args.lean_project, args.max_proofs, args.proof_timeout)


def certify(args):
    directory = Path(args.directory).resolve()
    report = read_json(directory / "report.json")
    if report.get("status") not in ("candidate_unverified", "proved"):
        raise ValueError("no searched calculus candidate is available to certify")
    return _certify(directory, report, args.lean_project, args.max_proofs, args.proof_timeout)


def verify(directory, report, proof_timeout, lean_project):
    environment = describe_project(lean_project, require_mathlib=True)
    if report.get("lean_environment") != environment:
        raise ValueError("Mathlib proof environment differs from the recorded environment")
    problem, system, candidates = _load(directory, report)
    solution = report.get("solution")
    candidate = next((row for row in candidates if row["rank"] == (solution or {}).get("rank")), None)
    if candidate is None or solution != _solution(problem, system, candidate):
        raise ValueError("reported calculus answer differs from the searched candidate")
    if (directory / "solution.txt").read_text() != _solution_text(problem, solution):
        raise ValueError("readable calculus solution differs from the certified candidate")
    expected = certificate_source(problem, system, candidate["numerators"], system.denominator)
    if (directory / "Certificate.lean").read_text() != expected:
        raise ValueError("calculus certificate is not bound to the saved input and candidate")
    with tempfile.TemporaryDirectory(prefix="algosynth-calculus-verify-") as temporary:
        proof = check_certificate(expected, Path(temporary) / "Certificate.lean", proof_timeout, lean_project)
    if not proof["verified"]:
        raise ValueError("Lean rejected the calculus certificate:\n" + proof["log"])
    scope = "real_antiderivative_for_all_inputs_and_exact_integral" if problem.kind == "definite-integral" else "real_antiderivative_for_all_inputs"
    expected_proof = {**{key: value for key, value in proof.items() if key != "log"},
                      "scope": scope, "theorems": list(THEOREMS)}
    if report.get("proof") != expected_proof:
        raise ValueError("reported calculus proof scope, axioms or trust differs from Lean")
    print(json.dumps({"status": "verified", "mode": "solve-calculus", "solution": solution,
                      "proof": expected_proof, "search_reexecuted": False,
                      "search_provenance": "recorded_trace; verification_rechecks_mathematical_correctness"}, indent=2))
    return 0
