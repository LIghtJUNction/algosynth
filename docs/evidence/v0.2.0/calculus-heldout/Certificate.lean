import AlgSynth.Audit
import Mathlib.Analysis.Calculus.Deriv.Pow
import Mathlib.Analysis.SpecialFunctions.ExpDeriv
import Mathlib.Analysis.SpecialFunctions.Trigonometric.Deriv
import Mathlib.MeasureTheory.Integral.IntervalIntegral.FundThmCalculus
import Mathlib.Tactic.FunProp
import Mathlib.Tactic.NormNum
import Mathlib.Tactic.Ring

set_option debug.skipKernelTC false
set_option linter.unusedTactic false
set_option linter.unreachableTactic false
set_option maxRecDepth 100000
set_option maxHeartbeats 8000000

open MeasureTheory intervalIntegral
namespace AlgSynthCertificate

noncomputable def integrand (x : ℝ) : ℝ := ((1 : ℝ) * (((x ^ 1) * Real.exp ((2 : ℝ) * x)) * Real.sin ((3 : ℝ) * x)))
noncomputable def candidate (x : ℝ) : ℝ := (((5 : ℝ) / (169 : ℝ)) * (((x ^ 0) * Real.exp ((2 : ℝ) * x)) * Real.sin ((3 : ℝ) * x))) + (((12 : ℝ) / (169 : ℝ)) * (((x ^ 0) * Real.exp ((2 : ℝ) * x)) * Real.cos ((3 : ℝ) * x))) + (((2 : ℝ) / (13 : ℝ)) * (((x ^ 1) * Real.exp ((2 : ℝ) * x)) * Real.sin ((3 : ℝ) * x))) + (((-3 : ℝ) / (13 : ℝ)) * (((x ^ 1) * Real.exp ((2 : ℝ) * x)) * Real.cos ((3 : ℝ) * x)))

theorem candidate_correct : ∀ x : ℝ, HasDerivAt candidate (integrand x) x := by
  intro x
  refine (((((((hasDerivAt_pow 0 x).mul (((hasDerivAt_id x).const_mul (2 : ℝ)).exp)).mul (((hasDerivAt_id x).const_mul (3 : ℝ)).sin)).const_mul ((5 : ℝ) / (169 : ℝ))).add ((((hasDerivAt_pow 0 x).mul (((hasDerivAt_id x).const_mul (2 : ℝ)).exp)).mul (((hasDerivAt_id x).const_mul (3 : ℝ)).cos)).const_mul ((12 : ℝ) / (169 : ℝ)))).add ((((hasDerivAt_pow 1 x).mul (((hasDerivAt_id x).const_mul (2 : ℝ)).exp)).mul (((hasDerivAt_id x).const_mul (3 : ℝ)).sin)).const_mul ((2 : ℝ) / (13 : ℝ)))).add ((((hasDerivAt_pow 1 x).mul (((hasDerivAt_id x).const_mul (2 : ℝ)).exp)).mul (((hasDerivAt_id x).const_mul (3 : ℝ)).cos)).const_mul ((-3 : ℝ) / (13 : ℝ)))).congr_deriv ?_
  first | (solve | norm_num [integrand]) | (norm_num [integrand]; ring)

noncomputable def exactResult : ℝ := (((-12 : ℝ) / (169 : ℝ))) + (((-27 : ℝ) / (169 : ℝ)) * Real.exp (2 : ℝ) * Real.cos (3 : ℝ)) + (((31 : ℝ) / (169 : ℝ)) * Real.exp (2 : ℝ) * Real.sin (3 : ℝ))

theorem solution_correct :
    (∫ x in (0 : ℝ)..(1 : ℝ), integrand x) = exactResult := by
  have continuous_integrand : Continuous integrand := by
    unfold integrand
    fun_prop
  calc
    (∫ x in (0 : ℝ)..(1 : ℝ), integrand x)
        = candidate (1 : ℝ) - candidate (0 : ℝ) :=
      intervalIntegral.integral_eq_sub_of_hasDerivAt
        (fun x _ => candidate_correct x)
        (continuous_integrand.intervalIntegrable (0 : ℝ) (1 : ℝ))
    _ = exactResult := by
      first | (solve | norm_num [candidate, exactResult]) | (norm_num [candidate, exactResult]; ring)

end AlgSynthCertificate

run_cmd _root_.AlgSynth.auditTheorem `AlgSynthCertificate.candidate_correct

run_cmd _root_.AlgSynth.auditTheorem `AlgSynthCertificate.solution_correct
