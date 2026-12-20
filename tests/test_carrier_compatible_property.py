"""Synthetic compatible-property parser tests; no hardware is read."""
import unittest
from pathlib import Path
from unittest.mock import patch

from egrit_preflight import carrier

PRIMARY = "/proc/device-tree/compatible"
ALIAS = "/sys/firmware/devicetree/base/compatible"
NVIDIA = b"nvidia,p3768-0000+p3767-0005"
ANTMICRO = b"antmicro,jetson-orin-baseboard"

def collect(primary=None, alias=None):
    values = {PRIMARY: primary, ALIAS: alias}

    def fake_read(_root, path, limit=4096):
        data = values.get(path)
        return (None, "unavailable or unreadable") if data is None else (data, None)

    with patch.object(carrier, "_read_bytes", side_effect=fake_read), \
            patch.object(carrier, "_scan_directory", return_value=([], {})), \
            patch.object(Path, "stat", side_effect=FileNotFoundError):
        return carrier.collect_carrier_discovery(Path("/fictional"))["carrier"]


class CompatibleEvidence(unittest.TestCase):
    def test_malformed_property_never_establishes_a_configured_carrier(self):
        cases = (
            b" " + NVIDIA, NVIDIA + b" \x00", b"\t" + ANTMICRO,
            ANTMICRO + b"\r\n", NVIDIA + b"\x00\x00nvidia,tegra234\x00",
            b"\x00" + NVIDIA + b"\x00", NVIDIA + b"\x00\x00",
            NVIDIA + b"\x00custom,bad\xc2\xa0label\x00",
            ANTMICRO + b"\x00custom,bad\xfflabel\x00",
        )
        for raw in cases:
            with self.subTest(raw=raw):
                self.assertEqual(collect(raw),
                                 {"value": None, "source": PRIMARY, "status": "unknown",
                                  "reason": "malformed compatible list"})

    def test_empty_components_cannot_establish_a_carrier(self):
        for invalid in (b"nvidia,+p3768-0000", b"nvidia,p3768-0000+",
                        b"nvidia,p3768-0000++p3767-0005"):
            with self.subTest(invalid=invalid):
                result = collect(invalid + b"\x00")
                self.assertEqual(result["status"], "unknown")
                self.assertEqual(result["reason"], "malformed compatible list")

    def test_exact_rosters_and_valid_alias_are_still_accepted(self):
        for value, expected in ((NVIDIA, "p3768-0000"),
                                (ANTMICRO, "antmicro,jetson-orin-baseboard")):
            for suffix in (b"", b"\x00", b"\x00nvidia,tegra234\x00"):
                with self.subTest(value=value, suffix=suffix):
                    result = collect(value + suffix)
                    self.assertEqual((result["value"]["id"], result["source"], result["status"]),
                                     (expected, PRIMARY, "declared"))
        result = collect(b" " + NVIDIA, ANTMICRO + b"\x00")
        self.assertEqual((result["value"]["id"], result["source"], result["status"]),
                         ("antmicro,jetson-orin-baseboard", ALIAS, "declared"))
        self.assertEqual(collect(b"\x00")["reason"], "empty compatible list")
        self.assertEqual(collect()["reason"], "unavailable or unreadable")

    def test_conflicting_readable_aliases_cannot_establish_a_carrier(self):
        agx = b"nvidia,p3737-0000+p3701-0000"
        for primary, alias in ((NVIDIA, ANTMICRO), (ANTMICRO, NVIDIA),
                               (NVIDIA, agx), (agx, NVIDIA),
                               (NVIDIA, NVIDIA + b"\x00" + ANTMICRO)):
            with self.subTest(primary=primary, alias=alias):
                self.assertEqual(collect(primary + b"\x00", alias + b"\x00"),
                                 {"value": None, "source": PRIMARY, "status": "unknown",
                                  "reason": "conflicting carrier IDs across device-tree aliases"})

    def test_equivalent_aliases_do_not_require_identical_extra_tokens(self):
        for alias in (NVIDIA + b"\x00", NVIDIA + b"\x00nvidia,tegra234\x00",
                      b"nvidia,tegra234\x00", None):
            with self.subTest(alias=alias):
                self.assertEqual(collect(NVIDIA + b"\x00", alias), collect(NVIDIA + b"\x00"))
