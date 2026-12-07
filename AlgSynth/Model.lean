import Std.Tactic.BVDecide

namespace AlgSynth

abbrev Word := BitVec 64

structure Op where
  code : Fin 31
  arg : Word := 0
  deriving Repr, DecidableEq

abbrev Program := List Op

def rol (value : Word) (amount : Nat) : Word :=
  let shift := amount % 64
  if shift = 0 then value
  else (value <<< shift) ||| (value >>> (64 - shift))

def ror (value : Word) (amount : Nat) : Word :=
  let shift := amount % 64
  if shift = 0 then value
  else (value >>> shift) ||| (value <<< (64 - shift))

def step (op : Op) (x y acc : Word) : Word :=
  match op.code.val with
  | 0 => x
  | 1 => y
  | 2 => op.arg
  | 3 => acc + x
  | 4 => acc + y
  | 5 => acc + op.arg
  | 6 => acc - x
  | 7 => acc - y
  | 8 => acc - op.arg
  | 9 => acc * x
  | 10 => acc * y
  | 11 => acc * op.arg
  | 12 => acc ^^^ x
  | 13 => acc ^^^ y
  | 14 => acc ^^^ op.arg
  | 15 => acc &&& x
  | 16 => acc &&& y
  | 17 => acc &&& op.arg
  | 18 => acc ||| x
  | 19 => acc ||| y
  | 20 => acc ||| op.arg
  | 21 => ~~~acc
  | 22 => -acc
  | 23 => acc <<< (op.arg.toNat % 64)
  | 24 => acc >>> (op.arg.toNat % 64)
  | 25 => rol acc op.arg.toNat
  | 26 => ror acc op.arg.toNat
  | 27 => x + acc * op.arg
  | 28 => y + acc * op.arg
  | 29 => x + y * op.arg
  | 30 => y + x * op.arg
  | _ => acc

def runFrom : Program → Word → Word → Word → Word
  | [], _, _, acc => acc
  | op :: rest, x, y, acc => runFrom rest x y (step op x y acc)

def run (program : Program) (x y : Word) : Word :=
  runFrom program x y x

theorem append_run (first second : Program) (x y acc : Word) :
    runFrom (first ++ second) x y acc =
      runFrom second x y (runFrom first x y acc) := by
  induction first generalizing acc with
  | nil => rfl
  | cons op rest ih => simpa [runFrom] using ih (step op x y acc)

structure Certified (reference : Word → Word → Word) where
  program : Program
  equivalent : ∀ x y, run program x y = reference x y

end AlgSynth
