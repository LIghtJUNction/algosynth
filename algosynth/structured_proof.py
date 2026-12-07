"""Generate exact Lean statements for validated foreach-u64 machines.

Source generation is not verification: callers must pass the returned source to
``proof.check_certificate`` and preserve its actual audit result. Universal
certificates compare complete initial states and transitions, then apply the
generic list-fold theorem. A sample-only certificate makes no universal claim.
"""

from __future__ import annotations

from collections.abc import Sequence

from .proof import axiom_audit
from .structured import (
    Instruction,
    Machine,
    Operand,
    machine_from_json,
    machine_to_json,
    samples_from_json,
)


_NAMESPACE = "_root_.AlgSynth.Structured"
_CERTIFICATE = "_root_.AlgSynthCertificate"
_OP_CODES = {
    "mov": "mov",
    "not": "bitnot",
    "neg": "neg",
    "add": "add",
    "sub": "sub",
    "mul": "mul",
    "xor": "bitxor",
    "and": "bitand",
    "or": "bitor",
    "shl": "shl",
    "shr": "shr",
    "rol": "rol",
    "ror": "ror",
    "eq": "eq",
    "ult": "ult",
    "ule": "ule",
    "select": "select",
}
_DEFINITIONS = (
    f"{_CERTIFICATE}.candidate",
    f"{_CERTIFICATE}.reference",
    f"{_NAMESPACE}.initialState",
    f"{_NAMESPACE}.runBody",
    f"{_NAMESPACE}.executeInstruction",
    f"{_NAMESPACE}.evaluateOperand",
    f"{_NAMESPACE}.applyOp",
    f"{_NAMESPACE}.writeState_read",
    f"{_NAMESPACE}.tabulateState_read",
    f"{_NAMESPACE}.maskedShift",
)


def _validated_machine(machine: Machine) -> Machine:
    """Recheck manually constructed dataclasses at the proof boundary."""
    if not isinstance(machine, Machine):
        raise ValueError("a structured proof requires a Machine")
    return machine_from_json(machine_to_json(machine))


def operand_term(operand: Operand) -> str:
    """Render one already validated operand without interpolating Lean code."""
    if operand.kind == "reg":
        return f"(.reg ⟨{operand.value}, by decide⟩)"
    if operand.kind == "param":
        return f"(.param ⟨{operand.value}, by decide⟩)"
    if operand.kind == "const":
        return f"(.constant {operand.value})"
    if operand.kind in ("item", "index", "length"):
        return f".{operand.kind}"
    raise ValueError(f"unknown structured operand: {operand.kind}")


def instruction_term(instruction: Instruction) -> str:
    """Unused fixed operand slots contain zero and have no observable effects."""
    try:
        code = _OP_CODES[instruction.op]
    except KeyError as error:
        raise ValueError(f"unknown structured operation: {instruction.op}") from error
    operands = [operand_term(operand) for operand in instruction.args]
    if not 1 <= len(operands) <= 3:
        raise ValueError("a structured instruction needs one through three operands")
    operands.extend("(.constant 0)" for _ in range(3 - len(operands)))
    return (
        "{ op := ." + code + f", dst := ⟨{instruction.dst}, by decide⟩, "
        f"first := {operands[0]}, second := {operands[1]}, third := {operands[2]} }}"
    )


def _finite_function(terms: Sequence[str], variable: str, default: str) -> str:
    """A total function on Fin n, including a well-typed function on Fin 0."""
    if not terms:
        return f"(fun _ => {default})"
    body = default
    for index in reversed(range(len(terms))):
        body = f"if {variable}.val = {index} then {terms[index]} else {body}"
    return f"(fun {variable} => {body})"


def machine_term(machine: Machine) -> str:
    machine = _validated_machine(machine)
    initial = _finite_function(
        [operand_term(operand) for operand in machine.initial],
        "register",
        "(.constant 0)",
    )
    body = "[" + ", ".join(instruction_term(instruction) for instruction in machine.body) + "]"
    return (
        "{ initial := " + initial + ", "
        "body := " + body + ", "
        f"  result := ⟨{machine.result}, by decide⟩ }}"
    )


