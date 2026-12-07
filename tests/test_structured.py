from dataclasses import replace
import itertools
import json
import os
from pathlib import Path
import platform
import random
import shutil
import tempfile
import unittest

from algosynth.backend import build_cuda
from algosynth.model import MASK
from algosynth.process import run as run_process
from algosynth.structured import (
    ARITY, OP_NAMES, Instruction, Machine, Operand, benchmark, check_native,
    emit_assembly, evaluate, execute_body, grammar_from_json, load_problem,
    machine_from_json, machine_to_json, operand_from_json, samples_from_json, search,
)


ROOT = Path(__file__).resolve().parents[1]
NATIVE = platform.system() == "Linux" and platform.machine().lower() in ("x86_64", "amd64") and shutil.which("cc")


def const(value):
    return Operand("const", value)


def reg(index):
    return Operand("reg", index)


def param(index):
    return Operand("param", index)


ITEM = Operand("item")


class StructuredModelTests(unittest.TestCase):
    def test_empty_arrays_multiple_parameters_and_index(self):
        machine = Machine(2, (param(0), param(1), Operand("length")), (
            Instruction("add", 0, (reg(0), ITEM)),
            Instruction("add", 1, (reg(1), Operand("index"))),
            Instruction("add", 2, (reg(0), reg(1))),
        ), result=2)
        self.assertEqual(evaluate(machine, [], [13, 7]), 0)
        self.assertEqual(evaluate(machine, [2, 3, 5], [13, 7]), 33)
        self.assertEqual(evaluate(machine, list(range(257)), [0, 0]), 65792)
        self.assertEqual(machine_from_json(machine_to_json(machine)), machine)

    def test_sequential_assignments_and_select(self):
        machine = Machine(0, (const(1), const(11)), (
            Instruction("select", 0, (reg(0), ITEM, reg(1))),
            Instruction("add", 1, (reg(0), reg(1))),
        ), result=1)
        self.assertEqual(execute_body(machine, [1, 11], 7, 0, 1, []), (7, 18))
        self.assertEqual(execute_body(machine, [0, 11], 7, 0, 1, []), (11, 22))
        self.assertEqual(evaluate(machine, [7, 0, 9], []), 36)

    def test_json_and_examples_reject_ambiguous_state(self):
        machine = Machine(1, (param(0),), ())
        samples = samples_from_json([
            {"values": [], "parameters": ["0xffffffffffffffff"], "output": str(MASK)},
            {"values": [], "parameters": [MASK], "output": MASK},
        ], machine)
        self.assertEqual(len(samples), 1)
        for values in ([{"values": [], "parameters": [0], "output": 0}, {"values": [], "parameters": [0], "output": 1}],
                       [{"values": [], "parameters": [], "output": 0}],
                       [{"values": [True], "parameters": [0], "output": 0}],
                       [{"values": [], "parameters": [0], "output": 0, "extra": 0}], []):
            with self.subTest(values=values), self.assertRaises(ValueError):
                samples_from_json(values, machine)
        for operand in ({"reg": True}, {"reg": "0"}, {"item": 1}, {"index": False}, {"const": MASK + 1}, {"reg": 0, "const": 0}):
            with self.subTest(operand=operand), self.assertRaises(ValueError):
                operand_from_json(operand)
        for initial in ((ITEM,), (reg(0),), (param(1),)):
            with self.subTest(initial=initial), self.assertRaises(ValueError):
                Machine(1, initial, ())
        with self.assertRaises(ValueError):
            machine.with_body([Instruction("add", 1, (reg(0), ITEM))])
        with self.assertRaises(ValueError):
            machine.with_body([Instruction("add", 0, (reg(1), ITEM))])
        with self.assertRaises(ValueError):
            grammar_from_json([{"op": "add", "dst": 0, "args": [{"reg": 0}]}], machine)

    def test_checked_in_examples_match_their_reference(self):
        for path in sorted((ROOT / "examples/loops").glob("*.json")):
            if path.name.startswith("infer_"):
                continue
            machine, _, samples = load_problem(path)
            with self.subTest(path=path.name):
                self.assertTrue(all(evaluate(machine, row["values"], row["parameters"]) == row["output"] for row in samples))


