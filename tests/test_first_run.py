"""First-run messages (#120): the quick-start placeholder, bare commands, report's default and missing files."""

import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from egrit_preflight import cli
from tests.fakes import FakeRunner, INFO_ARM, docker_ok, image_inspect, ok, DIGEST

PINNED = f"ubuntu@{DIGEST}"


def run(argv, rules=()):
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(argv, out=out, err=err, runner=FakeRunner(list(rules)))
    return code, out.getvalue(), err.getvalue()


class FirstRunTests(unittest.TestCase):
    def test_the_quick_start_placeholder_is_named_and_nothing_runs(self):
        for argv in (["image", "--image", "IMAGE_REF"], ["smoke", "--image", "IMAGE_REF", "--pull", "--yes"],
                     ["report", "--image", "IMAGE_REF", "--smoke", "--pull", "--yes", "-o", "report.json"],
                     ["gpu-probe", "--image", "IMAGE_REF", "--yes"]):
            with self.subTest(argv[0]):
                runner = FakeRunner([])
                err = io.StringIO()
                self.assertEqual(cli.main(argv, out=io.StringIO(), err=err, runner=runner), 2)
                self.assertIn("Replace IMAGE_REF with your image reference", err.getvalue())
                self.assertEqual(runner.calls, [])

    def test_bare_commands_get_helpful_usage(self):
        code, _, err = run(["target"])
        self.assertEqual(code, 2)
        self.assertIn("Releases: 5.1.8, 6.1, 6.2, 6.2.1, 6.2.3, 7.2", err)
        code, _, err = run(["image"])
        self.assertEqual(code, 2)
        self.assertIn("egrit-preflight image --image ubuntu:24.04@sha256:<digest>", err)
        code, _, err = run(["pack"])
        self.assertEqual(code, 2)
        self.assertIn("usage: egrit-preflight pack PACK_FILE", err)

    def test_report_prints_text_unless_json(self):
        rules = [(("docker", "image", "inspect"), ok(image_inspect("arm64")))] + docker_ok(INFO_ARM)
        code, out, _ = run(["report", "--image", PINNED], rules)
        self.assertTrue(out.startswith("Report (use --json"), out[:80])
        self.assertIn("Overall:", out)
        self.assertNotIn("{", out.splitlines()[0])
        code_j, out_j, _ = run(["report", "--json", "--image", PINNED], rules)
        self.assertEqual(str(json.loads(out_j)["schema_version"]), "1")
        self.assertEqual(code, code_j)

    def test_missing_files_are_one_plain_sentence(self):
        with tempfile.TemporaryDirectory() as d:
            missing = str(Path(d) / "absent.json")
            cases = (["assess", "--target", "kp-labs-serval-nano", "--workload", missing],
                     ["engine", "--engine", missing, "--build-record", missing, "--target", missing],
                     ["verify", "pack", missing, "--trust-roots", missing])
            for argv in cases:
                with self.subTest(argv[0]):
                    code, _, err = run(argv)
                    self.assertEqual(code, 2)
                    self.assertNotIn("Errno", err)
                    self.assertIn("not found", err.lower())
                    self.assertIn("absent.json", err)


if __name__ == "__main__":
    unittest.main()
