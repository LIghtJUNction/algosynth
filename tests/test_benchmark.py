import os
from pathlib import Path
import platform
import shutil
import tempfile
import unittest

from algosynth.model import MASK, Op, evaluate
from algosynth.native import benchmark_assembly, check_native


REFERENCE = """.text
.p2align 4
.globl original
.type original, @function
original:
    movq %rdi, %rax
    nop
    addq %rsi, %rax
    addq %rsi, %rax
    nop
    ret
.size original, .-original
.section .note.GNU-stack,"",@progbits
"""
AVAILABLE = platform.system() == "Linux" and platform.machine().lower() in ("x86_64", "amd64") and shutil.which("cc")


@unittest.skipUnless(AVAILABLE, "native benchmark requires Linux x86-64 and cc")
class NativeTests(unittest.TestCase):
    def test_native_validation_and_fresh_library(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            first = check_native([Op(5, 1)], [(0, 0, 1), (MASK, 0, 0)], directory)
            second = check_native([Op(5, 2)], [(0, 0, 2), (MASK, 0, 1)], directory)
            self.assertEqual(first["checked_samples"], 2)
            self.assertNotEqual(first["library"], second["library"])
            with self.assertRaisesRegex(ValueError, "native validation failed"):
                check_native([Op(5, 2)], [(0, 0, 1)], directory)

    def test_exact_reference_and_accounting(self):
        inputs = [(0, 0), (MASK, 1), (1 << 63, MASK), (97, 31)]
        iterations, runs = 30007, 3
        affinity = os.sched_getaffinity(0) if hasattr(os, "sched_getaffinity") else None
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            report = benchmark_assembly(REFERENCE, [Op(29, 2)], inputs, directory, iterations, runs)
            actual_source = Path(report["source"]).read_text()
            self.assertEqual(actual_source.count("    nop\n"), 2)
            self.assertIn("    addq %rsi, %rax\n    addq %rsi, %rax\n", actual_source)
            self.assertIn("algosynth_reference:", actual_source)
            self.assertNotIn("original:", actual_source)
        if affinity is not None:
            self.assertEqual(os.sched_getaffinity(0), affinity)
        self.assertEqual(report["iterations"], iterations)
        self.assertEqual(report["runs"], runs)
        self.assertEqual(report["sample_count"], len(inputs))
        self.assertEqual(report["measured_calls_per_implementation"], iterations * runs)
        self.assertEqual(len(report["baseline_ns_per_call"]), runs)
        self.assertEqual(len(report["candidate_ns_per_call"]), runs)
        self.assertGreater(report["baseline_median_ns"], 0)
        self.assertGreater(report["candidate_median_ns"], 0)
        self.assertIsInstance(report["measured_faster"], bool)
        outputs = [evaluate([Op(29, 2)], *pair) for pair in inputs]
        repeats, tail = divmod(iterations, len(inputs))
        self.assertEqual(report["expected_digest"], (sum(outputs) * repeats + sum(outputs[:tail])) & MASK)

    def test_label_free_and_zero_rotation(self):
        with tempfile.TemporaryDirectory() as temporary:
            report = benchmark_assembly("movq %rdi,%rax\nrolq $0,%rax\nret\n", [], [(0, 0), (MASK, 3)], Path(temporary), 101, 1)
        self.assertEqual(report["measured_calls_per_implementation"], 101)

    def test_mismatched_candidate_is_not_timed(self):
        with tempfile.TemporaryDirectory() as temporary:
            with self.assertRaisesRegex(ValueError, "benchmark equality check failed"):
                benchmark_assembly(REFERENCE, [Op(29, 1)], [(2, 3)], Path(temporary), 100, 1)

    def test_bad_reference_and_invalid_arguments(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            for reference in ("movq %rdi,%rax\ncall unknown\nret\n", "ret"):
                with self.subTest(reference=reference), self.assertRaises(ValueError):
                    benchmark_assembly(reference, [], [(0, 0)], directory, 100, 1)
            for iterations, runs in ((0, 1), (-1, 1), (True, 1), (1, 0), (1, False), (1, 1001)):
                with self.subTest(iterations=iterations, runs=runs), self.assertRaises(ValueError):
                    benchmark_assembly(REFERENCE, [Op(29, 2)], [(0, 0)], directory, iterations, runs)
            for inputs in ([], [(0,)], [(True, 0)], [(-1, 0)], [(1 << 64, 0)]):
                with self.subTest(inputs=inputs), self.assertRaises(ValueError):
                    benchmark_assembly(REFERENCE, [Op(29, 2)], inputs, directory, 1, 1)
            for samples in ([], [(0, 0)], [(0, 0, False)], [(0, 0, 1 << 64)]):
                with self.subTest(samples=samples), self.assertRaises(ValueError):
                    check_native([], samples, directory)


if __name__ == "__main__":
    unittest.main()
