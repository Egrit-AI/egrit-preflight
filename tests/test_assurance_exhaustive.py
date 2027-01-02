"""Keep the repository assurance harness's claim tied to its complete domain."""

import contextlib
import io
import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location("preflight_exhaustive", ROOT / "assurance/preflight/exhaustive.py")
exhaustive = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(exhaustive)


class ExhaustiveEvidence(unittest.TestCase):
    def run_with_one_check(self):
        output = io.StringIO()
        with patch.object(exhaustive, "MAX_LENGTH", 1), contextlib.redirect_stdout(output):
            result = exhaustive.main()
        return result, output.getvalue()

    def test_domain_drift_does_not_report_a_successful_proof(self):
        cases = (
            (exhaustive.outcomes, "OUTCOMES", ("PASS", "FAIL", "REQUIRES_HARDWARE")),
            (exhaustive.outcomes, "OUTCOMES", ("PASS", "FAIL", "UNKNOWN", "UNKNOWN")),
            (exhaustive.contract, "OVERALL", ("PASS", "FAIL")),
        )
        for module, name, values in cases:
            with self.subTest(name=name, values=values), patch.object(module, name, values):
                status, output = self.run_with_one_check()
                self.assertEqual(status, 1)
                self.assertIn("declared outcome domain differs from PF-3", output)
                self.assertNotIn("PF-3 holds", output)

    def test_valid_domains_report_exact_count_and_actual_bound(self):
        with patch.object(exhaustive.outcomes, "OUTCOMES", tuple(reversed(exhaustive.outcomes.OUTCOMES))):
            status, output = self.run_with_one_check()
        self.assertEqual(status, 0)
        self.assertIn("5 outcome lists of length 0 to 1 checked", output)
        self.assertIn("15 (list, claimed overall) pairs", output)
        self.assertIn("PF-3 holds for every list up to length 1", output)
