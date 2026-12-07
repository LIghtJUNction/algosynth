import Std

namespace Recurrence

def accumulate : Nat → Nat
  | 0 => 0
  | n + 1 => accumulate n + 1

def statement : Prop := ∀ n : Nat, accumulate n = n

end Recurrence
