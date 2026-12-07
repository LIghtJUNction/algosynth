import Std

namespace AlgSynth.SearchPolicy

variable {Sample Candidate : Type}

def shortCircuit (predicate : Sample → Bool) : List Sample → Bool
  | [] => true
  | sample :: rest => if predicate sample then shortCircuit predicate rest else false

def fullSamples (predicate : Sample → Bool) (samples : List Sample) : Bool :=
  samples.foldl (fun accepted sample => predicate sample && accepted) true

theorem fullSamples_acc (predicate : Sample → Bool) (samples : List Sample) (initial : Bool) :
    samples.foldl (fun accepted sample => predicate sample && accepted) initial =
      (shortCircuit predicate samples && initial) := by
  induction samples generalizing initial with
  | nil => rfl
  | cons sample rest inductionHypothesis =>
    change rest.foldl (fun accepted row => predicate row && accepted)
        (predicate sample && initial) =
      ((if predicate sample then shortCircuit predicate rest else false) && initial)
    rw [inductionHypothesis]
    cases predicate sample <;> cases shortCircuit predicate rest <;> cases initial <;> rfl

theorem fullSamples_eq_shortCircuit (predicate : Sample → Bool) (samples : List Sample) :
    fullSamples predicate samples = shortCircuit predicate samples := by
  unfold fullSamples
  rw [fullSamples_acc]
  cases shortCircuit predicate samples <;> rfl

theorem shortCircuit_append (predicate : Sample → Bool) (first second : List Sample) :
    shortCircuit predicate (first ++ second) =
      (shortCircuit predicate first && shortCircuit predicate second) := by
  induction first with
  | nil => rfl
  | cons sample rest inductionHypothesis =>
    change (if predicate sample then shortCircuit predicate (rest ++ second) else false) =
      ((if predicate sample then shortCircuit predicate rest else false) && shortCircuit predicate second)
    rw [inductionHypothesis]
    cases predicate sample <;> rfl

theorem shortCircuit_reverse (predicate : Sample → Bool) (samples : List Sample) :
    shortCircuit predicate samples.reverse = shortCircuit predicate samples := by
  induction samples with
  | nil => rfl
  | cons sample rest inductionHypothesis =>
    rw [List.reverse_cons, shortCircuit_append, inductionHypothesis]
    change (shortCircuit predicate rest && (if predicate sample then true else false)) =
      (if predicate sample then shortCircuit predicate rest else false)
    cases predicate sample <;> cases shortCircuit predicate rest <;> rfl

inductive CheckMode where
  | earlyExit | fullSamples

inductive SampleOrder where
  | original | reverse

def accepts (mode : CheckMode) (order : SampleOrder) (predicate : Sample → Bool)
    (samples : List Sample) : Bool :=
  let ordered := match order with
    | .original => samples
    | .reverse => samples.reverse
  match mode with
  | .earlyExit => shortCircuit predicate ordered
  | .fullSamples => fullSamples predicate ordered

theorem accepts_eq (mode : CheckMode) (order : SampleOrder) (predicate : Sample → Bool)
    (samples : List Sample) :
    accepts mode order predicate samples = shortCircuit predicate samples := by
  cases mode with
  | earlyExit =>
    cases order with
    | original => rfl
    | reverse => exact shortCircuit_reverse predicate samples
  | fullSamples =>
    cases order with
    | original => exact fullSamples_eq_shortCircuit predicate samples
    | reverse =>
      exact (fullSamples_eq_shortCircuit predicate samples.reverse).trans
        (shortCircuit_reverse predicate samples)

theorem filter_keeps_order (mode : CheckMode) (order : SampleOrder)
    (predicate : Candidate → Sample → Bool) (samples : List Sample) (candidates : List Candidate) :
    candidates.filter (fun candidate => accepts mode order (predicate candidate) samples) =
      candidates.filter (fun candidate => shortCircuit (predicate candidate) samples) := by
  have same : (fun candidate => accepts mode order (predicate candidate) samples) =
      (fun candidate => shortCircuit (predicate candidate) samples) := by
    funext candidate
    exact accepts_eq mode order (predicate candidate) samples
  rw [same]

theorem bounded_matches (mode : CheckMode) (order : SampleOrder)
    (predicate : Candidate → Sample → Bool) (samples : List Sample) (candidates : List Candidate)
    (candidateLimit matchLimit : Nat) :
    ((candidates.take candidateLimit).filter
      (fun candidate => accepts mode order (predicate candidate) samples)).take matchLimit =
    ((candidates.take candidateLimit).filter
      (fun candidate => shortCircuit (predicate candidate) samples)).take matchLimit := by
  rw [filter_keeps_order]

end AlgSynth.SearchPolicy
