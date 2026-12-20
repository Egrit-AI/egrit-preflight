"""Nix assignment token receipts with an in-memory configuration read."""

from pathlib import Path
import unittest
from unittest.mock import patch

from egrit_preflight import nix, nix_cache


ROOT = Path("/synthetic")


def inspect(text):
    with patch.object(nix_cache, "_read_config", return_value=text.encode("utf-8")):
        return nix_cache.inspect_cache_configuration(ROOT, ROOT / "etc")


class NixCacheAssignmentTokens(unittest.TestCase):
    def test_assignment_requires_a_standalone_equals_token(self):
        for text in ("substituters=https://one.invalid/", "substituters= https://one.invalid/",
                     "substituters =https://one.invalid/", "substituters="):
            with self.subTest(text=text):
                report = inspect(text)
                self.assertEqual(report["state"], "malformed")
                self.assertIsNone(report["substituter_hosts"])

    def test_only_documented_ascii_whitespace_delimits_tokens(self):
        for char in ("\u00a0", "\u2002", "\u2028", "\u3000", "\x0b", "\x0c", "\x85"):
            for text in (f"{char}substituters = https://one.invalid/",
                         f"substituters{char}= https://one.invalid/",
                         f"substituters ={char}https://one.invalid/",
                         f"substituters = https://one.invalid/{char}https://two.invalid/",
                         f"substituters = https://one.invalid/{char}"):
                with self.subTest(text=text):
                    report = inspect(text)
                    self.assertEqual(report["state"], "malformed")
                    self.assertIsNone(report["substituter_hosts"])
                    self.assertFalse(report["effective_configuration_verified"])

    def test_crlf_tabs_unicode_comments_and_empty_declarations_are_preserved(self):
        report = inspect("# inventé\u00a0注記\r\n\t substituters\t=\t https://one.invalid/private"
                         "\thttps://two.invalid/other # café\r\nextra-substituters \t =\r\n")
        self.assertEqual(report["state"], "observed")
        self.assertEqual(report["substituter_hosts"], ["one.invalid", "two.invalid"])
        self.assertFalse(report["cache_trust_verified"])
        self.assertNotIn("private", repr(report))
        self.assertEqual(inspect("substituters = # empty\n")["substituter_hosts"], [])
        self.assertIsNone(inspect("# no declaration\n")["substituter_hosts"])

    def test_inventory_keeps_other_facts_when_cache_assignment_is_malformed(self):
        def forbidden(*args, **kwargs):
            raise AssertionError("synthetic inventory must never execute a command")

        def collect(raw):
            with patch.object(nix_cache, "_read_config", return_value=raw), \
                    patch.object(nix, "_find_nix_binary", return_value=(None, "missing")), \
                    patch.object(Path, "stat", side_effect=FileNotFoundError), \
                    patch.object(nix, "_detect_nixos", return_value=({"detected": False}, "/etc/os-release")), \
                    patch.object(nix, "_detect_scope", return_value="alternate-root"), \
                    patch.object(nix, "inspect_staging_space", return_value={"state": "synthetic-space"}), \
                    patch.object(nix, "inspect_system_generations", return_value={"state": "synthetic-generations"}):
                return nix.collect_nix_capability(forbidden, ROOT)["value"]

        valid = collect(b"substituters = https://one.invalid\n")
        malformed = collect(b"substituters=https://one.invalid\n")
        self.assertEqual(valid.pop("cache_configuration")["substituter_hosts"], ["one.invalid"])
        self.assertEqual(malformed.pop("cache_configuration")["state"], "malformed")
        self.assertEqual(valid, malformed)
