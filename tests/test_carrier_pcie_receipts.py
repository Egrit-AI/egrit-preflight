"""Synthetic PCI identifiers; never read actual sysfs."""

from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from egrit_preflight import carrier


_SLOT = "0000:01:00.0"
_PATH = "sys/bus/pci/devices"
_FIELDS = {"vendor": b"0x10dE", "device": b"0x002A", "class": b"0x030000"}


def discover(values, slot=_SLOT):
    root = Path("/synthetic")

    def listing(path):
        if path == root / _PATH:
            return nullcontext(iter([SimpleNamespace(name=slot)]))
        raise FileNotFoundError

    def read(_root, path, limit=4096):
        prefix = f"{_PATH}/{slot}/"
        data = values.get(path[len(prefix):]) if path.startswith(prefix) else None
        return (data, None) if data is not None else (None, "permission denied")

    with patch.object(carrier.os, "scandir", side_effect=listing), \
            patch.object(Path, "stat", side_effect=FileNotFoundError), \
            patch.object(carrier, "_read_bytes", side_effect=read):
        return carrier.collect_carrier_discovery(root)


class CarrierPcieReceipts(unittest.TestCase):
    def test_unambiguous_byte_tokens_keep_case_and_leading_zeroes(self):
        for tail in (b"", b"\n", b"\r\n"):
            result = discover({field: value + tail for field, value in _FIELDS.items()})
            self.assertEqual(result["peripherals"]["pcie"],
                             [{"slot": _SLOT, **{f: v.decode() for f, v in _FIELDS.items()}}])

    def test_malformed_id_does_not_discard_the_row_or_other_fields(self):
        for field, value in _FIELDS.items():
            for malformed in (b" " + value, value + b" ", value + b"\0",
                              b"\0" + value, value + b"\n\n", value + b"\r",
                              b"\r\n" + value, value + b"\0\n", value + b"\xff",
                              value[1:], value + b"0", b"0xZZZZ"):
                with self.subTest(field=field, malformed=malformed):
                    result = discover({**_FIELDS, field: malformed})
                    self.assertEqual(result["enumeration"]["pcie"]["value"], 1)
                    expected = {"slot": _SLOT, **{f: v.decode() for f, v in _FIELDS.items()}}
                    expected[field] = None
                    self.assertEqual(result["peripherals"]["pcie"], [expected])

    def test_unavailable_ids_leave_enumerated_row_and_redacted_slot(self):
        result = discover({}, slot="synthetic-private-slot")
        self.assertEqual(result["enumeration"]["pcie"]["value"], 1)
        self.assertEqual(result["peripherals"]["pcie"],
                         [{"slot": None, "vendor": None, "device": None, "class": None}])
        self.assertNotIn("synthetic-private-slot", repr(result))
