"""Typed grammar search, native code generation, and the Lean proof boundary."""

import copy
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

from algosynth.cli import digest
from algosynth.generic_cli import (
    MODEL_FILES, PROTOCOL, RESULT_FILES, candidate_source,
    certificate_source, parse_search_output, run_benchmark, summarize_benchmark,
    validate_metadata, verify,
)
from algosynth.process import run as run_process
from algosynth.proof import ROOT, check_certificate, ensure_lean


HAS_LEAN = bool(shutil.which(os.environ.get("ALGOSYNTH_LAKE") or os.environ.get("LAKE") or "lake"))
EXAMPLES = ROOT / "examples/generic"


def metadata(mode="examples", budget=None):
    return {
        "type": "metadata", "protocol": PROTOCOL, "mode": mode, "sample_count": 5,
        "proof_names": {"input_type": "ListMap.Input", "output_type": "ListMap.Output",
                        "candidate_type": "ListMap.Candidate", "evaluate": "ListMap.evaluate",
                        "examples": "ListMap.examples",
                        "reference": "ListMap.reference" if mode == "reference" else None},
        "budget": budget or {"max_size": 2, "max_candidates": 21, "timeout_ms": 10000, "max_matches": 1},
    }


def match():
    return {"type": "match", "term": "([ListMap.Operation.increment, ListMap.Operation.double] : ListMap.Candidate)",
            "size": 2, "index": 1, "tested": 7}


def candidate_record(mode="examples"):
    return {"protocol": PROTOCOL, "problem": "ListMap.referenceTask" if mode == "reference" else "problem",
            "metadata": metadata(mode), "candidate": match(),
            "tactic": ("intro input\napply ListMap.recursive_map_correct\nintro value\nrfl"
                       if mode == "reference" else "decide +kernel")}


def raw_benchmark(reference=None, candidate=None):
    reference = [100, 100, 100] if reference is None else reference
    candidate = [80, 80, 80] if candidate is None else candidate
    return {"type": "benchmark", "protocol": PROTOCOL, "mode": "native_generic_evaluators",
            "timing_scope": "evaluator_and_identical_input_selection_equality_loop",
            "reference_ns": reference, "candidate_ns": candidate,
            "iterations": 10, "runs": len(reference), "sample_count": 5, "warmup_iterations": 10}


