"""The synthetic Nix staging receipt must preserve exact JSON byte counts."""

from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from egrit_preflight import nix


MAX_JSON_INTEGER = (1 << 53) - 1


def measure(nix_values, store_values):
    root = Path("/synthetic")
    with patch.object(nix, "_open_space_directory", side_effect=[(9, None), (10, None), (11, None)]), \
            patch.object(nix.os, "fstatvfs", side_effect=[
                SimpleNamespace(f_bavail=a, f_frsize=f, f_blocks=b)
                for a, f, b in (nix_values, store_values)]), \
            patch.object(nix.os, "close") as close:
        receipt = nix.inspect_staging_space(root)
    if [c.args for c in close.call_args_list] != [(9,), (11,), (10,)]:
        raise AssertionError("Synthetic staging handles must each close once")
    return receipt


@unittest.skipUnless(hasattr(nix.os, "fstatvfs") and hasattr(nix.os, "O_NOFOLLOW")
                     and hasattr(nix.os, "O_DIRECTORY") and nix.os.open in nix.os.supports_dir_fd,
                     "requires directory-relative staging observation")
class NixStagingNumericReceipts(unittest.TestCase):
    def test_unsafe_available_bytes_are_unknown_not_zero(self):
        for n in (MAX_JSON_INTEGER + 1, MAX_JSON_INTEGER + 2, (1 << 63) - 1):
            with self.subTest(n=n):
                result = measure((n, 1, n), (0, 4096, 128))
                self.assertEqual(result["nix"], {"state": "unknown", "available_bytes": None})
                self.assertEqual(result["store"], {"state": "observed", "available_bytes": 0})

    def test_safe_edge_and_large_capacity_with_small_availability_are_exact(self):
        result = measure((MAX_JSON_INTEGER, 1, MAX_JSON_INTEGER),
                         (7, 4096, (1 << 48) + 1))
        self.assertEqual(result["nix"], {"state": "observed", "available_bytes": MAX_JSON_INTEGER})
        self.assertEqual(result["store"], {"state": "observed", "available_bytes": 28672})

    def test_availability_product_is_checked_for_each_filesystem(self):
        result = measure((127, 4096, 256), ((1 << 41) + 1, 4096, (1 << 42)))
        self.assertEqual(result["nix"], {"state": "observed", "available_bytes": 520192})
        self.assertEqual(result["store"], {"state": "unknown", "available_bytes": None})

    def test_original_malformed_geometry_is_still_malformed(self):
        result = measure((2, 4096, 1), (1, 1, 1 << 63))
        for field in ("nix", "store"):
            self.assertEqual(result[field], {"state": "malformed", "available_bytes": None})
