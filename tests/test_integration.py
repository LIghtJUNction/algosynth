import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from algosynth.model import Op
from algosynth.proof import ROOT, certificate_source, check_certificate

HAS_LEAN = bool(shutil.which(os.environ.get("ALGOSYNTH_LAKE", "lake")))


@unittest.skipUnless(HAS_LEAN, "Lean toolchain required for integration checks")
class IntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)

    def command(self, *args, code=0):
        result = subprocess.run([sys.executable, "-m", "algosynth", *map(str, args)],
                                cwd=ROOT, capture_output=True, text=True, timeout=180)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        return json.loads(result.stdout or result.stderr)

    def test_synthesis_and_tampered_assembly(self):
        out = self.directory / "xor"
        report = self.command("synth", ROOT / "examples/xor.json", "--out", out,
                              "--max-length", 1, "--max-matches", 1)
        self.assertEqual(report["proof"]["scope"], "examples")
        self.command("verify", out)
        source = out / "candidate.s"
        source.write_text(source.read_text().replace("xorq", "orq"))
        error = self.command("verify", out, code=2)
        self.assertIn("artifact changed", error["error"])

    def test_universal_assembly_and_theorem(self):
        out = self.directory / "affine"
        report = self.command("optimize", ROOT / "examples/affine.s", "--out", out,
                              "--max-length", 1, "--max-matches", 4,
                              "--benchmark-iterations", 10000, "--benchmark-runs", 3)
        self.assertEqual(report["proof"]["scope"], "all_inputs")
        self.assertIn("speedup", report["benchmark"])
        self.command("verify", out)
        report_path = out / "report.json"
        original = report_path.read_text()
        del report["files"]["reference.s"]
        report_path.write_text(json.dumps(report))
        error = self.command("verify", out, code=2)
        self.assertIn("missing required files", error["error"])
        report_path.write_text(original)
        proof = self.directory / "theorem"
        result = self.command("prove", ROOT / "examples/Statement.lean", "--goal", "Goal.statement",
                              "--out", proof, "--timeout", 60)
        self.assertEqual(result["status"], "proved")
        self.command("verify", proof)

    def test_oracle_and_lean_reference(self):
        out = self.directory / "oracle"
        report = self.command("optimize", ROOT / "examples/oracle.py", "--format", "oracle",
                              "--spec", ROOT / "examples/Reference.lean", "--out", out,
                              "--operations", "xor,add", "--constants", "7",
                              "--max-length", 2, "--max-matches", 2,
                              "--oracle-repeats", 1, "--benchmark-runs", 1)
        self.assertEqual(report["proof"]["scope"], "all_inputs")
        self.assertEqual(report["reference"]["relation_to_spec"], "sample_checked")
        self.assertEqual(report["benchmark"]["mode"], "end_to_end_stdio")
        self.command("verify", out)

    def test_native_lean_reference(self):
        out = self.directory / "lean"
        report = self.command("optimize", ROOT / "examples/Reference.lean", "--format", "lean",
                              "--out", out, "--operations", "xor,add", "--constants", "7",
                              "--max-length", 2, "--max-matches", 2,
                              "--oracle-repeats", 1, "--benchmark-runs", 1)
        self.assertEqual(report["proof"]["scope"], "all_inputs")
        self.assertEqual(report["benchmark"]["mode"], "end_to_end_stdio")
        self.command("verify", out)

    def test_false_equivalence_and_custom_axiom(self):
        text, _ = certificate_source([Op(19)], [(3, 5, 7)], [Op(13)])
        result = check_certificate(text, self.directory / "False.lean", 15)
        self.assertFalse(result["verified"])
        bad = "import Std\naxiom invented : False\ndef reference (x y : BitVec 64) : BitVec 64 := False.elim invented\n"
        text, _ = certificate_source([], [(0, 0, 0)], spec_text=bad)
        result = check_certificate(text, self.directory / "Axiom.lean", 15)
        self.assertFalse(result["verified"])
        missing = "import AlgSynth\nrun_cmd AlgSynth.auditTheorem `NoSuchTheorem\n"
        result = check_certificate(missing, self.directory / "Missing.lean", 15)
        self.assertFalse(result["verified"])

    def test_exhausted_budget_is_not_success(self):
        out = self.directory / "budget"
        report = self.command("synth", ROOT / "examples/xor.json", "--out", out,
                              "--max-candidates", 0, code=1)
        self.assertEqual(report["status"], "no_verified_candidate")
        self.assertEqual(report["search"]["reason"], "candidate_limit")
        self.assertFalse((out / "candidate.s").exists())

    def test_loop_optimization_and_bound_reference(self):
        out = self.directory / "loop-optimize"
        report = self.command("optimize-loop", ROOT / "examples/loops/sum_times_eight.json",
                              "--out", out, "--max-length", 2,
                              "--benchmark-iterations", 10000, "--benchmark-runs", 3)
        self.assertEqual(report["proof"]["scope"], "all_inputs")
        self.assertEqual(report["benchmark"]["mode"], "native_structured_function_calls")
        verified = self.command("verify", out)
        self.assertIs(verified["benchmark_remeasured"], False)
        report_path = out / "report.json"
        original = report_path.read_text()
        forged = json.loads(original)
        forged["status"] = "measured_improvement"
        benchmark = forged["benchmark"]
        benchmark.update(baseline_ns_per_call=[100.0] * benchmark["runs"],
                         candidate_ns_per_call=[200.0] * benchmark["runs"],
                         baseline_median_ns=100.0, candidate_median_ns=200.0,
                         speedup=0.5, paired_faster_runs=0, measured_faster=True)
        report_path.write_text(json.dumps(forged))
        error = self.command("verify", out, code=2)
        self.assertIn("benchmark", error["error"])
        for field in ("sample_count", "array_lengths", "measured_calls_per_implementation", "expected_digest"):
            forged = json.loads(original)
            if field == "array_lengths":
                forged["benchmark"][field][0] += 1
            else:
                forged["benchmark"][field] += 1
            report_path.write_text(json.dumps(forged))
            error = self.command("verify", out, code=2)
            self.assertIn("benchmark", error["error"])
        report_path.write_text(original)
        del report["files"]["reference.json"]
        (out / "report.json").write_text(json.dumps(report))
        error = self.command("verify", out, code=2)
        self.assertIn("manifest", error["error"])

    def test_loop_example_synthesis_and_inductive_proof_search(self):
        out = self.directory / "loop-examples"
        report = self.command("synth-loop", ROOT / "examples/loops/infer_conditional_count.json",
                              "--out", out, "--max-length", 2)
        self.assertEqual(report["proof"]["scope"], "examples")
        self.command("verify", out)
        proof = self.directory / "induction"
        report = self.command("prove", ROOT / "examples/proofs/Induction.lean", "--out", proof,
                              "--goal", "Recurrence.statement", "--max-depth", 1,
                              "--tactics", ROOT / "examples/proofs/induction-tactics.json")
        self.assertEqual(report["status"], "proved")
        self.assertIn("induction", report["tactic"])
        self.command("verify", proof)


if __name__ == "__main__":
    unittest.main()
