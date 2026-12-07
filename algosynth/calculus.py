"""Exact, bounded expression families for calculus solution search.

The family is closed under differentiation.  Constructing its derivative matrix
does not solve the matrix: the native searcher still enumerates the unknown
primitive coefficients.
"""

from dataclasses import dataclass
from fractions import Fraction
from functools import reduce
from math import gcd, lcm
import re


I64_MAX = (1 << 63) - 1
MAX_COLUMNS = 12
MAX_ROWS = 64
_TRIG_ORDER = {"none": 0, "sin": 1, "cos": 2}
_TERM_KEYS = {"coefficient", "power", "exp", "trig", "frequency"}
_RATIONAL = re.compile(r"[+-]?\d+(?:/[1-9]\d*)?\Z")


def rational_text(value):
    value = Fraction(value)
    if value.denominator == 1:
        return str(value.numerator)
    return f"{value.numerator}/{value.denominator}"


def _rational(value, field):
    if type(value) is int:
        result = Fraction(value)
    elif isinstance(value, str) and len(value) <= 128 and _RATIONAL.fullmatch(value):
        result = Fraction(value)
    else:
        raise ValueError(f"{field} must be an integer or exact rational string")
    if abs(result.numerator) > I64_MAX or result.denominator > I64_MAX:
        raise ValueError(f"{field} exceeds the signed 64-bit rational input limit")
    return result


def _integer(value, low, high, field):
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"{field} must be an integer in {low}..{high}")
    return value


@dataclass(frozen=True)
class Basis:
    power: int
    exp: int
    trig: str
    frequency: int

    def sort_key(self):
        return self.power, self.exp, _TRIG_ORDER[self.trig], self.frequency

    def to_json(self):
        return {"power": self.power, "exp": self.exp,
                "trig": self.trig, "frequency": self.frequency}


@dataclass(frozen=True)
class Term:
    coefficient: Fraction
    power: int
    exp: int
    trig: str
    frequency: int

    @property
    def basis(self):
        return Basis(self.power, self.exp, self.trig, self.frequency)

    def to_json(self):
        return {"coefficient": rational_text(self.coefficient), **self.basis.to_json()}


def normalize_terms(terms):
    collected = {}
    for term in terms:
        collected[term.basis] = collected.get(term.basis, Fraction(0)) + term.coefficient
    return tuple(Term(coefficient, basis.power, basis.exp, basis.trig, basis.frequency)
                 for basis, coefficient in sorted(collected.items(), key=lambda item: item[0].sort_key())
                 if coefficient)


@dataclass(frozen=True)
class Problem:
    kind: str
    integrand: tuple
    lower: Fraction | None = None
    upper: Fraction | None = None

    def to_json(self):
        result = {"kind": self.kind, "integrand": [term.to_json() for term in self.integrand]}
        if self.kind == "definite-integral":
            result.update(lower=rational_text(self.lower), upper=rational_text(self.upper))
        return result


def parse_problem(value):
    if not isinstance(value, dict) or value.get("kind") not in ("definite-integral", "antiderivative"):
        raise ValueError("calculus kind must be definite-integral or antiderivative")
    expected = {"kind", "integrand"}
    if value["kind"] == "definite-integral":
        expected |= {"lower", "upper"}
    if set(value) != expected:
        raise ValueError("calculus problem has missing or unexpected fields")
    raw = value["integrand"]
    if not isinstance(raw, list) or len(raw) > 64:
        raise ValueError("integrand must be a JSON array of at most 64 terms")
    terms = []
    for index, term in enumerate(raw):
        if not isinstance(term, dict) or set(term) != _TERM_KEYS:
            raise ValueError(f"integrand term {index} has missing or unexpected fields")
        power = _integer(term["power"], 0, 8, "power")
        exponential = _integer(term["exp"], -16, 16, "exp")
        trig = term["trig"]
        if not isinstance(trig, str) or trig not in _TRIG_ORDER:
            raise ValueError("trig must be none, sin or cos")
        frequency = _integer(term["frequency"], 0 if trig == "none" else 1,
                             0 if trig == "none" else 16, "frequency")
        terms.append(Term(_rational(term["coefficient"], "coefficient"),
                          power, exponential, trig, frequency))
    normalized = normalize_terms(terms)
    for item in normalized:
        if abs(item.coefficient.numerator) > I64_MAX or item.coefficient.denominator > I64_MAX:
            raise ValueError("combined integrand coefficient exceeds the signed 64-bit rational input limit")
    lower = _rational(value["lower"], "lower") if "lower" in value else None
    upper = _rational(value["upper"], "upper") if "upper" in value else None
    return Problem(value["kind"], normalized, lower, upper)


