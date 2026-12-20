"""Synthetic NIM memory declarations remain exact for JSON consumers."""

import unittest

from egrit_preflight.nim import assess
from tests.test_nim import candidate, outcome, target

LIMIT = (1 << 53) - 1


class NimMemoryBounds(unittest.TestCase):
    def test_out_of_range_memory_never_enters_a_static_receipt(self):
        for bad in (LIMIT + 1, LIMIT + 2, 2**63, 10**100):
            for field in ("minimum_memory_mib", "memory_mib"):
                with self.subTest(bad=bad, field=field):
                    spec = candidate(**{field: bad}) if field == "minimum_memory_mib" else candidate()
                    host = target(**{field: bad}) if field == "memory_mib" else target()
                    with self.assertRaisesRegex(ValueError, "^" + field + " exceeds the exact JSON integer range$"):
                        assess(spec, host)

    def test_exact_boundary_remains_eligible_and_compares_without_rounding(self):
        spec = candidate(minimum_memory_mib=LIMIT)
        result = assess(spec, target(memory_mib=LIMIT))
        self.assertEqual(result["candidate"]["minimum_memory_mib"], LIMIT)
        self.assertEqual(result["target"]["memory_mib"], LIMIT)
        self.assertEqual(outcome(result, "memory"), "match")
        self.assertFalse(result["hardware_verified"])
        result = assess(spec, target(memory_mib=LIMIT - 1))
        self.assertEqual(outcome(result, "memory"), "mismatch")
        self.assertEqual(result["decision"], "reject")

    def test_unknown_and_invalid_memory_remain_distinct(self):
        self.assertEqual(outcome(assess(candidate(minimum_memory_mib=None), target()), "memory"), "unknown")
        self.assertEqual(outcome(assess(candidate(), target(memory_mib=None)), "memory"), "unknown")
        for value in (False, True, 0, -1, 8192.0, "8192"):
            with self.subTest(value=value):
                with self.assertRaisesRegex(ValueError, "must be a positive integer or unknown"):
                    assess(candidate(), target(memory_mib=value))
