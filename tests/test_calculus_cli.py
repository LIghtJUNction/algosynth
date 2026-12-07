import contextlib
import copy
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from algosynth import calculus_cli
from algosynth.cli import main
from algosynth.proof import ROOT


class CalculusArtifactTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name) / "search"
        with contextlib.redirect_stdout(io.StringIO()):
            status = main(["solve-calculus", str(ROOT / "examples/calculus/x_exp_definite.json"),
                           "--out", str(self.directory), "--backend", "cpu", "--search-only",
                           "--numerator-bound", "2"])
        self.assertEqual(status, 0)
        self.report = json.loads((self.directory / "report.json").read_text())

    def test_search_only_is_not_a_lean_certificate(self):
        problem, system, candidates = calculus_cli._load(self.directory, self.report)
        self.assertEqual(self.report["status"], "candidate_unverified")
        self.assertEqual(candidates, [{"rank": 8, "numerators": [-1, 1]}])
        self.assertFalse((self.directory / "Certificate.lean").exists())
        self.assertEqual(calculus_cli._solution(problem, system, candidates[0])["answer"], "1")
        self.assertNotIn("solution", json.loads((self.directory / "problem.json").read_text()))
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(main(["verify", str(self.directory)]), 2)

    def test_rehashed_wrong_candidate_and_false_counts_are_rejected(self):
        report = copy.deepcopy(self.report)
        report["search"]["tested"] = report["search"]["consumed"] = 0
        with self.assertRaises(ValueError):
            calculus_cli._load(self.directory, report)
        report = copy.deepcopy(self.report)
        report["search_configuration"]["max_candidates"] = True
        with self.assertRaises(ValueError):
            calculus_cli._load(self.directory, report)
        path = self.directory / "candidates.json"
        path.write_text('[{"rank": 7, "numerators": [1, 1]}]')
        report = copy.deepcopy(self.report)
        report["files"]["candidates.json"] = calculus_cli._digest(path)
        with self.assertRaisesRegex(ValueError, "derivative identity"):
            calculus_cli._load(self.directory, report)

    def test_staged_certification_binds_readable_answer_and_scope(self):
        proof = {"verified": True, "axioms": ["propext"], "trust": "lean_kernel", "log": "test-only proof result"}
        environment = {"test_environment": True}
        # This test checks the artifact boundary; real Mathlib acceptance is
        # separately opt-in and never inferred from this mock proof response.
        with patch.object(calculus_cli, "describe_project", return_value=environment), \
                patch.object(calculus_cli, "check_certificate", return_value=proof), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(calculus_cli._certify(self.directory, self.report, "unused", 1, 10), 0)
            report = json.loads((self.directory / "report.json").read_text())
            self.assertEqual(calculus_cli.verify(self.directory, report, 10, "unused"), 0)
            tampered = copy.deepcopy(report)
            tampered["proof"]["scope"] = "examples"
            with self.assertRaisesRegex(ValueError, "scope"):
                calculus_cli.verify(self.directory, tampered, 10, "unused")
            path = self.directory / "solution.txt"
            path.write_text(path.read_text().replace("Answer: 1", "Answer: 999"))
            report["files"]["solution.txt"] = calculus_cli._digest(path)
            with self.assertRaisesRegex(ValueError, "readable calculus solution"):
                calculus_cli.verify(self.directory, report, 10, "unused")

    def test_finite_budget_preserves_unknown(self):
        directory = Path(self.temporary.name) / "limited"
        with contextlib.redirect_stdout(io.StringIO()):
            status = main(["solve-calculus", str(ROOT / "examples/calculus/x_exp_definite.json"),
                           "--out", str(directory), "--backend", "cpu", "--search-only",
                           "--numerator-bound", "2", "--max-candidates", "7"])
        self.assertEqual(status, 1)
        report = json.loads((directory / "report.json").read_text())
        self.assertEqual(report["status"], "unknown")
        self.assertEqual(report["search"]["tested"], 7)
        self.assertEqual(report["candidate_count"], 0)
        calculus_cli._load(directory, report)


if __name__ == "__main__":
    unittest.main()
