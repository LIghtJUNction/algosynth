"""Meta-search decisions, exact candidate traces, journaling, and resume safety."""

from contextlib import contextmanager, redirect_stdout
import copy
import io
import itertools
import json
from pathlib import Path
import tempfile
import time
import types
import unittest
from unittest import mock

from algosynth import meta_search as meta
from algosynth.model import evaluate, program_from_json
from algosynth.search_plan import DEFAULT_PLAN, SearchPlan


def oracle(task):
    grammar = program_from_json(task["grammar"])
    tested = 0
    found = []
    reason = "exhausted"
    for size in range(task["max_length"] + 1):
        for indices in itertools.product(range(len(grammar)), repeat=size):
            if tested >= task["max_candidates"]:
                return found, {"tested": tested, "matches": len(found), "reason": "candidate_limit"}
            tested += 1
            program = [grammar[index] for index in indices]
            if all(evaluate(program, x, y) == expected for x, y, expected in task["samples"]):
                found.append((program, {"type": "match", "indices": list(indices), "length": size, "tested": tested}))
                if len(found) >= task["max_matches"]:
                    return found, {"tested": tested, "matches": len(found), "reason": "match_limit"}
    return found, {"tested": tested, "matches": len(found), "reason": reason}


def paired(before, after, names=("large", "small")):
    return [{"baseline_ns": sum(before), "candidate_ns": sum(after),
             "tasks": [{"task": name, "baseline_ns": old, "candidate_ns": new}
                       for name, old, new in zip(names, before, after)]} for _ in range(3)]


