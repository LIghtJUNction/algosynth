import itertools
from pathlib import Path
import unittest

from algosynth.backend import select_backend
from algosynth.model import Op, evaluate
from algosynth.search import search


class CudaSearchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        selected = select_backend("auto")
        if selected["selected"] != "cuda":
            raise unittest.SkipTest(selected.get("diagnostic", "CUDA device unavailable"))

    def compare(self, grammar, samples, max_length=2, max_candidates=10000, max_matches=10000):
        cpu, cdone = search(grammar, samples, max_length, max_candidates, 20, max_matches,
                            backend="cpu")
        gpu, gdone = search(grammar, samples, max_length, max_candidates, 20, max_matches,
                            backend="cuda")
        self.assertEqual([(program, row["tested"]) for program, row in gpu],
                         [(program, row["tested"]) for program, row in cpu])
        self.assertEqual(gdone["reason"], cdone["reason"])
        self.assertEqual(gdone["matches"], cdone["matches"])
        self.assertLessEqual(gdone["tested"], max_candidates)
        self.assertEqual(gdone["tested"], gdone["device_evaluated"])
        self.assertEqual(gdone["tested"] - gdone["consumed"], gdone["speculative_evaluations"])
        if cdone["reason"] != "match_limit":
            self.assertEqual(gdone["tested"], cdone["tested"])
        else:
            self.assertEqual(gdone["consumed"], cdone["tested"])
        return gdone

    def test_all_opcodes_after_nonidentity_prefix(self):
        pairs = [(0, 0), (1, (1 << 64) - 1), ((1 << 64) - 1, 3),
                 (1 << 63, 17), (0x123456789ABCDEF0, 0xFEDCBA9876543210)]
        for code in range(31):
            with self.subTest(code=code):
                arg = 8 if code >= 27 else (65 if code >= 23 else (1 << 64) - 1)
                grammar = [Op(2, (1 << 64) - 3), Op(code, arg)]
                samples = [(x, y, evaluate(grammar, x, y)) for x, y in pairs]
                self.compare(grammar, samples)

    def test_order_limits_and_speculative_accounting(self):
        grammar = [Op(0), Op(5, 1), Op(13)]
        for maximum in (0, 1, 2, 5, 12, 13, 14):
            with self.subTest(maximum=maximum):
                self.compare(grammar, [(0, 9, 100)], max_candidates=maximum)
        done = self.compare(grammar, [(1, 0, 1)], max_matches=2)
        self.assertGreater(done["speculative_evaluations"], 0)
        self.compare(grammar, [(1, 0, 1)], max_matches=0)
        self.compare([], [(1, 0, 1)], max_length=16)

    def test_zero_timeout_and_random_mixed_programs(self):
        matches, done = search([Op(0)], [(1, 2, 1)], 16, 1000000, 0, 10, backend="cuda")
        self.assertEqual(matches, [])
        self.assertEqual(done["reason"], "timeout")
        self.assertEqual(done["tested"], 0)
        grammar = [Op(5, 7), Op(13), Op(25, 0), Op(26, 63), Op(11, 3)]
        pairs = [(0, 0), (1, 2), ((1 << 64) - 1, 1), (0xAA55AA55, 0x33333333)]
        samples = [(x, y, evaluate([grammar[1], grammar[0], grammar[4]], x, y))
                   for x, y in pairs]
        self.compare(grammar, samples, max_length=3)


if __name__ == "__main__":
    unittest.main()
