"""Inert device-tree enumeration controls; no actual sysfs is read."""

from contextlib import nullcontext
import errno
from pathlib import Path
import stat
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from egrit_preflight import carrier

ROOT = Path("/synthetic")
SOURCE = "/proc/device-tree"


def collect(records, directory_failure=None):
    def scandir(path):
        if path == ROOT / SOURCE.lstrip("/"):
            if directory_failure is not None:
                raise directory_failure
            return nullcontext(iter(SimpleNamespace(name=name) for name in records))
        raise FileNotFoundError

    def metadata(path, **kwargs):
        rel = path.relative_to(ROOT).parts
        if len(rel) not in (3, 4) or rel[:2] != ("proc", "device-tree"):
            raise FileNotFoundError
        kind, status_metadata, _ = records[rel[2]]
        value = kind if len(rel) == 3 else status_metadata
        if isinstance(value, Exception):
            raise value
        return SimpleNamespace(st_mode=value)

    def read(_root, name, limit=4096):
        if name.startswith("proc/device-tree/") and name.endswith("/status"):
            value = records[name.split("/")[-2]][2]
            if value == "denied":
                return None, "permission denied"
            return value, None if value is not None else "unavailable or unreadable"
        return None, "unavailable or unreadable"

    with patch.object(carrier.os, "scandir", side_effect=scandir), \
            patch.object(Path, "stat", autospec=True, side_effect=metadata), \
            patch.object(Path, "lstat", autospec=True, side_effect=metadata), \
            patch.object(carrier, "_read_bytes", side_effect=read):
        return carrier.collect_carrier_discovery(ROOT)


class PartialStatuses(unittest.TestCase):
    def test_status_leaf_symlinks_are_not_properties_but_node_aliases_work(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            nodes = root / SOURCE.lstrip("/")
            nodes.mkdir(parents=True)
            unrelated = root / "unrelated"
            unrelated.write_bytes(b"okay\x00")
            redirected = nodes / "pcie@1"
            redirected.mkdir()
            (redirected / "status").symlink_to(unrelated)
            dangling = nodes / "spi@2"
            dangling.mkdir()
            (dangling / "status").symlink_to(root / "absent")
            sibling = nodes / "usb@3"
            sibling.mkdir()
            (sibling / "status").write_bytes(b"disabled\x00")
            real_node = root / "actual-node"
            real_node.mkdir()
            (real_node / "status").write_bytes(b"okay\x00")
            (nodes / "i2c@4").symlink_to(real_node, target_is_directory=True)

            result = carrier.collect_carrier_discovery(root)
            self.assertEqual(result["enumeration"]["dt_node_statuses"]["value"], 4)
            self.assertEqual(result["device_tree"]["node_statuses"],
                             [{"node": "i2c@4", "status": "okay"},
                              {"node": "usb@3", "status": "disabled"}])

    def test_missing_and_unknown_node_kind_do_not_erase_good_siblings(self):
        data = {"spi@1": (stat.S_IFDIR, stat.S_IFREG, b"disabled"),
                "usb@2": (PermissionError(), stat.S_IFREG, b"okay"),
                "camera@3": (stat.S_IFDIR, FileNotFoundError(errno.ENOENT, "absent"), None)}
        result = collect(data)
        self.assertEqual(result["enumeration"]["dt_node_statuses"]["value"], 3)
        self.assertEqual(result["device_tree"]["node_statuses"], [{"node": "spi@1", "status": "disabled"}])

    def test_inaccessible_status_keeps_only_a_sanitized_unknown(self):
        for failure in (PermissionError(), OSError()):
            with self.subTest(failure=failure):
                data = {"synthetic-private-label": (stat.S_IFDIR, failure, b"okay"),
                        "pcie@9": (stat.S_IFDIR, stat.S_IFREG, "denied"),
                        "usb@2": (stat.S_IFDIR, stat.S_IFREG, b"okay")}
                result = collect(data)
                self.assertEqual(result["enumeration"]["dt_node_statuses"]["value"], 3)
                self.assertEqual(result["device_tree"]["node_statuses"],
                                 [{"node": "pcie@9", "status": None},
                                  {"node": None, "status": None},
                                  {"node": "usb@2", "status": "okay"}])
                self.assertNotIn("synthetic-private-label", str(result))

    def test_unreadable_status_payload_keeps_metadata_observation(self):
        data = {
            "pcie@9": (stat.S_IFDIR, stat.S_IFREG, None),
            "usb@2": (stat.S_IFDIR, stat.S_IFREG, b"okay"),
            "spi@1": (stat.S_IFDIR, stat.S_IFDIR, None),
        }
        result = collect(data)
        self.assertEqual(result["enumeration"]["dt_node_statuses"]["value"], 3)
        self.assertEqual(result["device_tree"]["node_statuses"],
                         [{"node": "pcie@9", "status": None},
                          {"node": "usb@2", "status": "okay"}])

    def test_complete_device_tree_statuses_and_redacted_failure_reason(self):
        for value, expected in ((b"ok", "ok"), (b"okay", "okay"), (b"disabled", "disabled"),
                                (b"reserved", "reserved"), (b"fail", "fail"),
                                (b"fail-invented board diagnostic", "fail")):
            for ending in (b"", b"\x00", b"\n", b"\r\n"):
                with self.subTest(value=value, ending=ending):
                    result = collect({"usb@2": (stat.S_IFDIR, stat.S_IFREG, value + ending)})
                    self.assertEqual(result["device_tree"]["node_statuses"],
                                     [{"node": "usb@2", "status": expected}])
                    self.assertNotIn("invented board diagnostic", str(result))

    def test_incomplete_device_tree_statuses_keep_the_row_and_siblings(self):
        invalid = (b" disabled", b"disabled ", b"\x00okay", b"okay\x00\x00", b"okay\n\n",
                   b"okay\r", b"okay\x00\n", b"okay\x00disabled", b"OKAY", b"unknown",
                   b"fail-\x00", b" fail-diagnostic\x00", b"fail-diagnostic \x00",
                   b"fail-\xff", b"fail-diagnostic\x00extra", b"fail-diagnostic\nextra")
        for value in invalid:
            with self.subTest(value=value):
                data = {"spi@1": (stat.S_IFDIR, stat.S_IFREG, b"okay\x00"),
                        "usb@2": (stat.S_IFDIR, stat.S_IFREG, value)}
                result = collect(data)
                self.assertEqual(result["enumeration"]["dt_node_statuses"]["value"], 2)
                self.assertEqual(result["device_tree"]["node_statuses"],
                                 [{"node": "spi@1", "status": "okay"},
                                  {"node": "usb@2", "status": None}])

    def test_missing_directory_and_observed_empty_remain_distinct(self):
        self.assertEqual(collect({})["enumeration"]["dt_node_statuses"]["value"], 0)
        missing = collect({}, FileNotFoundError())["enumeration"]["dt_node_statuses"]
        self.assertIsNone(missing["value"])
        self.assertEqual(missing["status"], "unknown")
        denied = collect({}, PermissionError())["enumeration"]["dt_node_statuses"]
        self.assertEqual(denied["reason"], "permission denied")
