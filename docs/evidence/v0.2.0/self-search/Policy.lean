import AlgSynth.SearchPolicy
import AlgSynth.Audit
import Lean.Elab.Command
set_option debug.skipKernelTC false

run_cmd _root_.AlgSynth.auditTheorem `AlgSynth.SearchPolicy.fullSamples_eq_shortCircuit

run_cmd _root_.AlgSynth.auditTheorem `AlgSynth.SearchPolicy.shortCircuit_reverse

run_cmd _root_.AlgSynth.auditTheorem `AlgSynth.SearchPolicy.accepts_eq

run_cmd _root_.AlgSynth.auditTheorem `AlgSynth.SearchPolicy.filter_keeps_order

run_cmd _root_.AlgSynth.auditTheorem `AlgSynth.SearchPolicy.bounded_matches
