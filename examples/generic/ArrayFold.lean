import AlgSynth.Generic
import AlgSynth.Model

namespace ArrayFold

abbrev Word := BitVec 64

structure Input where
  values : Array Word
  initial : Word
  deriving Repr

abbrev Output := Word
abbrev Candidate := AlgSynth.Program

def evaluate (candidate : Candidate) (input : Input) : Output :=
  input.values.foldl (fun state item => AlgSynth.run candidate state item) input.initial

def reference (input : Input) : Output :=
  input.values.foldl (fun state item => state + item) input.initial

def inputs : List Input :=
  [⟨#[], 17⟩, ⟨#[1, 2, 3], 9⟩, ⟨#[0, 0, 0], 11⟩,
   ⟨#[0xffffffffffffffff, 1, 7], 0⟩, ⟨#[5, 5, 5, 5], 3⟩,
   ⟨#[0x8000000000000000, 0x8000000000000000, 9], 0xffffffffffffffff⟩]

def examples : List (Input × Output) := inputs.map fun input => (input, reference input)

def operations : Array AlgSynth.Op :=
  #[⟨0, 0⟩, ⟨1, 0⟩, ⟨3, 0⟩, ⟨4, 0⟩, ⟨7, 0⟩, ⟨10, 0⟩, ⟨13, 0⟩, ⟨16, 0⟩, ⟨19, 0⟩]

def render (candidate : Candidate) : String :=
  "([" ++ String.intercalate ", " (candidate.map fun operation =>
    s!"⟨{operation.code.val}, {operation.arg.toNat}⟩") ++ "] : ArrayFold.Candidate)"

def task : AlgSynth.Generic.Problem Input Output Candidate := {
  grammar := { layer := AlgSynth.Generic.Layer.sequences operations, render }
  evaluate
  equal := (· == ·)
  specification := .reference reference inputs
  proofNames := {
    inputType := "ArrayFold.Input"
    outputType := "ArrayFold.Output"
    candidateType := "ArrayFold.Candidate"
    evaluate := "ArrayFold.evaluate"
    examples := "ArrayFold.examples"
    reference := some "ArrayFold.reference" }
}

theorem fold_correct (candidate : Candidate)
    (transition : ∀ state item, AlgSynth.run candidate state item = state + item)
    (input : Input) : evaluate candidate input = reference input := by
  have same : (fun state item => AlgSynth.run candidate state item) =
      (fun state item : Word => state + item) := by
    funext state item
    exact transition state item
  unfold evaluate reference
  rw [same]

end ArrayFold

def problem := ArrayFold.task
