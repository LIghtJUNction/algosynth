"""Cross-check the loop IR, Lean semantics, native lowering and proof boundaries."""

import os
from pathlib import Path
import platform
import random
import shutil
import subprocess
import tempfile
import unittest

from algosynth.model import MASK
from algosynth.process import run as run_process
from algosynth.proof import ROOT, check_certificate, ensure_lean, lake_command
from algosynth.structured import (
    ARITY,
    OP_NAMES,
    Instruction,
    Machine,
    Operand,
    check_native,
    evaluate,
)
from algosynth.structured_proof import certificate_source, machine_term


HAS_LEAN = bool(shutil.which(os.environ.get("ALGOSYNTH_LAKE") or os.environ.get("LAKE") or "lake"))
HAS_NATIVE = platform.system() == "Linux" and platform.machine().lower() in ("x86_64", "amd64") and bool(shutil.which("cc"))


def register(index):
    return Operand("reg", index)


def parameter(index):
    return Operand("param", index)


def constant(value):
    return Operand("const", value)


def instruction(op, destination, *operands):
    return Instruction(op, destination, tuple(operands))


def examples(machine, inputs):
    return [
        {"values": list(values), "parameters": list(parameters),
         "output": evaluate(machine, values, parameters)}
        for values, parameters in inputs
    ]


def opcode_cases():
    """The shared 17-operation, 44-input cross-model corpus."""
    rng = random.Random(20261207)
    inputs = [([], [0, 0, MASK, 1])]
    for value in (0, 1, 1 << 63, MASK, 0x123456789ABCDEF0):
        for count in (0, 1, 63, 64, 65, 127, 128, MASK):
            inputs.append(([MASK], [value, count, MASK - 1, 1]))
    inputs.extend([
        ([0, 1, MASK, 1 << 63], [MASK, 64, 0, 63]),
        ([1, 1, 0, 2, 3], [0, MASK, MASK, MASK]),
        ([rng.getrandbits(64) for _ in range(11)],
         [rng.getrandbits(64) for _ in range(4)]),
    ])
    cases = []
    for op in OP_NAMES:
        arguments = (register(0), register(1), register(2))[:ARITY[op]]
        machine = Machine(4, (parameter(0), parameter(1), parameter(2), Operand("length")), (
            instruction(op, 0, *arguments),
            instruction("xor", 2, register(2), Operand("item")),
            instruction("add", 1, register(1), parameter(3)),
            instruction("add", 3, register(3), Operand("index")),
            instruction("xor", 0, register(0), register(3)),
        ), 0)
        cases.append((machine, examples(machine, inputs)))
    return cases


def crosscheck_source(cases):
    """Use shared inputs and flushed progress to distinguish compile/runtime stalls."""
    if not cases:
        raise ValueError("cross-check needs at least one machine")
    first_machine, first_samples = cases[0]
    registers, parameter_count = first_machine.register_count, first_machine.parameters
    inputs = [(row["values"], row["parameters"]) for row in first_samples]
    for machine, samples in cases:
        if (machine.register_count, machine.parameters) != (registers, parameter_count):
            raise ValueError("cross-check machines must share the same interface")
        if [(row["values"], row["parameters"]) for row in samples] != inputs:
            raise ValueError("cross-check machines must share the same inputs")
    if any(len(parameters) != parameter_count for _, parameters in inputs):
        raise ValueError("cross-check parameter vector has the wrong length")

    def words(values):
        return "[" + ", ".join(str(value) for value in values) + "]"

    return (
        "import AlgSynth.Structured\n\n"
        "open AlgSynth\nopen AlgSynth.Structured\n\n"
        "set_option debug.skipKernelTC false\n"
        "set_option maxRecDepth 100000\n"
        "set_option maxHeartbeats 8000000\n\n"
        f"def machines : List (Machine {registers} {parameter_count}) :=\n  ["
        + ",\n   ".join(machine_term(machine) for machine, _ in cases)
        + "]\n\n"
        "def inputs : List (List Word × List Word) :=\n  ["
        + ",\n   ".join(f"({words(values)}, {words(parameters)})" for values, parameters in inputs)
        + "]\n\n"
        "def main : IO Unit := do\n"
        "  let output ← IO.getStdout\n"
        "  let diagnostic ← IO.getStderr\n"
        '  diagnostic.putStrLn "ALGOSYNTH_STARTED"\n'
        "  diagnostic.flush\n"
        "  for entry in machines.zipIdx do\n"
        "    let machine := entry.1\n"
        "    for input in inputs.zipIdx do\n"
        '      diagnostic.putStrLn s!"ALGOSYNTH_CASE {entry.2} {input.2}"\n'
        "      diagnostic.flush\n"
        "      let row := input.1\n"
        f"      let parameters : Params {parameter_count} := fun index => row.2.getD index.val 0\n"
        "      let result := AlgSynth.Structured.run machine row.1 parameters\n"
        '      output.putStrLn s!"ALGOSYNTH_VALUE {result.toNat}"\n'
        "      output.flush\n"
        '  diagnostic.putStrLn "ALGOSYNTH_FINISHED"\n'
        "  diagnostic.flush\n"
    )


