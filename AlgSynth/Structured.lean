import AlgSynth.Model
import Init.Data.Vector.OfFn
import Init.Data.Vector.Lemmas

/-!
A finite register machine with a single read-only traversal of a list of words.

Register and parameter references are bounded by their types. Each instruction
reads all operands from the incoming state and then updates one register. The
loop index and the actual list length are converted to words modulo `2^64`.
-/

namespace AlgSynth.Structured

structure State (registers : Nat) where
  values : Vector Word registers

def State.read (state : State registers) (register : Fin registers) : Word :=
  state.values[register.val]

instance instCoeFunState : CoeFun (State registers) (fun _ => Fin registers → Word) where
  coe := State.read

/-- Register values determine the complete state. -/
theorem state_ext {left right : State registers}
    (same : ∀ register, left register = right register) : left = right := by
  cases left
  cases right
  congr 1
  apply Vector.ext
  intro index bound
  exact same ⟨index, bound⟩

def tabulateState (read : Fin registers → Word) : State registers :=
  ⟨Vector.ofFn read⟩

@[simp] theorem tabulateState_read (read : Fin registers → Word)
    (register : Fin registers) : tabulateState read register = read register := by
  change (Vector.ofFn read)[register.val] = read register
  exact Vector.getElem_ofFn register.isLt

abbrev Params (parameters : Nat) := Fin parameters → Word

inductive Operand (registers parameters : Nat) where
  | reg (index : Fin registers)
  | param (index : Fin parameters)
  | constant (value : Word)
  | item
  | index
  | length
  deriving Repr, DecidableEq

inductive OpCode where
  | mov | bitnot | neg | add | sub | mul | bitxor | bitand | bitor
  | shl | shr | rol | ror | eq | ult | ule | select
  deriving Repr, DecidableEq

structure Instruction (registers parameters : Nat) where
  op : OpCode
  dst : Fin registers
  first : Operand registers parameters
  second : Operand registers parameters := .constant 0
  third : Operand registers parameters := .constant 0
  deriving Repr, DecidableEq

structure Machine (registers parameters : Nat) where
  initial : Fin registers → Operand registers parameters
  body : List (Instruction registers parameters)
  result : Fin registers

def evaluateOperand (operand : Operand registers parameterCount)
    (parameters : Params parameterCount) (item index length : Word)
    (state : State registers) : Word :=
  match operand with
  | .reg register => state register
  | .param parameter => parameters parameter
  | .constant value => value
  | .item => item
  | .index => index
  | .length => length

def maskedShift (amount : Word) : Nat := (amount &&& 63).toNat

def applyOp (op : OpCode) (first second third : Word) : Word :=
  match op with
  | .mov => first
  | .bitnot => ~~~first
  | .neg => -first
  | .add => first + second
  | .sub => first - second
  | .mul => first * second
  | .bitxor => first ^^^ second
  | .bitand => first &&& second
  | .bitor => first ||| second
  | .shl => first <<< maskedShift second
  | .shr => first >>> maskedShift second
  | .rol => (first <<< maskedShift second) ||| (first >>> maskedShift (-second))
  | .ror => (first >>> maskedShift second) ||| (first <<< maskedShift (-second))
  | .eq => if first = second then 1 else 0
  | .ult => if first.ult second then 1 else 0
  | .ule => if first.ule second then 1 else 0
  | .select => if first = 0 then third else second

def writeState (state : State registers) (destination : Fin registers)
    (value : Word) : State registers :=
  ⟨state.values.set destination.val value destination.isLt⟩

@[simp] theorem writeState_read (state : State registers) (destination : Fin registers)
    (value : Word) (register : Fin registers) :
    writeState state destination value register =
      if destination.val = register.val then value else state register := by
  change (state.values.set destination.val value destination.isLt)[register.val] = _
  exact Vector.getElem_set destination.isLt register.isLt

def executeInstruction (instruction : Instruction registers parameterCount)
    (parameters : Params parameterCount) (item index length : Word)
    (state : State registers) : State registers :=
  let first := evaluateOperand instruction.first parameters item index length state
  let second := evaluateOperand instruction.second parameters item index length state
  let third := evaluateOperand instruction.third parameters item index length state
  writeState state instruction.dst (applyOp instruction.op first second third)

def runBody (body : List (Instruction registers parameterCount))
    (parameters : Params parameterCount) (item index length : Word)
    (state : State registers) : State registers :=
  body.foldl (fun current instruction =>
    executeInstruction instruction parameters item index length current) state

def initialState (machine : Machine registers parameterCount)
    (parameters : Params parameterCount) (length : Word) : State registers :=
  tabulateState fun register =>
    evaluateOperand (machine.initial register) parameters 0 0 length (tabulateState fun _ => 0)

abbrev Transition (registers parameterCount : Nat) :=
  Params parameterCount → Word → Word → Word → State registers → State registers

def foreach (transition : Transition registers parameterCount)
    (parameters : Params parameterCount) (values : List Word)
    (initial : State registers) : State registers :=
  values.zipIdx.foldl (fun state row =>
    transition parameters row.1 (BitVec.ofNat 64 row.2)
      (BitVec.ofNat 64 values.length) state) initial

def run (machine : Machine registers parameterCount) (values : List Word)
    (parameters : Params parameterCount) : Word :=
  (foreach (runBody machine.body) parameters values
    (initialState machine parameters (BitVec.ofNat 64 values.length))) machine.result

universe u v

/-- Replacing every transition by an extensionally equal transition preserves a fold. -/
theorem foldl_congr {Element : Type u} {Accumulator : Type v}
    (candidate reference : Accumulator → Element → Accumulator)
    (same_step : ∀ state item, candidate state item = reference state item)
    (values : List Element) (initial : Accumulator) :
    values.foldl candidate initial = values.foldl reference initial := by
  induction values generalizing initial with
  | nil => rfl
  | cons item rest ih =>
    simp only [List.foldl_cons]
    rw [same_step initial item]
    exact ih (reference initial item)

/-- The list length is unrestricted; equality is required for every input state. -/
theorem foreach_congr (candidate reference : Transition registers parameterCount)
    (same_step : ∀ parameters item index length state,
      candidate parameters item index length state =
        reference parameters item index length state)
    (parameters : Params parameterCount) (values : List Word)
    (initial : State registers) :
    foreach candidate parameters values initial =
      foreach reference parameters values initial := by
  unfold foreach
  apply foldl_congr
  intro state row
  exact same_step parameters row.1 (BitVec.ofNat 64 row.2)
    (BitVec.ofNat 64 values.length) state

/-- Initial state, every transition, and the observed register are all accounted for. -/
theorem run_congr (candidate reference : Machine registers parameterCount)
    (same_initial : ∀ parameters length,
      initialState candidate parameters length = initialState reference parameters length)
    (same_step : ∀ parameters item index length state,
      runBody candidate.body parameters item index length state =
        runBody reference.body parameters item index length state)
    (same_result : candidate.result = reference.result)
    (values : List Word) (parameters : Params parameterCount) :
    run candidate values parameters = run reference values parameters := by
  unfold run
  rw [same_initial parameters (BitVec.ofNat 64 values.length)]
  rw [foreach_congr (runBody candidate.body) (runBody reference.body)
    same_step parameters values (initialState reference parameters (BitVec.ofNat 64 values.length))]
  rw [same_result]

end AlgSynth.Structured
