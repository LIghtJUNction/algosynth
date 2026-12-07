"""Bounded rational-coefficient search for elementary antiderivatives.

CUDA screens coefficient candidates; Fraction checks each surviving constraint.
The final checker differentiates the assembled expression independently with
SymPy. No integration or equation-solving routine supplies a candidate.
"""

import ast
from fractions import Fraction
import hashlib
import itertools
import json
import math
from pathlib import Path
import subprocess
import time

from . import __version__
from .backend import ROOT, build_cuda, select_backend
from .process import run as run_process


PROTOCOL = "algosynth.math.v1"
BATCH_SIZE = 4096
TRUST = "sympy_differentiation_and_exact_rational_polynomial_arithmetic"
REFERENCES = [
    "https://docs.sympy.org/latest/tutorials/intro-tutorial/calculus.html#derivatives",
    "https://docs.sympy.org/latest/modules/polys/reference.html",
    "https://docs.sympy.org/latest/modules/parsing.html",
]


class UnsupportedProblem(ValueError):
    pass


def _sympy():
    try:
        import sympy
    except ImportError as error:
        raise ValueError("solve-math requires SymPy; install it in the Python environment") from error
    return sympy


def parse_expression(text, variable="x"):
    """Construct expressions from a small AST, without eval/parse_expr."""
    sp = _sympy()
    if not isinstance(variable, str) or not variable.isidentifier() or variable in {"exp", "E", "C"}:
        raise ValueError("variable must be an identifier other than exp, E or C")
    if not isinstance(text, str) or not text.strip() or len(text) > 4096:
        raise ValueError("expected a nonempty mathematical expression of at most 4096 characters")
    source = text.strip().replace("^", "**")
    try:
        tree = ast.parse(source, mode="eval")
    except (SyntaxError, RecursionError) as error:
        raise ValueError("invalid expression; use explicit multiplication and exp(...)") from error
    if sum(1 for _ in ast.walk(tree)) > 256:
        raise ValueError("expression exceeds the 256-node input limit")
    symbol = sp.Symbol(variable, real=True)

    def visit(node):
        if isinstance(node, ast.Constant) and type(node.value) in (int, float):
            token = ast.get_source_segment(source, node)
            try:
                value = sp.Rational(token)
            except (ValueError, TypeError) as error:
                raise ValueError("numeric literals must be finite rational numbers") from error
            if max(abs(int(value.p)).bit_length(), int(value.q).bit_length()) > 256:
                raise ValueError("numeric literal exceeds the 256-bit input limit")
            return value, 0
        if isinstance(node, ast.Name) and node.id == variable:
            return symbol, 1
        if isinstance(node, ast.Name) and node.id == "E":
            return sp.E, 0
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
            value, degree = visit(node.operand)
            return (-value if isinstance(node.op, ast.USub) else value), degree
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "exp":
            if len(node.args) != 1 or node.keywords:
                raise ValueError("exp requires exactly one positional argument")
            argument, degree = visit(node.args[0])
            if degree > 1 or argument.has(sp.exp):
                raise UnsupportedProblem("supported exponent arguments are affine rational expressions a*x+b")
            try:
                sp.Poly(argument, symbol, domain=sp.QQ)
            except sp.PolynomialError as error:
                raise UnsupportedProblem("the exponential argument must be an affine polynomial") from error
            return sp.exp(argument), 0
        if isinstance(node, ast.BinOp):
            left, left_degree = visit(node.left)
            right, right_degree = visit(node.right)
            if isinstance(node.op, (ast.Add, ast.Sub)):
                value = left + right if isinstance(node.op, ast.Add) else left - right
                degree = max(left_degree, right_degree)
            elif isinstance(node.op, ast.Mult):
                degree = left_degree + right_degree
                value = left * right
            elif isinstance(node.op, ast.Div):
                if right.is_Rational is not True or right == 0:
                    raise UnsupportedProblem("this grammar supports division by nonzero rational constants")
                degree, value = left_degree, left / right
            elif isinstance(node.op, ast.Pow):
                if right.is_Integer is not True or not 0 <= right <= 32:
                    raise UnsupportedProblem("supported powers are integers in 0..32")
                degree = left_degree * int(right)
                if degree > 32:
                    raise UnsupportedProblem("polynomial input degree exceeds 32")
                value = left ** right
            else:
                raise ValueError("allowed operators are +, -, *, / and **")
            if degree > 32:
                raise UnsupportedProblem("polynomial input degree exceeds 32")
            if value.is_Rational and max(abs(int(value.p)).bit_length(), int(value.q).bit_length()) > 4096:
                raise ValueError("rational arithmetic exceeds the input size limit")
            return value, degree
        raise ValueError("only rational literals, the variable, arithmetic and exp(...) are accepted")

    expression, _ = visit(tree.body)
    return expression, symbol


