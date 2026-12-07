from pathlib import Path
import subprocess
import sys
import time
import unittest

from algosynth.process import run


class ProcessTests(unittest.TestCase):
    def test_timeout_terminates_descendants(self):
        script = "import subprocess,sys,time; child=subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)']); print(child.pid,flush=True); time.sleep(60)"
        with self.assertRaises(subprocess.TimeoutExpired) as caught:
            run([sys.executable, "-c", script], timeout=0.2, capture_output=True, text=True)
        pid = int(caught.exception.output.strip())
        for _ in range(50):
            status = Path(f"/proc/{pid}/stat")
            if not status.exists() or status.read_text().split()[2] == "Z":
                break
            time.sleep(0.02)
        else:
            self.fail("timed-out command left its descendant running")

    def test_input_output_and_exit_status(self):
        result = run([sys.executable, "-c", "import sys; print(sys.stdin.read().upper()); sys.exit(3)"],
                     input="hello", capture_output=True, text=True, timeout=2)
        self.assertEqual(result.stdout, "HELLO\n")
        self.assertEqual(result.returncode, 3)


if __name__ == "__main__":
    unittest.main()
