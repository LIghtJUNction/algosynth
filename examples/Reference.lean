import Std

def reference (x y : BitVec 64) : BitVec 64 :=
  (x ^^^ y) + 7