def derivative_basis(basis):
    terms = []
    if basis.power:
        terms.append(Term(Fraction(basis.power), basis.power - 1,
                          basis.exp, basis.trig, basis.frequency))
    if basis.exp:
        terms.append(Term(Fraction(basis.exp), basis.power,
                          basis.exp, basis.trig, basis.frequency))
    if basis.trig != "none":
        sign = 1 if basis.trig == "sin" else -1
        trig = "cos" if basis.trig == "sin" else "sin"
        terms.append(Term(Fraction(sign * basis.frequency), basis.power,
                          basis.exp, trig, basis.frequency))
    return normalize_terms(terms)


def derivative_terms(terms):
    return normalize_terms(Term(term.coefficient * derived.coefficient, derived.power,
                                derived.exp, derived.trig, derived.frequency)
                           for term in terms for derived in derivative_basis(term.basis))


@dataclass(frozen=True)
class System:
    problem: Problem
    basis: tuple
    rows: tuple
    matrix: tuple
    target: tuple
    denominator: int
    max_degree: int
    max_safe_numerator: int

    def to_json(self):
        return {"basis": [basis.to_json() for basis in self.basis],
                "rows": [basis.to_json() for basis in self.rows],
                "matrix": [list(row) for row in self.matrix], "target": list(self.target),
                "denominator": self.denominator, "max_degree": self.max_degree,
                "max_safe_numerator": self.max_safe_numerator}


