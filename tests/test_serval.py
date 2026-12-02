import json
from pathlib import Path
import unittest

from egrit_preflight.assessment import assess, read_assessment

EXAMPLES = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "serval"


class ServalTests(unittest.TestCase):
    def test_examples(self):
        for file in EXAMPLES.glob("*.assessment.json"):
            doc = json.loads(file.read_text())
            self.assertEqual(read_assessment(doc), assess(json.loads(
                file.with_name(file.name.replace("assessment", "workload")).read_text())))
            self.assertIs(doc["hardware_verified"], False)

    def test_fallback_mismatch_and_unresolved(self):
        workload = json.loads((EXAMPLES / "eurosat-cpu.workload.json").read_text())
        for changes, decision in [
            ({"runtime": "nvidia-optional"}, "cpu-bench-candidate"),
            ({"binary": "incompatible"}, "reject"), ({"binary": "unknown"}, "unresolved"),
            ({"resident_bytes": 9 * 1024**3}, "reject"),
            ({"manifests": workload["manifests"][:1]}, "reject"),
        ]:
            self.assertEqual(assess(dict(workload, **changes))["decision"], decision)
        original = assess(workload)
        for changes in [{"decision": "reject"}, {"hardware_verified": 0}, {"format": "future"}]:
            with self.assertRaises(ValueError):
                read_assessment(dict(original, **changes))
