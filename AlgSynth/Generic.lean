import Lean.Data.Json
import Std

namespace AlgSynth.Generic

open Lean

structure Layer (Candidate : Type) where
  count : Nat
  candidateAt : Nat → Option Candidate

namespace Layer

variable {Candidate Other : Type}

def empty : Layer Candidate := ⟨0, fun _ => none⟩

def singleton (candidate : Candidate) : Layer Candidate :=
  ⟨1, fun index => if index == 0 then some candidate else none⟩

def ofArray (candidates : Array Candidate) : Layer Candidate :=
  ⟨candidates.size, fun index => candidates[index]?⟩

def map (transform : Candidate → Other) (layer : Layer Candidate) : Layer Other :=
  ⟨layer.count, fun index => (layer.candidateAt index).map transform⟩

def append (first second : Layer Candidate) : Layer Candidate :=
  ⟨first.count + second.count, fun index =>
    if index < first.count then first.candidateAt index
    else if index < first.count + second.count then second.candidateAt (index - first.count)
    else none⟩

def product (first : Layer Candidate) (second : Layer Other) : Layer (Candidate × Other) :=
  ⟨first.count * second.count, fun index => do
    if index ≥ first.count * second.count || second.count == 0 then none
    else return (← first.candidateAt (index / second.count), ← second.candidateAt (index % second.count))⟩

private def sequenceAt (pool : Array Candidate) : Nat → Nat → Option (List Candidate)
  | 0, _ => some []
  | length + 1, index => do
    let stride := pool.size ^ length
    let head ← pool[index / stride]?
    let tail ← sequenceAt pool length (index % stride)
    return head :: tail

def sequences (pool : Array Candidate) (length : Nat) : Layer (List Candidate) :=
  ⟨pool.size ^ length, fun index =>
    if index < pool.size ^ length then sequenceAt pool length index else none⟩

end Layer

structure Grammar (Candidate : Type) where
  layer : Nat → Layer Candidate
  render : Candidate → String

inductive Specification (Input Output : Type) where
  | examples (samples : List (Input × Output))
  | reference (evaluate : Input → Output) (inputs : List Input)

structure ProofNames where
  inputType : String
  outputType : String
  candidateType : String
  evaluate : String
  examples : String
  reference : Option String := none

structure Problem (Input Output Candidate : Type) where
  grammar : Grammar Candidate
  evaluate : Candidate → Input → Output
  equal : Output → Output → Bool
  specification : Specification Input Output
  proofNames : ProofNames

def Correct (problem : Problem Input Output Candidate) (candidate : Candidate) : Prop :=
  match problem.specification with
  | .reference reference _ => ∀ input, problem.evaluate candidate input = reference input
  | .examples samples => ∀ row ∈ samples, problem.evaluate candidate row.1 = row.2

structure Budget where
  maxSize : Nat := 4
  maxCandidates : Nat := 1000000
  timeoutMs : Nat := 30000
  maxMatches : Nat := 32
  deriving Repr

variable {Input Output Candidate : Type}

theorem foldlOfStepEq {Input State : Type}
    (first second : State → Input → State)
    (step : ∀ state input, first state input = second state input)
    (inputs : List Input) (initial : State) :
    inputs.foldl first initial = inputs.foldl second initial := by
  induction inputs generalizing initial with
  | nil => rfl
  | cons input rest inductionHypothesis =>
    simp only [List.foldl_cons]
    rw [step initial input]
    exact inductionHypothesis (second initial input)

theorem foldlSimulation {Input First Second : Type}
    (first : First → Input → First) (second : Second → Input → Second)
    (relation : First → Second → Prop)
    (step : ∀ left right input, relation left right →
      relation (first left input) (second right input))
    (inputs : List Input) (left : First) (right : Second)
    (initial : relation left right) :
    relation (inputs.foldl first left) (inputs.foldl second right) := by
  induction inputs generalizing left right with
  | nil => exact initial
  | cons input rest inductionHypothesis =>
    simp only [List.foldl_cons]
    exact inductionHypothesis (first left input) (second right input)
      (step left right input initial)

private def emit (fields : List (String × Json)) : IO Unit := do
  let output ← IO.getStdout
  output.putStrLn (Json.mkObj fields).compress
  output.flush

