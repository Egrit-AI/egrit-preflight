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
