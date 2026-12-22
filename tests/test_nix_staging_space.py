"""Synthetic CPU fixtures for visible Nix filesystem observations (#222)."""

import errno
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from egrit_preflight.nix import collect_nix_capability, inspect_staging_space


def filesystem(available=3, fragment=4096, blocks=10):
    return SimpleNamespace(f_bavail=available, f_frsize=fragment, f_blocks=blocks)


@unittest.skipUnless(hasattr(os, "fstatvfs") and hasattr(os, "O_NOFOLLOW")
                     and hasattr(os, "O_DIRECTORY") and os.open in os.supports_dir_fd,
                     "requires safe directory-relative filesystem observation")
class StagingSpaceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_distinct_filesystems_and_zero_available(self):
        (self.root / "nix/store").mkdir(parents=True)
        with patch("egrit_preflight.nix.os.fstatvfs", side_effect=[filesystem(), filesystem(0)]):
            result = inspect_staging_space(self.root)
        self.assertEqual(result["scope"], "alternate-root-filesystem")
        self.assertEqual(result["nix"], {"state": "observed", "available_bytes": 12288})
        self.assertEqual(result["store"], {"state": "observed", "available_bytes": 0})

    def test_missing_paths_do_not_infer_host_space(self):
        with patch("egrit_preflight.nix.os.fstatvfs") as probe:
            result = inspect_staging_space(self.root)
            self.assertEqual(result["nix"]["state"], "missing")
            self.assertEqual(result["store"]["state"], "missing")
            probe.assert_not_called()
        (self.root / "nix").mkdir()
        with patch("egrit_preflight.nix.os.fstatvfs", return_value=filesystem()):
            result = inspect_staging_space(self.root)
        self.assertEqual(result["nix"]["state"], "observed")
        self.assertEqual(result["store"], {"state": "missing", "available_bytes": None})

    def test_symlink_parent_and_store_not_followed(self):
        outside = self.root / "private"
        (outside / "store").mkdir(parents=True)
        (self.root / "nix").symlink_to(outside, target_is_directory=True)
        with patch("egrit_preflight.nix.os.fstatvfs") as probe:
            result = inspect_staging_space(self.root)
            self.assertEqual(result["nix"]["state"], "ambiguous")
            self.assertEqual(result["store"]["state"], "ambiguous")
            probe.assert_not_called()
        (self.root / "nix").unlink()
        (self.root / "nix").mkdir()
        (self.root / "nix/store").symlink_to(outside / "store", target_is_directory=True)
        with patch("egrit_preflight.nix.os.fstatvfs", return_value=filesystem()) as probe:
            result = inspect_staging_space(self.root)
            probe.assert_called_once()
        self.assertEqual(result["store"], {"state": "ambiguous", "available_bytes": None})
        self.assertNotIn("private", json.dumps(result))

    def test_denied_or_error_is_not_zero(self):
        (self.root / "nix/store").mkdir(parents=True)
        for exc, state in [(PermissionError(errno.EACCES, "private"), "denied"),
                           (OSError(errno.EIO, "private"), "error")]:
            with self.subTest(state=state), patch("egrit_preflight.nix.os.fstatvfs", side_effect=exc):
                result = inspect_staging_space(self.root)
            for name in ("nix", "store"):
                self.assertEqual(result[name], {"state": state, "available_bytes": None})
            self.assertNotIn("private", json.dumps(result))

    def test_malformed_values_stay_unknown(self):
        (self.root / "nix/store").mkdir(parents=True)
        for info in (filesystem(-1), filesystem(11), filesystem(fragment=0),
                     filesystem(fragment=True), filesystem(1, 2**63, 2),
                     filesystem(blocks=-1), SimpleNamespace()):
            with self.subTest(info=info), patch("egrit_preflight.nix.os.fstatvfs", return_value=info):
                result = inspect_staging_space(self.root)
            for name in ("nix", "store"):
                self.assertEqual(result[name], {"state": "malformed", "available_bytes": None})

    def test_inventory_fact_and_deterministic_fixture_roundtrip(self):
        (self.root / "nix/store").mkdir(parents=True)
        with patch("egrit_preflight.nix.os.fstatvfs", return_value=filesystem()):
            first = collect_nix_capability(root=self.root)
            second = collect_nix_capability(root=self.root)
        self.assertEqual(first, second)
        self.assertEqual(first["value"]["staging_space"], json.loads(json.dumps(first))["value"]["staging_space"])
        self.assertEqual(first["value"]["staging_space"]["nix"]["available_bytes"], 12288)

    def test_symlink_alternate_root_is_not_followed(self):
        outside = self.root / "outside"
        (outside / "nix/store").mkdir(parents=True)
        alternate = self.root / "redirected-root"
        alternate.symlink_to(outside, target_is_directory=True)
        for root in (alternate, str(alternate) + "/"):
            with self.subTest(root=root), patch("egrit_preflight.nix.os.fstatvfs", return_value=filesystem()) as probe:
                result = inspect_staging_space(root)
                self.assertEqual(result["nix"], {"state": "ambiguous", "available_bytes": None})
                self.assertEqual(result["store"], {"state": "ambiguous", "available_bytes": None})
                probe.assert_not_called()
