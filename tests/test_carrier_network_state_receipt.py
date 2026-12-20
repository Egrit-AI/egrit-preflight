"""Synthetic network operstate captures; no actual interface is queried."""

from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from egrit_preflight import carrier


def discover(values):
    root = Path("/synthetic")
    source = root / "sys/class/net"

    def listing(path):
        if path == source:
            return nullcontext(iter(SimpleNamespace(name=name) for name in values))
        raise FileNotFoundError

    def read(_root, path, limit=4096):
        data = values.get(path.split("/")[-2]) if path.endswith("/operstate") else None
        return (data, None) if data is not None else (None, "permission denied")

    with patch.object(carrier.os, "scandir", side_effect=listing), \
            patch.object(Path, "stat", side_effect=FileNotFoundError), \
            patch.object(carrier, "_read_bytes", side_effect=read):
        return carrier.collect_carrier_discovery(root)


class CarrierNetworkStateReceipt(unittest.TestCase):
    def test_padded_or_binary_fields_do_not_establish_a_state(self):
        for raw in (b" up", b"up ", b"up\0", b"\0down", b"up\n\n", b"\r\nup",
                    b"up\x00\n", b"\r\rup"):
            with self.subTest(raw=raw):
                result = discover({"eth0": raw, "wlan0": b"dormant\n"})
                self.assertEqual(result["enumeration"]["network"]["value"], 2)
                self.assertEqual(result["peripherals"]["network"],
                                 [{"name": "eth0", "operstate": None},
                                  {"name": "wlan0", "operstate": "dormant"}])

    def test_literal_states_and_single_line_endings_preserved(self):
        for state in ("unknown", "notpresent", "down", "lowerlayerdown", "testing", "dormant", "up"):
            for end in ("", "\n", "\r\n"):
                with self.subTest(state=state, end=end):
                    result = discover({"eth0": (state + end).encode("ascii")})
                    self.assertEqual(result["peripherals"]["network"], [{"name": "eth0", "operstate": state}])

    def test_incomplete_state_keeps_row_without_disclosing_interface_name(self):
        result = discover({"eth0": None, "fixture-private-name": b"private-status", "lo": b"up\n"})
        self.assertEqual(result["enumeration"]["network"]["value"], 3)
        self.assertEqual(result["peripherals"]["network"],
                         [{"name": "eth0", "operstate": None}, {"name": None, "operstate": None}])
        self.assertNotIn("fixture-private-name", repr(result))
