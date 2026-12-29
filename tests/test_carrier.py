"""Unit tests for offline-safe carrier-board and peripheral discovery."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from egrit_preflight.carrier import collect_carrier_discovery
from egrit_preflight.inventory import collect_inventory


def _write(root: Path, rel: str, data: bytes | str):
    path = root / rel.lstrip("/")
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, str):
        path.write_text(data, encoding="utf-8")
    else:
        path.write_bytes(data)
    return path


class CarrierDiscoveryTests(unittest.TestCase):
    def test_nvidia_reference_carrier_and_peripherals(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(root, "/proc/device-tree/model", "NVIDIA Jetson Orin Nano Developer Kit\x00")
            _write(
                root,
                "/proc/device-tree/compatible",
                b"nvidia,p3768-0000+p3767-0005\x00nvidia,tegra234\x00",
            )
            _write(root, "/sys/bus/pci/devices/0000:01:00.0/vendor", "0x10ec\n")
            _write(root, "/sys/bus/pci/devices/0000:01:00.0/device", "0x8168\n")
            _write(root, "/sys/bus/pci/devices/0000:01:00.0/class", "0x020000\n")
            _write(root, "/sys/bus/usb/devices/1-1/idVendor", "046d\n")
            _write(root, "/sys/bus/usb/devices/1-1/idProduct", "0825\n")
            _write(root, "/sys/bus/usb/devices/1-1/product", "HD Webcam\n")
            (root / "sys/block/nvme0n1").mkdir(parents=True)
            (root / "sys/block/loop0").mkdir(parents=True)
            _write(root, "/sys/class/net/eth0/operstate", "up\n")
            _write(root, "/sys/class/net/eth0/address", "aa:bb:cc:dd:ee:ff\n")
            _write(root, "/sys/class/net/lo/operstate", "unknown\n")
            _write(root, "/sys/class/video4linux/video0/name", "vi-output, imx219\n")

            res = collect_carrier_discovery(root=root)
            self.assertEqual(res["carrier"]["status"], "declared")
            self.assertEqual(res["carrier"]["value"]["vendor"], "NVIDIA")
            self.assertEqual(res["carrier"]["value"]["id"], "p3768-0000")
            self.assertEqual(len(res["peripherals"]["pcie"]), 1)
            self.assertEqual(res["peripherals"]["usb"][0]["idVendor"], "046d")
            self.assertEqual(res["peripherals"]["storage"], [{"name": "nvme0n1"}])
            self.assertEqual(res["peripherals"]["network"], [{"name": "eth0", "operstate": "up"}])
            self.assertNotIn("address", res["peripherals"]["network"][0])
            self.assertEqual(res["peripherals"]["video"][0]["device"], "video0")

    def test_network_rows_preserve_presence_without_exporting_site_or_mac_names(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(root, "/sys/class/net/enx001122aabbcc/operstate", "up")
            _write(root, "/sys/class/net/site-lab/operstate", "private-label")
            _write(root, "/sys/class/net/wlan0/operstate", "dormant")
            _write(root, "/sys/class/net/lo/operstate", "unknown")

            carrier = collect_inventory(root=root, workspace=root)["carrier"]
            self.assertEqual(carrier["enumeration"]["network"]["value"], 4)
            self.assertEqual(carrier["peripherals"]["network"], [
                {"name": None, "operstate": "up"},
                {"name": None, "operstate": None},
                {"name": "wlan0", "operstate": "dormant"},
            ])

    def test_antmicro_baseboard_and_eeprom(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(root, "/proc/device-tree/model", "Antmicro Jetson Orin Baseboard\x00")
            _write(
                root,
                "/proc/device-tree/compatible",
                b"antmicro,jetson-orin-baseboard\x00nvidia,tegra234\x00",
            )
            _write(root, "/sys/bus/i2c/devices/0-0050/eeprom", b"\x01\x02\x03\x04")

            res = collect_carrier_discovery(root=root)
            self.assertEqual(res["carrier"]["status"], "declared")
            self.assertEqual(res["carrier"]["value"]["vendor"], "Antmicro")
            self.assertEqual(res["carrier"]["value"]["id"], "antmicro,jetson-orin-baseboard")
            self.assertEqual(len(res["eeproms"]), 1)
            self.assertEqual(res["eeproms"][0]["path"], "/sys/bus/i2c/devices/0-0050/eeprom")
            self.assertEqual(res["eeproms"][0]["status"], "observed")
            self.assertTrue(res["eeproms"][0]["presence_only"])

    def test_ambiguous_module_only_never_infers_carrier(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(root, "/proc/device-tree/model", "NVIDIA Jetson Orin Nano\x00")
            _write(root, "/proc/device-tree/compatible", b"nvidia,p3767-0005\x00nvidia,tegra234\x00")

            res = collect_carrier_discovery(root=root)
            self.assertEqual(res["carrier"]["status"], "unknown")
            self.assertIsNone(res["carrier"]["value"])
            self.assertEqual(res["eeproms"], [])

    def test_carrier_unknown_retains_the_device_tree_read_failure(self):
        from egrit_preflight import safe

        primary = "/proc/device-tree/compatible"
        fallback = "/sys/firmware/devicetree/base/compatible"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            missing = collect_carrier_discovery(root)["carrier"]
            self.assertEqual(missing["status"], "unknown")
            self.assertEqual(missing["reason"], "unavailable or unreadable")

            _write(root, fallback, b"\x00")
            empty = collect_carrier_discovery(root)["carrier"]
            self.assertEqual((empty["source"], empty["reason"]), (fallback, "empty compatible list"))

            read = safe.read_small_file
            def deny_primary(path, **kwargs):
                if path == root / primary.lstrip("/"):
                    raise PermissionError("private diagnostic")
                return read(path, **kwargs)

            with patch.object(safe, "read_small_file", side_effect=deny_primary):
                denied = collect_carrier_discovery(root)["carrier"]
                self.assertEqual((denied["status"], denied["source"], denied["reason"]),
                                 ("unknown", primary, "permission denied"))
                _write(root, fallback, b"antmicro,jetson-orin-baseboard\x00")
                declared = collect_carrier_discovery(root)["carrier"]
                self.assertEqual((declared["status"], declared["source"]), ("declared", fallback))

    def test_sysfs_model_conflict_keeps_carrier_unknown_without_proc_alias(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            base = "/sys/firmware/devicetree/base/"
            _write(root, base + "compatible", "nvidia,p3768-0000+p3767-0005")
            model = _write(root, base + "model", "Antmicro Jetson Orin Baseboard")
            carrier = collect_carrier_discovery(root)["carrier"]
            self.assertEqual(carrier["reason"], "conflicting configured carrier identities")
            self.assertIsNone(carrier["value"])

            model.write_text("NVIDIA p3768-0000")
            carrier = collect_carrier_discovery(root)["carrier"]
            self.assertEqual(carrier["status"], "declared")
            self.assertEqual(carrier["value"]["id"], "p3768-0000")

    def test_conflicting_and_partial_carrier_ids_remain_unknown(self):
        reference = "nvidia,p3768-0000+p3767-0005"
        antmicro = "antmicro,jetson-orin-baseboard"
        cases = [
            ("", [reference, antmicro]),
            ("", [antmicro, reference]),
            ("Antmicro Jetson Orin Baseboard", [reference]),
            ("", ["nvidia,p3768-00001"]),
            ("", ["custom,p3768-0000"]),
            ("NVIDIA p3768-0000", ["nvidia,tegra234"]),
        ]
        for model, compatible in cases:
            with self.subTest(model=model, compatible=compatible), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                _write(root, "/proc/device-tree/model", model)
                _write(root, "/proc/device-tree/compatible", "\x00".join(compatible))
                carrier = collect_carrier_discovery(root=root)["carrier"]
                self.assertEqual(carrier["status"], "unknown")
                self.assertIsNone(carrier["value"])

    def test_custom_bsp_disabled_nodes_and_container_scope(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(root, "/.dockerenv", "")
            _write(root, "/proc/device-tree/nvidia,dtsfilename", "/custom/bsp/tegra234-custom.dts\x00")
            _write(root, "/proc/device-tree/pcie@14100000/status", "disabled\x00")
            _write(root, "/proc/device-tree/pcie@141a0000/status", "okay\x00")

            res = collect_carrier_discovery(root=root)
            self.assertEqual(res["scope"], "container")
            self.assertNotIn("dts_filename", res["device_tree"])
            self.assertEqual(
                res["device_tree"]["node_statuses"],
                [
                    {"node": "pcie@14100000", "status": "disabled"},
                    {"node": "pcie@141a0000", "status": "okay"},
                ],
            )

    def test_discovery_never_reads_eeprom_payload(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(root, "/sys/bus/i2c/devices/0-0057/eeprom", b"private")
            from egrit_preflight import safe
            read_small_file = safe.read_small_file

            def read_except_eeprom(path, **kwargs):
                if Path(path).name == "eeprom":
                    self.fail("inventory opened an EEPROM payload")
                return read_small_file(path, **kwargs)

            with patch.object(safe, "read_small_file", side_effect=read_except_eeprom):
                res = collect_carrier_discovery(root=root)
            self.assertEqual(res["eeproms"], [{
                "path": "/sys/bus/i2c/devices/0-0057/eeprom",
                "status": "observed",
                "presence_only": True,
            }])

    def test_enumeration_distinguishes_empty_missing_denied_and_oversized(self):
        from egrit_preflight import carrier

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            usb = root / "sys/bus/usb/devices"
            usb.mkdir(parents=True)
            _write(root, "/.dockerenv", "")
            result = collect_carrier_discovery(root)
            status = result["enumeration"]["usb"]
            self.assertEqual(status, {
                "status": "observed", "value": 0, "source": "/sys/bus/usb/devices",
                "reason": None, "scope": "container",
            })
            self.assertEqual(result["enumeration"]["pcie"]["status"], "unknown")

            with patch.object(carrier.os, "scandir", side_effect=PermissionError):
                status = collect_carrier_discovery(root)["enumeration"]["usb"]
                self.assertIsNone(status["value"])
                self.assertEqual(status["reason"], "permission denied")

            with patch.object(carrier, "_ENTRY_LIMIT", 2):
                for i in range(2):
                    _write(root, f"sys/bus/usb/devices/{i}/idVendor", "1234")
                self.assertEqual(len(collect_carrier_discovery(root)["peripherals"]["usb"]), 2)
                _write(root, "sys/bus/usb/devices/2/idVendor", "1234")
                result = collect_carrier_discovery(root)
                self.assertEqual(result["peripherals"]["usb"], [])
                status = result["enumeration"]["usb"]
                self.assertEqual(status["status"], "unknown")
                self.assertEqual(status["reason"], "directory entry limit exceeded")

    def test_carrier_directory_receipts_stay_inside_alternate_root(self):
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as foreign:
            root = Path(tmp)
            external = Path(foreign)
            for name, rel, entry in (
                ("storage", "sys/block", "nvme0n1"),
                ("video", "sys/class/video4linux", "video0"),
                ("usb", "sys/bus/usb/devices", "1-1/idVendor"),
            ):
                with self.subTest(name=name):
                    source = root / rel
                    source.parent.mkdir(parents=True, exist_ok=True)
                    _write(external, f"{name}/{entry}", "046d")
                    source.symlink_to(external / name, target_is_directory=True)
                    record = collect_carrier_discovery(root)
                    self.assertEqual(record["peripherals"][name], [])
                    self.assertEqual(record["enumeration"][name]["status"], "unknown")
                    self.assertIsNone(record["enumeration"][name]["value"])
                    source.unlink()

    def test_carrier_active_attribute_lookups_stay_inside_alternate_root(self):
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as foreign:
            root = Path(tmp)
            external = Path(foreign)
            for rel, entry, attr, payload in (
                ("sys/class/net", "eth0", "operstate", "up"),
                ("sys/bus/i2c/devices", "0-0057", "eeprom", "opaque"),
                ("proc/device-tree", "pcie@1", "status", "okay"),
            ):
                directory = root / rel
                directory.mkdir(parents=True)
                _write(external, f"{entry}/{attr}", payload)
                (directory / entry).symlink_to(external / entry, target_is_directory=True)

            result = collect_carrier_discovery(root)
            for expected, actual in (
                ([], result["eeproms"]),
                ([{"name": "eth0", "operstate": None}], result["peripherals"]["network"]),
                ([], result["device_tree"]["node_statuses"]),
            ):
                with self.subTest(actual=actual):
                    self.assertEqual(actual, expected)
            self.assertEqual(result["enumeration"]["network"]["value"], 1)
            self.assertNotIn(str(external), json.dumps(result))

    def test_carrier_admits_contained_aliases_without_reading_eeprom_payload(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(root, "fixtures/network/operstate", "up")
            _write(root, "fixtures/i2c/eeprom", "opaque")
            _write(root, "fixtures/node/status", "okay")
            (root / "fixtures/video/video0").mkdir(parents=True)
            for rel, fixture in (
                ("sys/class/net/eth0", "network"),
                ("sys/bus/i2c/devices/0-0057", "i2c"),
                ("proc/device-tree/pcie@1", "node"),
                ("sys/class/video4linux", "video"),
            ):
                path = root / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                path.symlink_to(root / "fixtures" / fixture, target_is_directory=True)

            result = collect_carrier_discovery(root)
            self.assertEqual(result["peripherals"]["network"], [{"name": "eth0", "operstate": "up"}])
            self.assertEqual(result["eeproms"], [{
                "path": "/sys/bus/i2c/devices/0-0057/eeprom", "status": "observed", "presence_only": True,
            }])
            self.assertEqual(result["device_tree"]["node_statuses"], [{"node": "pcie@1", "status": "okay"}])
            self.assertEqual(result["peripherals"]["video"], [{"device": "video0"}])

    def test_carrier_output_omits_site_specific_labels(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(root, "/proc/device-tree/model", "customer-model-label")
            _write(root, "/proc/device-tree/compatible",
                   b"antmicro,jetson-orin-baseboard\x00custom,customer-board-label\x00")
            _write(root, "/proc/device-tree/nvidia,dtsfilename", "/customer-build-path/board.dts")
            _write(root, "/sys/bus/usb/devices/1-1/idVendor", "046d")
            _write(root, "/sys/bus/usb/devices/1-1/product", "customer-usb-label")
            _write(root, "/sys/class/video4linux/video0/name", "customer-camera-label")

            carrier = collect_inventory(root=root, workspace=root)["carrier"]
            encoded = json.dumps(carrier)
            for label in ("customer-model-label", "customer-board-label", "customer-build-path",
                          "customer-usb-label", "customer-camera-label"):
                self.assertNotIn(label, encoded)
            self.assertEqual(carrier["carrier"]["status"], "declared")
            self.assertEqual(carrier["carrier"]["value"]["vendor"], "Antmicro")
            self.assertEqual(carrier["peripherals"]["usb"][0]["idVendor"], "046d")
            self.assertEqual(carrier["peripherals"]["video"], [{"device": "video0"}])

    def test_shareable_fields_keep_rows_without_exporting_free_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            private = "internal-site-label"
            _write(root, f"/proc/device-tree/{private}/status", "disabled")
            _write(root, "/proc/device-tree/pcie@14100000/status", private)
            usb = "/sys/bus/usb/devices/1-1"
            _write(root, usb + "/idVendor", private)
            _write(root, usb + "/idProduct", "ABcd")
            slot = "/sys/bus/pci/devices/0000:01:00.0"
            _write(root, slot + "/vendor", "0x10ec")
            _write(root, slot + "/device", private)
            _write(root, slot + "/class", "0x12345")

            result = collect_inventory(root=root, workspace=root)["carrier"]
            self.assertNotIn(private, json.dumps(result))
            self.assertEqual(result["device_tree"]["node_statuses"], [
                {"node": None, "status": "disabled"},
                {"node": "pcie@14100000", "status": None},
            ])
            self.assertEqual(result["peripherals"]["usb"], [
                {"bus_id": "1-1", "idVendor": None, "idProduct": "ABcd"},
            ])
            self.assertEqual(result["peripherals"]["pcie"], [
                {"slot": "0000:01:00.0", "vendor": "0x10ec", "device": None, "class": None},
            ])

    def test_nonstandard_sysfs_names_keep_presence_without_exporting_labels(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            private = "workshop-station-26"
            _write(root, f"/sys/bus/i2c/devices/{private}/eeprom", "")
            _write(root, f"/sys/bus/pci/devices/{private}/vendor", "0x10ec")
            _write(root, f"/sys/bus/usb/devices/{private}/idVendor", "046d")
            (root / f"sys/block/{private}").mkdir(parents=True)
            (root / f"sys/class/video4linux/{private}").mkdir(parents=True)

            carrier = collect_inventory(root=root, workspace=root)["carrier"]
            self.assertNotIn(private, json.dumps(carrier))
            self.assertEqual(carrier["eeproms"], [
                {"path": None, "status": "observed", "presence_only": True},
            ])
            for kind, field in (("pcie", "slot"), ("usb", "bus_id"),
                                ("storage", "name"), ("video", "device")):
                with self.subTest(kind=kind):
                    self.assertEqual(carrier["enumeration"][kind]["value"], 1)
                    self.assertIsNone(carrier["peripherals"][kind][0][field])

    def test_denied_container_marker_preserves_other_visible_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(root, "/proc/device-tree/compatible", b"antmicro,jetson-orin-baseboard\x00")
            original_stat = Path.stat

            def stat(path, *args, **kwargs):
                if path == root / ".dockerenv":
                    raise PermissionError("marker unavailable")
                return original_stat(path, *args, **kwargs)

            with patch.object(Path, "stat", stat):
                for scope in ("host-or-unestablished", "container"):
                    with self.subTest(scope=scope):
                        if scope == "container":
                            _write(root, "/run/.containerenv", "")
                        result = collect_carrier_discovery(root)
                        self.assertEqual(result["scope"], scope)
                        self.assertEqual(result["carrier"]["status"], "declared")
                        self.assertEqual(result["enumeration"]["video"]["scope"], scope)

    def test_inventory_includes_carrier_discovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(root, "/proc/device-tree/compatible", b"antmicro,jetson-orin-baseboard\x00")
            record = collect_inventory(root=root, workspace=root)
            self.assertIn("carrier", record)
            self.assertEqual(record["carrier"]["carrier"]["value"]["vendor"], "Antmicro")


if __name__ == "__main__":
    unittest.main()
