"""The report-only parity command validates limits even without sibling readers."""

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "assurance/preflight/parity.py"


class ParityLimits(unittest.TestCase):
    def CLI(self, *args):
        with tempfile.TemporaryDirectory() as tmp:
            empty = Path(tmp)
            env = dict(os.environ, EGRIT_DIR=str(empty / "core"), EGRIT_ELEVATOR_DIR=str(empty / "elevator"),
                       PYTHONPATH=os.pathsep.join(filter(None, (str(ROOT / "src"), os.getenv("PYTHONPATH")))))
            return subprocess.run([sys.executable, str(SCRIPT), *args], env=env, cwd=ROOT,
                                  capture_output=True, text=True, timeout=15, check=False)

    def test_nonpositive_document_count_is_a_usage_error(self):
        for value in ("0", "-1"):
            with self.subTest(value=value):
                result = self.CLI("--count", value)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertEqual(result.stdout, "")
                self.assertIn("--count must be at least 1", result.stderr)
                self.assertNotIn("Traceback", result.stderr)

    def test_negative_show_limit_is_a_usage_error(self):
        result = self.CLI("--show", "-1")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertIn("--show must be non-negative", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_zero_show_and_positive_count_still_allow_absent_readers(self):
        result = self.CLI("--show", "0", "--count", "1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("no other reader present; nothing to compare", result.stdout)
        self.assertEqual(result.stderr, "")
