import AlgSynth.Generic

namespace ListMap

abbrev Input := List Nat
abbrev Output := List Nat

inductive Operation where
  | increment | double | square | halve
  deriving Repr, DecidableEq

abbrev Candidate := List Operation

def step : Operation → Nat → Nat
  | .increment, value => value + 1
  | .double, value => value * 2
  | .square, value => value * value
  | .halve, value => value / 2

def applyOperations (candidate : Candidate) (value : Nat) : Nat :=
  candidate.foldl (fun current operation => step operation current) value

def evaluate (candidate : Candidate) : Input → Output
  | [] => []
  | first :: rest => applyOperations candidate first :: evaluate candidate rest

def reference : Input → Output
  | [] => []
  | first :: rest => (first + 1) * 2 :: reference rest

def inputs : List Input := [[], [0], [1, 2, 3], [7, 0, 101], [8, 8, 8]]

def examples : List (Input × Output) :=
  [([], []), ([0], [2]), ([1, 2, 3], [4, 6, 8]),
   ([7, 0, 101], [16, 2, 204]), ([8, 8, 8], [18, 18, 18])]

def operations : Array Operation := #[.increment, .double, .square, .halve]

def operationTerm : Operation → String
  | .increment => "ListMap.Operation.increment"
  | .double => "ListMap.Operation.double"
  | .square => "ListMap.Operation.square"
  | .halve => "ListMap.Operation.halve"

def render (candidate : Candidate) : String :=
  "([" ++ String.intercalate ", " (candidate.map operationTerm) ++ "] : ListMap.Candidate)"

def task : AlgSynth.Generic.Problem Input Output Candidate := {
  grammar := { layer := AlgSynth.Generic.Layer.sequences operations, render }
  evaluate
  equal := (· == ·)
  specification := .examples examples
  proofNames := {
    inputType := "ListMap.Input"
    outputType := "ListMap.Output"
    candidateType := "ListMap.Candidate"
    evaluate := "ListMap.evaluate"
    examples := "ListMap.examples" }
}

def referenceTask : AlgSynth.Generic.Problem Input Output Candidate := {
  task with
  specification := .reference reference inputs
  proofNames := { task.proofNames with reference := some "ListMap.reference" }
}

theorem recursive_map_correct (candidate : Candidate)
    (transition : ∀ value, applyOperations candidate value = (value + 1) * 2)
    (input : Input) : evaluate candidate input = reference input := by
  induction input with
  | nil => rfl
  | cons first rest inductionHypothesis =>
    simp only [evaluate, reference, transition first, inductionHypothesis]

end ListMap

def problem := ListMap.task