class GenericProtocolTests(unittest.TestCase):
    def test_certificate_binds_actual_problem_grammar_scope_and_metadata(self):
        source = (EXAMPLES / "ListMap.lean").read_text()
        record = candidate_record()
        text, scope = certificate_source(source, record)
        self.assertEqual(scope, "examples")
        self.assertIn("AlgSynth.Generic.Correct (_root_.problem)", text)
        self.assertIn("Generic.Problem _root_.ListMap.Input _root_.ListMap.Output _root_.ListMap.Candidate", text)
        self.assertIn(".grammar.layer 2).candidateAt 1", text)
        self.assertIn("1 < ((_root_.problem).grammar.layer 2).count", text)
        self.assertIn("7 = ((_root_.List.range 2).foldl", text)
        self.assertIn('("examples", 5) := by rfl', text)
        self.assertIn("row ∈ _root_.ListMap.examples", text)
        self.assertEqual(text.count("auditTheorem `AlgSynthCertificate."), 5)
        native = candidate_source(source, record)
        self.assertIn("@[export algosynth_synthesized]", native)
        self.assertIn("(_root_.problem).evaluate _root_.AlgSynthCertificate.candidate input", native)
        universal, scope = certificate_source(source, candidate_record("reference"))
        self.assertEqual(scope, "all_inputs")
        self.assertIn("change ∀ input : _root_.ListMap.Input", universal)
        self.assertIn("= _root_.ListMap.reference input", universal)

    def test_reserved_namespace_and_wrong_reference_metadata_rejected(self):
        record = candidate_record()
        with self.assertRaisesRegex(ValueError, "reserved"):
            candidate_source("namespace AlgSynthCertificate\nend AlgSynthCertificate", record)
        record["metadata"]["proof_names"]["reference"] = "ListMap.reference"
        with self.assertRaisesRegex(ValueError, "examples-only"):
            validate_metadata(record["metadata"])
        record = candidate_record("reference")
        record["metadata"]["proof_names"]["input_type"] = "Nat\naxiom bad : False"
        with self.assertRaisesRegex(ValueError, "declaration"):
            validate_metadata(record["metadata"])

    def test_protocol_counts_budget_and_partial_timeout(self):
        meta = metadata()
        end = {"type": "done", "reason": "match_limit", "tested": 7, "matches": 1, "elapsed_ms": 1}
        output = "\n".join(json.dumps(row) for row in (meta, match(), end)) + "\n"
        observed, candidates, done = parse_search_output(output, expected_budget=meta["budget"])
        self.assertEqual(observed, meta)
        self.assertEqual(candidates, [match()])
        self.assertEqual(done, end)
        bad_end = {**end, "tested": 6}
        with self.assertRaisesRegex(ValueError, "counts"):
            parse_search_output("\n".join(json.dumps(row) for row in (meta, match(), bad_end)))
        with self.assertRaisesRegex(ValueError, "budget"):
            parse_search_output(output, expected_budget={**meta["budget"], "max_candidates": 0})
        partial = "\n".join(json.dumps(row) for row in (meta, match())) + '\n{"type":"'
        _, candidates, done = parse_search_output(partial, timed_out=True)
        self.assertEqual(candidates, [match()])
        self.assertEqual(done["reason"], "parent_timeout")
        self.assertIsNone(done["tested"])
        self.assertEqual(done["last_match_tested"], 7)
        with self.assertRaisesRegex(ValueError, "completion"):
            parse_search_output(json.dumps(meta) + "\n")

    def test_benchmark_requires_median_and_paired_majority(self):
        self.assertTrue(summarize_benchmark(raw_benchmark())["faster"])
        self.assertFalse(summarize_benchmark(raw_benchmark(candidate=[99, 99, 99]))["faster"])
        boundary = summarize_benchmark(raw_benchmark(candidate=[97, 97, 97]))
        self.assertTrue(boundary["measured_faster"])
        self.assertEqual(boundary["minimum_time_reduction_fraction"], 0.03)
        self.assertFalse(summarize_benchmark(raw_benchmark([103, 103, 103], [100, 100, 100]))["measured_faster"])
        misleading_median = raw_benchmark([100, 200, 300, 400, 500], [101, 201, 280, 401, 1])
        checked = summarize_benchmark(misleading_median)
        self.assertGreater(checked["speedup"], 1.03)
        self.assertEqual(checked["paired_wins"], 2)
        self.assertFalse(checked["faster"])
        with self.assertRaisesRegex(ValueError, "positive"):
            summarize_benchmark(raw_benchmark(candidate=[0, 1, 2]))

    def test_native_benchmark_restores_affinity_after_timeout(self):
        args = types.SimpleNamespace(benchmark_iterations=10, benchmark_runs=3, proof_timeout=1)
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary)
            with mock.patch("algosynth.generic_cli.compile_native", return_value=work / "benchmark"), \
                    mock.patch("algosynth.generic_cli.os.sched_getaffinity", return_value={2, 4}, create=True), \
                    mock.patch("algosynth.generic_cli.os.sched_setaffinity", create=True) as affinity, \
                    mock.patch("algosynth.generic_cli.run_process", side_effect=subprocess.TimeoutExpired("benchmark", 1)):
                with self.assertRaises(subprocess.TimeoutExpired):
                    run_benchmark((EXAMPLES / "ListMap.lean").read_text(), candidate_record("reference"), args, work)
                self.assertEqual(affinity.call_args_list, [mock.call(0, {2}), mock.call(0, {2, 4})])

    def test_verify_refuses_partial_required_manifest_before_lean(self):
        report = {"mode": "search-lean", "status": "verified_candidate",
                  "model_sha256": digest(ROOT / "AlgSynth/Model.lean"),
                  "models": {name: digest(ROOT / name) for name in MODEL_FILES},
                  "files": {"Certificate.lean": "not-a-hash"}}
        with tempfile.TemporaryDirectory() as temporary:
            with mock.patch("algosynth.generic_cli.check_certificate") as checker:
                with self.assertRaisesRegex(ValueError, "required files"):
                    verify(temporary, report, 5)
                checker.assert_not_called()


