import itertools
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


MASK = (1 << 64) - 1
SOURCE = Path(__file__).resolve().parents[1] / "native" / "search.c"


def operation_result(code, argument, accumulator, x, y):
    shift = argument % 64
    left = ((accumulator << shift) | (accumulator >> ((64 - shift) % 64))) & MASK
    right = ((accumulator >> shift) | (accumulator << ((64 - shift) % 64))) & MASK
    values = [
        x, y, argument,
        accumulator + x, accumulator + y, accumulator + argument,
        accumulator - x, accumulator - y, accumulator - argument,
        accumulator * x, accumulator * y, accumulator * argument,
        accumulator ^ x, accumulator ^ y, accumulator ^ argument,
        accumulator & x, accumulator & y, accumulator & argument,
        accumulator | x, accumulator | y, accumulator | argument,
        ~accumulator, -accumulator,
        accumulator << shift, accumulator >> shift, left, right,
        x + accumulator * argument, y + accumulator * argument,
        x + y * argument, y + x * argument,
    ]
    return values[code] & MASK


class NativeSearchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory(prefix="algosynth-native-")
        cls.binary = Path(cls.directory.name) / "search"
        subprocess.run(
            [os.environ.get("CC", "cc"), "-std=c11", "-O3", "-Wall", "-Wextra",
             "-Werror", str(SOURCE), "-o", str(cls.binary)],
            check=True,
            capture_output=True,
            text=True,
        )

    @classmethod
    def tearDownClass(cls):
        cls.directory.cleanup()

    def run_search(self, pool, samples, length=2, candidates=1000,
                   timeout_ms=10000, matches=1000):
        rows = [f"{length} {candidates} {timeout_ms} {matches} {len(pool)} {len(samples)}"]
        rows.extend(f"{code} {argument}" for code, argument in pool)
        rows.extend(f"{x} {y} {expected}" for x, y, expected in samples)
        result = subprocess.run(
            [str(self.binary)], input="\n".join(rows) + "\n", text=True,
            capture_output=True, timeout=10, check=True,
        )
        self.assertEqual(result.stderr, "")
        lines = [json.loads(line) for line in result.stdout.splitlines()]
        self.assertEqual(lines[-1]["type"], "done")
        self.assertTrue(all(line["type"] == "match" for line in lines[:-1]))
        return lines[:-1], lines[-1]

    def test_exhaustive_order_preserves_semantically_duplicate_programs(self):
        found, done = self.run_search([(0, 0), (5, 1)], [(1, 0, 1)])
        self.assertEqual([match["indices"] for match in found], [[], [0], [0, 0], [1, 0]])
        self.assertEqual([match["tested"] for match in found], [1, 2, 4, 6])
        self.assertEqual(done["reason"], "exhausted")
        self.assertEqual(done["tested"], 7)
        self.assertEqual(done["matches"], 4)

    def test_candidate_limit_is_exact_including_identity(self):
        for limit in range(9):
            with self.subTest(limit=limit):
                _, done = self.run_search([(0, 0), (5, 1)], [(1, 0, 99)], candidates=limit)
                self.assertEqual(done["tested"], min(limit, 7))
                self.assertEqual(done["reason"], "candidate_limit" if limit < 7 else "exhausted")

    def test_length_zero_and_empty_pool_have_only_identity(self):
        for pool, length in [([(5, 1)], 0), ([], 16)]:
            with self.subTest(pool=pool, length=length):
                found, done = self.run_search(pool, [(MASK, 12, MASK)], length=length)
                self.assertEqual([match["indices"] for match in found], [[]])
                self.assertEqual(done["tested"], 1)
                self.assertEqual(done["reason"], "exhausted")

    def test_depth_sixteen_and_maximum_samples(self):
        samples = [(value, value * 7, value) for value in range(4096)]
        found, done = self.run_search([(0, 0)], samples, length=16)
        self.assertEqual(done["tested"], 17)
        self.assertEqual(done["matches"], 17)
        self.assertEqual(found[-1]["indices"], [0] * 16)

    def test_match_limit_stops_after_requested_match(self):
        found, done = self.run_search([(0, 0), (5, 1)], [(1, 0, 1)], matches=2)
        self.assertEqual(len(found), 2)
        self.assertEqual(done["tested"], 2)
        self.assertEqual(done["reason"], "match_limit")
        found, done = self.run_search([(0, 0)], [(1, 0, 1)], matches=0)
        self.assertEqual(found, [])
        self.assertEqual(done["tested"], 0)
        self.assertEqual(done["reason"], "match_limit")

    def test_timeout_zero_is_immediate(self):
        found, done = self.run_search([(0, 0)], [(1, 0, 1)], timeout_ms=0)
        self.assertEqual(found, [])
        self.assertEqual(done["tested"], 0)
        self.assertEqual(done["reason"], "timeout")

    def test_positive_timeout_interrupts_large_search(self):
        _, done = self.run_search(
            [(5, 1), (5, 2), (5, 3)], [(0, 0, 1000)], length=16,
            candidates=MASK, timeout_ms=5, matches=MASK,
        )
        self.assertEqual(done["reason"], "timeout")
        self.assertEqual(done["tested"] % 256, 0)
        self.assertGreaterEqual(done["elapsed_ms"], 5)

    def test_all_operations_and_wrapping_after_nonidentity_prefix(self):
        inputs = [(0, 0), (1, MASK), (MASK, 1), (1 << 63, 17),
                  (0x123456789ABCDEF0, 0xFEDCBA9876543210)]
        for code, argument in itertools.product(range(31), [64, 65, MASK]):
            with self.subTest(code=code, argument=argument):
                pool = [(2, MASK - 2), (code, argument)]
                samples = [
                    (x, y, operation_result(code, argument, MASK - 2, x, y))
                    for x, y in inputs
                ]
                found, done = self.run_search(pool, samples)
                expected_programs = []
                for length in range(3):
                    for indices in itertools.product(range(2), repeat=length):
                        valid = True
                        for x, y, expected in samples:
                            accumulator = x
                            for index in indices:
                                opcode, value = pool[index]
                                accumulator = operation_result(opcode, value, accumulator, x, y)
                            if accumulator != expected:
                                valid = False
                                break
                        if valid:
                            expected_programs.append(list(indices))
                self.assertEqual([match["indices"] for match in found], expected_programs)
                self.assertIn([0, 1], expected_programs)
                self.assertEqual(done["tested"], 7)

    def test_invalid_input_has_no_protocol_output(self):
        invalid = [
            "", "1 1", "-1 1 1 1 0 1\n1 2 3\n",
            "17 1 1 1 0 1\n1 2 3\n", "1 1 1 1 65537 1\n",
            "1 1 1 1 0 0\n", "1 1 1 1 0 4097\n",
            "1 1 1 1 1 1\n31 0\n1 2 3\n",
            "1 1 1 1 0 1\n1 2 18446744073709551616\n",
            "1 1 1 1 0 1\n1 2 3 trailing\n",
            "1 1 1 1 0 1\n1 2 +3\n",
        ]
        for data in invalid:
            with self.subTest(data=data):
                result = subprocess.run(
                    [str(self.binary)], input=data, text=True, capture_output=True,
                    timeout=10,
                )
                self.assertEqual(result.returncode, 2)
                self.assertEqual(result.stdout, "")
                self.assertTrue(result.stderr.startswith("algosynth-search: "))


if __name__ == "__main__":
    unittest.main()