private def proofNamesJson (names : ProofNames) : Json :=
  Json.mkObj [
    ("input_type", toJson names.inputType),
    ("output_type", toJson names.outputType),
    ("candidate_type", toJson names.candidateType),
    ("evaluate", toJson names.evaluate),
    ("examples", toJson names.examples),
    ("reference", match names.reference with | some name => toJson name | none => Json.null)]

private def budgetJson (budget : Budget) : Json :=
  Json.mkObj [("max_size", toJson budget.maxSize),
    ("max_candidates", toJson budget.maxCandidates),
    ("timeout_ms", toJson budget.timeoutMs), ("max_matches", toJson budget.maxMatches)]

private def sampleCount (specification : Specification Input Output) : Nat :=
  match specification with
  | .examples samples => samples.length
  | .reference _ inputs => inputs.length

private def mode (specification : Specification Input Output) : String :=
  match specification with
  | .examples _ => "examples"
  | .reference _ _ => "reference"

private def expired (started : Nat) (budget : Budget) : IO Bool := do
  return decide ((← IO.monoMsNow) - started ≥ budget.timeoutMs)

private def prepareSamples (specification : Specification Input Output)
    (started : Nat) (budget : Budget) : IO (Option (Array (Input × Output))) := do
  match specification with
  | .examples samples => return some samples.toArray
  | .reference reference inputs =>
    let mut result := #[]
    for input in inputs do
      if ← expired started budget then return none
      let expected ← IO.lazyPure fun _ => reference input
      if ← expired started budget then return none
      result := result.push (input, expected)
    return some result

private def screen (problem : Problem Input Output Candidate) (candidate : Candidate)
    (samples : Array (Input × Output)) (started : Nat) (budget : Budget) : IO (Option Bool) := do
  for (input, expected) in samples do
    if ← expired started budget then return none
    let actual ← IO.lazyPure fun _ => problem.evaluate candidate input
    if ← expired started budget then return none
    if !problem.equal actual expected then return some false
  return some true

private def finish (reason : String) (tested matchedCount started : Nat) : IO Unit := do
  emit [("type", toJson "done"), ("reason", toJson reason),
    ("tested", toJson tested), ("matches", toJson matchedCount),
    ("elapsed_ms", toJson ((← IO.monoMsNow) - started))]

def search (problem : Problem Input Output Candidate) (budget : Budget) : IO Unit := do
  let started ← IO.monoMsNow
  let count := sampleCount problem.specification
  if count == 0 then throw <| IO.userError "generic search needs at least one input/output sample"
  match problem.specification, problem.proofNames.reference with
  | .reference _ _, none => throw <| IO.userError "reference mode requires a reference declaration name"
  | .examples _, some _ => throw <| IO.userError "examples mode must not claim a reference declaration"
  | _, _ => pure ()
  emit [("type", toJson "metadata"), ("protocol", toJson "algosynth.generic.v1"),
    ("mode", toJson (mode problem.specification)), ("sample_count", toJson count),
    ("proof_names", proofNamesJson problem.proofNames), ("budget", budgetJson budget)]
  if budget.maxCandidates == 0 then
    finish "candidate_limit" 0 0 started
    return
  if budget.maxMatches == 0 then
    finish "match_limit" 0 0 started
    return
  if ← expired started budget then
    finish "timeout" 0 0 started
    return
  let some samples ← prepareSamples problem.specification started budget
    | finish "timeout" 0 0 started
  let mut tested := 0
  let mut matchedCount := 0
  for size in [:budget.maxSize + 1] do
    if ← expired started budget then
      finish "timeout" tested matchedCount started
      return
    let layer ← IO.lazyPure fun _ => problem.grammar.layer size
    for index in [:layer.count] do
      if tested ≥ budget.maxCandidates then
        finish "candidate_limit" tested matchedCount started
        return
      if ← expired started budget then
        finish "timeout" tested matchedCount started
        return
      let some candidate ← IO.lazyPure (fun _ => layer.candidateAt index)
        | throw <| IO.userError s!"grammar layer {size} omitted its declared index {index}"
      let some matched ← screen problem candidate samples started budget
        | do
          finish "timeout" tested matchedCount started
          return
      tested := tested + 1
      if matched then
        matchedCount := matchedCount + 1
        emit [("type", toJson "match"), ("term", toJson (problem.grammar.render candidate)),
          ("size", toJson size), ("index", toJson index), ("tested", toJson tested)]
        if matchedCount ≥ budget.maxMatches then
          finish "match_limit" tested matchedCount started
          return
  finish "exhausted" tested matchedCount started

