"""Catalogue output is navigation, not evidence for an engine target."""

import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from egrit_preflight import cli
from tests.test_capture import Session


def run(args):
    def unexpected_command(*_args, **_kwargs):
        raise AssertionError("engine comparison and explicit target lookup must stay offline")

    out, err = io.StringIO(), io.StringIO()
    code = cli.main(args, out=out, err=err, runner=unexpected_command)
    return code, out.getvalue(), err.getvalue()


def engine_fixture(directory):
    artifact = directory / "sample.engine"
    data = b"synthetic engine bytes, never executed"
    artifact.write_bytes(data)
    build = directory / "build.json"
    build.write_text(json.dumps({"engine_sha256": "sha256:" + hashlib.sha256(data).hexdigest()}), encoding="utf-8")
    return artifact, build


class EngineNavigationTarget(unittest.TestCase):
    def test_cli_refuses_both_catalogue_envelopes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            artifact, build = engine_fixture(root)
            target = root / "target.json"
            common = ["engine", "--engine", str(artifact), "--build-record", str(build), "--target", str(target), "--json"]
            for navigation in (["--list"], ["--nearest", "--l4t", "36.4.7"]):
                code, payload, err = run(["target", *navigation, "--json"])
                self.assertEqual(code, 0, err)
                target.write_text(payload, encoding="utf-8")
                for flags in ([], ["--strict"]):
                    with self.subTest(navigation=navigation, flags=flags), patch("egrit_preflight.engine.digest") as digest:
                        code, out, err = run(common + flags)
                        digest.assert_not_called()
                        self.assertEqual(code, 2)
                        self.assertEqual(out, "")
                        self.assertIn("not a target record", err)
                        self.assertIn("target --jetpack VERSION", err)

            code, payload, err = run(["target", "--jetpack", "6.2.1", "--json"])
            self.assertEqual(code, 0, err)
            target.write_text(payload, encoding="utf-8")
            code, out, err = run(common)
            self.assertEqual(code, 0, err)
            checks = {c["id"]: c["outcome"] for c in json.loads(out)["checks"]}
            self.assertEqual(checks["engine.digest"], "PASS")
            self.assertEqual(checks["engine.inference"], "REQUIRES_HARDWARE")

            target.write_text(json.dumps({"format": [], "software": {"jetpack": "6.2.1"}}), encoding="utf-8")
            code, out, err = run(common)
            self.assertEqual(code, 0, err)
            self.assertEqual(json.loads(out)["overall"], "UNKNOWN")

    def test_capture_records_refusal_without_an_engine_result(self):
        with Session() as session:
            artifact, build = engine_fixture(session.work)
            target = session.work / "catalogue.json"
            code, payload, err = run(["target", "--list", "--json"])
            self.assertEqual(code, 0, err)
            target.write_text(payload, encoding="utf-8")
            code, _, err = session.run("-d", "bundle", "--engine", str(artifact), "--build-record", str(build),
                                       "--engine-target", str(target))
            self.assertEqual(code, 0, err)
            bundle = session.work / "bundle"
            step = json.loads((bundle / "manifest.json").read_text(encoding="utf-8"))["steps"]["engine"]
            self.assertFalse(step["ran"])
            self.assertIsNone(step["file"])
            self.assertIn("not a target record", step["reason"])
            self.assertFalse((bundle / "engine.json").exists())
