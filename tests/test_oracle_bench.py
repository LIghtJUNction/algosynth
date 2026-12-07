import json
import math
import os
from pathlib import Path
import platform
import shutil
import tempfile
import unittest
from unittest.mock import patch

from algosynth.model import Op
from algosynth.oracle_bench import benchmark_oracle


@unittest.skipUnless(shutil.which("cc") and platform.system() == "Linux"
                     and platform.machine().lower() in ("x86_64", "amd64"),
                     "native oracle benchmarking requires Linux x86-64 and cc")
class OracleBenchmarkTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="algosynth oracle test ")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.program = [Op(4)]
        self.pairs = [(0, 0), (1, 2), ((1 << 64) - 1, 1), (1 << 63, 1 << 63)]
        self.oracle = self.root / "reference oracle.py"
        self.write_oracle("print((x + y) & ((1 << 64) - 1))")

    def write_oracle(self, expression):
        self.oracle.write_text("import sys\nfor line in sys.stdin:\n"
                               "    x, y = map(int, line.split())\n"
                               f"    {expression}\n", encoding="utf-8")

    def benchmark(self, **kwargs):
        return benchmark_oracle(self.oracle, self.program, self.pairs,
                                self.root / "artifacts", repeats=2, runs=3,
                                **kwargs)

    def test_real_oracle_and_assembly_outputs_and_timing_report(self):
        original_affinity = os.sched_getaffinity(0) if hasattr(os, "sched_getaffinity") else None
        report = self.benchmark()
        self.assertEqual(report["mode"], "end_to_end_stdio")
        self.assertIn("startup", report["timing_scope"])
        self.assertIn("stdout", report["timing_scope"])
        self.assertEqual(report["sample_count"], 4)
        self.assertEqual(report["calls_per_run"], 8)
        self.assertEqual(report["measured_calls_per_implementation"], 24)
        self.assertEqual(report["run_order"], [["baseline", "candidate"],
                                              ["candidate", "baseline"],
                                              ["baseline", "candidate"]])
        for key in ("baseline_ns_per_call", "candidate_ns_per_call"):
            self.assertEqual(len(report[key]), 3)
            self.assertTrue(all(math.isfinite(value) and value > 0 for value in report[key]))
        self.assertGreater(report["speedup"], 0)
        self.assertIsInstance(report["measured_faster"], bool)
        self.assertTrue(Path(report["executable"]).is_file())
        json.dumps(report)
        if original_affinity is not None:
            self.assertEqual(os.sched_getaffinity(0), original_affinity)

    def test_bad_oracle_outputs_are_rejected(self):
        expressions = ["print(99)", "print('noisy')", "print(-1)",
                       "print(1 << 64)", "print('0x0')", "print('')",
                       "print((x+y) & ((1 << 64)-1)); print(0)", "pass"]
        for expression in expressions:
            with self.subTest(expression=expression):
                self.write_oracle(expression)
                with self.assertRaises(ValueError):
                    self.benchmark()

    def test_nonzero_status_is_rejected(self):
        self.oracle.write_text("import sys\nprint('failed', file=sys.stderr)\nsys.exit(7)\n")
        with self.assertRaisesRegex(ValueError, "reference oracle warmup exited 7: failed"):
            self.benchmark()

    def test_stderr_diagnostics_do_not_count_as_output(self):
        self.write_oracle("print('diagnostic', file=sys.stderr); print((x+y) & ((1 << 64)-1))")
        report = self.benchmark()
        self.assertEqual(report["calls_per_run"], 8)

    def test_per_process_timeout_and_affinity_restoration(self):
        self.oracle.write_text("import time\ntime.sleep(2)\n")
        original_affinity = os.sched_getaffinity(0) if hasattr(os, "sched_getaffinity") else None
        with self.assertRaisesRegex(ValueError, "reference oracle warmup exceeded"):
            self.benchmark(timeout=0.2)
        if original_affinity is not None:
            self.assertEqual(os.sched_getaffinity(0), original_affinity)

    def test_measured_runs_are_checked_after_successful_warmup(self):
        counter = self.root / "run-count.txt"
        self.oracle.write_text(
            "import sys\nfrom pathlib import Path\n"
            f"path = Path({str(counter)!r})\n"
            "count = int(path.read_text()) if path.exists() else 0\n"
            "path.write_text(str(count + 1))\n"
            "for line in sys.stdin:\n"
            "    x, y = map(int, line.split())\n"
            "    print(((x + y) & ((1 << 64)-1)) if count == 0 else 42)\n")
        with self.assertRaisesRegex(ValueError, "reference oracle run 1 output mismatch"):
            self.benchmark()
        self.assertEqual(counter.read_text(), "2")

    def test_invalid_budgets_and_inputs_fail_before_compilation(self):
        invalid = [
            {"repeats": 0}, {"repeats": True}, {"repeats": 4097},
            {"runs": 0}, {"runs": 32}, {"runs": 1.5},
            {"timeout": 0}, {"timeout": math.inf}, {"timeout": math.nan}, {"timeout": True},
            {"timeout": 10 ** 1000},
            {"inputs": []}, {"inputs": [(True, 0)]}, {"inputs": [(-1, 0)]},
            {"inputs": [(0, 1 << 64)]}, {"inputs": [(1,)]},
            {"inputs": [(0, 0)] * 4097},
            {"inputs": [(0, 0)] * 4096, "repeats": 4096},
            {"inputs": [((1 << 64)-1, (1 << 64)-1)] * 4096, "repeats": 128},
        ]
        for settings in invalid:
            arguments = {"oracle_path": self.oracle, "program": self.program,
                         "inputs": self.pairs, "directory": self.root / "artifacts",
                         **settings}
            with self.subTest(settings=str(settings)[:100]), patch(
                    "algosynth.oracle_bench._compile_candidate", side_effect=AssertionError("compiled")):
                with self.assertRaises(ValueError):
                    benchmark_oracle(**arguments)


if __name__ == "__main__":
    unittest.main()
