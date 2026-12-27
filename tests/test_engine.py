import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from egrit_preflight.cli import main


class EngineComparison(unittest.TestCase):
    def test_engine_cli_uses_actual_bytes_and_preserves_unknowns(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            artifact = root / "sample.engine"
            artifact.write_bytes(b"synthetic")
            build = {"engine_sha256": "sha256:" + hashlib.sha256(b"synthetic").hexdigest(),
                     "module": "NX 16GB", "jetpack": "6.2", "l4t": "36.4.3", "tensorrt": "10.3"}
            target = {"software": {"jetpack": "6.2", "jetson_linux": "36.4.3"},
                      "inventory": {"facts": {"model": {"value": "NX 16GB"}}}, "runtimes": {"tensorrt": "10.3"}}
            (root / "build").write_text(json.dumps(build))
            args = ["engine", "--engine", str(artifact), "--build-record", str(root / "build"),
                    "--target", str(root / "target"), "--strict", "--json"]
            for version, status, code in [("10.3", "PASS", 0), ("10.2", "FAIL", 1), (None, "UNKNOWN", 3)]:
                target["runtimes"]["tensorrt"] = version
                (root / "target").write_text(json.dumps(target))
                output = io.StringIO()
                self.assertEqual(main(args, out=output), code)
                checks = {c["id"]: c["outcome"] for c in json.loads(output.getvalue())["checks"]}
                self.assertEqual(checks["engine.tensorrt"], status)
                self.assertEqual(checks["engine.inference"], "REQUIRES_HARDWARE")
            target["runtimes"]["tensorrt"] = "10.2"
            (root / "target").write_text(json.dumps(target))
            terminal = io.StringIO()
            self.assertEqual(main(args[:-1], out=terminal), 1)
            self.assertIn("[FAIL] engine.tensorrt: Build tensorrt='10.3'", terminal.getvalue())
            self.assertIn("target runtimes.tensorrt='10.2'", terminal.getvalue())

            artifact.write_bytes(b"different")
            output = io.StringIO()
            self.assertEqual(main(args, out=output), 1)
            checks = {c["id"]: c for c in json.loads(output.getvalue())["checks"]}
            self.assertEqual(checks["engine.digest"]["outcome"], "FAIL")
            for field in ("module", "jetpack", "l4t", "tensorrt"):
                self.assertEqual(checks["engine." + field]["outcome"], "UNKNOWN")
            self.assertEqual(checks["engine.inference"]["outcome"], "REQUIRES_HARDWARE")

    def test_duplicate_keys_refused_before_hash_or_comparison(self):
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            artifact = root / "sample.engine"
            artifact.write_bytes(b"synthetic")
            digest = "sha256:" + hashlib.sha256(b"synthetic").hexdigest()
            build_path, target_path = root / "build", root / "target"
            build = {"engine_sha256": digest, "module": "NX 16GB", "jetpack": "6.2",
                     "l4t": "36.4.3", "tensorrt": "10.3"}
            target = {"software": {"jetpack": "6.2", "jetson_linux": "36.4.3"},
                      "inventory": {"facts": {"model": {"value": "NX 16GB"}}}, "runtimes": {"tensorrt": "10.3"}}
            build_json, target_json = json.dumps(build), json.dumps(target)
            args = ["engine", "--engine", str(artifact), "--build-record", str(build_path),
                    "--target", str(target_path), "--strict", "--json"]
            cases = (
                (build_json.replace('"engine_sha256":', '"engine_sha256": "sha256:wrong", "engine_sha256":'),
                 target_json),
                (build_json.replace('"tensorrt":', '"tensorrt": "10.2", "tensorrt":'), target_json),
                (build_json.replace('"tensorrt":', '"tensorrt": "10.3", "tensorrt":'), target_json),
                (build_json, target_json.replace('"tensorrt":', '"tensorrt": "10.2", "tensorrt":')),
                (build_json, target_json.replace('"software":', '"software": {}, "software":')),
                (build_json, target_json.replace('"value":', '"value": "other board", "value":')),
            )
            for duplicate_build, duplicate_target in cases:
                with self.subTest(build=duplicate_build, target=duplicate_target):
                    build_path.write_text(duplicate_build)
                    target_path.write_text(duplicate_target)
                    out, err = io.StringIO(), io.StringIO()
                    with patch("egrit_preflight.engine.digest", return_value=digest) as hashed:
                        self.assertEqual(main(args, out=out, err=err), 2)
                        hashed.assert_not_called()
                    self.assertEqual(out.getvalue(), "")
                    self.assertIn("duplicate JSON key", err.getvalue())
            build_path.write_text(build_json)
            target_path.write_text(target_json)
            out, err = io.StringIO(), io.StringIO()
            self.assertEqual(main(args, out=out, err=err), 0, err.getvalue())
            checks = {c["id"]: c["outcome"] for c in json.loads(out.getvalue())["checks"]}
            self.assertEqual(checks["engine.digest"], "PASS")
            self.assertEqual(checks["engine.tensorrt"], "PASS")
            self.assertEqual(checks["engine.inference"], "REQUIRES_HARDWARE")
