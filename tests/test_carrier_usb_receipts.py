"""Synthetic USB identifiers; no actual sysfs or peripherals are read."""

from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from egrit_preflight import carrier


_BUS = "1-2.3"
_PATH = "sys/bus/usb/devices"
_FIELDS = {"idVendor": b"10dE", "idProduct": b"002A"}


def discover(values, bus=_BUS):
    root = Path("/synthetic")

    def listing(path):
        if path == root / _PATH:
            return nullcontext(iter([SimpleNamespace(name=bus)]))
        raise FileNotFoundError

    def read(_root, path, limit=4096):
        prefix = f"{_PATH}/{bus}/"
        data = values.get(path[len(prefix):]) if path.startswith(prefix) else None
        return (data, None) if data is not None else (None, "permission denied")

    with patch.object(carrier.os, "scandir", side_effect=listing), \
            patch.object(Path, "stat", side_effect=FileNotFoundError), \
            patch.object(carrier, "_read_bytes", side_effect=read):
        return carrier.collect_carrier_discovery(root)


class CarrierUsbReceipts(unittest.TestCase):
    def test_complete_ids_keep_leading_zeroes_and_case(self):
        for tail in (b"", b"\n", b"\r\n"):
            with self.subTest(tail=tail):
                result = discover({field: value + tail for field, value in _FIELDS.items()})
                self.assertEqual(result["peripherals"]["usb"],
                                 [{"bus_id": _BUS, **{f: v.decode() for f, v in _FIELDS.items()}}])

    def test_malformed_id_does_not_hide_other_field_or_device(self):
        for field, value in _FIELDS.items():
            for invalid in (b" " + value, value + b" ", value + b"\0", b"\0" + value,
                            value + b"\n\n", value + b"\r", b"\r\n" + value,
                            value + b"\0\n", value + b"\xff", value[1:], value + b"0", b"ZZZZ"):
                with self.subTest(field=field, invalid=invalid):
                    result = discover({**_FIELDS, field: invalid})
                    self.assertEqual(result["enumeration"]["usb"]["value"], 1)
                    expected = {"bus_id": _BUS, **{f: v.decode() for f, v in _FIELDS.items()}}
                    expected[field] = None
                    self.assertEqual(result["peripherals"]["usb"], [expected])

    def test_partial_ids_and_unavailable_attributes_keep_existing_boundary(self):
        self.assertEqual(discover({"idProduct": b"002A"}, bus="synthetic-private")["peripherals"]["usb"],
                         [{"bus_id": None, "idVendor": None, "idProduct": "002A"}])
        result = discover({"idVendor": b" 10dE", "idProduct": b"002A\0"})
        self.assertEqual(result["peripherals"]["usb"],
                         [{"bus_id": _BUS, "idVendor": None, "idProduct": None}])
        for values in ({}, {"idVendor": b"", "idProduct": b"\0 \r\n"}):
            result = discover(values)
            self.assertEqual(result["peripherals"]["usb"], [])
            self.assertEqual(result["enumeration"]["usb"]["value"], 1)