def describe_problem(expression, variable="x"):
    sp = _sympy()
    integrand, symbol = parse_expression(expression, variable)
    integrand = sp.powsimp(integrand, combine="exp")
    exponentials = list(integrand.atoms(sp.exp))
    if not exponentials and integrand.has(sp.E):
        exponentials = [sp.E]
    if len(exponentials) > 1:
        raise UnsupportedProblem("supported input is one rational polynomial times one affine exponential")
    factor = exponentials[0] if exponentials else sp.Integer(1)
    try:
        polynomial = sp.Poly(sp.cancel(integrand / factor), symbol, domain=sp.QQ)
        affine = sp.Poly(sp.Integer(1) if factor == sp.E else factor.args[0], symbol, domain=sp.QQ) if exponentials else None
    except (sp.PolynomialError, sp.polys.polyerrors.CoercionFailed) as error:
        raise UnsupportedProblem("supported input is a rational polynomial, optionally times exp(a*x+b)") from error
    if affine is not None and affine.degree() > 1:
        raise UnsupportedProblem("the exponential argument must be affine")
    rate = Fraction(affine.nth(1)) if affine is not None else Fraction(0)
    degree = max(0, int(polynomial.degree())) if not polynomial.is_zero else 0
    if degree > 32:
        raise UnsupportedProblem("polynomial input degree exceeds 32")
    # A constant exponential factor can be kept outside a polynomial primitive.
    kind = "polynomial_exponential" if rate else "polynomial"
    answer_degree = degree if rate else degree + 1
    return {"integrand": integrand, "symbol": symbol, "factor": factor,
            "polynomial": polynomial, "rate": rate, "kind": kind,
            "degree": degree, "answer_degree": answer_degree,
            "coefficients": [Fraction(polynomial.nth(i)) for i in range(degree + 1)]}


def rational_candidates(max_numerator, max_denominator):
    """Canonical order: zero, then denominator, absolute numerator, positive/negative."""
    yield (0, 1)
    for denominator in range(1, max_denominator + 1):
        for numerator in range(1, max_numerator + 1):
            if math.gcd(numerator, denominator) == 1:
                yield (numerator, denominator)
                yield (-numerator, denominator)


def _numeric_matches(rows, multiplier, target):
    matches = []
    scale, expected = float(multiplier), float(target)
    for index, (numerator, denominator) in enumerate(rows):
        actual = scale * (numerator / denominator)
        if math.isfinite(actual) and abs(actual - expected) <= 1e-10 * max(1.0, abs(actual), abs(expected)):
            matches.append(index)
    return matches


def _cuda_matches(binary, rows, multiplier, target, timeout):
    payload = f"{len(rows)} {float(multiplier):.17g} {float(target):.17g}\n"
    payload += "".join(f"{numerator} {denominator}\n" for numerator, denominator in rows)
    completed = run_process([str(binary)], input=payload, text=True, capture_output=True,
                            timeout=timeout, check=False)
    if completed.returncode:
        raise ValueError("CUDA coefficient screening failed: " + (completed.stderr or completed.stdout)[-2000:])
    try:
        result = json.loads(completed.stdout)
        indices = result["matches"]
        if (result.get("screened") != len(rows) or not isinstance(indices, list) or
                indices != sorted(set(indices)) or any(type(i) is not int or not 0 <= i < len(rows) for i in indices)):
            raise ValueError("invalid candidate indices")
    except (ValueError, KeyError, TypeError) as error:
        raise ValueError("CUDA coefficient screener returned invalid output") from error
    return indices


def _assemble(problem, coefficients):
    sp = _sympy()
    polynomial = sum(sp.Rational(value.numerator, value.denominator) * problem["symbol"] ** i
                     for i, value in enumerate(coefficients))
    return polynomial * problem["factor"]


