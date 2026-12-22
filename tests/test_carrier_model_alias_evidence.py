"""Synthetic carrier model aliases: independent bytes, no live device."""

from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from egrit_preflight import carrier


PRIMARY = "/proc/device-tree/model"
ALIAS = "/sys/firmware/devicetree/base/model"
COMPAT = "/proc/device-tree/compatible"
PCI = "/sys/bus/pci/devices"
NANO = b"nvidia,p3768-0000\0"
DEFAULT_MODEL = b"fixture p3768-0000\0"
OTHER_BOARD = b"fixture p3737-0000\0"


def discover(primary, alias, compatible=NANO):
    root = Path("/synthetic")
    props = {PRIMARY: primary, ALIAS: alias, COMPAT: compatible,
             PCI + "/0000:01:00.0/vendor": b"0x10de\n"}

    def listing(path):
        if path == root / PCI.lstrip("/"):
            return nullcontext(iter([SimpleNamespace(name="0000:01:00.0")]))
        raise FileNotFoundError

    def read(_root, path, limit=4096):
        value = props.get("/" + path.lstrip("/"))
        return (value, None) if value is not None else (None, "permission denied")

    with patch.object(carrier.os, "scandir", side_effect=listing), \
            patch.object(Path, "stat", side_effect=FileNotFoundError), \
            patch.object(carrier, "_read_bytes", side_effect=read):
        return carrier.collect_carrier_discovery(root)


class CarrierModelAliasEvidenceTests(unittest.TestCase):
    def test_both_complete_model_aliases_can_contradict_compatible(self):
        for p, a in ((DEFAULT_MODEL, OTHER_BOARD), (OTHER_BOARD, DEFAULT_MODEL),
                     (b"customer-site-label\0", OTHER_BOARD)):
            with self.subTest(p=p, a=a):
                result = discover(p, a)
                self.assertEqual(result["carrier"],
                                 {"value": None, "source": COMPAT, "status": "unknown",
                                  "reason": "conflicting configured carrier identities"})
                self.assertEqual(result["peripherals"]["pcie"][0]["vendor"], "0x10de")
                self.assertNotIn("customer-site-label", repr(result))

    def test_unreadable_or_fragmented_alias_does_not_invent_a_conflict(self):
        for alias in (None, b"p3737-0000\0\0", b"\xffp3737-0000", b"\x00p3737-0000",
                      b"fragment\np3737-0000", b"\rp3737-0000"):
            with self.subTest(alias=alias):
                result = discover(DEFAULT_MODEL, alias)
                self.assertEqual(result["carrier"]["value"]["id"], "p3768-0000")

    def test_two_partial_model_aliases_do_not_create_an_antmicro_label(self):
        result = discover(b"Antmicro\0", b"baseboard\0")
        self.assertEqual(result["carrier"]["value"]["id"], "p3768-0000")
        result = discover(b"Antmicro Baseboard\r\n", b"fixture")
        self.assertEqual(result["carrier"]["status"], "unknown")

    def test_consistent_aliases_cannot_establish_identity_without_compatible(self):
        result = discover(DEFAULT_MODEL, DEFAULT_MODEL, compatible=b"nvidia,p3767-0005\0")
        self.assertEqual(result["carrier"]["status"], "unknown")
        self.assertEqual(result["carrier"]["reason"], "no recognised carrier ID in device-tree compatible")
