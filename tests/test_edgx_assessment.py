import copy
import json
import io
import unittest
from pathlib import Path

from egrit_preflight.cli import main
from egrit_preflight.assessment_v2 import assess, read_assessment


class EdgxAssessmentTests(unittest.TestCase):
    def test_same_image_separate_references(self):
        path = Path(__file__).parent / "fixtures/serval-v2/jetson-only.workload.json"
        workload = json.loads(path.read_text())
        reports = [assess(workload, target) for target in ("edgx-sterna", "edgx-morus")]
        self.assertEqual(reports[0]["image_digest"], reports[1]["image_digest"])
        self.assertNotEqual(reports[0]["target"]["reference_sha256"], reports[1]["target"]["reference_sha256"])
        for report in reports:
            self.assertEqual(report, read_assessment(report))
            self.assertEqual(report["decision"], "unresolved")
            self.assertIs(report["hardware_verified"], False)
            forged = copy.deepcopy(report)
            forged["decision"] = "cpu-bench-candidate"
            with self.assertRaises(ValueError):
                read_assessment(forged)
        workload["manifests"] = [m for m in workload["manifests"] if m["platform"] == "linux/amd64"]
        for target in ("edgx-sterna", "edgx-morus"):
            self.assertEqual(assess(workload, target)["decision"], "reject")

    def test_cli_resolves_each_bundled_reference(self):
        path = Path(__file__).parent / "fixtures/serval-v2/jetson-only.workload.json"
        for target in ("edgx-sterna", "edgx-morus"):
            with self.subTest(target=target):
                out = io.StringIO()
                self.assertEqual(main(["assess", "--target", target, "--workload", str(path)], out=out), 0)
                report = read_assessment(json.loads(out.getvalue()))
                self.assertEqual(report["target"]["id"], target)
                self.assertEqual(report["decision"], "unresolved")
