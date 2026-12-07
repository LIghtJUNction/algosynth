import AlgSynth.Generic

open AlgSynth.Generic

#guard (Layer.sequences (#[0, 1] : Array Nat) 3).count == 8
#guard (Layer.sequences (#[0, 1] : Array Nat) 3).candidateAt 0 == some [0, 0, 0]
#guard (Layer.sequences (#[0, 1] : Array Nat) 3).candidateAt 5 == some [1, 0, 1]
#guard (Layer.sequences (#[0, 1] : Array Nat) 3).candidateAt 8 == none
#guard (Layer.sequences (#[] : Array Nat) 0).candidateAt 0 == some []
#guard (Layer.sequences (#[] : Array Nat) 1).count == 0
#guard (Layer.product (Layer.ofArray #[2, 3]) (Layer.ofArray #[5, 7, 11])).candidateAt 4 == some (3, 7)
#guard (Layer.append (Layer.singleton 8) (Layer.singleton 9)).candidateAt 1 == some 9
#guard (Layer.map (· + 2) (Layer.singleton 8)).candidateAt 0 == some 10

example (inputs : List Nat) (initial : Nat) :
    inputs.foldl (fun state item => state + item) initial =
      inputs.foldl (fun state item => item + state) initial := by
  apply foldlOfStepEq
  exact Nat.add_comm

example (inputs : List Nat) (initial : Nat) :
    inputs.foldl (fun state item => state + item) initial =
      inputs.foldl (fun state item => item + state) initial := by
  apply foldlSimulation _ _ Eq
  · intro left right input equal
    subst right
    exact Nat.add_comm left input
  · rfl
