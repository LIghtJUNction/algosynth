import dataclasses
from fractions import Fraction
import json
import os
from pathlib import Path
import tempfile
import unittest

from algosynth.calculus import (I64_MAX, Term, candidate_terms, derivative_terms, parse_problem,
                               prepare_system, pretty_expression, pretty_result,
                               result_terms, validate_numerator_bound)
from algosynth.calculus_proof import certificate_source


ROOT = Path(__file__).resolve().parents[1]


def term(coefficient=1, power=0, exp=0, trig="none", frequency=0):
    return dict(coefficient=coefficient, power=power, exp=exp, trig=trig, frequency=frequency)


def problem(*terms, kind="antiderivative", lower=0, upper=1):
    value = {"kind": kind, "integrand": list(terms)}
    if kind == "definite-integral":
        value.update(lower=lower, upper=upper)
    return parse_problem(value)


def satisfies(system, numerators):
    return all(sum(a * n for a, n in zip(row, numerators)) == target
               for row, target in zip(system.matrix, system.target))


class CalculusModelTests(unittest.TestCase):
    def test_exact_normalization_and_immutable_problem(self):
        p = problem(term("1/2", 2), term("-3/6", 2), term("6/4", 1), term(0))
        self.assertEqual(p.to_json(), {"kind": "antiderivative", "integrand": [term("3/2", 1)]})
        self.assertEqual(parse_problem(p.to_json()), p)
        with self.assertRaises(dataclasses.FrozenInstanceError):
            p.kind = "definite-integral"

    def test_rejects_lossy_numbers_and_invalid_domains(self):
        for bad in [True, 0.5, "1.5", "1/0", "1e2", " 1", "NaN", I64_MAX + 1]:
            with self.subTest(value=bad), self.assertRaises(ValueError):
                problem(term(bad))
        for updates in [dict(power=True), dict(power=9), dict(exp=-17), dict(exp=1.5),
                        dict(trig="tan"), dict(frequency=1), dict(trig="sin", frequency=0),
                        dict(trig="cos", frequency=17), dict(answer=1)]:
            with self.subTest(updates=updates), self.assertRaises(ValueError):
                problem({**term(), **updates})

    def test_strict_top_level_and_bounds(self):
        for value in [dict(kind="antiderivative", integrand=[], lower=0, upper=1),
                      dict(kind="definite-integral", integrand=[], lower=0),
                      dict(kind="antiderivative", integrand=[], answer=0),
                      dict(kind="limit", integrand=[]),
                      dict(kind="antiderivative", integrand=[term()] * 65)]:
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse_problem(value)
        with self.assertRaises(ValueError):
            problem(term(), kind="definite-integral", lower=False)
        with self.assertRaises(ValueError):
            problem(term(I64_MAX), term(1))

    def test_x_exp_search_matrix_finds_by_parts_primitive(self):
        p = problem(term(power=1, exp=1), kind="definite-integral")
        system = prepare_system(p, None, 1)
        self.assertEqual(system.matrix, ((1, 1), (0, 1)))
        self.assertEqual(system.target, (0, 1))
        self.assertTrue(satisfies(system, [-1, 1]))
        self.assertFalse(satisfies(system, [0, 1]))
        candidate = candidate_terms(system, [-1, 1], 1)
        self.assertEqual(derivative_terms(candidate), p.integrand)
        self.assertEqual(pretty_expression(candidate), "-exp(x) + x * exp(x)")
        self.assertEqual(pretty_result(p, candidate), "1")

    def test_exp_sin_closes_both_trig_functions(self):
        p = problem(term(exp=1, trig="sin", frequency=1))
        system = prepare_system(p, None, 2)
        self.assertEqual(system.matrix, ((1, -1), (1, 1)))
        self.assertEqual(system.target, (2, 0))
        self.assertTrue(satisfies(system, [1, -1]))
        self.assertFalse(satisfies(prepare_system(p, None, 1), [1, -1]))
        candidate = candidate_terms(system, [1, -1], 2)
        self.assertEqual(derivative_terms(candidate), p.integrand)
        self.assertEqual(pretty_result(p, candidate),
                         "1/2 * exp(x) * sin(x) - 1/2 * exp(x) * cos(x) + C")

    def test_mixed_polynomial_exponential_and_trig_derivative(self):
        # Independently expanded product/chain-rule result for
        # x^2*exp(-2x)*cos(3x)/3 + 2*x*sin(2x)/5.
        p = problem(term("2/3", 1, -2, "cos", 3), term("-2/3", 2, -2, "cos", 3),
                    term(-1, 2, -2, "sin", 3), term("2/5", 0, 0, "sin", 2),
                    term("4/5", 1, 0, "cos", 2))
        system = prepare_system(p, None, 15)
        primitive = (Term(Fraction(1, 3), 2, -2, "cos", 3), Term(Fraction(2, 5), 1, 0, "sin", 2))
        coefficients = {t.basis: t.coefficient for t in primitive}
        numerators = [int(15 * coefficients.get(b, Fraction(0))) for b in system.basis]
        candidate = candidate_terms(system, numerators, 15)
        self.assertEqual(len(system.basis), 10)
        self.assertTrue(satisfies(system, numerators))
        self.assertEqual(derivative_terms(candidate), p.integrand)
        numerators[0] += 1
        self.assertFalse(satisfies(system, numerators))

    def test_rational_targets_and_zero_integrand(self):
        p = problem(term("1/3"))
        system = prepare_system(p, None, 3)
        self.assertTrue(satisfies(system, [1]))
        self.assertEqual(derivative_terms(candidate_terms(system, [1], 3)), p.integrand)
        zero = problem(term(0))
        zero_system = prepare_system(zero, None, 1)
        self.assertTrue(satisfies(zero_system, [0]))
        self.assertEqual(parse_problem(zero.to_json()), zero)

    def test_candidate_space_limits_and_overflow_guard(self):
        with self.assertRaises(ValueError):
            prepare_system(problem(term(power=8, exp=1, trig="sin", frequency=1)), None, 1)
        with self.assertRaises(ValueError):
            prepare_system(problem(term()), 0, 1)
        for degree in [True, -1, 10]:
            with self.subTest(degree=degree), self.assertRaises(ValueError):
                prepare_system(problem(term()), degree, 1)
        for denominator in [True, 0, -1, I64_MAX + 1]:
            with self.subTest(denominator=denominator), self.assertRaises(ValueError):
                prepare_system(problem(term()), None, denominator)
        system = prepare_system(problem(term(exp=16)), None, 1)
        validate_numerator_bound(system, system.max_safe_numerator)
        with self.assertRaises(ValueError):
            validate_numerator_bound(system, system.max_safe_numerator + 1)
        with self.assertRaises(ValueError):
            prepare_system(problem(term(I64_MAX, exp=2)), None, I64_MAX)

    def test_candidate_binding_and_exact_endpoints(self):
        p = problem(term(power=1, exp=1), kind="definite-integral", lower=1, upper=0)
        system = prepare_system(p, None, 1)
        candidate = candidate_terms(system, [-1, 1], 1)
        self.assertEqual(pretty_result(p, candidate), "-1")
        self.assertEqual(result_terms(p, candidate)[0].coefficient, Fraction(-1))
        for numerators, denominator in [([True, 1], 1), ([-1], 1), ([-1, 1], 2), ([-1, 1], True)]:
            with self.subTest(numerators=numerators, denominator=denominator), self.assertRaises(ValueError):
                candidate_terms(system, numerators, denominator)

    def test_certificate_binds_real_integrand_and_selected_candidate(self):
        p = problem(term(power=1, exp=1), kind="definite-integral")
        system = prepare_system(p, None, 1)
        source = certificate_source(p, system, [-1, 1], 1)
        self.assertIn("HasDerivAt candidate (integrand x) x", source)
        self.assertIn("intervalIntegral.integral_eq_sub_of_hasDerivAt", source)
        self.assertIn("noncomputable def exactResult : ℝ := ((1 : ℝ))", source)
        self.assertEqual(source.count("run_cmd _root_.AlgSynth.auditTheorem"), 2)
        self.assertNotIn("sorry", source)
        with self.assertRaises(ValueError):
            certificate_source(problem(term(2)), system, [-1, 1], 1)

    def test_examples_contain_no_solutions(self):
        examples = sorted((ROOT / "examples/calculus").glob("*.json"))
        self.assertEqual(len(examples), 3)
        for path in examples:
            p = parse_problem(json.loads(path.read_text()))
            self.assertNotIn("answer", p.to_json())
            self.assertNotIn("candidate", p.to_json())


