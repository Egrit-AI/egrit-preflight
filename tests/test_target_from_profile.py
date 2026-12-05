"""target --from-profile (#128): one vendor-side format with a command that reads it. Synthetic fixtures only."""

import io
import json
import tempfile
import unittest
from pathlib import Path

from egrit_preflight import cli
from egrit_preflight.image import inspect_image, load_target_detail
from tests.fakes import DIGEST, FakeRunner, image_inspect, ok

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "tests" / "fixtures" / "profiles"
COMPLETE = FIXTURES / "valid" / "complete-declared.json"


def run(argv):
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(argv, out=out, err=err, runner=lambda *a, **k: (_ for _ in ()).throw(AssertionError("no process")))
    return code, out.getvalue(), err.getvalue()


class FromProfileTests(unittest.TestCase):
    def test_a_valid_profile_gives_a_declared_target_record_naming_the_profile(self):
        code, out, err = run(["target", "--from-profile", str(COMPLETE)])
        self.assertEqual(code, 0, err)
        record = json.loads(out)
        self.assertEqual(record["status"], "declared")
        self.assertEqual(record["profile"]["file"], COMPLETE.name)
        self.assertRegex(record["profile"]["file_sha256"], r"^sha256:[0-9a-f]{64}$")
        self.assertTrue(record["sources"])
        for s in record["sources"]:
            self.assertTrue(s["url"].startswith("https://") and s["retrieved"])
            self.assertIn(f"{s['url']} (retrieved {s['retrieved']})", err)
        self.assertIn("graded declared; none is promoted to observed", err)
        self.assertNotIn("observed\"", out)

    def test_observed_statements_are_still_exported_declared(self):
        code, out, _ = run(["target", "--from-profile", str(FIXTURES / "valid" / "observed-statements.json")])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["status"], "declared")

    def test_every_invalid_fixture_is_refused_with_every_reason_and_nothing_printed(self):
        for path in sorted((FIXTURES / "invalid").glob("*.json")):
            with self.subTest(path.name):
                code, out, err = run(["target", "--from-profile", str(path)])
                self.assertEqual((code, out), (1, ""))
                self.assertIn("Profile refused", err)
                self.assertIn("Nothing from it is used", err)
        doc = json.loads(COMPLETE.read_text())
        del doc["identity"]["model"]
        doc["facts"]["cuda"] = "12.6"
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "two-problems.json"
            path.write_text(json.dumps(doc))
            code, out, err = run(["target", "--from-profile", str(path)])
        self.assertEqual((code, out), (1, ""))
        self.assertIn("identity.model is missing", err)
        self.assertIn("facts.cuda must be a list", err)

    def test_missing_file_is_one_sentence(self):
        code, _, err = run(["target", "--from-profile", "/nonexistent/profile.json"])
        self.assertEqual(code, 2)
        self.assertIn("File not found", err)

    def test_the_record_drives_image_target_and_every_target_check_is_declared(self):
        code, out, _ = run(["target", "--from-profile", str(COMPLETE)])
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "target.json"
            path.write_text(out)
            self.assertIsNone(load_target_detail(path)["error"])
            runner = FakeRunner([(("docker", "image", "inspect"), ok(image_inspect("arm64")))])
            result = inspect_image(f"nvcr.io/nvidia/l4t-base:r36.4.0@{DIGEST}", str(path), runner=runner)
        target_checks = [c for c in result["checks"] if c["id"].startswith("target.")]
        self.assertTrue(target_checks)
        for c in target_checks:
            self.assertEqual(c["evidence"], "declared", c["id"])
        self.assertNotIn("target.record", {c["id"] for c in target_checks})

    def test_a_missing_fact_stays_unknown_downstream(self):
        code, out, _ = run(["target", "--from-profile", str(FIXTURES / "valid" / "contradictory-jetpack.json")])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["software"]["jetpack"], "not established")


if __name__ == "__main__":
    unittest.main()
