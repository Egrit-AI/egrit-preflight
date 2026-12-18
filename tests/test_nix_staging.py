"""Nix staging space, cache trust and rollback generation evidence (#222). Synthetic roots; Nix is never run."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from egrit_preflight.nix import collect_nix_capability
from egrit_preflight.nix_staging import (collect_cache_trust, collect_generations, collect_staging_evidence,
                                         collect_store_space)
from tests.fakes import FakeRunner

PUBLIC_KEY = "cache.nixos.org-1:6NCHdD59X431o0gWypbMrAURkbJ16ZPMQFGspcDShjY="
PRIVATE_KEY = "private-site-cache-1:" + "A" * 43 + "="
GEN = "/nix/store/" + "a" * 32 + "-nixos-system-private-host-24.11"
GEN2 = "/nix/store/" + "b" * 32 + "-nixos-system-private-host-24.11"


class StagingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def write(self, rel, text):
        path = self.root / rel.lstrip("/")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def link(self, rel, target):
        path = self.root / rel.lstrip("/")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.symlink_to(target)

    def assertPrivate(self, value):
        self.assertNotIn("private", json.dumps(value))

    # Cache trust

    def test_cache_trust_reports_declared_settings_without_private_names(self):
        self.write("/etc/nix/nix.conf", (
            "# comment with private-note\n"
            "substituters = https://cache.nixos.org https://user:secret@private-cache.example:8443/path?q=1\n"
            "extra-substituters = s3://private-bucket?region=eu file:///private/local/cache\n"
            "trusted-public-keys = " + PUBLIC_KEY + "\n"
            "extra-trusted-public-keys = " + PRIVATE_KEY + " not-a-key\n"
            "require-sigs = true\n"
            "access-tokens = github.com=private-token\n"))
        trust = collect_cache_trust(self.root)
        self.assertEqual((trust["state"], trust["evidence"], trust["require_sigs"]), ("observed", "declared", True))
        self.assertEqual([(s["scheme"], s["host"], s["recognised"]) for s in trust["substituters"]],
                         [("https", "cache.nixos.org", True), ("https", None, True), ("s3", None, True),
                          ("file", None, True)])
        self.assertIsNotNone(trust["substituters"][1]["host_sha256"])
        self.assertIsNone(trust["substituters"][3]["host_sha256"])
        keys = trust["trusted_public_keys"]
        self.assertEqual([(k["name"], k["well_formed"]) for k in keys],
                         [("cache.nixos.org-1", True), (None, True), (None, False)])
        self.assertPrivate(trust)
        self.assertNotIn("secret", json.dumps(trust))
        self.assertNotIn("8443", json.dumps(trust))

    def test_last_assignment_wins_and_extra_settings_append(self):
        self.write("/etc/nix/nix.conf", "substituters = https://cache.nixos.org\nsubstituters =\n"
                                        "extra-substituters = https://cache.nixos.org\nrequire-sigs = false\n")
        trust = collect_cache_trust(self.root)
        self.assertEqual(len(trust["substituters"]), 1)
        self.assertIs(trust["require_sigs"], False)

    def test_cache_trust_states(self):
        self.assertEqual(collect_cache_trust(self.root)["state"], "missing")
        for text, state in (("include /etc/nix/private.conf\n", "partial"),
                            ("!include private.conf\nrequire-sigs = true\n", "partial"),
                            ("this line is not a setting\n", "ambiguous"),
                            ("require-sigs = maybe\n", "ambiguous"),
                            ("require-sigs = true\n", "observed")):
            with self.subTest(text=text):
                self.write("/etc/nix/nix.conf", text)
                trust = collect_cache_trust(self.root)
                self.assertEqual(trust["state"], state)
                self.assertPrivate(trust)
        self.write("/etc/nix/nix.conf", "substituters = " + " ".join(["https://cache.nixos.org"] * 1025))
        self.assertEqual(collect_cache_trust(self.root)["state"], "error")
        (self.root / "etc/nix/nix.conf").write_bytes(b"\xff\xfe")
        self.assertEqual(collect_cache_trust(self.root)["state"], "error")
        (self.root / "etc/nix/nix.conf").write_bytes(b"x" * (64 * 1024 + 1))
        self.assertEqual(collect_cache_trust(self.root)["state"], "error")
        with patch("egrit_preflight.nix_staging.safe.read_small_file", side_effect=PermissionError("private")):
            denied = collect_cache_trust(self.root)
        self.assertEqual((denied["state"], denied["reason"]), ("denied", "permission denied"))

    def test_nixos_style_links_resolve_inside_the_root(self):
        # /etc/nix/nix.conf -> /etc/static/nix/nix.conf, /etc/static -> a store path: both absolute.
        store_etc = "/nix/store/" + "c" * 32 + "-etc/etc"
        self.write(store_etc + "/nix/nix.conf", "require-sigs = true\n")
        self.link("/etc/static", store_etc)
        self.link("/etc/nix/nix.conf", "/etc/static/nix/nix.conf")
        trust = collect_cache_trust(self.root)
        self.assertEqual((trust["state"], trust["require_sigs"]), ("observed", True))

    def test_links_never_escape_to_the_host(self):
        outside = tempfile.TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        host_file = Path(outside.name) / "nix.conf"
        host_file.write_text("require-sigs = false\n")
        self.link("/etc/nix/nix.conf", "../../../../../../../../" + str(host_file).lstrip("/"))
        self.assertEqual(collect_cache_trust(self.root)["state"], "missing")
        os.unlink(self.root / "etc/nix/nix.conf")
        self.link("/etc/nix/nix.conf", "/etc/nix/nix.conf")
        self.assertEqual(collect_cache_trust(self.root)["state"], "error")

    # Generations

    def test_generations_report_numbers_current_and_target_presence(self):
        (self.root / GEN.lstrip("/")).mkdir(parents=True)
        self.link("/nix/var/nix/profiles/system-41-link", GEN2)
        self.link("/nix/var/nix/profiles/system-42-link", GEN)
        self.link("/nix/var/nix/profiles/system", "system-42-link")
        self.link("/nix/var/nix/profiles/per-user", "/private")
        result = collect_generations(self.root)
        self.assertEqual((result["state"], result["evidence"], result["current_generation"]),
                         ("observed", "observed", 42))
        self.assertEqual(result["generations"], [{"generation": 41, "target": "missing"},
                                                 {"generation": 42, "target": "present"}])
        self.assertPrivate(result)

    def test_generation_ambiguity_and_absence(self):
        self.assertEqual(collect_generations(self.root)["state"], "missing")
        self.link("/nix/var/nix/profiles/system-3-link", "/private/not-a-store-path")
        result = collect_generations(self.root)
        self.assertEqual(result["state"], "ambiguous")
        self.assertEqual(result["generations"], [{"generation": 3, "target": "ambiguous"}])
        self.link("/nix/var/nix/profiles/system", "system-9-link")
        result = collect_generations(self.root)
        self.assertEqual((result["state"], result["current_generation"]), ("ambiguous", None))
        self.assertPrivate(result)
        self.write("/nix/var/nix/profiles/system-4-link", "a regular file")
        rows = {row["generation"]: row["target"] for row in collect_generations(self.root)["generations"]}
        self.assertEqual(rows[4], "ambiguous")

    def test_generation_listing_denied(self):
        with patch("egrit_preflight.nix_staging.os.scandir", side_effect=PermissionError("private")):
            self.write("/nix/var/nix/profiles/.keep", "")
            result = collect_generations(self.root)
        self.assertEqual((result["state"], result["evidence"]), ("denied", "none"))

    # Store space

    def test_store_space(self):
        self.assertEqual(collect_store_space(self.root)["state"], "missing")
        (self.root / "nix/store").mkdir(parents=True)
        fake = lambda _: SimpleNamespace(f_bavail=10, f_frsize=4096, f_blocks=100)
        space = collect_store_space(self.root, statvfs=fake)
        self.assertEqual((space["state"], space["free_bytes"], space["total_bytes"]), ("observed", 40960, 409600))
        denied = collect_store_space(self.root, statvfs=lambda _: (_ for _ in ()).throw(PermissionError()))
        self.assertEqual(denied["state"], "denied")
        (self.root / "nix/store").rmdir()
        (self.root / "nix/store").write_text("")
        self.assertEqual(collect_store_space(self.root)["state"], "ambiguous")

    # Integration

    def test_nix_fact_carries_staging_without_changing_its_state(self):
        before = collect_nix_capability(runner=FakeRunner([]), root=self.root)
        self.write("/etc/nix/nix.conf", "this line is not a setting\n")
        after = collect_nix_capability(runner=FakeRunner([]), root=self.root)
        self.assertEqual((before["status"], before["value"]["state"]), (after["status"], after["value"]["state"]))
        self.assertEqual(after["value"]["staging"]["cache_trust"]["state"], "ambiguous")
        self.assertEqual(set(after["value"]["staging"]), {"store_space", "cache_trust", "generations"})

    def test_deterministic(self):
        self.write("/etc/nix/nix.conf", "substituters = https://cache.nixos.org\n")
        fake = lambda _: SimpleNamespace(f_bavail=1, f_frsize=1, f_blocks=1)
        first = json.dumps(collect_staging_evidence(self.root, statvfs=fake), sort_keys=True)
        self.assertEqual(first, json.dumps(collect_staging_evidence(self.root, statvfs=fake), sort_keys=True))


if __name__ == "__main__":
    unittest.main()
