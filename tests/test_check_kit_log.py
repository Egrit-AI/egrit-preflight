"""Local sealed doctor-log framing, without a physical or hardware claim."""

import hashlib
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


CHECKER = Path(__file__).resolve().parents[1] / "scripts" / "check_kit_log.py"
DOCTOR = b"=== doctor (limit 60s)\n"
ENVIRONMENT = b"Environment (read from this process):\n"


class DoctorLogFraming(unittest.TestCase):
    def check(self, body):
        trailer = f"sha256 {hashlib.sha256(body).hexdigest()} (of every line above this one)\n".encode()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "results.txt"
            sealed = body + trailer
            path.write_bytes(sealed)
            result = subprocess.run((sys.executable, str(CHECKER), str(path)), capture_output=True, timeout=5)
            self.assertEqual(path.read_bytes(), sealed)
            return result

    def test_duplicate_or_conflicting_exit_lines_are_refused_even_when_sealed(self):
        cases = (
            b"  [OK] fixture\nexit 0\nexit 0\n",
            b"  [OK] fixture\nexit 1\nexit 0\n",
            b"  [FAIL] fixture\nexit 0\nexit 1\n",
        )
        for block in cases:
            with self.subTest(block=block):
                result = self.check(DOCTOR + ENVIRONMENT + block)
                self.assertEqual(result.returncode, 1)
                self.assertIn(b"doctor output or exit status", result.stderr)

    def test_duplicate_environment_heading_is_refused_even_when_sealed(self):
        result = self.check(DOCTOR + ENVIRONMENT + ENVIRONMENT + b"  [OK] fixture\nexit 0\n")
        self.assertEqual(result.returncode, 1)
        self.assertIn(b"doctor output or exit status", result.stderr)

    def test_one_doctor_status_is_checked_separately_from_other_blocks(self):
        for doctor in (b"  [OK] fixture\nexit 0\n", b"  [FAIL] fixture\nexit 1\n"):
            with self.subTest(doctor=doctor):
                result = self.check(DOCTOR + ENVIRONMENT + doctor + b"=== observe (limit 30s)\nexit 0\n")
                self.assertEqual(result.returncode, 0, result.stderr)
