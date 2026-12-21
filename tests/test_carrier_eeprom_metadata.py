"""EEPROM presence is based on file metadata, never content."""

import errno
import stat
import tempfile
import unittest
from pathlib import Path
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import patch

from egrit_preflight import carrier


ROOT = Path("/synthetic")
SOURCE = "/sys/bus/i2c/devices"
IDS = ["0-0050", "0-0051", "0-0052", "0-0053", "0-0054", "0-0055", "0-0056"]


def read(modes):
    def metadata(path, **_kwargs):
        mode = modes.get(path)
        if isinstance(mode, OSError):
            raise mode
        if mode is None:
            raise FileNotFoundError(errno.ENOENT, "not found")
        return SimpleNamespace(st_mode=mode)

    entries = [SimpleNamespace(name=device_id) for device_id in IDS]
    with patch.object(Path, "lstat", autospec=True, side_effect=metadata), \
            patch.object(carrier.safe, "read_small_file", side_effect=AssertionError("payload read")), \
            patch.object(carrier.os, "scandir") as scan:
        scan.return_value.__enter__.return_value = iter(entries)
        return carrier._scan_directory(ROOT, SOURCE, carrier._discover_eeproms, "container")


class EepromPresence(unittest.TestCase):
    def test_special_entries_are_not_eeprom_presence_evidence(self):
        path = lambda name: ROOT / SOURCE.lstrip("/") / name / "eeprom"
        for mode in (stat.S_IFDIR, stat.S_IFIFO, stat.S_IFCHR, stat.S_IFSOCK, stat.S_IFBLK, stat.S_IFLNK):
            with self.subTest(mode=mode):
                evidence, coverage = read({path(IDS[0]): stat.S_IFREG, path(IDS[1]): mode})
                self.assertEqual(evidence, [{"path": SOURCE + "/" + IDS[0] + "/eeprom",
                                             "status": "observed", "presence_only": True}])
                self.assertEqual((coverage["value"], coverage["status"]), (len(IDS), "observed"))

    def test_eeprom_leaf_symlink_is_not_attribute_but_device_directory_alias_is_supported(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            devices = root / SOURCE.lstrip("/")
            devices.mkdir(parents=True)
            unrelated = root / "private-file"
            unrelated.write_bytes(b"not an EEPROM")
            redirected = devices / IDS[0]
            redirected.mkdir()
            (redirected / "eeprom").symlink_to(unrelated)
            real_device = root / "synthetic-device"
            real_device.mkdir()
            (real_device / "eeprom").write_bytes(b"synthetic attribute")
            (devices / IDS[1]).symlink_to(real_device, target_is_directory=True)
            missing = devices / IDS[2]
            missing.mkdir()
            (missing / "eeprom").symlink_to(root / "absent")
            with patch.object(carrier.safe, "read_small_file", side_effect=AssertionError("payload read")):
                evidence, coverage = carrier._scan_directory(root, SOURCE, carrier._discover_eeproms,
                                                               "host-or-unestablished")
            self.assertEqual(evidence, [{"path": SOURCE + "/" + IDS[1] + "/eeprom",
                                         "status": "observed", "presence_only": True}])
            self.assertEqual((coverage["value"], coverage["status"]), (3, "observed"))

    def test_unreadable_metadata_does_not_discard_sibling_evidence(self):
        path = lambda dev: ROOT / SOURCE.lstrip("/") / dev / "eeprom"
        for error in (PermissionError(errno.EACCES, "denied"), OSError(errno.EIO, "unreadable")):
            with self.subTest(error=error):
                evidence, coverage = read({path(IDS[1]): stat.S_IFREG, path(IDS[3]): error,
                                           path(IDS[5]): stat.S_IFREG})
                self.assertEqual(evidence, [
                    {"path": SOURCE + "/" + name + "/eeprom", "status": "observed", "presence_only": True}
                    for name in (IDS[1], IDS[5])])
                self.assertEqual((coverage["value"], coverage["status"]), (len(IDS), "observed"))

    def test_regular_attribute_and_missing_path_retain_distinct_observations(self):
        evidence, coverage = read({ROOT / SOURCE.lstrip("/") / IDS[-1] / "eeprom": stat.S_IFREG})
        self.assertEqual(evidence, [{"path": SOURCE + "/" + IDS[-1] + "/eeprom",
                                     "status": "observed", "presence_only": True}])
        self.assertEqual(coverage,
                         {"value": len(IDS), "source": SOURCE, "status": "observed",
                          "reason": None, "scope": "container"})
        self.assertEqual(read({})[0], [])

    def test_inconclusive_carrier_identity_does_not_erase_independent_eeprom_evidence(self):
        self._assert_independent_eeprom_evidence(b" nvidia,p3768-0000+p3767-0005\x00", None)

    def test_conflicting_aliases_do_not_erase_independent_eeprom_evidence(self):
        self._assert_independent_eeprom_evidence(b"nvidia,p3768-0000+p3767-0005\x00",
                                                 b"antmicro,jetson-orin-baseboard\x00")

    def _assert_independent_eeprom_evidence(self, primary, alternate):
        path = lambda dev: ROOT / SOURCE.lstrip("/") / dev / "eeprom"
        modes = {path(IDS[0]): stat.S_IFREG, path(IDS[1]): stat.S_IFDIR}

        def metadata(path, **kwargs):
            if path not in modes:
                raise FileNotFoundError(errno.ENOENT, "not found")
            return SimpleNamespace(st_mode=modes[path])

        def read_only_property(_root, path, limit):
            if path == "/proc/device-tree/compatible":
                return primary, None
            if path == "/sys/firmware/devicetree/base/compatible" and alternate is not None:
                return alternate, None
            return None, "unavailable or unreadable"

        def entries(path):
            if path == ROOT / SOURCE.lstrip("/"):
                return nullcontext(iter(SimpleNamespace(name=dev) for dev in IDS[:2]))
            raise FileNotFoundError(errno.ENOENT, "not found")

        with patch.object(Path, "stat", autospec=True, side_effect=metadata), \
                patch.object(Path, "lstat", autospec=True, side_effect=metadata), \
                patch.object(carrier, "_read_bytes", side_effect=read_only_property), \
                patch.object(carrier.safe, "read_small_file", side_effect=AssertionError("payload read")), \
                patch.object(carrier.os, "scandir", side_effect=entries):
            record = carrier.collect_carrier_discovery(ROOT)
        self.assertEqual(record["carrier"]["status"], "unknown")
        self.assertIsNone(record["carrier"]["value"])
        self.assertEqual(record["enumeration"]["eeproms"]["value"], 2)
        self.assertEqual(record["eeproms"], [{"path": SOURCE + "/" + IDS[0] + "/eeprom",
                                              "status": "observed", "presence_only": True}])