def check_antiderivative(expression, candidate, variable="x"):
    """Independent differentiation and exact normalization, not sample matching."""
    sp = _sympy()
    problem = describe_problem(expression, variable)
    result, symbol = parse_expression(candidate, variable)
    derivative = sp.diff(result, symbol)
    residual = sp.cancel(sp.expand((derivative - problem["integrand"]) / problem["factor"]))
    try:
        verified = bool(sp.Poly(residual, symbol, domain=sp.QQ).is_zero)
    except (sp.PolynomialError, sp.polys.polyerrors.CoercionFailed):
        verified = False
    return {"verified": verified, "method": "differentiate_and_normalize_exactly",
            "derivative": str(derivative), "normalized_residual": str(residual),
            "scope": "all_real_inputs", "domain": f"{variable} in R",
            "trust": TRUST, "sympy_version": sp.__version__, "lean_checked": False}


def _limits(max_degree, max_numerator, max_denominator, max_candidates, timeout):
    if type(max_degree) is not int or not 0 <= max_degree <= 32:
        raise ValueError("max-degree must be an integer in 0..32")
    for name, value in (("max-numerator", max_numerator), ("max-denominator", max_denominator)):
        if type(value) is not int or not 1 <= value <= 4096:
            raise ValueError(f"{name} must be an integer in 1..4096")
    if type(max_candidates) is not int or not 0 <= max_candidates <= 1000000000:
        raise ValueError("max-candidates must be an integer in 0..1000000000")
    if not math.isfinite(timeout) or timeout < 0:
        raise ValueError("timeout must be finite and nonnegative")


