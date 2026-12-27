"""Declared versus observed software-stack evidence (#197 P1). CPU-only fixtures; no hardware is exercised."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from egrit_preflight.inventory import collect_inventory
from egrit_preflight.stack import collect_stack_evidence, read_driver_version
from tests.fakes import FakeRunner, ok

OPEN_RM = ("NVRM version: NVIDIA UNIX Open Kernel Module for aarch64  580.00  Release Build  "
           "(builder@private-host-42)  Mon Jan  1 00:00:00 UTC 2026\nGCC version:  gcc version 13.2.0\n")
LEGACY_RM = "NVRM version: NVIDIA UNIX x86_64 Kernel Module  535.104.05  Sat Aug 19 01:15:15 UTC 2023\n"


def _fact(value, source="fixture"):
    return {"value": value, "source": source, "status": "observed" if value is not None else "unknown",
            "reason": None if value is not None else "unavailable or unreadable"}


def _facts(jetpack="6.2", jetson_linux="36.4.3", kernel="5.15.148-tegra", cuda="12.6", tensorrt="10.3.0"):
    return {"jetpack": _fact(jetpack, "dpkg-query nvidia-jetpack"),
            "jetson_linux": _fact(jetson_linux, "/etc/nv_tegra_release"),
            "kernel": _fact(kernel, "platform.release"),
            "cuda": _fact(cuda, "dpkg-query cuda-cudart-*"),
            "tensorrt": _fact(tensorrt, "dpkg-query libnvinfer[0-9]*")}


CARRIER = {"carrier": {"value": {"vendor": "NVIDIA", "id": "p3768-0000", "name": "Orin Nano devkit"},
                       "source": "/proc/device-tree/compatible", "status": "declared", "reason": None}}
MODULE_ONLY = {"carrier": {"value": None, "source": "/proc/device-tree/compatible", "status": "unknown",
                           "reason": "no recognised carrier ID in device-tree compatible"}}


class StackEvidenceTests(unittest.TestCase):
    def stack(self, facts=None, carrier=CARRIER, driver=None):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            if driver is not None:
                (root / "proc/driver/nvidia").mkdir(parents=True)
                (root / "proc/driver/nvidia/version").write_text(driver)
            return collect_stack_evidence(facts if facts is not None else _facts(), carrier, root=root)

    def test_package_and_file_layers_are_declared_never_observed(self):
        layers = self.stack()["layers"]
        for name, basis in (("jetpack", "package-database"), ("jetson_linux", "release-file"),
                            ("cuda", "package-database"), ("tensorrt", "package-database")):
            with self.subTest(layer=name):
                self.assertEqual(layers[name]["evidence"], "declared")
                self.assertEqual(layers[name]["basis"], basis)
        self.assertEqual(layers["carrier"], {"value": {"vendor": "NVIDIA", "id": "p3768-0000"},
                                             "evidence": "declared", "basis": "device-tree-compatible",
                                             "source": "/proc/device-tree/compatible", "reason": None})

    def test_alternate_root_does_not_report_the_running_kernel(self):
        kernel = self.stack()["layers"]["kernel"]
        self.assertIsNone(kernel["value"])
        self.assertEqual(kernel["evidence"], "none")
        self.assertIn("alternate root", kernel["reason"])

    def test_live_root_kernel_is_observed(self):
        with patch("egrit_preflight.stack.read_driver_version",
                   return_value={"value": None, "evidence": "none", "basis": "loaded-driver-interface",
                                 "source": "/proc/driver/nvidia/version", "reason": "fixture"}):
            kernel = collect_stack_evidence(_facts(), CARRIER, root=Path("/"))["layers"]["kernel"]
        self.assertEqual((kernel["value"], kernel["evidence"], kernel["basis"]),
                         ("5.15.148-tegra", "observed", "running-kernel"))

    def test_missing_tools_leave_layers_unknown_with_reasons(self):
        facts = {name: _fact(None) for name in ("jetpack", "jetson_linux", "kernel", "cuda", "tensorrt")}
        stack = self.stack(facts=facts, carrier={})
        for name, layer in stack["layers"].items():
            with self.subTest(layer=name):
                self.assertIsNone(layer["value"])
                self.assertEqual(layer["evidence"], "none")
                self.assertTrue(layer["reason"])
        self.assertEqual(stack["checks"][0]["state"], "unknown")

    def test_module_only_carrier_is_not_inferred(self):
        carrier = self.stack(carrier=MODULE_ONLY)["layers"]["carrier"]
        self.assertIsNone(carrier["value"])
        self.assertEqual(carrier["evidence"], "none")
        self.assertEqual(carrier["reason"], "no recognised carrier ID in device-tree compatible")

    def test_driver_interface_keeps_only_the_version(self):
        for text, version in ((OPEN_RM, "580.00"), (LEGACY_RM, "535.104.05")):
            with self.subTest(version=version), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                (root / "proc/driver/nvidia").mkdir(parents=True)
                (root / "proc/driver/nvidia/version").write_text(text)
                live = read_driver_version(root, live=True)
                copy = read_driver_version(root, live=False)
                self.assertEqual((live["value"], live["evidence"], live["basis"]),
                                 (version, "observed", "loaded-driver-interface"))
                # A file under an alternate root is a statement about some system, not this one's loaded driver.
                self.assertEqual((copy["value"], copy["evidence"], copy["basis"]),
                                 (version, "declared", "driver-interface-file"))
                self.assertNotIn("private-host", json.dumps([live, copy]))

    def test_absent_malformed_and_conflicting_driver_interfaces_stay_unknown(self):
        for text in (None, "", "NVRM version: something else\n", OPEN_RM + LEGACY_RM, "NVRM version: NVIDIA UNIX "
                     "Open Kernel Module for aarch64  Release Build", "\xff" * 5000):
            with self.subTest(text=(text or "")[:30]):
                driver = self.stack(driver=text)["layers"]["gpu_driver"]
                self.assertIsNone(driver["value"])
                self.assertEqual(driver["evidence"], "none")
                self.assertTrue(driver["reason"])
                if text is None:
                    self.assertIn("not inferred from a loaded module", driver["reason"])

    def test_driver_capture_rejects_non_ascii_and_non_line_control_bytes(self):
        valid = LEGACY_RM.rstrip("\n").encode("ascii")
        malformed = (
            b"other\v" + valid + b"\n",
            b"other\x1c" + valid + b"\n",
            valid + b"\v",
            valid + b" build host \xff\n",
            valid + b" build host \x00\n",
            valid + b"\r",
        )
        for data in malformed:
            with self.subTest(data=data), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                path = root / "proc/driver/nvidia/version"
                path.parent.mkdir(parents=True)
                path.write_bytes(data)
                driver = read_driver_version(root, live=False)
                self.assertIsNone(driver["value"])
                self.assertEqual(driver["evidence"], "none")
                self.assertTrue(driver["reason"])

    def test_driver_version_must_be_first_and_unambiguous(self):
        # An unrelated first line or a hidden second version is not the RM driver's first-line receipt.
        for data in ("other receipt\n" + LEGACY_RM,
                     "\n" + LEGACY_RM,
                     "GCC version: gcc version 13.2\n" + OPEN_RM,
                     LEGACY_RM + " " + OPEN_RM):
            for live in (True, False):
                with self.subTest(data=data, live=live), tempfile.TemporaryDirectory() as directory:
                    root = Path(directory)
                    path = root / "proc/driver/nvidia/version"
                    path.parent.mkdir(parents=True)
                    path.write_text(data)
                    driver = read_driver_version(root, live=live)
                    self.assertIsNone(driver["value"])
                    self.assertEqual(driver["evidence"], "none")
                    self.assertTrue(driver["reason"])

    def test_driver_capture_recognizes_lf_crlf_and_single_line(self):
        valid = LEGACY_RM.rstrip("\n").encode("ascii")
        for data in (valid, valid + b"\n", valid + b"\r\nGCC version:  13.2\r\n"):
            with self.subTest(data=data), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                path = root / "proc/driver/nvidia/version"
                path.parent.mkdir(parents=True)
                path.write_bytes(data)
                driver = read_driver_version(root, live=False)
                self.assertEqual((driver["value"], driver["evidence"], driver["basis"]),
                                 ("535.104.05", "declared", "driver-interface-file"))

    def test_module_alone_never_yields_a_driver_version(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "sys/module/nvgpu").mkdir(parents=True)
            (root / "sys/module/nvgpu/initstate").write_text("live\n")
            driver = read_driver_version(root, live=True)
        self.assertIsNone(driver["value"])

    def test_unreadable_driver_interface_is_denied_not_absent(self):
        with tempfile.TemporaryDirectory() as directory, \
                patch("egrit_preflight.stack.safe.read_small_file", side_effect=PermissionError):
            driver = read_driver_version(Path(directory), live=True)
        self.assertEqual(driver["reason"], "permission denied")

    def test_pairing_with_bundled_records(self):
        for jetpack, l4t, state in (("6.2", "36.4.3", "consistent"), ("6.1", "36.4", "consistent"),
                                    ("6.1", "36.4.0", "consistent"), ("6.2", "36.4.4", "conflicting"),
                                    ("5.1.8", "36.4.3", "conflicting"), ("7.0", "38.2", "unknown"),
                                    ("6.2", "R36", "unknown"), (None, "36.4.3", "unknown")):
            with self.subTest(jetpack=jetpack, l4t=l4t):
                check = self.stack(facts=_facts(jetpack=jetpack, jetson_linux=l4t))["checks"][0]
                self.assertEqual(check["state"], state)
                self.assertEqual(check["layers"], ["jetpack", "jetson_linux"])
                if state == "conflicting":
                    self.assertIn("the release file states " + l4t, check["reason"])
                if state == "consistent":
                    self.assertIsNone(check["reason"])
                    self.assertEqual(check["record"], "jetpack-" + jetpack)

    def test_deterministic_json(self):
        first = json.dumps(self.stack(driver=OPEN_RM), sort_keys=True)
        second = json.dumps(self.stack(driver=OPEN_RM), sort_keys=True)
        self.assertEqual(first, second)


class InventoryIntegrationTests(unittest.TestCase):
    def test_inventory_carries_stack_outside_the_strict_fact_set(self):
        runner = FakeRunner([
            (("dpkg-query", "-W", "-f=${Status}\t${Version}", "nvidia-jetpack"), ok("install ok installed\t6.2+b77")),
            (("dpkg-query", "-W", "-f=${Status}\t${Version}\n", "cuda-cudart-*"),
             ok("install ok installed\t12.6.68-1\n")),
            (("dpkg-query", "-W", "-f=${Status}\t${Version}\n", "libnvinfer[0-9]*"),
             ok("install ok installed\t10.3.0.30-1+cuda12.5\n")),
        ])
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "etc").mkdir()
            (root / "etc/nv_tegra_release").write_text("# R36 (release), REVISION: 4.4, GCID: 1, BOARD: generic\n")
            record = collect_inventory(runner, root, workspace=root)
        self.assertNotIn("software_stack", record["inventory"]["facts"])
        stack = record["software_stack"]
        self.assertEqual(stack["schema_version"], 1)
        self.assertEqual(stack["layers"]["jetpack"]["value"], "6.2")
        self.assertEqual(stack["layers"]["jetson_linux"]["value"], "36.4.4")
        self.assertEqual(stack["layers"]["cuda"]["value"], "12.6.68")
        # A JetPack 6.2 meta-package beside a 36.4.4 release file disagrees with the bundled 6.2 record.
        self.assertEqual(stack["checks"][0]["state"], "conflicting")
        # Inventory facts keep their existing grading; the stack section adds the declared/observed distinction.
        self.assertEqual(record["inventory"]["facts"]["jetpack"]["status"], "observed")
        self.assertEqual(stack["layers"]["jetpack"]["evidence"], "declared")
        # No extra command is run for the stack section.
        self.assertFalse([call for call in runner.calls if "nvidia" in " ".join(call) and "jetpack" not in
                          " ".join(call)])


if __name__ == "__main__":
    unittest.main()