@unittest.skipUnless(HAS_LEAN, "Lean toolchain required for generic native integration checks")
class GenericIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        ensure_lean()

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="algosynth-generic-tests-")
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)

    def command(self, *arguments, code=0):
        completed = run_process([sys.executable, "-m", "algosynth", *map(str, arguments)],
                                cwd=ROOT, text=True, capture_output=True, timeout=180)
        self.assertEqual(completed.returncode, code, completed.stdout + completed.stderr)
        return json.loads(completed.stdout if code != 2 else completed.stderr)

    def check(self, record, source=None, name="Certificate"):
        source = (EXAMPLES / "ListMap.lean").read_text() if source is None else source
        text, _ = certificate_source(source, record)
        return check_certificate(text, self.directory / f"{name}.lean", 30)

    def test_list_examples_native_search_export_verify_and_scope_tamper(self):
        output = self.directory / "list-result"
        report = self.command("search-lean", EXAMPLES / "ListMap.lean", "--out", output,
                              "--max-size", 2, "--max-matches", 1, "--max-candidates", 21,
                              "--tactics", EXAMPLES / "ListMap.tactics.json", "--no-benchmark")
        self.assertEqual(report["status"], "verified_candidate")
        self.assertEqual(report["proof"]["scope"], "examples")
        self.assertIsNone(report["benchmark"])
        self.assertEqual(report["candidate"], match())
        self.assertEqual(set(report["files"]), set(RESULT_FILES))
        self.assertIn("algosynth_synthesized", (output / "candidate.s").read_text())
        verified = self.command("verify", output)
        self.assertEqual(verified["scope"], "examples")
        self.assertTrue(verified["native_check"]["assembly_recompiled"])
        report["proof"]["scope"] = "all_inputs"
        (output / "report.json").write_text(json.dumps(report))
        error = self.command("verify", output, code=2)
        self.assertIn("scope", error["error"])

    def test_array_reference_universal_proof_and_native_benchmark(self):
        output = self.directory / "array-result"
        report = self.command("search-lean", EXAMPLES / "ArrayFold.lean", "--out", output,
                              "--max-size", 1, "--max-matches", 1, "--max-candidates", 10,
                              "--tactics", EXAMPLES / "ArrayFold.tactics.json",
                              "--benchmark-iterations", 100, "--benchmark-runs", 3)
        self.assertEqual(report["proof"]["scope"], "all_inputs")
        self.assertEqual(report["proof"]["trust"], "lean_kernel")
        self.assertEqual((report["candidate"]["size"], report["candidate"]["index"]), (1, 3))
        benchmark = report["benchmark"]
        self.assertEqual(benchmark["mode"], "native_generic_evaluators")
        self.assertEqual(benchmark["sample_count"], 6)
        self.assertEqual(len(benchmark["candidate_ns"]), 3)
        self.assertEqual(len(benchmark["reference_ns"]), 3)
        self.assertEqual(report["status"] == "measured_improvement", benchmark["faster"])
        self.command("verify", output)

    def test_recursive_universal_proof_and_wrong_metadata_or_enumeration_rejected(self):
        record = candidate_record("reference")
        checked = self.check(record)
        self.assertTrue(checked["verified"], checked["log"])
        self.assertNotIn("sorryAx", checked["axioms"])
        self.assertEqual(checked["trust"], "lean_kernel")
        mutations = []
        wrong_index = copy.deepcopy(record)
        wrong_index["candidate"]["index"] = 0
        mutations.append(("WrongIndex", wrong_index))
        wrong_rank = copy.deepcopy(record)
        wrong_rank["candidate"]["tested"] += 1
        mutations.append(("WrongRank", wrong_rank))
        wrong_type = copy.deepcopy(record)
        wrong_type["metadata"]["proof_names"]["input_type"] = "Nat"
        mutations.append(("WrongType", wrong_type))
        wrong_output = copy.deepcopy(record)
        wrong_output["metadata"]["proof_names"]["output_type"] = "Int"
        mutations.append(("WrongOutput", wrong_output))
        wrong_evaluator = copy.deepcopy(record)
        wrong_evaluator["metadata"]["proof_names"]["evaluate"] = "ListMap.applyOperations"
        mutations.append(("WrongEvaluator", wrong_evaluator))
        wrong_count = copy.deepcopy(record)
        wrong_count["metadata"]["sample_count"] += 1
        mutations.append(("WrongCount", wrong_count))
        for name, changed in mutations:
            with self.subTest(name=name):
                rejected = self.check(changed, name=name)
                self.assertFalse(rejected["verified"], rejected["log"])
        malformed_layer = (EXAMPLES / "ListMap.lean").read_text().replace(
            "grammar := { layer := AlgSynth.Generic.Layer.sequences operations, render }",
            "grammar := { layer := fun size => { count := 0, "
            "candidateAt := (AlgSynth.Generic.Layer.sequences operations size).candidateAt }, render }")
        # Its getter still returns the right AST at index 1, but count=0 makes
        # that index unreachable by the actual native enumerator.
        rejected = self.check(record, source=malformed_layer, name="OutOfDomain")
        self.assertFalse(rejected["verified"], rejected["log"])

    def test_permissive_equal_screen_does_not_create_a_false_certificate(self):
        source = (EXAMPLES / "ListMap.lean").read_text().replace("equal := (· == ·)", "equal := fun _ _ => true")
        path = self.directory / "Permissive.lean"
        path.write_text(source)
        output = self.directory / "permissive-result"
        report = self.command("search-lean", path, "--out", output,
                              "--max-size", 2, "--max-matches", 1, "--max-candidates", 21,
                              "--tactics", EXAMPLES / "ListMap.tactics.json", "--no-benchmark", code=1)
        self.assertEqual(report["status"], "no_verified_candidate")
        self.assertFalse(report["proof_attempts"][0]["verified"])
        self.assertFalse((output / "candidate.s").exists())

    def test_zero_budget_is_not_success(self):
        output = self.directory / "zero-budget"
        report = self.command("search-lean", EXAMPLES / "ListMap.lean", "--out", output,
                              "--max-candidates", 0, "--no-benchmark", code=1)
        self.assertEqual(report["status"], "no_verified_candidate")
        self.assertEqual(report["search"]["reason"], "candidate_limit")
        self.assertEqual(report["search"]["tested"], 0)
        self.assertFalse(report["proof_attempts"])


if __name__ == "__main__":
    unittest.main()