@unittest.skipUnless(NATIVE, "native structured validation requires Linux x86-64 and cc")
class StructuredNativeTests(unittest.TestCase):
    def assert_accounting(self, record):
        self.assertEqual(record["tested"], record["launched_candidates"])
        self.assertEqual(record["completed_candidates"] + record["unfinished_candidates"], record["tested"])
        self.assertLessEqual(record["consumed"], record["completed_candidates"])
        self.assertEqual(record["speculative_evaluations"], record["completed_candidates"] - record["consumed"])
        self.assertEqual(record["unconsumed_candidates"], record["speculative_evaluations"] + record["unfinished_candidates"])
        self.assertEqual(record["timeout_scope"], "search_only_excludes_setup")
        self.assertGreaterEqual(record["setup_ms"], 0)
        self.assertAlmostEqual(record["total_elapsed_ms"], record["setup_ms"] + record["elapsed_ms"], places=2)

    def test_every_operation_matches_native_and_keeps_inputs(self):
        rng = random.Random(0x51CE)
        inputs = [([], [1, 2]), ([0], [0, MASK]), ([MASK, 1 << 63, 0, 63, 64], [MASK, 1]),
                  (list(range(257)), [64, 17])]
        inputs.extend(([rng.getrandbits(64) for _ in range(5)], [rng.getrandbits(64), rng.getrandbits(64)]) for _ in range(3))
        with tempfile.TemporaryDirectory() as temporary:
            for op in OP_NAMES:
                args = (ITEM,) if ARITY[op] == 1 else (ITEM, param(0)) if ARITY[op] == 2 else (ITEM, param(0), param(1))
                machine = Machine(2, (const(9), param(0), param(1)), (Instruction(op, 0, args),))
                rows = [{"values": values, "parameters": params, "output": evaluate(machine, values, params)} for values, params in inputs]
                with self.subTest(op=op):
                    result = check_native(machine, rows, Path(temporary) / op)
                    self.assertEqual(result["checked_samples"], len(rows))
                    self.assertEqual(result["array_lengths"], [len(row["values"]) for row in rows])

    def test_multiregister_state_and_all_operand_sources(self):
        machine = Machine(2, (param(0), param(1), Operand("length"), const(MASK)), (
            Instruction("add", 0, (reg(0), ITEM)),
            Instruction("xor", 1, (reg(1), Operand("index"))),
            Instruction("add", 2, (reg(0), reg(1))),
            Instruction("select", 3, (reg(2), reg(2), const(MASK))),
        ), result=3)
        cases = [([], [0, 0]), ([1, MASK, 3], [2, 7]), (list(range(129)), [MASK, 1 << 63])]
        rows = [{"values": values, "parameters": params, "output": evaluate(machine, values, params)} for values, params in cases]
        with tempfile.TemporaryDirectory() as temporary:
            check_native(machine, rows, Path(temporary))

    def test_enumeration_matches_exact_python_product_and_budgets(self):
        machine = Machine(1, (param(0), const(0)), ())
        grammar = [Instruction("add", 0, (reg(0), ITEM)), Instruction("mul", 1, (ITEM, const(2))), Instruction("add", 0, (reg(0), reg(1)))]
        inputs = [([], [7]), ([1, 3], [0]), ([MASK, 1], [9])]
        samples = [{"values": values, "parameters": params, "output": (params[0] + sum(values) * 2) & MASK} for values, params in inputs]
        expected = []
        for length in range(3):
            for indices in itertools.product(range(len(grammar)), repeat=length):
                candidate = machine.with_body([grammar[index] for index in indices])
                if all(evaluate(candidate, row["values"], row["parameters"]) == row["output"] for row in samples):
                    expected.append(list(indices))
        matches, terminal = search(machine, grammar, samples, 2, 100, 5, 100, backend="cpu")
        self.assertEqual([record["indices"] for _, record in matches], expected)
        self.assertEqual(terminal["tested"], 13)
        self.assertEqual(terminal["reason"], "exhausted")
        self.assertEqual(terminal["speculative_evaluations"], 0)
        self.assert_accounting(terminal)
        _, limited = search(machine, grammar, samples, 2, 3, 5, 100, backend="cpu")
        self.assertEqual((limited["tested"], limited["reason"]), (3, "candidate_limit"))
        for candidates, timeout, matches_limit, reason in ((0, 5, 100, "candidate_limit"), (100, 0, 100, "timeout"), (100, 5, 0, "match_limit")):
            _, done = search(machine, grammar, samples, 2, candidates, timeout, matches_limit, backend="cpu")
            self.assertEqual((done["tested"], done["reason"]), (0, reason))
            self.assert_accounting(done)

    def test_timeout_does_not_count_partial_candidate_as_completed(self):
        machine = Machine(0, (const(0),), ())
        grammar = [Instruction("add", 0, (reg(0), ITEM))]
        samples = [{"values": [1] * 1000000, "parameters": [], "output": MASK}]
        matches, record = search(machine, grammar, samples, 1, 10, 0.001, 10, backend="cpu")
        self.assertEqual(matches, [])
        self.assertEqual(record["reason"], "timeout")
        self.assertEqual((record["tested"], record["completed_candidates"], record["unfinished_candidates"]), (2, 1, 1))
        self.assertEqual(record["consumed"], 1)
        self.assert_accounting(record)

    def test_examples_are_synthesized_and_benchmark_accounts_for_slices(self):
        machine, grammar, samples = load_problem(ROOT / "examples/loops/sum_times_eight.json")
        matches, terminal = search(machine, grammar, samples, 2, 100, 5, 20, backend="cpu")
        self.assertTrue(matches)
        self.assertLessEqual(terminal["tested"], 100)
        candidate = next(program for program, _ in matches if program.body[0].op == "mul")
        self.assertEqual(len(candidate.body), 2)
        previous = os.sched_getaffinity(0) if hasattr(os, "sched_getaffinity") else None
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            check_native(candidate, samples, directory / "check")
            report = benchmark(machine, candidate, samples, directory / "benchmark", iterations=1003, runs=3)
        if previous is not None:
            self.assertEqual(os.sched_getaffinity(0), previous)
        self.assertEqual(report["measured_calls_per_implementation"], 3009)
        self.assertEqual(report["array_lengths"], [len(row["values"]) for row in samples])
        self.assertEqual(len(report["baseline_ns_per_call"]), 3)
        outputs = [row["output"] for row in samples]
        cycles, tail = divmod(1003, len(samples))
        self.assertEqual(report["expected_digest"], (sum(outputs) * cycles + sum(outputs[:tail])) & MASK)

    def test_sample_only_conditional_count_is_synthesized(self):
        machine, grammar, samples = load_problem(ROOT / "examples/loops/infer_conditional_count.json")
        self.assertEqual(machine.body, ())
        matches, terminal = search(machine, grammar, samples, 2, 100, 5, 20, backend="cpu")
        self.assertTrue(matches)
        self.assertEqual([instr.op for instr in matches[0][0].body], ["eq", "add"])
        self.assertEqual(terminal["reason"], "exhausted")

    @unittest.skipUnless(os.environ.get("ALGOSYNTH_TEST_CUDA") == "1", "set ALGOSYNTH_TEST_CUDA=1 on a CUDA device")
    def test_cuda_has_same_enumeration_and_hard_candidate_budget(self):
        machine, grammar, samples = load_problem(ROOT / "examples/loops/sum_times_eight.json")
        cpu, cpu_done = search(machine, grammar, samples, 3, 73, 5, 100, backend="cpu")
        gpu, gpu_done = search(machine, grammar, samples, 3, 73, 5, 100, backend="cuda")
        self.assertEqual([record["indices"] for _, record in cpu], [record["indices"] for _, record in gpu])
        self.assertEqual((cpu_done["tested"], gpu_done["tested"]), (73, 73))
        self.assertEqual(gpu_done["backend"], "cuda")
        self.assert_accounting(gpu_done)
        one, early = search(machine, grammar, samples, 3, 73, 5, 1, backend="cuda")
        self.assertEqual(len(one), 1)
        self.assertLessEqual(early["tested"], 73)
        self.assert_accounting(early)

    @unittest.skipUnless(os.environ.get("ALGOSYNTH_TEST_CUDA") == "1", "set ALGOSYNTH_TEST_CUDA=1 on a CUDA device")
    def test_cuda_zero_budget_does_not_initialize_a_device(self):
        executable = build_cuda(ROOT / "native/structured_search.cu", ROOT / "build/algosynth-structured-cuda",
                                dependencies=(ROOT / "native/structured_search.h",))
        cases = [(0, 1000, 10, "candidate_limit"), (10, 0, 10, "timeout"), (10, 1000, 0, "match_limit")]
        for candidates, timeout_ms, max_matches, reason in cases:
            data = f"1 0 0 1 {candidates} {timeout_ms} {max_matches} 1 1\n2 0\n3 0 2 0 0 3 0\n1 1 1\n"
            result = run_process([str(executable)], input=data, text=True, capture_output=True,
                                 env={**os.environ, "CUDA_VISIBLE_DEVICES": ""}, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)
            record = json.loads(result.stdout)
            self.assertEqual((record["tested"], record["reason"]), (0, reason))
            self.assert_accounting(record)

    @unittest.skipUnless(os.environ.get("ALGOSYNTH_TEST_CUDA") == "1", "set ALGOSYNTH_TEST_CUDA=1 on a CUDA device")
    def test_cuda_timeout_counts_unfinished_candidates(self):
        machine = Machine(0, (const(0),), ())
        grammar = [Instruction("add", 0, (reg(0), ITEM))]
        samples = [{"values": [1] * 4000000, "parameters": [], "output": MASK}]
        matches, record = search(machine, grammar, samples, 1, 2, 0.05, 10, backend="cuda")
        self.assertEqual(matches, [])
        self.assertEqual(record["reason"], "timeout")
        self.assertGreater(record["unfinished_candidates"], 0)
        self.assertLessEqual(record["tested"], 2)
        self.assert_accounting(record)


if __name__ == "__main__":
    unittest.main()