def prepare_system(problem, max_degree=None, denominator=1):
    if not isinstance(problem, Problem):
        raise ValueError("prepare_system requires a parsed calculus problem")
    denominator = _integer(denominator, 1, I64_MAX, "denominator")
    if max_degree is not None:
        max_degree = _integer(max_degree, 0, 9, "max_degree")
    families = {}
    for term in problem.integrand:
        key = term.exp, term.frequency
        families[key] = max(families.get(key, 0), term.power)
    if not families:
        families[(0, 0)] = 0
    columns = set()
    for (exponential, frequency), power in families.items():
        degree = (power + int(exponential == 0 and frequency == 0)
                  if max_degree is None else max_degree)
        trigs = ("sin", "cos") if frequency else ("none",)
        for p in range(degree + 1):
            for trig in trigs:
                # Adding a constant does not change a derivative.  Its canonical
                # coefficient is zero and it is not a search dimension.
                if p == 0 and exponential == 0 and trig == "none":
                    continue
                columns.add(Basis(p, exponential, trig, frequency))
    basis = tuple(sorted(columns, key=Basis.sort_key))
    if not basis:
        raise ValueError("max_degree leaves no nonconstant candidate basis")
    if len(basis) > MAX_COLUMNS:
        raise ValueError(f"calculus search requires {len(basis)} columns; maximum is {MAX_COLUMNS}")
    derivatives = [{term.basis: term.coefficient for term in derivative_basis(column)} for column in basis]
    expected = {term.basis: term.coefficient for term in problem.integrand}
    row_set = set(expected)
    for derivative in derivatives:
        row_set.update(derivative)
    rows = tuple(sorted(row_set, key=Basis.sort_key))
    if len(rows) > MAX_ROWS:
        raise ValueError(f"calculus search requires {len(rows)} rows; maximum is {MAX_ROWS}")
    matrix, target = [], []
    maximum = I64_MAX
    for row in rows:
        coefficients = [derivative.get(row, Fraction(0)) for derivative in derivatives]
        rhs = denominator * expected.get(row, Fraction(0))
        multiplier = lcm(rhs.denominator, *(item.denominator for item in coefficients))
        integers = [int(item * multiplier) for item in coefficients]
        result = int(rhs * multiplier)
        common = reduce(gcd, (abs(item) for item in [*integers, result]), 0)
        if common > 1:
            integers = [item // common for item in integers]
            result //= common
        magnitude = sum(abs(item) for item in integers)
        if magnitude > I64_MAX or abs(result) > I64_MAX:
            raise ValueError("calculus integer matrix exceeds signed 64-bit range")
        if magnitude:
            maximum = min(maximum, (I64_MAX - abs(result)) // magnitude)
        matrix.append(tuple(integers))
        target.append(result)
    return System(problem, basis, rows, tuple(matrix), tuple(target), denominator,
                  max(column.power for column in basis), maximum)


def validate_numerator_bound(system, bound):
    _integer(bound, 0, I64_MAX, "numerator bound")
    if bound > system.max_safe_numerator:
        raise ValueError("numerator bound can overflow a signed 64-bit matrix evaluation")
    return bound


def candidate_terms(system, numerators, denominator):
    if type(denominator) is not int or denominator != system.denominator:
        raise ValueError("candidate denominator differs from the prepared system")
    if not isinstance(numerators, (list, tuple)) or len(numerators) != len(system.basis):
        raise ValueError("candidate must have one integer numerator per basis column")
    for numerator in numerators:
        if type(numerator) is not int:
            raise ValueError("candidate numerators must be integers")
        validate_numerator_bound(system, abs(numerator))
    return normalize_terms(Term(Fraction(numerator, denominator), basis.power,
                                basis.exp, basis.trig, basis.frequency)
                           for basis, numerator in zip(system.basis, numerators))


def _signed_sum(parts):
    if not parts:
        return "0"
    out = ""
    for coefficient, factors in parts:
        negative = coefficient < 0
        absolute = abs(coefficient)
        pieces = ([] if absolute == 1 and factors else [rational_text(absolute)]) + factors
        value = " * ".join(pieces)
        out += (("-" if negative else "") if not out else (" - " if negative else " + ")) + value
    return out


def _scaled_variable(value):
    if value == 1:
        return "x"
    if value == -1:
        return "-x"
    return f"{value}*x"


def pretty_expression(terms):
    parts = []
    for term in normalize_terms(terms):
        factors = []
        if term.power:
            factors.append("x" if term.power == 1 else f"x^{term.power}")
        if term.exp:
            factors.append(f"exp({_scaled_variable(term.exp)})")
        if term.trig != "none":
            factors.append(f"{term.trig}({_scaled_variable(term.frequency)})")
        parts.append((term.coefficient, factors))
    return _signed_sum(parts)


@dataclass(frozen=True)
class ValueTerm:
    coefficient: Fraction
    exp_argument: Fraction
    trig: str
    trig_argument: Fraction

    def to_json(self):
        return {"coefficient": rational_text(self.coefficient),
                "exp_argument": rational_text(self.exp_argument), "trig": self.trig,
                "trig_argument": rational_text(self.trig_argument)}


def result_terms(problem, terms):
    if problem.kind != "definite-integral":
        raise ValueError("exact endpoint values are only defined for definite integrals")
    collected = {}
    for point, sign in [(problem.upper, 1), (problem.lower, -1)]:
        for term in terms:
            coefficient = sign * term.coefficient * point ** term.power
            exponential = term.exp * point
            trig, argument = term.trig, term.frequency * point
            if trig == "sin" and argument == 0:
                continue
            if trig == "cos" and argument == 0:
                trig, argument = "none", Fraction(0)
            key = exponential, trig, argument
            collected[key] = collected.get(key, Fraction(0)) + coefficient
    return tuple(ValueTerm(coefficient, exponential, trig, argument)
                 for (exponential, trig, argument), coefficient in sorted(collected.items())
                 if coefficient)


def pretty_result(problem, terms):
    if problem.kind == "antiderivative":
        return pretty_expression(terms) + " + C"
    parts = []
    for term in result_terms(problem, terms):
        factors = []
        if term.exp_argument:
            factors.append(f"exp({rational_text(term.exp_argument)})")
        if term.trig != "none":
            factors.append(f"{term.trig}({rational_text(term.trig_argument)})")
        parts.append((term.coefficient, factors))
    return _signed_sum(parts)
