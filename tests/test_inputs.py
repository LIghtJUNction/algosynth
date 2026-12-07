import json
from pathlib import Path
import tempfile
import unittest

from algosynth.inputs import MASK, load_samples, uint64


class InputTests(unittest.TestCase):
    def test_exact_integer_domain(self):
        self.assertEqual(uint64("0007"), 7)
        self.assertEqual(uint64("0xffffffffffffffff"), MASK)
        for value in (True, 1.0, -1, 1 << 64, "nan", "1e3", "+1", "-1"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                uint64(value)

    def test_conflicts_and_duplicate_keys(self):
        cases = ["[]", '{"x":1}', '[{"x":0,"x":1,"y":0,"out":1}]',
                 '[{"x":0,"y":0,"out":1},{"x":0,"y":0,"out":2}]']
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "samples.json"
            for text in cases:
                path.write_text(text)
                with self.subTest(text=text), self.assertRaises(ValueError):
                    load_samples(path)
            path.write_text(json.dumps([{"x": 0, "y": 1, "out": 2}] * 2))
            self.assertEqual(load_samples(path), [(0, 1, 2)])


if __name__ == "__main__":
    unittest.main()
