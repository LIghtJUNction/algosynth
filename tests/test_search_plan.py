import itertools
import json
import os
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

from algosynth.backend import build_cuda, select_backend
from algosynth.model import Op, evaluate
from algosynth.search import ROOT, search
from algosynth.search_plan import DEFAULT_PLAN, SearchPlan, plan_from_json, plan_json


class SearchPlanTests(unittest.TestCase):
    def test_default_and_finite_strategy_grid_round_trip(self):
        expected = {
            "version": 1, "batch_size": 65536, "threads": 256,
            "check_mode": "early_exit", "sample_order": "original",
        }
        self.assertEqual(DEFAULT_PLAN.to_json(), expected)
        self.assertEqual(plan_json(SearchPlan()), expected)
        for batch, threads, mode, order in itertools.product(
                (4096, 65536, 1048576), (64, 128, 256, 512),
                ("early_exit", "full_samples"), ("original", "reverse")):
            plan = SearchPlan(batch_size=batch, threads=threads,
                              check_mode=mode, sample_order=order)
            self.assertEqual(SearchPlan.from_json(json.loads(json.dumps(plan.to_json()))), plan)
        for batch in (1, 2, 1 << 22):
            self.assertEqual(plan_from_json({**expected, "batch_size": batch}).batch_size, batch)

    def test_invalid_schema_and_values_are_rejected(self):
        valid = DEFAULT_PLAN.to_json()
        invalid = [None, [], {}, {**valid, "extra": 1}]
        invalid.extend({key: value for key, value in valid.items() if key != missing}
                       for missing in valid)
        for field, values in {
                "version": (True, 0, 2, "1", 1.0),
                "batch_size": (True, 0, -1, 3, (1 << 22) + 1, 1 << 23, "4096", 4096.0),
                "threads": (True, 0, 32, 1024, "256", 256.0),
                "check_mode": (None, False, "early", "FULL_SAMPLES"),
                "sample_order": (None, False, "random", "Reverse"),
        }.items():
            invalid.extend({**valid, field: value} for value in values)
        for value in invalid:
            with self.subTest(value=value), self.assertRaises(ValueError):
                plan_from_json(value)
        with self.assertRaises(ValueError):
            SearchPlan(batch_size=3)

    def test_explicit_plan_cannot_be_silently_ignored_on_cpu(self):
        args = ([Op(0)], [(1, 2, 1)], 1, 2, 1, 2)
        with patch("algosynth.search.select_backend") as select:
            with self.assertRaisesRegex(ValueError, "requires the CUDA backend"):
                search(*args, backend="cpu", plan=DEFAULT_PLAN)
            select.assert_not_called()
        selection = {"selected": "cpu", "requested": "auto", "reason": "cuda_unavailable",
                     "diagnostic": "test GPU unavailable"}
        with patch("algosynth.search.select_backend", return_value=selection), \
                patch("algosynth.search.build_search") as build:
            with self.assertRaisesRegex(ValueError, "automatic CPU fallback is disabled.*test GPU unavailable"):
                search(*args, backend="auto", plan=DEFAULT_PLAN.to_json())
            build.assert_not_called()
        matches, done = search(*args, backend="cpu")
        self.assertEqual([record["indices"] for _, record in matches], [[], [0]])
        self.assertIsNone(done["selected_plan"])

    def test_python_adapter_sends_and_checks_native_plan(self):
        plan = SearchPlan(batch_size=4096, threads=128, check_mode="full_samples",
                          sample_order="reverse")
        done = {"type": "done", "selected_plan": plan.to_json()}
        selection = {"selected": "cuda", "requested": "cuda", "reason": "test"}
        with patch("algosynth.search.select_backend", return_value=selection), \
                patch("algosynth.search.build_cuda", return_value=Path("/tmp/search-cuda")), \
                patch("algosynth.search.run_process") as run:
            run.return_value = subprocess.CompletedProcess([], 0, json.dumps(done) + "\n", "")
            samples = [(1, 2, 3), (4, 5, 6)]
            _, report = search([Op(4)], samples, 2, 100, 1, 10, backend="cuda", plan=plan.to_json())
            self.assertEqual(run.call_args.args[0], [
                "/tmp/search-cuda", "--plan-version", "1", "--batch-size", "4096",
                "--threads", "128", "--check-mode", "full_samples", "--sample-order", "reverse",
            ])
            self.assertTrue(run.call_args.kwargs["input"].endswith("1 2 3\n4 5 6\n"))
            self.assertEqual(samples, [(1, 2, 3), (4, 5, 6)])
            self.assertEqual(report["selected_plan"], plan.to_json())
            for wrong in (DEFAULT_PLAN.to_json(), None):
                run.return_value = subprocess.CompletedProcess(
                    [], 0, json.dumps({"type": "done", "selected_plan": wrong}) + "\n", "")
                with self.assertRaises(ValueError):
                    search([Op(0)], [(1, 0, 1)], 0, 1, 1, 1, backend="cuda", plan=plan)


class CudaSearchPlanTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        selected = select_backend("auto")
        if selected["selected"] != "cuda":
            raise unittest.SkipTest(selected.get("diagnostic", "CUDA device unavailable"))
        cls.binary = build_cuda(ROOT / "native/search_cuda.cu", ROOT / "build/algosynth-search-cuda")

    @staticmethod
    def expected_diagnostics(grammar, samples, max_length, tested, plan):
        """Independently count work over the entire launched candidate prefix."""
        sample_evaluations = sample_mismatches = visited = 0
        rows = samples if plan.sample_order == "original" else list(reversed(samples))
        for length in range(max_length + 1):
            for indices in itertools.product(range(len(grammar)), repeat=length):
                if visited == tested:
                    return sample_evaluations, sample_mismatches
                visited += 1
                program = [grammar[index] for index in indices]
                for x, y, expected in rows:
                    sample_evaluations += 1
                    if evaluate(program, x, y) != expected:
                        sample_mismatches += 1
                        if plan.check_mode == "early_exit":
                            break
        return sample_evaluations, sample_mismatches

    def test_strategy_changes_preserve_order_and_change_actual_sample_work(self):
        grammar = [Op(0), Op(2, 7), Op(5, 0)]
        samples = [(0, 8, 7), (7, 1, 7), (7, 2, 7)]
        original_samples = list(samples)
        cpu, cpu_done = search(grammar, samples, 3, 18, 20, 100, backend="cpu")
        plans = [
            SearchPlan(batch_size=2, threads=64),
            SearchPlan(batch_size=4, threads=128, sample_order="reverse"),
            SearchPlan(batch_size=4096, threads=256, check_mode="full_samples"),
            SearchPlan(batch_size=1048576, threads=512, check_mode="full_samples", sample_order="reverse"),
        ]
        reports = []
        for plan in plans:
            with self.subTest(plan=plan):
                gpu, done = search(grammar, samples, 3, 18, 20, 100, backend="cuda", plan=plan)
                self.assertEqual([(record["indices"], record["tested"]) for _, record in gpu],
                                 [(record["indices"], record["tested"]) for _, record in cpu])
                self.assertEqual(done["tested"], cpu_done["tested"])
                self.assertEqual(done["tested"], 18)
                self.assertEqual(done["consumed"], 18)
                self.assertEqual(done["speculative_evaluations"], 0)
                self.assertEqual(done["reason"], "candidate_limit")
                self.assertEqual(done["selected_plan"], plan.to_json())
                self.assertEqual(done["batch_limit"], plan.batch_size)
                self.assertEqual((done["sample_evaluations"], done["sample_mismatches"]),
                                 self.expected_diagnostics(grammar, samples, 3, done["tested"], plan))
                reports.append(done)
        self.assertEqual(samples, original_samples)
        self.assertLess(reports[0]["sample_evaluations"], reports[1]["sample_evaluations"])
        self.assertEqual(reports[2]["sample_evaluations"], 18 * len(samples))
        self.assertEqual(reports[2]["sample_evaluations"], reports[3]["sample_evaluations"])
        self.assertEqual(reports[2]["sample_mismatches"], reports[3]["sample_mismatches"])
        self.assertGreater(reports[0]["batches"], reports[2]["batches"])

    def test_budget_counts_speculative_work_for_each_batch_size(self):
        grammar = [Op(0), Op(2, 7), Op(5, 0)]
        samples = [(0, 8, 7), (7, 1, 7), (7, 2, 7)]
        cpu, cpu_done = search(grammar, samples, 3, 10, 20, 2, backend="cpu")
        reports = []
        for batch_size in (1, 4, 64):
            plan = SearchPlan(batch_size=batch_size, check_mode="full_samples")
            gpu, done = search(grammar, samples, 3, 10, 20, 2, backend="cuda", plan=plan)
            self.assertEqual([record["indices"] for _, record in gpu],
                             [record["indices"] for _, record in cpu])
            self.assertEqual(done["consumed"], cpu_done["tested"])
            self.assertLessEqual(done["tested"], 10)
            self.assertEqual(done["device_evaluated"], done["tested"])
            self.assertEqual(done["speculative_evaluations"], done["tested"] - done["consumed"])
            self.assertEqual((done["sample_evaluations"], done["sample_mismatches"]),
                             self.expected_diagnostics(grammar, samples, 3, done["tested"], plan))
            reports.append(done)
        self.assertEqual(reports[0]["speculative_evaluations"], 0)
        self.assertGreater(reports[-1]["speculative_evaluations"], 0)

    def test_zero_budget_and_invalid_native_plan_do_not_initialize_cuda(self):
        environment = {**os.environ, "CUDA_VISIBLE_DEVICES": ""}
        data = "2 0 10000 10 1 1\n0 0\n1 0 1\n"
        result = subprocess.run(
            [str(self.binary), "--batch-size", str(1 << 22), "--threads", "512",
             "--check-mode", "full_samples", "--sample-order", "reverse"],
            input=data, text=True, capture_output=True, env=environment, timeout=10, check=True)
        done = json.loads(result.stdout)
        self.assertEqual(done["tested"], 0)
        self.assertEqual(done["sample_evaluations"], 0)
        self.assertEqual(done["sample_mismatches"], 0)
        self.assertEqual(done["selected_plan"], SearchPlan(
            batch_size=1 << 22, threads=512, check_mode="full_samples", sample_order="reverse").to_json())
        for options in (["--plan-version", "2"], ["--batch-size", "3"], ["--threads", "32"],
                        ["--check-mode", "ignored"], ["--sample-order", "ignored"],
                        ["--threads", "64", "--threads", "128"], ["--unknown", "1"]):
            with self.subTest(options=options):
                result = subprocess.run([str(self.binary), *options], input=data, text=True,
                                        capture_output=True, env=environment, timeout=10)
                self.assertEqual(result.returncode, 2)
                self.assertEqual(result.stdout, "")
                self.assertTrue(result.stderr.startswith("algosynth-cuda-search: "))


if __name__ == "__main__":
    unittest.main()
