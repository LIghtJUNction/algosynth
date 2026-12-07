import contextlib
import hashlib
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from algosynth.backend import select_backend
from algosynth.math_search import (UnsupportedProblem, check_antiderivative, parse_expression,
                                   run, solve, verify)


class MathSearchTests(unittest.TestCase):
    def test_searches_changed_inputs_without_integration_or_solve(self):
        # A fresh coefficient/degree combination exercises the reusable grammar.
        import sympy
        cases = ["x**2*exp(3*x)", "(7*x**3-2*x+5)*exp(-2*x+1)",
                 "3*x**4-2*x+7/3", "x*exp(1)"]
        with patch.object(sympy, "integrate", side_effect=AssertionError("integration oracle used")), \
                patch.object(sympy, "solve", side_effect=AssertionError("equation oracle used")):
            for expression in cases:
                with self.subTest(expression=expression):
                    report, candidate, trace = solve(expression, backend="cpu")
                    self.assertEqual(report["status"], "verified_candidate")
                    self.assertTrue(check_antiderivative(expression, candidate["expression"])["verified"])
                    self.assertGreater(report["search"]["coefficient_candidates_screened"], 1)
                    self.assertEqual(report["search"]["full_expressions_checked"], 1)
                    self.assertTrue(any(row["exact_match"] for row in trace))
                    self.assertTrue(report["antiderivative"].endswith(" + C"))
                    self.assertFalse(report["proof"]["lean_checked"])

    def test_wrong_primitive_and_numeric_false_positives(self):
        self.assertFalse(check_antiderivative("x**2*exp(3*x)", "x**2*exp(3*x)/3")["verified"])
        # A broken/all-pass numerical filter still cannot certify a wrong answer.
        with patch("algosynth.math_search._numeric_matches", side_effect=lambda rows, *_: list(range(len(rows)))):
            report, candidate, _ = solve("x*exp(2*x)", backend="cpu", max_numerator=8, max_denominator=8)
        self.assertEqual(report["status"], "verified_candidate")
        self.assertGreater(report["search"]["exact_constraint_checks"], report["search"]["coefficients_selected"])
        self.assertTrue(check_antiderivative("x*exp(2*x)", candidate["expression"])["verified"])

    def test_budget_and_grammar_failures_are_distinct(self):
        cases = [({"max_candidates": 0}, "candidate_limit"),
                 ({"timeout": 0}, "timeout"),
                 ({"max_degree": 1}, "degree_limit"),
                 ({"max_denominator": 1}, "coefficient_space_exhausted")]
        for options, reason in cases:
            with self.subTest(reason=reason):
                report, candidate, _ = solve("x**2*exp(3*x)", backend="cpu", **options)
                self.assertIsNone(candidate)
                self.assertEqual(report["status"], "no_verified_candidate")
                self.assertEqual(report["search"]["reason"], reason)
                self.assertLessEqual(report["search"]["coefficient_candidates_screened"], options.get("max_candidates", 1000000))

    def test_expression_parser_does_not_evaluate_python(self):
        for expression in ["__import__('os').system('false')", "x.__class__", "[x][0]", "lambda: x"]:
            with self.subTest(expression=expression), self.assertRaises(ValueError):
                parse_expression(expression)
        with self.assertRaises(UnsupportedProblem):
            solve("exp(x**2)", backend="cpu")
        with self.assertRaises(UnsupportedProblem):
            solve("1/(x+1)", backend="cpu")
        report, candidate, _ = solve("t**2*exp(3*t)", variable="t", backend="cpu")
        self.assertEqual(report["status"], "verified_candidate")
        self.assertTrue(check_antiderivative("t**2*exp(3*t)", candidate["expression"], "t")["verified"])

    def test_explicit_cuda_failure_never_falls_back(self):
        with patch("algosynth.math_search.select_backend", return_value={"selected": "cuda", "requested": "cuda"}), \
                patch("algosynth.math_search.build_cuda", side_effect=ValueError("CUDA unavailable")), \
                patch("algosynth.math_search._numeric_matches") as cpu:
            with self.assertRaisesRegex(ValueError, "CUDA unavailable"):
                solve("x**2", backend="cuda")
            cpu.assert_not_called()

    def test_screening_overflow_and_underflow_keep_error_reports(self):
        for expression in ("((10**20)**32)*x", "x*exp(x/((10**20)**32))"):
            with self.subTest(expression=expression), tempfile.TemporaryDirectory() as name:
                directory = Path(name) / "result"
                args = SimpleNamespace(input=expression, out=str(directory), backend="cpu", file=False,
                                       max_degree=2)
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(run(args), 2)
                report = json.loads((directory / "report.json").read_text())
                self.assertEqual(report["status"], "error")
                self.assertIn("floating-point screening range", report["error"])
                self.assertIn("problem.json", report["files"])
                self.assertFalse((directory / "candidate.json").exists())

    def make_artifact(self, directory):
        args = SimpleNamespace(input="x**2*exp(3*x)", out=str(directory), backend="cpu", file=False)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(run(args), 0)
        return json.loads((directory / "report.json").read_text())

    def test_artifact_replay_and_semantic_tamper_rejection(self):
        with tempfile.TemporaryDirectory() as name:
            directory = Path(name) / "result"
            report = self.make_artifact(directory)
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(verify(directory, report, 30), 0)
            path = directory / "candidate.json"
            record = json.loads(path.read_text())
            record["expression"] = "x**2*exp(3*x)/3"
            path.write_text(json.dumps(record))
            report["files"][path.name] = hashlib.sha256(path.read_bytes()).hexdigest()
            with self.assertRaisesRegex(ValueError, "independent derivative check"):
                verify(directory, report, 30)

    def test_forged_search_trace_and_readable_result_rejected(self):
        for filename in ("search.jsonl", "solution.txt"):
            with self.subTest(filename=filename), tempfile.TemporaryDirectory() as name:
                directory = Path(name) / "result"
                report = self.make_artifact(directory)
                path = directory / filename
                if filename == "search.jsonl":
                    records = [json.loads(line) for line in path.read_text().splitlines()]
                    records[0]["offset"] += 1
                    path.write_text("".join(json.dumps(row) + "\n" for row in records))
                else:
                    path.write_text("Result: 0 + C\n")
                report["files"][filename] = hashlib.sha256(path.read_bytes()).hexdigest()
                with self.assertRaises(ValueError):
                    verify(directory, report, 30)

    def test_unsupported_problem_keeps_a_machine_readable_result(self):
        with tempfile.TemporaryDirectory() as name:
            directory = Path(name) / "result"
            args = SimpleNamespace(input="exp(x**2)", out=str(directory), backend="cpu", file=False)
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(run(args), 2)
            report = json.loads((directory / "report.json").read_text())
            self.assertEqual(report["status"], "unsupported_problem")
            self.assertIn("problem.json", report["files"])
            self.assertFalse((directory / "candidate.json").exists())


class CudaMathSearchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        selected = select_backend("auto")
        if selected["selected"] != "cuda":
            raise unittest.SkipTest(selected.get("diagnostic", "CUDA unavailable"))

    def test_real_gpu_matches_cpu_search(self):
        for expression in ("x**2*exp(3*x)", "(7*x**3-2*x+5)*exp(-2*x+1)"):
            with self.subTest(expression=expression):
                cpu, candidate_cpu, _ = solve(expression, backend="cpu")
                gpu, candidate_gpu, trace_gpu = solve(expression, backend="cuda")
                self.assertEqual(candidate_cpu, candidate_gpu)
                self.assertEqual(gpu["backend"]["selected"], "cuda")
                self.assertEqual(gpu["search"]["coefficient_candidates_screened"], cpu["search"]["coefficient_candidates_screened"])
                self.assertTrue(gpu["proof"]["verified"])
                self.assertTrue(trace_gpu)


if __name__ == "__main__":
    unittest.main()
