"""Local command-line controls for the installed verifier smoke harness."""

from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "check_installed_verifier.py"


class InstalledVerifierSmokeTests(unittest.TestCase):
    def test_refuses_optimisation_before_opening_any_inputs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for flag in ("-O", "-OO"):
                with self.subTest(flag=flag):
                    result = subprocess.run(
                        [sys.executable, "-I", flag, str(SCRIPT),
                         "--base", str(root / "base"), "--crypto", str(root / "crypto"),
                         "--wheel", str(root / "wheel"), "--fixture-source", str(root / "fixtures"),
                         "--crypto-version", "unused"],
                        cwd=root, capture_output=True, text=True, timeout=10,
                    )
                    self.assertEqual(result.returncode, 1)
                    self.assertEqual(result.stdout, "")
                    self.assertEqual(result.stderr, "Run the installed verifier smoke without Python optimisation.\n")
                    self.assertEqual(list(root.iterdir()), [])

    def test_help_remains_available(self):
        result = subprocess.run([sys.executable, "-I", "-O", str(SCRIPT), "--help"],
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0)
        self.assertIn("--fixture-source", result.stdout)
        self.assertEqual(result.stderr, "")


if __name__ == "__main__":
    unittest.main()
