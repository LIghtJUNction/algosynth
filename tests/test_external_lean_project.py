"""Exercise actual Lake module-path shadowing without importing Mathlib."""

import os
from pathlib import Path
import shutil
import tempfile
import unittest

from algosynth.process import run as run_process
from algosynth.proof import ROOT, check_certificate, ensure_lean, lake_command


HAS_LEAN = bool(shutil.which(os.environ.get("ALGOSYNTH_LAKE") or os.environ.get("LAKE") or "lake"))


@unittest.skipUnless(HAS_LEAN, "Lean toolchain required for actual external-project checks")
class ExternalLeanProjectTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        ensure_lean()

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="algosynth-external-project-")
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.project = self.directory / "shadow"
        (self.project / "AlgSynth").mkdir(parents=True)
        (self.project / "lakefile.toml").write_text(
            'name = "shadow"\nversion = "0.1.0"\ndefaultTargets = ["AlgSynth"]\n'
            '[[lean_lib]]\nname = "AlgSynth"\n')
        (self.project / "lean-toolchain").write_text((ROOT / "lean-toolchain").read_text())
        (self.project / "AlgSynth.lean").write_text("import AlgSynth.Audit\n")

    def test_local_auditor_precedes_same_named_external_module(self):
        (self.project / "AlgSynth/Audit.lean").write_text(
            "import Lean.Elab.Command\nopen Lean\nnamespace AlgSynth\n"
            "def auditTheorem (_theoremName : Name) : Elab.Command.CommandElabM Unit := do\n"
            '  throwError "SHADOW_AUDITOR_SELECTED"\nend AlgSynth\n')
        clean_environment = os.environ.copy()
        clean_environment.pop("LEAN_PATH", None)
        built = run_process([lake_command(), "build"], cwd=self.project,
                            env=clean_environment, text=True, capture_output=True, timeout=60)
        self.assertEqual(built.returncode, 0, built.stdout + built.stderr)
        source = ("import AlgSynth.Audit\nimport Lean.Elab.Command\n"
                  "set_option debug.skipKernelTC false\n"
                  "theorem AlgSynthCertificate.path_check : (1 : Nat) = 1 := by rfl\n"
                  "run_cmd _root_.AlgSynth.auditTheorem `AlgSynthCertificate.path_check\n")
        probe = self.directory / "Probe.lean"
        probe.write_text(source)
        old_environment = os.environ.copy()
        old_environment["LEAN_PATH"] = str(ROOT / ".lake/build/lib/lean")
        # This is the old launch arrangement: Lake puts its shadow library
        # before the inherited local model path, so the fixture must reject.
        shadowed = run_process([lake_command(), "env", "lean", str(probe)], cwd=self.project,
                              env=old_environment, text=True, capture_output=True, timeout=30)
        self.assertNotEqual(shadowed.returncode, 0)
        self.assertIn("SHADOW_AUDITOR_SELECTED", shadowed.stdout + shadowed.stderr)
        checked = check_certificate(source, self.directory / "Certificate.lean", 30,
                                    lean_project=self.project)
        self.assertTrue(checked["verified"], checked["log"])
        self.assertEqual(checked["trust"], "lean_kernel")
        self.assertIn("ALGOSYNTH_THEOREM:AlgSynthCertificate.path_check", checked["log"])
        self.assertNotIn("SHADOW_AUDITOR_SELECTED", checked["log"])

    def test_external_project_must_match_pinned_toolchain(self):
        (self.project / "lean-toolchain").write_text("leanprover/lean4:v4.35.0\n")
        with self.assertRaisesRegex(ValueError, "same pinned lean-toolchain"):
            check_certificate("import Lean\n", self.directory / "WrongVersion.lean", 30,
                              lean_project=self.project)


if __name__ == "__main__":
    unittest.main()
