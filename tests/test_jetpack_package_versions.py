"""Synthetic package records through inventory, observation and engine comparison (#200)."""
import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from egrit_preflight.device import inspect_device
from egrit_preflight.engine import compare
from egrit_preflight.observe import observe_device
from egrit_preflight.runner import CmdResult


class JetPackPackageVersions(unittest.TestCase):
    def test_package_suffixes_in_inventory_observation_and_engine_comparison(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            release = root / "etc/nv_tegra_release"
            release.parent.mkdir()
            release.write_text("# R36 (release), REVISION: 4.3, BOARD: generic\n")
            model = root / "proc/device-tree/model"
            model.parent.mkdir(parents=True)
            model.write_bytes(b"Synthetic Orin\0")
            engine = root / "synthetic.plan"
            engine.write_bytes(b"synthetic engine fixture")
            build = root / "build.json"
            build.write_text(json.dumps({
                "engine_sha256": "sha256:" + hashlib.sha256(engine.read_bytes()).hexdigest(),
                "jetpack": "6.2",
            }))
            target = root / "target.json"

            for raw, version in (("6.2+b77", "6.2"), ("6.2.1+b38", "6.2.1"),
                                 ("6.2-b104", "6.2"), ("1:6.2+b77", "6.2")):
                with self.subTest(raw=raw):
                    def runner(argv, timeout):
                        package = raw if argv[-1] == "nvidia-jetpack" else "10.3.0+cuda12"
                        return CmdResult(argv, 0, "install ok installed\t" + package)

                    inventory = inspect_device(runner, release)
                    self.assertEqual(inventory["software"]["jetpack"], version)
                    self.assertEqual(inventory["runtimes"]["tensorrt"], "10.3.0")
                    observed = observe_device(runner, root, lambda: "aarch64")
                    self.assertEqual(observed["software"]["jetpack"], version)
                    target.write_text(json.dumps(inventory))
                    outcomes = {c["id"]: c["outcome"] for c in compare(engine, build, target)}
                    self.assertEqual(outcomes["engine.jetpack"], "PASS" if version == "6.2" else "FAIL")
                    self.assertEqual(outcomes["engine.inference"], "REQUIRES_HARDWARE")