def solve(expression, *, variable="x", backend="auto", max_degree=12,
          max_numerator=128, max_denominator=128, max_candidates=1000000, timeout=30):
    """Return a JSON-compatible report, candidate and replayable search trace."""
    _limits(max_degree, max_numerator, max_denominator, max_candidates, timeout)
    setup_started = time.monotonic()
    problem = describe_problem(expression, variable)
    report = {"protocol": PROTOCOL, "mode": "solve-math", "status": "no_verified_candidate",
              "problem": {"integrand": str(problem["integrand"]), "variable": variable,
                          "kind": problem["kind"], "domain": f"{variable} in R"},
              "grammar": {"template": "Q(x)*exp(a*x+b)" if problem["rate"] else "Q(x)*constant_factor",
                          "max_degree": max_degree, "max_numerator": max_numerator,
                          "max_denominator": max_denominator,
                          "coefficient_order": "zero; increasing denominator; increasing absolute numerator; positive then negative",
                          "pruning": "highest remaining derivative coefficient, checked with exact Fractions"},
              "budgets": {"max_coefficient_candidates": max_candidates, "search_seconds": timeout,
                          "setup_excluded": "SymPy parsing, CUDA probe and compilation"},
              "search": {"coefficient_candidates_screened": 0, "exact_constraint_checks": 0,
                         "coefficients_selected": 0, "full_expressions_checked": 0,
                         "reason": "degree_limit"}, "references": REFERENCES}
    if problem["answer_degree"] > max_degree:
        report["setup_seconds"] = time.monotonic() - setup_started
        return report, None, []
    selected = select_backend(backend)
    report["backend"] = selected
    binary = (build_cuda(ROOT / "native/math_search.cu", ROOT / "build/math-search-cuda")
              if selected["selected"] == "cuda" else None)
    report["setup_seconds"] = time.monotonic() - setup_started
    started = time.monotonic()
    deadline = started + timeout
    stats = report["search"]
    trace = []
    coefficients = [Fraction(0) for _ in range(problem["answer_degree"] + 1)]
    equations = range(problem["degree"], -1, -1)
    for power in equations:
        if problem["rate"]:
            multiplier = problem["rate"]
            higher = coefficients[power + 1] if power + 1 < len(coefficients) else Fraction(0)
            target = problem["coefficients"][power] - (power + 1) * higher
            coefficient_index = power
        else:
            multiplier = Fraction(power + 1)
            target = problem["coefficients"][power]
            coefficient_index = power + 1
        try:
            screening_values = [(value, float(value)) for value in (multiplier, target)]
        except (OverflowError, ValueError) as error:
            raise ValueError("coefficient magnitude exceeds floating-point screening range") from error
        if any(not math.isfinite(converted) or (exact != 0 and converted == 0)
               for exact, converted in screening_values):
            raise ValueError("coefficient magnitude exceeds floating-point screening range")
        enumerator = rational_candidates(max_numerator, max_denominator)
        offset, found = 0, False
        while True:
            remaining = max_candidates - stats["coefficient_candidates_screened"]
            if time.monotonic() >= deadline:
                stats["reason"] = "timeout"
                break
            if remaining <= 0:
                stats["reason"] = "candidate_limit"
                break
            rows = list(itertools.islice(enumerator, min(BATCH_SIZE, remaining)))
            if not rows:
                stats["reason"] = "coefficient_space_exhausted"
                break
            if time.monotonic() >= deadline:
                stats["reason"] = "timeout"
                break
            record = {"coefficient_index": coefficient_index, "multiplier": str(multiplier),
                      "target": str(target), "offset": offset, "screened": len(rows),
                      "numeric_survivors": [], "exact_match": None}
            try:
                matches = (_cuda_matches(binary, rows, multiplier, target, deadline - time.monotonic())
                           if binary else _numeric_matches(rows, multiplier, target))
            except subprocess.TimeoutExpired:
                stats["reason"] = "timeout"
                record["screened"] = None
                record["reason"] = "screening_interrupted"
                trace.append(record)
                break
            stats["coefficient_candidates_screened"] += len(rows)
            record["numeric_survivors"] = matches
            for index in matches:
                numerator, denominator = rows[index]
                candidate = Fraction(numerator, denominator)
                stats["exact_constraint_checks"] += 1
                if multiplier * candidate == target:
                    coefficients[coefficient_index] = candidate
                    record["exact_match"] = {"rank": offset + index, "value": [numerator, denominator]}
                    stats["coefficients_selected"] += 1
                    found = True
                    break
            trace.append(record)
            offset += len(rows)
            if found:
                break
        if not found:
            stats["elapsed_seconds"] = time.monotonic() - started
            report["partial_coefficients"] = [[value.numerator, value.denominator] for value in coefficients]
            return report, None, trace
    result = _assemble(problem, coefficients)
    stats["full_expressions_checked"] = 1
    checked = check_antiderivative(expression, str(result), variable)
    report["proof"] = checked
    stats["reason"] = "verified" if checked["verified"] else "verification_failed"
    stats["elapsed_seconds"] = time.monotonic() - started
    if not checked["verified"]:
        return report, None, trace
    report["status"] = "verified_candidate"
    report["antiderivative"] = str(result) + " + C"
    candidate = {"protocol": PROTOCOL, "expression": str(result), "constant": "C",
                 "coefficients": [[value.numerator, value.denominator] for value in coefficients]}
    report["steps"] = [
        f"Write the input as P({variable}) times {problem['factor']}, with P = {problem['polynomial'].as_expr()}.",
        (f"Search Q of degree at most {max_degree}; the derivative constraint is Q' + ({problem['rate']})*Q = P."
         if problem["rate"] else f"Search Q of degree at most {max_degree}; the derivative constraint is Q' = P."),
        f"Enumerate reduced rational coefficients with |numerator| <= {max_numerator} and denominator <= {max_denominator}.",
        "Match derivative coefficients from highest degree down; retain a screened candidate only after exact rational checking.",
        f"Assemble F = {result}; independently differentiate and normalize (F' - f)/{problem['factor']} to zero.",
        f"The antiderivatives on R are F + C, with arbitrary real C.",
    ]
    return report, candidate, trace


def _digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _solution_text(expression, variable, report):
    text = f"Integral: {expression.strip()} d{variable}\nResult: {report['antiderivative']}\n\n"
    text += "\n".join(f"{i}. {step}" for i, step in enumerate(report["steps"], 1))
    return text + "\n\nVerification: exact symbolic differentiation with SymPy; Lean checking was not performed.\n"