def write_crosscheck_debug(path):
    """Persist the identical test program for a separately monitored Lean run."""
    cases = opcode_cases()
    path = Path(path).resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    source = crosscheck_source(cases)
    path.write_text(source)
    return {"path": str(path), "bytes": len(source.encode()),
            "machines": len(cases), "samples": sum(len(samples) for _, samples in cases),
            "machine_order": list(OP_NAMES)}


class StructuredProofSourceTests(unittest.TestCase):
    def test_scope_and_incompatible_interfaces(self):
        machine = Machine(0, (constant(0),), (), 0)
        rows = [{"values": [], "parameters": [], "output": 0}]
        text, scope = certificate_source(machine, rows)
        self.assertEqual(scope, "examples")
        self.assertIn("decide +kernel", text)
        self.assertNotIn("∀ (values", text)
        self.assertEqual(text.count("auditTheorem `AlgSynthCertificate.candidate_correct"), 1)

        text, scope = certificate_source(machine, rows, reference=machine)
        self.assertEqual(scope, "all_inputs")
        self.assertIn("∀ (values : List", text)
        self.assertIn("initial_equivalent transition_equivalent", text)
        self.assertNotIn("decide +kernel", text)

        wrong_interfaces = [
            Machine(1, (constant(0),), (), 0),
            Machine(0, (constant(0), constant(0)), (), 0),
        ]
        for reference in wrong_interfaces:
            with self.subTest(reference=reference), self.assertRaises(ValueError):
                certificate_source(machine, rows, reference=reference)
        two_registers = Machine(0, (constant(0), constant(0)), (), 0)
        with self.assertRaisesRegex(ValueError, "result register"):
            certificate_source(two_registers, rows,
                               reference=Machine(0, two_registers.initial, (), 1))

    def test_invalid_examples_do_not_create_certificates(self):
        machine = Machine(0, (constant(0),), (), 0)
        bad_rows = [
            [],
            [{"values": [], "parameters": [], "output": True}],
            [{"values": [MASK + 1], "parameters": [], "output": 0}],
            [{"values": [], "parameters": [], "output": 0},
             {"values": [], "parameters": [], "output": 1}],
        ]
        for rows in bad_rows:
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                certificate_source(machine, rows)


