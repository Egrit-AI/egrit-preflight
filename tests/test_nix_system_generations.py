"""CPU-only filesystem witnesses for NixOS system generation link evidence (#222)."""

import errno
import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from egrit_preflight.nix import collect_nix_capability, inspect_system_generations


SUPPORTED = (hasattr(os, "O_DIRECTORY") and hasattr(os, "O_NOFOLLOW")
             and os.open in os.supports_dir_fd and os.scandir in os.supports_fd
             and os.readlink in os.supports_dir_fd)


@unittest.skipUnless(SUPPORTED, "requires safe directory-relative link observation")
class SystemGenerationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.profiles = self.root / "nix/var/nix/profiles"

    def test_absent_empty_and_sorted_links_without_target_traversal(self):
        result = inspect_system_generations(self.root)
        self.assertEqual(result, {"scope": "alternate-root-profile-links", "state": "missing",
                                  "generations": None})
        self.profiles.mkdir(parents=True)
        self.assertEqual(inspect_system_generations(self.root)["generations"], [])
        a = "/nix/store/" + "0" * 32 + "-private-hostname"
        b = "/nix/store/" + "1" * 32 + "-other-private-hostname"
        # Neither store path exists here. The result is about the links alone.
        (self.profiles / "system-12-link").symlink_to(a)
        (self.profiles / "system-2-link").symlink_to(b)
        (self.profiles / "system").symlink_to("system-12-link")
        (self.profiles / "unrelated-private-name").touch()
        receipt = inspect_system_generations(self.root)
        self.assertEqual(receipt, {"scope": "alternate-root-profile-links", "state": "observed",
                                   "generations": [
                                       {"generation": 2, "state": "observed",
                                        "store_path_sha256": hashlib.sha256(b.encode("ascii")).hexdigest()},
                                       {"generation": 12, "state": "observed",
                                        "store_path_sha256": hashlib.sha256(a.encode("ascii")).hexdigest()},
                                   ]})
        self.assertNotIn("private", json.dumps(receipt))
        fact = collect_nix_capability(root=self.root)
        self.assertEqual(fact["value"]["retained_system_generations"], receipt)
        self.assertEqual(inspect_system_generations(self.root), receipt)

    def test_noncanonical_targets_and_regular_entries_are_not_observed(self):
        self.profiles.mkdir(parents=True)
        (self.profiles / "system-1-link").symlink_to("/private/path")
        (self.profiles / "system-2-link").touch()
        (self.profiles / "system-3-link").symlink_to("../private")
        receipt = inspect_system_generations(self.root)
        self.assertEqual(receipt["state"], "ambiguous")
        self.assertEqual(receipt["generations"], [
            {"generation": i, "state": "ambiguous", "store_path_sha256": None}
            for i in (1, 2, 3)])
        self.assertNotIn("private", json.dumps(receipt))

    def test_redirected_profile_path_never_read(self):
        self.profiles.parent.mkdir(parents=True)
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "system-2-link").symlink_to("/nix/store/" + "0" * 32 + "-private")
        self.profiles.symlink_to(outside, target_is_directory=True)
        receipt = inspect_system_generations(self.root)
        self.assertEqual(receipt["state"], "ambiguous")
        self.assertIsNone(receipt["generations"])

    def test_denied_directory_and_link_race_are_unknown(self):
        self.profiles.mkdir(parents=True)
        (self.profiles / "system-1-link").symlink_to("/nix/store/" + "0" * 32 + "-private")
        with patch("egrit_preflight.nix._open_space_directory", return_value=(None, "denied")):
            self.assertEqual(inspect_system_generations(self.root)["state"], "denied")
        for error, expected in ((PermissionError(), "denied"), (FileNotFoundError(errno.ENOENT, ""), "ambiguous"),
                                (OSError(errno.EIO, ""), "error")):
            with self.subTest(expected=expected), patch("egrit_preflight.nix.os.readlink", side_effect=error) as probe:
                with patch("egrit_preflight.nix.os.supports_dir_fd", os.supports_dir_fd | {probe}):
                    receipt = inspect_system_generations(self.root)
                self.assertEqual(receipt["state"], "ambiguous")
                self.assertEqual(receipt["generations"], [{"generation": 1, "state": expected,
                                                          "store_path_sha256": None}])

    def test_bad_generation_and_both_bounds_never_return_partial_list(self):
        self.profiles.mkdir(parents=True)
        (self.profiles / "system-01-link").touch()
        (self.profiles / "system-1-link").touch()
        self.assertEqual(inspect_system_generations(self.root)["state"], "malformed")
        self.assertIsNone(inspect_system_generations(self.root)["generations"])
        for constant in ("GENERATION_SCAN_MAX_ENTRIES", "GENERATION_MAX_LINKS"):
            with self.subTest(constant=constant), patch("egrit_preflight.nix." + constant, 1):
                receipt = inspect_system_generations(self.root)
                self.assertEqual(receipt["state"], "over-limit")
                self.assertIsNone(receipt["generations"])

    def test_symlink_alternate_root_is_not_followed(self):
        self.profiles.mkdir(parents=True)
        (self.profiles / "system-1-link").symlink_to("/nix/store/" + "0" * 32 + "-synthetic")
        alternate = self.root / "redirected-root"
        alternate.symlink_to(self.root, target_is_directory=True)
        with patch("egrit_preflight.nix.os.scandir", wraps=os.scandir) as scanner:
            with patch("egrit_preflight.nix.os.supports_fd", os.supports_fd | {scanner}):
                receipt = inspect_system_generations(alternate)
        self.assertEqual(receipt, {"scope": "alternate-root-profile-links", "state": "ambiguous",
                                  "generations": None})
        scanner.assert_not_called()