def run(args):
    from .cli import new_output
    variable = getattr(args, "variable", "x")
    expression = Path(args.input).read_text(encoding="utf-8") if getattr(args, "file", False) else args.input
    options = {key: getattr(args, key, default) for key, default in (
        ("backend", "auto"), ("max_degree", 12), ("max_numerator", 128),
        ("max_denominator", 128), ("max_candidates", 1000000), ("timeout", 30))}
    _limits(options["max_degree"], options["max_numerator"], options["max_denominator"],
            options["max_candidates"], options["timeout"])
    directory = new_output(args.out)
    problem = {"protocol": PROTOCOL, "integrand": expression.strip(), "variable": variable,
               "options": options}
    (directory / "problem.json").write_text(json.dumps(problem, indent=2) + "\n")
    try:
        report, candidate, trace = solve(expression, variable=variable, **options)
        status = 0 if candidate else 1
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        report = {"protocol": PROTOCOL, "mode": "solve-math", "status": "unsupported_problem" if isinstance(error, UnsupportedProblem) else "error",
                  "error": str(error), "references": REFERENCES}
        candidate, trace, status = None, [], 2
    (directory / "search.jsonl").write_text("".join(json.dumps(row) + "\n" for row in trace))
    files = ["problem.json", "search.jsonl"]
    if candidate:
        (directory / "candidate.json").write_text(json.dumps(candidate, indent=2) + "\n")
        (directory / "solution.txt").write_text(_solution_text(expression, variable, report))
        files += ["candidate.json", "solution.txt"]
    report["version"] = __version__
    report["files"] = {name: _digest(directory / name) for name in files}
    (directory / "report.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))
    return status


def verify(directory, report, timeout=30):
    """Recheck artifacts and replay deterministic search on the CPU."""
    directory = Path(directory)
    required = {"problem.json", "candidate.json", "search.jsonl", "solution.txt"}
    if report.get("protocol") != PROTOCOL or report.get("mode") != "solve-math" or report.get("status") != "verified_candidate":
        raise ValueError("this report has no verified math candidate")
    if not isinstance(report.get("files"), dict) or set(report["files"]) != required:
        raise ValueError("math artifact manifest differs from the required files")
    for name in required:
        if _digest(directory / name) != report["files"][name]:
            raise ValueError(f"artifact changed: {name}")
    problem = json.loads((directory / "problem.json").read_text())
    candidate = json.loads((directory / "candidate.json").read_text())
    if problem.get("protocol") != PROTOCOL or candidate.get("protocol") != PROTOCOL:
        raise ValueError("unsupported math artifact protocol")
    if (set(candidate) != {"protocol", "expression", "constant", "coefficients"} or candidate["constant"] != "C" or
            not isinstance(candidate["coefficients"], list) or
            any(not isinstance(pair, list) or len(pair) != 2 or any(type(value) is not int for value in pair)
                or pair[1] <= 0 or math.gcd(pair[0], pair[1]) != 1 for pair in candidate["coefficients"])):
        raise ValueError("invalid rational coefficient artifact")
    checked = check_antiderivative(problem["integrand"], candidate["expression"], problem["variable"])
    if not checked["verified"] or any(report.get("proof", {}).get(key) != checked[key] for key in ("verified", "scope", "domain", "trust", "lean_checked")):
        raise ValueError("independent derivative check disagrees with the reported math result")
    options = dict(problem["options"])
    options.update(backend="cpu", timeout=timeout)
    replay, replay_candidate, replay_trace = solve(problem["integrand"], variable=problem["variable"], **options)
    if replay_candidate != candidate or replay.get("antiderivative") != report.get("antiderivative"):
        raise ValueError("recorded math candidate does not reproduce under the recorded search grammar")
    if any(report.get(key) != replay.get(key) for key in ("problem", "grammar", "steps")):
        raise ValueError("reported math problem, search grammar or derivation differs from replay")
    if (directory / "solution.txt").read_text() != _solution_text(problem["integrand"], problem["variable"], replay):
        raise ValueError("readable math solution differs from the verified derivation")
    recorded_trace = [json.loads(line) for line in (directory / "search.jsonl").read_text().splitlines() if line]
    # Numerical survivors can differ at tolerance boundaries; exact selections,
    # candidate ranges and constraints must reproduce across CPU and GPU.
    stable_fields = ("coefficient_index", "multiplier", "target", "offset", "screened", "exact_match")
    if ([{key: row[key] for key in stable_fields} for row in recorded_trace] !=
            [{key: row[key] for key in stable_fields} for row in replay_trace]):
        raise ValueError("recorded coefficient search trace does not reproduce")
    for key in ("coefficient_candidates_screened", "coefficients_selected", "full_expressions_checked", "reason"):
        if report.get("search", {}).get(key) != replay["search"][key]:
            raise ValueError("reported math search counts differ from replay")
    print(json.dumps({"status": "verified", "mode": "solve-math", "directory": str(directory),
                      "proof": checked, "search_replayed": True, "replay_backend": "cpu"}, indent=2))
    return 0