@unittest.skipUnless(os.environ.get("ALGOSYNTH_MATHLIB_PROJECT"),
                     "set ALGOSYNTH_MATHLIB_PROJECT to the cached Mathlib v4.36.0 project")
class CalculusProofIntegrationTests(unittest.TestCase):
    def test_real_calculus_certificates_and_wrong_primitive_rejection(self):
        from algosynth.proof import check_certificate
        cases = [
            (problem(term(power=1, exp=1), kind="definite-integral"), [-1, 1], 1),
            (problem(term(exp=1, trig="sin", frequency=1)), [1, -1], 2),
            (problem(term(2, 1), term(3, 2), kind="definite-integral"), [0, 1, 1], 1),
            (problem(kind="definite-integral", lower="1/3", upper="2/5"), [0], 1),
            (problem(term(power=1), kind="definite-integral", lower="1/3", upper="2/5"), [0, 1], 2),
            (problem(term(exp=1, trig="sin", frequency=1), kind="definite-integral"), [1, -1], 2),
            (problem(term(power=1, exp=1), kind="definite-integral", lower=1, upper=0), [-1, 1], 1),
        ]
        primitive = [Term(Fraction(1, 3), 2, -2, "cos", 3), Term(Fraction(2, 5), 1, 0, "sin", 2)]
        mixed = problem(*(t.to_json() for t in derivative_terms(primitive)))
        mixed_system = prepare_system(mixed, None, 15)
        coefficients = {t.basis: t.coefficient for t in primitive}
        mixed_numerators = [int(15 * coefficients.get(b, Fraction(0))) for b in mixed_system.basis]
        cases.append((mixed, mixed_numerators, 15))
        imports, bodies = [], []
        for index, (p, numerators, denominator) in enumerate(cases):
            system = prepare_system(p, None, denominator)
            source = certificate_source(p, system, numerators, denominator)
            source = source.replace("AlgSynthCertificate", f"CalculusTestCase{index}")
            lines = source.splitlines()
            for line in lines:
                if line.startswith("import ") and line not in imports:
                    imports.append(line)
            bodies.append("\n".join(line for line in lines if not line.startswith("import ")))
        negative = """
example : True := by
  fail_if_success
    have _wrong : ∀ x : ℝ,
        HasDerivAt (fun y => y * Real.exp y) (x * Real.exp x) x := by
      intro x
      refine ((hasDerivAt_id x).mul (Real.hasDerivAt_exp x)).congr_deriv ?_
      solve | ring
  trivial
"""
        source = "\n".join(imports) + "\n\n" + "\n\n".join(bodies) + negative
        with tempfile.TemporaryDirectory(prefix="algosynth-calculus-test-") as temporary:
            checked = check_certificate(source, Path(temporary) / "CalculusBatch.lean", 240,
                                        os.environ["ALGOSYNTH_MATHLIB_PROJECT"])
        self.assertTrue(checked["verified"], checked["log"])
        self.assertEqual(checked["trust"], "lean_kernel")
        self.assertEqual(checked["log"].count("ALGOSYNTH_THEOREM:"), 2 * len(cases))


if __name__ == "__main__":
    unittest.main()