private def parseArguments : List String → Budget → Except String Budget
  | [], budget => .ok budget
  | flag :: value :: rest, budget => do
    let some number := value.toNat? | .error s!"{flag} requires an unsigned decimal integer"
    let updated ← match flag with
      | "--max-size" => .ok { budget with maxSize := number }
      | "--max-candidates" => .ok { budget with maxCandidates := number }
      | "--timeout-ms" => .ok { budget with timeoutMs := number }
      | "--max-matches" => .ok { budget with maxMatches := number }
      | _ => .error s!"unknown generic search option: {flag}"
    parseArguments rest updated
  | [flag], _ => .error s!"missing value after {flag}"

def runCli (problem : Problem Input Output Candidate) (arguments : List String) : IO UInt32 := do
  try
    let budget ← match parseArguments arguments {} with
      | .ok budget => pure budget
      | .error error => throw <| IO.userError error
    search problem budget
    return 0
  catch error =>
    emit [("type", toJson "error"), ("error", toJson error.toString)]
    return 2

private def timeEvaluator (evaluate : Input → Output) (equal : Output → Output → Bool)
    (samples : Array (Input × Output)) (iterations : Nat) : IO Nat := do
  let started ← IO.monoNanosNow
  for iteration in [:iterations] do
    let some (input, expected) := samples[iteration % samples.size]?
      | throw <| IO.userError "benchmark input distribution is empty"
    let actual ← IO.lazyPure fun _ => evaluate input
    unless equal actual expected do
      throw <| IO.userError s!"benchmark output mismatch at iteration {iteration}"
  return (← IO.monoNanosNow) - started

def benchmark (problem : Problem Input Output Candidate) (candidate : Candidate)
    (iterations runs : Nat) : IO UInt32 := do
  try
    if iterations == 0 || runs == 0 || runs > 1000 then
      throw <| IO.userError "benchmark needs positive iterations and 1..1000 runs"
    let .reference reference inputs := problem.specification
      | throw <| IO.userError "generic benchmarking requires a reference function"
    if inputs.isEmpty then throw <| IO.userError "generic benchmarking requires input cases"
    let mut samples := #[]
    for input in inputs do
      let expected ← IO.lazyPure fun _ => reference input
      let actual ← IO.lazyPure fun _ => problem.evaluate candidate input
      unless problem.equal actual expected do
        throw <| IO.userError "candidate disagrees with a reference benchmark input"
      samples := samples.push (input, expected)
    let warmup := min iterations (max 1 (samples.size * 4))
    discard <| timeEvaluator reference problem.equal samples warmup
    discard <| timeEvaluator (problem.evaluate candidate) problem.equal samples warmup
    let mut referenceTimes := #[]
    let mut candidateTimes := #[]
    for run in [:runs] do
      let pair ← if run % 2 == 0 then do
          let baseline ← timeEvaluator reference problem.equal samples iterations
          let candidateTime ← timeEvaluator (problem.evaluate candidate) problem.equal samples iterations
          pure (baseline, candidateTime)
        else do
          let candidateTime ← timeEvaluator (problem.evaluate candidate) problem.equal samples iterations
          let baseline ← timeEvaluator reference problem.equal samples iterations
          pure (baseline, candidateTime)
      referenceTimes := referenceTimes.push pair.1
      candidateTimes := candidateTimes.push pair.2
    emit [("type", toJson "benchmark"), ("protocol", toJson "algosynth.generic.v1"),
      ("mode", toJson "native_generic_evaluators"),
      ("timing_scope", toJson "evaluator_and_identical_input_selection_equality_loop"),
      ("reference_ns", toJson referenceTimes), ("candidate_ns", toJson candidateTimes),
      ("iterations", toJson iterations), ("runs", toJson runs),
      ("sample_count", toJson samples.size), ("warmup_iterations", toJson warmup)]
    return 0
  catch error =>
    emit [("type", toJson "error"), ("error", toJson error.toString)]
    return 2

end AlgSynth.Generic
