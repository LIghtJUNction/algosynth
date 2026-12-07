import Lean.Elab.Command
import Std.Tactic.BVDecide

namespace AlgSynth

open Lean

private def isNativeBVName (theoremName dependency : Name) : Bool :=
  match dependency with
  | .str parent suffix =>
    parent == theoremName ++ `_native.bv_decide &&
      match suffix.splitOn "_" with
      | "ax" :: indices =>
        !indices.isEmpty && indices.all (fun index =>
          !index.isEmpty && index.toList.all Char.isDigit)
      | _ => false
  | _ => false

private def isClosedSafeDefinition (env : Environment) (value : Expr) : Bool :=
  match value with
  | .const name levels =>
    levels.isEmpty &&
      match env.checked.get.find? name with
      | some (.defnInfo definition) =>
        definition.safety == .safe && definition.levelParams.isEmpty &&
          !definition.value.hasFVar && !definition.value.hasMVar &&
          !definition.value.hasLooseBVars
      | _ => false
  | _ => false

private def isNativeBVType (env : Environment) (type : Expr) : Bool :=
  if !type.isAppOfArity ``Eq 3 then false
  else
    let arguments := type.getAppArgs
    let expression := arguments[1]!
    arguments[0]!.isConstOf ``Bool &&
      arguments[2]!.isConstOf ``Bool.true &&
      expression.isAppOfArity ``Std.Tactic.BVDecide.Reflect.verifyBVExpr 2 &&
      expression.getAppArgs.all (isClosedSafeDefinition env)

def auditTheorem (theoremName : Lean.Name) : Lean.Elab.Command.CommandElabM Unit := do
  let env ← getEnv
  let some (.thmInfo _) := env.checked.get.find? theoremName
    | throwError "expected a checked theorem: {theoremName}"
  let allowed := [`propext, `Classical.choice, `Quot.sound]
  let dependencies ← collectAxioms theoremName
  for dependency in dependencies do
    unless allowed.contains dependency do
      unless isNativeBVName theoremName dependency do
        throwError "unapproved axiom: {dependency}"
      let some (.axiomInfo declaration) := env.checked.get.find? dependency
        | throwError "expected a native verification axiom: {dependency}"
      if declaration.isUnsafe || !declaration.levelParams.isEmpty ||
          !isNativeBVType env declaration.type then
        throwError "invalid native verification axiom: {dependency}"
  logInfo ("ALGOSYNTH_THEOREM:" ++ theoremName.toString)
  logInfo ("ALGOSYNTH_AXIOMS:" ++ String.intercalate "," (dependencies.toList.map toString))

end AlgSynth
