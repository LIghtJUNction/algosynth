"""Lean certificates for the actual real functions in a calculus search."""

from fractions import Fraction

from .calculus import candidate_terms, result_terms
from .proof import axiom_audit


MATHLIB_IMPORTS = (
    "Mathlib.Analysis.Calculus.Deriv.Pow",
    "Mathlib.Analysis.SpecialFunctions.ExpDeriv",
    "Mathlib.Analysis.SpecialFunctions.Trigonometric.Deriv",
    "Mathlib.MeasureTheory.Integral.IntervalIntegral.FundThmCalculus",
    "Mathlib.Tactic.FunProp",
    "Mathlib.Tactic.NormNum",
    "Mathlib.Tactic.Ring",
)
THEOREMS = ("AlgSynthCertificate.candidate_correct", "AlgSynthCertificate.solution_correct")


def _rational(value):
    value = Fraction(value)
    if value.denominator == 1:
        return f"({value.numerator} : ℝ)"
    return f"(({value.numerator} : ℝ) / ({value.denominator} : ℝ))"


def _basis(basis, variable="x"):
    result = f"({variable} ^ {basis.power})"
    if basis.exp:
        result = f"({result} * Real.exp ({_rational(basis.exp)} * {variable}))"
    if basis.trig != "none":
        result = f"({result} * Real.{basis.trig} ({_rational(basis.frequency)} * {variable}))"
    return result


def _expression(terms, variable="x"):
    return " + ".join(f"({_rational(term.coefficient)} * {_basis(term.basis, variable)})"
                      for term in terms) or "(0 : ℝ)"


def _basis_derivative_proof(basis):
    proof = f"(hasDerivAt_pow {basis.power} x)"
    if basis.exp:
        linear = f"((hasDerivAt_id x).const_mul {_rational(basis.exp)})"
        proof = f"({proof}.mul ({linear}.exp))"
    if basis.trig != "none":
        linear = f"((hasDerivAt_id x).const_mul {_rational(basis.frequency)})"
        proof = f"({proof}.mul ({linear}.{basis.trig}))"
    return proof


def _derivative_proof(terms):
    proofs = [f"({_basis_derivative_proof(term.basis)}.const_mul {_rational(term.coefficient)})"
              for term in terms]
    if not proofs:
        return "(hasDerivAt_const x (0 : ℝ))"
    combined = proofs[0]
    for proof in proofs[1:]:
        combined = f"({combined}.add {proof})"
    return combined


def _endpoint_expression(problem, terms):
    expressions = []
    for term in result_terms(problem, terms):
        factors = [_rational(term.coefficient)]
        if term.exp_argument:
            factors.append(f"Real.exp {_rational(term.exp_argument)}")
        if term.trig != "none":
            factors.append(f"Real.{term.trig} {_rational(term.trig_argument)}")
        expressions.append("(" + " * ".join(factors) + ")")
    return " + ".join(expressions) or "(0 : ℝ)"


def certificate_source(problem, system, numerators, denominator):
    if system.problem != problem:
        raise ValueError("calculus certificate problem differs from the searched system")
    terms = candidate_terms(system, numerators, denominator)
    imports = ["import AlgSynth.Audit", *("import " + name for name in MATHLIB_IMPORTS)]
    lines = [*imports, "", "set_option debug.skipKernelTC false",
             "set_option linter.unusedTactic false",
             "set_option linter.unreachableTactic false",
             "set_option maxRecDepth 100000", "set_option maxHeartbeats 8000000", "",
             "open MeasureTheory intervalIntegral", "namespace AlgSynthCertificate", "",
             f"noncomputable def integrand ({'x' if problem.integrand else '_x'} : ℝ) : ℝ := {_expression(problem.integrand)}",
             f"noncomputable def candidate ({'x' if terms else '_x'} : ℝ) : ℝ := {_expression(terms)}", "",
             "theorem candidate_correct : ∀ x : ℝ, HasDerivAt candidate (integrand x) x := by",
             "  intro x",
             f"  refine {_derivative_proof(terms)}.congr_deriv ?_",
             "  first | (solve | norm_num [integrand]) | (norm_num [integrand]; ring)", ""]
    if problem.kind == "definite-integral":
        lower, upper = _rational(problem.lower), _rational(problem.upper)
        lines += [f"noncomputable def exactResult : ℝ := {_endpoint_expression(problem, terms)}", "",
                  "theorem solution_correct :",
                  f"    (∫ x in {lower}..{upper}, integrand x) = exactResult := by",
                  "  have continuous_integrand : Continuous integrand := by",
                  "    unfold integrand",
                  "    fun_prop",
                  "  calc",
                  f"    (∫ x in {lower}..{upper}, integrand x)",
                  f"        = candidate {upper} - candidate {lower} :=",
                  "      intervalIntegral.integral_eq_sub_of_hasDerivAt",
                  "        (fun x _ => candidate_correct x)",
                  f"        (continuous_integrand.intervalIntegrable {lower} {upper})",
                  "    _ = exactResult := by",
                  "      first | (solve | norm_num [candidate, exactResult]) | (norm_num [candidate, exactResult]; ring)"]
    else:
        lines += ["theorem solution_correct : ∀ C x : ℝ,",
                  "    HasDerivAt (fun y => candidate y + C) (integrand x) x := by",
                  "  intro C x",
                  "  simpa using (candidate_correct x).add_const C"]
    lines += ["", "end AlgSynthCertificate"]
    return "\n".join(lines) + "\n" + "".join(axiom_audit(name) for name in THEOREMS)