@unittest.skipUnless(HAS_LEAN, "Lean toolchain required for structured integration checks")
class StructuredIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        ensure_lean()

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="algosynth-structured-proof-")
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)

    def prove(self, candidate, samples, reference=None, name="Certificate", timeout=30):
        source, scope = certificate_source(candidate, samples, reference=reference)
        checked = check_certificate(source, self.directory / f"{name}.lean", timeout)
        return scope, checked

    def assert_verified(self, checked):
        self.assertTrue(checked["verified"], checked.get("log", ""))
        self.assertNotIn("sorryAx", checked["axioms"])
        self.assertIn(checked["trust"], ("lean_kernel", "lean_kernel_and_native_compiler"))
        self.assertIn("ALGOSYNTH_THEOREM:AlgSynthCertificate.candidate_correct", checked["log"])

    def evaluate_lean_batch(self, cases):
        """Share input data and traverse it at runtime instead of elaborating 748 closures."""
        path = self.directory / "CrossCheck.lean"
        path.write_text(crosscheck_source(cases))
        expected = [sample["output"] for _, samples in cases for sample in samples]
        try:
            completed = run_process(
                [lake_command(), "env", "lean", "-DwarningAsError=true", "--run", str(path)],
                cwd=ROOT, text=True, capture_output=True, timeout=60,
            )
        except subprocess.TimeoutExpired as error:
            def text(value):
                return value.decode("utf-8", "replace") if isinstance(value, bytes) else value or ""

            output, diagnostic = text(error.output), text(error.stderr)
            count = sum(line.startswith("ALGOSYNTH_VALUE ") for line in output.splitlines())
            self.fail(
                f"Lean cross-check timed out after 60 seconds: completed {count}/{len(expected)}.\n"
                "No ALGOSYNTH_STARTED marker means main has not begun; ALGOSYNTH_CASE "
                "identifies the zero-based machine and input being evaluated.\n"
                f"stdout tail:\n{chr(10).join(output.splitlines()[-6:])}\n"
                f"stderr tail:\n{chr(10).join(diagnostic.splitlines()[-6:])}\n"
                "Reproduce persistently with write_crosscheck_debug(path)."
            )
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        actual = [int(line.removeprefix("ALGOSYNTH_VALUE "))
                  for line in completed.stdout.splitlines() if line.startswith("ALGOSYNTH_VALUE ")]
        self.assertEqual(actual, expected)

    @unittest.skipUnless(HAS_NATIVE, "Linux x86-64 and cc required for native cross-checks")
    def test_all_opcodes_mixed_state_lean_and_native(self):
        cases = opcode_cases()
        for op, (machine, samples) in zip(OP_NAMES, cases):
            with self.subTest(op=op):
                native = check_native(machine, samples, self.directory / f"native-{op}")
                self.assertEqual(native["checked_samples"], len(samples))
        self.evaluate_lean_batch(cases)

    def test_examples_certificate_and_incorrect_output(self):
        machine = Machine(0, (constant(0),), (
            instruction("xor", 0, register(0), Operand("item")),
        ), 0)
        samples = examples(machine, [([], []), ([1, 2, 3], []), ([MASK, 1 << 63], [])])
        scope, checked = self.prove(machine, samples)
        self.assertEqual(scope, "examples")
        self.assert_verified(checked)
        self.assertEqual(checked["trust"], "lean_kernel")
        incorrect = [dict(sample) for sample in samples]
        incorrect[-1]["output"] ^= 1
        _, rejected = self.prove(machine, incorrect, name="WrongSample")
        self.assertFalse(rejected["verified"])
        self.assertEqual(rejected["reason"], "proof_rejected")

    def test_universal_multistate_and_conditional_body(self):
        initial = (parameter(0), constant(0), Operand("length"))
        prefix = instruction("mul", 2, Operand("item"), constant(2))
        suffix = (
            instruction("xor", 1, register(1), Operand("index")),
            instruction("select", 2, parameter(1), register(2), constant(0)),
        )
        reference = Machine(2, initial, (
            prefix,
            instruction("add", 0, register(0), Operand("item")),
            instruction("add", 0, register(0), Operand("item")),
            *suffix,
        ), 0)
        candidate = reference.with_body((
            prefix, instruction("add", 0, register(0), register(2)), *suffix,
        ))
        samples = examples(reference, [([], [7, 0]), ([1, 2, 3], [0, 1]),
                                       ([MASK, 1 << 63], [MASK, MASK])])
        scope, checked = self.prove(candidate, samples, reference=reference)
        self.assertEqual(scope, "all_inputs")
        self.assert_verified(checked)
        if HAS_NATIVE:
            check_native(reference, samples, self.directory / "reference-native")
            check_native(candidate, samples, self.directory / "candidate-native")

    def test_variable_shift_mask_equivalence(self):
        for op in ("shl", "shr", "rol", "ror"):
            with self.subTest(op=op):
                mask_count = instruction("and", 1, parameter(0), constant(63))
                reference = Machine(2, (parameter(1), constant(0)), (
                    mask_count, instruction(op, 0, register(0), parameter(0)),
                ), 0)
                candidate = reference.with_body((
                    mask_count, instruction(op, 0, register(0), register(1)),
                ))
                samples = examples(reference, [([], [64, MASK]), ([0], [0, MASK]),
                                               ([0], [64, 1 << 63]), ([0], [65, MASK]),
                                               ([0, 0], [MASK, 0x123456789ABCDEF0])])
                scope, checked = self.prove(candidate, samples, reference=reference, name=f"Shift_{op}")
                self.assertEqual(scope, "all_inputs")
                self.assert_verified(checked)

    def test_false_body_rejected_even_when_every_sample_matches(self):
        candidate = Machine(0, (constant(0),), (
            instruction("xor", 0, register(0), Operand("item")),
        ), 0)
        reference = candidate.with_body((instruction("or", 0, register(0), Operand("item")),))
        samples = examples(candidate, [([], []), ([1], []), ([2], []), ([1, 2], [])])
        self.assertTrue(all(evaluate(reference, row["values"], []) == row["output"] for row in samples))
        self.assertNotEqual(evaluate(candidate, [1, 1], []), evaluate(reference, [1, 1], []))
        scope, checked = self.prove(candidate, samples, reference=reference)
        self.assertEqual(scope, "all_inputs")
        self.assertFalse(checked["verified"])
        self.assertEqual(checked["reason"], "proof_rejected")

    def test_empty_input_initialization_is_not_ignored(self):
        body = (instruction("mov", 0, Operand("item")),)
        candidate = Machine(0, (constant(0),), body, 0)
        reference = Machine(0, (constant(1),), body, 0)
        samples = examples(candidate, [([4], []), ([5, 7], [])])
        self.assertTrue(all(evaluate(reference, row["values"], []) == row["output"] for row in samples))
        self.assertNotEqual(evaluate(candidate, [], []), evaluate(reference, [], []))
        _, checked = self.prove(candidate, samples, reference=reference)
        self.assertFalse(checked["verified"])
        self.assertEqual(checked["reason"], "proof_rejected")

    def test_maximum_register_and_parameter_indices(self):
        candidate = Machine(32, tuple(parameter(index) for index in range(32)), (
            instruction("xor", 31, register(31), Operand("item")),
        ), 31)
        reference = candidate.with_body((instruction("mov", 0, register(0)), *candidate.body))
        parameters = list(range(31)) + [MASK]
        samples = examples(candidate, [([], parameters), ([1, 1 << 63, MASK], parameters)])
        scope, checked = self.prove(candidate, samples, reference=reference, timeout=60)
        self.assertEqual(scope, "all_inputs")
        self.assert_verified(checked)


if __name__ == "__main__":
    unittest.main()