def _prefix(candidate: Machine, reference: Machine | None = None) -> str:
    source = (
        "import AlgSynth.Structured\n"
        "import AlgSynth.Audit\n"
        "import Lean.Elab.Command\n\n"
        "set_option debug.skipKernelTC false\n"
        "set_option maxRecDepth 100000\n"
        "set_option maxHeartbeats 8000000\n\n"
        "set_option linter.unusedSimpArgs false\n\n"
        "namespace AlgSynthCertificate\n"
        "open AlgSynth\n"
        "open AlgSynth.Structured\n\n"
        f"def candidate : {_NAMESPACE}.Machine {candidate.register_count} "
        f"{candidate.parameters} :=\n  {machine_term(candidate)}\n\n"
    )
    if reference is not None:
        source += (
            f"def reference : {_NAMESPACE}.Machine {reference.register_count} "
            f"{reference.parameters} :=\n  {machine_term(reference)}\n\n"
        )
    return source


def _sample_definition(samples: list[dict], parameter_count: int) -> str:
    rows = []
    for sample in samples:
        values = "[" + ", ".join(str(value) for value in sample["values"]) + "]"
        parameters = _finite_function(
            [str(value) for value in sample["parameters"]], "parameter", "0"
        )
        rows.append(f"({values}, {parameters}, {sample['output']})")
    return (
        "def samples : List (List _root_.AlgSynth.Word × "
        f"{_NAMESPACE}.Params {parameter_count} × _root_.AlgSynth.Word) :=\n  ["
        + ",\n   ".join(rows)
        + "]\n\n"
    )


def _state_extensionality(register_count: int, indentation: int = 4) -> str:
    """Reduce finite state equality to explicit bit-vector equations.

    The finite split uses only core tactics and omega, not Mathlib's fin_cases.
    Each bv_decide invocation stays inside candidate_correct, so its native
    axioms have the exact theorem provenance required by AlgSynth.Audit.
    """
    pad = " " * indentation
    lines = [
        f"{pad}apply {_NAMESPACE}.state_ext",
        f"{pad}intro register",
        f"{pad}have bound : register.val < {register_count} := register.isLt",
    ]
    alternatives = " ∨ ".join(f"register.val = {index}" for index in range(register_count))
    lines.append(f"{pad}have positions : {alternatives} := by omega")
    if register_count > 1:
        names = " | ".join(f"at_{index}" for index in range(register_count))
        lines.append(f"{pad}rcases positions with {names}")
    definitions = ", ".join(_DEFINITIONS)
    for index in range(register_count):
        hypothesis = "positions" if register_count == 1 else f"at_{index}"
        branch_pad = pad if register_count == 1 else pad + "  "
        bullet = "" if register_count == 1 else "· "
        lines.append(
            f"{pad}{bullet}have chosen : register = (⟨{index}, by decide⟩ : Fin {register_count}) := by"
        )
        lines.append(f"{branch_pad}  apply Fin.ext")
        lines.append(f"{branch_pad}  exact {hypothesis}")
        lines.append(f"{branch_pad}subst register")
        # The unrestricted simp set rewrites `(word &&& mask).toNat` to
        # Nat bitwise expressions. BVDecide then cannot relate the resulting
        # ofNatClamp shift amounts to their original word operands. First
        # reduce only the machine interpreter and the concrete instruction
        # list; preserve Word operators for BVDecide's own preprocessing.
        # Keep the previous simplification route as a fallback for arithmetic
        # goals where its additional rewrites are useful.
        lines.append(f"{branch_pad}first")
        lines.append(
            f"{branch_pad}| (simp only [{definitions}, List.foldl] <;> "
            "(first | rfl | omega | bv_decide))"
        )
        lines.append(
            f"{branch_pad}| (simp [{definitions}] <;> (first | rfl | omega | bv_decide))"
        )
    return "\n".join(lines) + "\n"


