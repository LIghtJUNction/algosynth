import AlgSynth
import Lean.Elab.Command



set_option debug.skipKernelTC false
set_option maxRecDepth 100000
set_option maxHeartbeats 8000000
namespace AlgSynthCertificate
open AlgSynth
def candidate : _root_.AlgSynth.Program := [⟨13, 0⟩]
def samples : List (_root_.AlgSynth.Word × _root_.AlgSynth.Word × _root_.AlgSynth.Word) := [(0, 0, 0), (1, 0, 1), (0, 1, 1), (3, 5, 6), (18446744073709551615, 9223372036854775808, 9223372036854775807)]
theorem candidate_correct : _root_.AlgSynthCertificate.samples.all (fun row => _root_.AlgSynth.run _root_.AlgSynthCertificate.candidate row.1 row.2.1 == row.2.2) = true := by
  decide +kernel
end AlgSynthCertificate

run_cmd _root_.AlgSynth.auditTheorem `AlgSynthCertificate.candidate_correct
