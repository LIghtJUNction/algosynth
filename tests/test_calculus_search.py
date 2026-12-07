import os
import json
from pathlib import Path
from subprocess import CompletedProcess
import unittest
from unittest import mock

from algosynth.calculus_search import (INT64_MAX, build_cpu, decode_rank, search_linear,
                                      validate_search_evidence, validate_system)
from algosynth.model import MASK
from algosynth.process import run as run_process


class ExactCoefficientSearchTests(unittest.TestCase):
    def test_rank_and_cpu_search(self):
        # Primitive (x - 1) exp(x) for x exp(x), with unknown coefficients.
        matrix, target = [[1, 1], [0, 1]], [0, 1]
        matches, done = search_linear(matrix, target, 2, backend="cpu")
        self.assertEqual(matches, [{"rank": 8, "numerators": [-1, 1]}])
        self.assertEqual(done["tested"], 25)
        self.assertEqual(done["reason"], "exhausted")
        self.assertEqual(decode_rank(8, 2, 2), [-1, 1])

    def test_hard_limits_zero_dimension_and_no_solution(self):
        matches, done = search_linear([[1, 1], [0, 1]], [0, 1], 2,
                                      max_candidates=7, backend="cpu")
        self.assertEqual(matches, [])
        self.assertEqual(done["tested"], 7)
        self.assertEqual(done["reason"], "budget")
        for budget in (0, 1):
            found, record = search_linear([], [], 0, columns=0,
                                          max_candidates=budget, backend="cpu")
            self.assertEqual(len(found), budget)
            self.assertEqual(record["tested"], budget)
        for limits in ({"timeout": 0}, {"max_matches": 0}):
            found, record = search_linear([[1]], [1], 2, backend="cpu", **limits)
            self.assertEqual((found, record["tested"]), ([], 0))

    def test_rejects_overflow_and_nonexact_values(self):
        cases = [([[1 << 62]], [0], 3), ([[1]], [True], 2),
                 ([[1.0]], [1], 2), ([[1, 2]], [1], 2)]
        for matrix, target, bound in cases:
            with self.subTest(matrix=matrix, target=target), self.assertRaises(ValueError):
                validate_system(matrix, target, bound, columns=1)
        with self.assertRaises(ValueError):
            decode_rank(26, 2, 2)

    def test_zero_bound_accepts_large_row_and_signed_arithmetic_edges(self):
        found, done = search_linear([[INT64_MAX, INT64_MAX, -INT64_MAX]], [0], 0, backend="cpu")
        self.assertEqual(found, [{"rank": 1, "numerators": [0, 0, 0]}])
        self.assertEqual((done["tested"], done["reason"]), (1, "exhausted"))
        found, done = search_linear([[INT64_MAX]], [0], 1, backend="cpu")
        self.assertEqual(found, [{"rank": 1, "numerators": [0]}])
        self.assertEqual(done["tested"], 3)
        for target, expected in ((0, [{"rank": 1, "numerators": []}]), (1, [])):
            with self.subTest(target=target):
                found, done = search_linear([[]], [target], 3, backend="cpu")
                self.assertEqual(found, expected)
                self.assertEqual(done["tested"], 1)

    def test_direct_native_rejects_malformed_integer_protocol(self):
        invalid = {
            "dimension_wrap": "4294967296 0 0 1 1000 1\n",
            "negative_dimension": "-1 0 0 1 1000 1\n",
            "negative_budget": "0 1 1 -1 1000 3\n",
            "uint64_overflow": "0 0 0 18446744073709551616 1000 1\n",
            "dimension_limit": "0 13 0 1 1000 1\n",
            "coefficient_bound_limit": "0 0 65537 1 1000 1\n",
            "fraction_suffix": "1 1 1 3 1000 1\n1 1.5\n",
            "exponent_suffix": "1 1 1 3 1000 1\n1 1e3\n",
            "trailing_tokens": "0 0 0 1 1000 1 garbage\n",
            "coefficient_overflow": "1 1 0 1 1000 1\n0 9223372036854775808\n",
            "coefficient_minimum": "1 1 0 1 1000 1\n0 -9223372036854775808\n",
            "target_overflow": "1 0 0 1 1000 1\n9223372036854775808\n",
            "target_minimum": "1 0 0 1 1000 1\n-9223372036854775808\n",
            "sign_without_digits": "1 1 0 1 1000 1\n0 -\n",
            "missing_coefficient": "1 1 0 1 1000 1\n0\n",
        }
        binary = build_cpu()
        for name, payload in invalid.items():
            with self.subTest(name=name):
                completed = run_process([str(binary)], input=payload, text=True, capture_output=True, timeout=2)
                self.assertEqual(completed.returncode, 2)
                self.assertEqual(completed.stdout, "")
                self.assertIn("invalid", completed.stderr)

    def test_direct_native_valid_signed_tokens_and_uint64_budget(self):
        payload = ("\t1 2 0 18446744073709551615 1000 1\n"
                   "+0 +9223372036854775807 -9223372036854775807\t\n")
        completed = run_process([str(build_cpu())], input=payload, text=True, capture_output=True, timeout=2)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        records = [json.loads(line) for line in completed.stdout.splitlines()]
        self.assertEqual(records[0], {"type": "match", "rank": 1, "numerators": [0, 0]})
        self.assertEqual((records[-1]["tested"], records[-1]["consumed"]), (1, 1))

    def fake_output(self, output, **options):
        with mock.patch("algosynth.calculus_search.select_backend", return_value={"selected": "cpu"}), \
                mock.patch("algosynth.calculus_search.build_cpu", return_value=Path("/fake/linear-search")), \
                mock.patch("algosynth.calculus_search.run_process", return_value=CompletedProcess([], 0, output, "")):
            matrix = options.pop("matrix", [[1]])
            target = options.pop("target", [1])
            bound = options.pop("bound", 1)
            return search_linear(matrix, target, bound, backend="cpu", **options)

    def terminal(self, reason="exhausted", tested=3, consumed=None):
        consumed = tested if consumed is None else consumed
        return {"type": "done", "backend": "cpu", "reason": reason, "tested": tested,
                "consumed": consumed, "speculative_evaluations": tested - consumed,
                "elapsed_ms": 0, "setup_ms": 0, "kernel_ms": 0,
                "timeout_scope": "enumeration_only_excludes_backend_setup_and_proof"}

    def test_backend_termination_and_exact_types_are_bound_to_budget(self):
        candidate = {"type": "match", "rank": 2, "numerators": [1]}
        invalid = [
            ([], self.terminal(tested=0), {}),
            ([], self.terminal("budget", 1), {"max_candidates": 2}),
            ([], self.terminal("budget", 3), {"max_candidates": 5}),
            ([], self.terminal("matches", 0), {}),
            ([candidate], self.terminal("matches", 3), {"max_matches": 1}),
            ([candidate], self.terminal("matches", 3, 2), {"max_matches": 1}),
            ([], self.terminal("timeout", 3), {}),
            ([{**candidate, "numerators": [True]}], self.terminal(), {}),
            ([{**candidate, "numerators": [1.0]}], self.terminal(), {}),
            ([], {**self.terminal(tested=3), "speculative_evaluations": False}, {}),
        ]
        for candidates, done, options in invalid:
            with self.subTest(candidates=candidates, done=done, options=options), self.assertRaises(ValueError):
                output = "\n".join(json.dumps(row) for row in [*candidates, done]) + "\n"
                self.fake_output(output, **options)
        duplicate = json.dumps(self.terminal()).replace('"tested": 3', '"tested": 0, "tested": 3')
        with self.assertRaisesRegex(ValueError, "duplicate JSON"):
            self.fake_output(duplicate + "\n")
        with self.assertRaisesRegex(ValueError, "JSON objects"):
            self.fake_output("[]\n")

    def test_native_zero_limit_precedence_and_saturated_space(self):
        for options, expected in (
            ({"max_matches": 0, "max_candidates": 0, "timeout": 0}, "matches"),
            ({"max_matches": 1, "max_candidates": 0, "timeout": 0}, "timeout"),
            ({"max_matches": 1, "max_candidates": 0, "timeout": 1}, "budget"),
            ({"max_matches": 1, "max_candidates": 3, "timeout": 0.0001}, "timeout"),
        ):
            with self.subTest(options=options):
                found, done = search_linear([[1]], [1], 1, backend="cpu", **options)
                self.assertEqual((found, done["tested"], done["consumed"], done["reason"]), ([], 0, 0, expected))
        output = json.dumps(self.terminal("budget", MASK)) + "\n"
        found, done = self.fake_output(output, matrix=[[0] * 12], target=[1], bound=65536,
                                      max_candidates=MASK)
        self.assertEqual(found, [])
        self.assertGreater(done["space_size"], MASK)
        self.assertEqual(done["reason"], "budget")
        with self.assertRaisesRegex(ValueError, "millisecond protocol"):
            search_linear([[1]], [1], 1, backend="cpu", timeout=MASK / 1000)

    def test_saved_evidence_uses_the_same_live_counter_validation(self):
        candidates, done = search_linear([[1]], [1], 2, max_candidates=5, max_matches=2, backend="cpu")
        config = dict(columns=1, bound=2, max_candidates=5, max_matches=2, timeout=30, backend="cpu")
        self.assertEqual(validate_search_evidence(candidates, done, **config), 5)
        for key, value in (("tested", 0), ("consumed", 0), ("reason", "matches")):
            with self.subTest(key=key), self.assertRaises(ValueError):
                validate_search_evidence(candidates, {**done, key: value}, **config)
        with self.assertRaisesRegex(ValueError, "candidate"):
            validate_search_evidence([{"rank": 2, "numerators": [True]}], done, **config)


@unittest.skipUnless(os.environ.get("ALGOSYNTH_TEST_CUDA") == "1", "explicit CUDA test opt-in required")
class CudaCoefficientSearchTests(unittest.TestCase):
    def test_cpu_gpu_results_order_and_budget(self):
        for matrix, target, bound, maximum, cap in (
            ([[1, 1], [0, 1]], [0, 1], 8, 289, 16),
            ([[0, 0]], [0], 2, 17, 3),
            ([[2]], [1], 100, 123, 16),
            ([], [], 0, 1, 1),
        ):
            with self.subTest(matrix=matrix, target=target):
                kwargs = dict(max_candidates=maximum, max_matches=cap)
                cpu, cpu_done = search_linear(matrix, target, bound, backend="cpu", **kwargs)
                gpu, gpu_done = search_linear(matrix, target, bound, backend="cuda", **kwargs)
                self.assertEqual(cpu, gpu)
                self.assertEqual(cpu_done["consumed"], gpu_done["consumed"])
                self.assertLessEqual(gpu_done["tested"], maximum)
                self.assertEqual(gpu_done["backend_info"]["selected"], "cuda")


if __name__ == "__main__":
    unittest.main()