class MetaSearchUnitTests(unittest.TestCase):
    def test_public_fixed_suite_has_separate_training_and_small_holdout(self):
        suite = meta.make_suite(10000)
        self.assertEqual(suite, meta.make_suite(10000))
        self.assertEqual([task["split"] for task in suite["tasks"]], ["train", "train", "holdout", "holdout"])
        self.assertNotEqual(suite["tasks"][0]["samples"], suite["tasks"][2]["samples"])
        self.assertLess(suite["tasks"][3]["max_candidates"], 10000)
        self.assertEqual(suite["scope"], "fixed_synthetic_search_acceptance_tasks")

    def test_promotion_needs_complete_holdout_and_preserves_small_task(self):
        training = paired([100, 100], [70, 70])
        held = paired([100, 100], [95, 95])
        self.assertTrue(meta.promotion_decision(training, held)["promote"])
        with self.assertRaisesRegex(ValueError, "all training and holdout"):
            meta.promotion_decision(training, held[:2])
        small_regression = paired([1000, 100], [700, 110])
        decision = meta.promotion_decision(training, small_regression)
        self.assertFalse(decision["promote"])
        self.assertFalse(decision["holdout_tasks"]["small"]["within_regression_limit"])
        not_three_percent = paired([103, 103], [100, 100])
        self.assertFalse(meta.promotion_decision(not_three_percent, [])["promote"])
        misleading = [{"baseline_ns": before, "candidate_ns": after}
                      for before, after in zip([100, 200, 300, 400, 500], [101, 201, 280, 401, 1])]
        self.assertFalse(meta.compare_rounds(misleading)["measured_faster"])

    def test_candidate_order_rank_and_hard_budget_with_speculation(self):
        task = meta.validation_tasks()[1]
        found, cpu_done = oracle(task)
        expected = meta.normalize_result(task, found, cpu_done)
        gpu_done = {**cpu_done, "tested": 3, "consumed": 2, "device_evaluated": 3,
                    "speculative_evaluations": 1, "selected_plan": DEFAULT_PLAN.to_json(),
                    "backend_selection": {"selected": "cuda"}, "sample_evaluations": 6,
                    "sample_mismatches": 0}
        self.assertEqual(meta.normalize_result(task, found, gpu_done, DEFAULT_PLAN), expected)
        for changed in ({**gpu_done, "tested": 6}, {**gpu_done, "consumed": 1}):
            with self.assertRaises(ValueError):
                meta.normalize_result(task, found, changed, DEFAULT_PLAN)
        wrong = copy.deepcopy(found)
        wrong[-1][1]["tested"] += 1
        with self.assertRaisesRegex(ValueError, "ordinal"):
            meta.normalize_result(task, wrong, gpu_done, DEFAULT_PLAN)
        reversed_matches = list(reversed(found))
        with self.assertRaisesRegex(ValueError, "ordinal"):
            meta.normalize_result(task, reversed_matches, gpu_done, DEFAULT_PLAN)

    def test_full_sample_strategy_requires_observable_full_work(self):
        task = meta.validation_tasks()[0]
        found, done = oracle(task)
        plan = SearchPlan(check_mode="full_samples")
        gpu = {**done, "consumed": done["tested"], "device_evaluated": done["tested"],
               "speculative_evaluations": 0, "selected_plan": plan.to_json(),
               "backend_selection": {"selected": "cuda"}, "sample_evaluations": done["tested"],
               "sample_mismatches": done["tested"]}
        with self.assertRaisesRegex(ValueError, "every sample"):
            meta.normalize_result(task, found, gpu, plan)

    def test_new_rounds_do_not_repeat_batch_grid(self):
        state = {"incumbent": DEFAULT_PLAN.to_json(), "used_batch_powers": [], "rounds_completed": 0}
        first = meta.next_round(state)
        self.assertEqual(len(first["plans"]), 48)
        second = meta.next_round(state)
        self.assertFalse({meta.object_hash(plan) for plan in first["plans"]} &
                         {meta.object_hash(plan) for plan in second["plans"]})
        seen = {meta.object_hash(plan) for plan in first["plans"] + second["plans"]}
        while True:
            current = meta.next_round(state)
            if current is None:
                break
            values = {meta.object_hash(plan) for plan in current["plans"]}
            self.assertFalse(seen & values)
            seen |= values
        self.assertEqual(len(seen), 368)

    def test_affinity_is_restored_on_exception(self):
        with mock.patch.object(meta.os, "sched_getaffinity", return_value={2, 4}, create=True), \
                mock.patch.object(meta.os, "sched_setaffinity", create=True) as setter:
            with self.assertRaisesRegex(RuntimeError, "stop"):
                with meta.cpu_affinity() as selected:
                    self.assertEqual(selected, 2)
                    raise RuntimeError("stop")
            self.assertEqual(setter.call_args_list, [mock.call(0, {2}), mock.call(0, {2, 4})])

    def test_journal_recovers_complete_observations_and_rejects_tampering(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "history.jsonl"
            journal = meta.Journal(path)
            journal.append({"type": "checkpoint", "state": {"generation": 1}})
            count, head = journal.count, journal.head
            journal.append({"type": "measurement", "elapsed_ns": 100})
            with path.open("ab") as output:
                output.write(b'{"interrupted":')
            restored = meta.Journal(path, count, head)
            self.assertEqual(restored.count, 2)
            self.assertEqual(restored.latest_state, {"generation": 1})
            self.assertTrue(path.with_name("history.partial.jsonl").exists())
            text = path.read_text().replace('"elapsed_ns":100', '"elapsed_ns":99')
            path.write_text(text)
            with self.assertRaisesRegex(ValueError, "hash chain"):
                meta.Journal(path, count, head)

    def test_measurement_calls_public_cuda_search_and_records_full_time(self):
        task = meta.validation_tasks()[1]
        found, cpu = oracle(task)
        done = {**cpu, "consumed": cpu["tested"], "device_evaluated": cpu["tested"],
                "speculative_evaluations": 0, "selected_plan": DEFAULT_PLAN.to_json(),
                "backend_selection": {"selected": "cuda"}, "sample_evaluations": cpu["tested"] * 2,
                "sample_mismatches": 0}
        with tempfile.TemporaryDirectory() as temporary:
            journal = meta.Journal(Path(temporary) / "history.jsonl")
            with mock.patch.object(meta, "search", return_value=(found, done)) as native, \
                    mock.patch.object(meta.time, "perf_counter_ns", side_effect=[100, 500]):
                result = meta.invoke(task, DEFAULT_PLAN, time.monotonic() + 30, journal, 1, "training", 0, "candidate")
            self.assertEqual(result["elapsed_ns"], 400)
            self.assertEqual(native.call_args.kwargs, {"backend": "cuda", "plan": DEFAULT_PLAN})
            self.assertEqual(journal.count, 1)


class MetaSearchResumeTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="algosynth-meta-test-")
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name) / "result"
        self.oracles = {task["name"]: meta.normalize_result(task, *oracle(task)) for task in meta.validation_tasks()}
        self.calls = []
        self.interrupt_holdout = False
        self.candidate_ns = 70
        self.source_version = "fixed"

        @contextmanager
        def affinity(_preferred=None):
            yield 3

        def proof(directory, _timeout):
            (directory / "Policy.lean").write_text(meta.policy_source())
            (directory / "policy-proof.log").write_text("mocked unit-test checker\n")
            return {"verified": True, "trust": "lean_kernel", "axioms": []}

        def invoke(task, plan, _deadline, journal, trial, phase, index, role):
            self.calls.append((phase, index, role, task["name"]))
            if phase == "holdout" and self.interrupt_holdout:
                journal.append({"type": "measurement", "complete": False, "reason": "unit_test_deadline"})
                raise meta.BudgetExpired("unit test interrupted incomplete held-out round")
            transcript = self.oracles.get(task["name"], {"matches": [], "reason": "candidate_limit", "consumed": task["max_candidates"]})
            elapsed = 100 if role == "baseline" else self.candidate_ns
            sequence = journal.append({"type": "measurement", "trial": trial, "phase": phase, "round": index,
                                       "role": role, "task": task["name"], "elapsed_ns": elapsed,
                                       "plan": plan.to_json(), "complete": True, "transcript": transcript})
            return {"elapsed_ns": elapsed, "transcript": transcript, "event": sequence}

        replacements = {
            "cpu_affinity": affinity,
            "audit_policy": proof,
            "cpu_oracles": lambda: self.oracles,
            "fingerprint": lambda suite, cpu: {"sources": self.source_version, "suite_sha256": meta.object_hash(suite),
                                               "cpu_affinity": cpu, "device": {"name": "unit-test-device"}},
            "invoke": invoke,
        }
        for name, value in replacements.items():
            patcher = mock.patch.object(meta, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_search(self, resume=False, **updates):
        values = dict(out=None if resume else str(self.directory), resume=str(self.directory) if resume else None,
                      rounds=1, max_trials=1, timeout=30, runs=3, candidates=256, proof_timeout=1)
        values.update(updates)
        output = io.StringIO()
        with redirect_stdout(output):
            code = meta.run(types.SimpleNamespace(**values))
        return code, json.loads(output.getvalue())

    def test_resume_retains_best_and_never_promotes_a_regression(self):
        code, report = self.run_search()
        self.assertEqual(code, 0)
        self.assertEqual(report["promotions_total"], 1)
        best = report["best_plan"]
        self.candidate_ns = 120
        code, resumed = self.run_search(resume=True)
        self.assertEqual(code, 1)
        self.assertTrue(resumed["resumed"])
        self.assertEqual(resumed["best_plan"], best)
        self.assertEqual(resumed["promotions_total"], 1)
        self.assertEqual(resumed["trials_completed"], 2)
        self.assertFalse(resumed["global_optimality_claim"])

    def test_incomplete_holdout_resumes_without_accepting_partial_results(self):
        self.interrupt_holdout = True
        code, interrupted = self.run_search()
        self.assertEqual(code, 1)
        self.assertEqual(interrupted["promotions_total"], 0)
        self.assertEqual(interrupted["trials_completed"], 0)
        self.assertEqual(len(interrupted["pending_trial"]["training"]), 3)
        self.assertEqual(interrupted["pending_trial"]["holdout"], [])
        self.assertEqual(interrupted["best_plan"], DEFAULT_PLAN.to_json())
        self.interrupt_holdout = False
        self.calls.clear()
        code, resumed = self.run_search(resume=True)
        self.assertEqual(code, 0)
        self.assertEqual(resumed["promotions_total"], 1)
        self.assertIsNone(resumed["pending_trial"])
        self.assertFalse(any(call[0] == "training" for call in self.calls))
        self.assertEqual(resumed["trials_started"], 1)
        self.assertEqual(resumed["trials_completed"], 1)

    def test_resume_rejects_changed_source_suite_and_best_artifact(self):
        self.run_search()
        self.source_version = "changed"
        with self.assertRaisesRegex(ValueError, "checkpoint source"):
            self.run_search(resume=True)
        self.source_version = "fixed"
        with self.assertRaisesRegex(ValueError, "saved task suite"):
            self.run_search(resume=True, candidates=257)
        (self.directory / "best-plan.json").write_text(json.dumps(DEFAULT_PLAN.to_json()))
        with self.assertRaisesRegex(ValueError, "best-plan"):
            self.run_search(resume=True)


if __name__ == "__main__":
    unittest.main()
