"""Count-domain controls for real, offline update-assessment/1 producer output."""
import unittest

from egrit_preflight import update
from tests.test_update import OLD, NEW, LIBC, NEW_ROOT, entry, export


class UpdateCountContractTests(unittest.TestCase):
    def assertCountDomains(self, assessment):
        for kind in ("from", "to"):
            value = assessment["inputs"][kind]["entries"]
            self.assertIs(type(value), int)
            self.assertGreaterEqual(value, 1)
        for group in ("delta", "platform_layers"):
            for key, value in assessment[group].items():
                with self.subTest(group=group, key=key):
                    if group == "delta" and key in ("changed", "added_declared_bytes") and value is None:
                        continue
                    self.assertIs(type(value), int)
                    self.assertGreaterEqual(value, 0)

    def test_nix_count_domains(self):
        no_size = export({NEW_ROOT: {"references": [LIBC]}, LIBC: entry([])})
        zero_size = export({NEW_ROOT: entry([LIBC], 0), LIBC: entry([])})
        for candidate in (OLD, NEW, no_size, zero_size):
            with self.subTest(candidate=candidate):
                self.assertCountDomains(update.assess(OLD, candidate))
        self.assertEqual(update.assess(OLD, OLD)["delta"]["added_declared_bytes"], 0)
        self.assertIsNone(update.assess(OLD, no_size)["delta"]["added_declared_bytes"])
        # Nix writes 0 for a size it does not know.
        self.assertIsNone(update.assess(OLD, zero_size)["delta"]["added_declared_bytes"])

    def test_manifest_count_domains(self):
        old = b"app arm64 1\nlib arm64 1\n"
        for candidate in (old, b"app arm64 2\nlib arm64 1\n", b"other arm64 1\n", b"app arm64 1\n"):
            with self.subTest(candidate=candidate):
                result = update.assess(old, candidate)
                self.assertCountDomains(result)
                self.assertIsNone(result["delta"]["added_declared_bytes"])

    def test_empty_inputs_refused(self):
        for valid, empty in ((OLD, b"{}"), (OLD, b"[]"), (b"app arm64 1\n", b"\n")):
            for before, after in ((valid, empty), (empty, valid)):
                with self.subTest(before=before, after=after):
                    with self.assertRaises(update.Refused):
                        update.assess(before, after)