def _universal_theorem(candidate: Machine, reference: Machine) -> str:
    registers, parameters = candidate.register_count, candidate.parameters
    candidate_name, reference_name = f"{_CERTIFICATE}.candidate", f"{_CERTIFICATE}.reference"
    source = (
        "-- This theorem covers all words, all parameter values, and every finite list length.\n"
        "theorem candidate_correct :\n"
        f"    ∀ (values : List _root_.AlgSynth.Word) (parameters : {_NAMESPACE}.Params {parameters}),\n"
        f"      {_NAMESPACE}.run {candidate_name} values parameters =\n"
        f"        {_NAMESPACE}.run {reference_name} values parameters := by\n"
        f"  have initial_equivalent : ∀ (parameters : {_NAMESPACE}.Params {parameters}) "
        "(length : _root_.AlgSynth.Word),\n"
        f"      {_NAMESPACE}.initialState {candidate_name} parameters length =\n"
        f"        {_NAMESPACE}.initialState {reference_name} parameters length := by\n"
        "    intro parameters length\n"
    )
    if candidate.initial == reference.initial:
        source += "    rfl\n"
    else:
        source += _state_extensionality(registers)
    source += (
        f"  have transition_equivalent : ∀ (parameters : {_NAMESPACE}.Params {parameters})\n"
        "      (item index length : _root_.AlgSynth.Word) "
        f"(state : {_NAMESPACE}.State {registers}),\n"
        f"      {_NAMESPACE}.runBody {candidate_name}.body parameters item index length state =\n"
        f"        {_NAMESPACE}.runBody {reference_name}.body parameters item index length state := by\n"
        "    intro parameters item index length state\n"
    )
    if candidate.body == reference.body:
        source += "    rfl\n"
    else:
        source += _state_extensionality(registers)
    source += (
        "  intro values parameters\n"
        f"  exact {_NAMESPACE}.run_congr {candidate_name} {reference_name}\n"
        "    initial_equivalent transition_equivalent (by rfl) values parameters\n"
    )
    return source


def certificate_source(candidate: Machine, samples, reference: Machine | None = None) -> tuple[str, str]:
    """Return Lean source and its claimed scope, never an unearned verification flag.

    ``all_inputs`` means every list of Word values, every parameter vector, and
    every list length in the modeled semantics. Its transition proof quantifies
    over arbitrary states, elements, indices and lengths. Register counts,
    parameter counts and the result register must agree between the machines;
    differing initial states must be proved equivalent by Lean.
    """
    candidate = _validated_machine(candidate)
    normalized = samples_from_json(samples, candidate)
    if reference is None:
        source = _prefix(candidate) + _sample_definition(normalized, candidate.parameters)
        source += (
            "-- Only the explicitly listed examples are asserted here.\n"
            "theorem candidate_correct :\n"
            f"    {_CERTIFICATE}.samples.all (fun row =>\n"
            f"      {_NAMESPACE}.run {_CERTIFICATE}.candidate row.1 row.2.1 == row.2.2) = true := by\n"
            "  decide +kernel\n"
        )
        scope = "examples"
    else:
        reference = _validated_machine(reference)
        if candidate.parameters != reference.parameters:
            raise ValueError("candidate and reference must have the same parameter count")
        if candidate.register_count != reference.register_count:
            raise ValueError("candidate and reference must have the same register count")
        if candidate.result != reference.result:
            raise ValueError("candidate and reference must observe the same result register")
        source = _prefix(candidate, reference) + _universal_theorem(candidate, reference)
        scope = "all_inputs"
    source += "end AlgSynthCertificate\n"
    source += axiom_audit("AlgSynthCertificate.candidate_correct")
    return source, scope


def evaluation_source(machine: Machine, samples) -> str:
    """Emit a Lean --run program for cross-checking outputs; this is not a proof."""
    machine = _validated_machine(machine)
    normalized = samples_from_json(samples, machine)
    source = _prefix(machine) + _sample_definition(normalized, machine.parameters)
    source += (
        "end AlgSynthCertificate\n\n"
        "def main : IO Unit := do\n"
        f"  for row in {_CERTIFICATE}.samples do\n"
        f"    let result := {_NAMESPACE}.run {_CERTIFICATE}.candidate row.1 row.2.1\n"
        '    IO.println s!"ALGOSYNTH_VALUE {result.toNat}"\n'
    )
    return source
