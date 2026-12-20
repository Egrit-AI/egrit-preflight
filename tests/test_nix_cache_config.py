"""CPU-only Nix cache configuration receipts (#222)."""
import base64
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from egrit_preflight.nix import collect_nix_capability
from egrit_preflight.nix_cache import inspect_cache_configuration
from tests.test_capture import Session

SUPPORTED = (hasattr(os, "O_DIRECTORY") and hasattr(os, "O_NOFOLLOW")
             and os.open in os.supports_dir_fd and os.stat in os.supports_dir_fd
             and os.stat in os.supports_follow_symlinks)
KEY = base64.b64encode(b"p" * 32).decode("ascii")


@unittest.skipUnless(SUPPORTED, "requires directory-relative no-follow reads")
class CacheConfiguration(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.path = self.root / "etc/nix/nix.conf"
        self.path.parent.mkdir(parents=True)

    def receipt(self):
        return collect_nix_capability(root=self.root)["value"]["cache_configuration"]

    def test_declared_hosts_and_key_names_only(self):
        self.path.write_text(
            "substituters = https://cache.example/private-token https://CACHE.EXAMPLE/other\n"
            "extra-substituters = https://second.example:8080\n"
            f"trusted-public-keys = example-1:{KEY}\n"
            "access-tokens = private-secret\n")
        r = self.receipt()
        self.assertEqual(r["state"], "observed")
        self.assertEqual(r["substituter_hosts"], ["cache.example", "second.example"])
        self.assertEqual(r["trusted_key_names"], ["example-1"])
        self.assertFalse(r["effective_configuration_verified"])
        self.assertFalse(r["cache_trust_verified"])
        for private in ("private-token", "private-secret", KEY, "8080"):
            self.assertNotIn(private, json.dumps(r))
        self.assertEqual(r, self.receipt())

    def test_missing_empty_and_explicitly_empty_distinct(self):
        self.assertEqual(self.receipt()["state"], "missing")
        self.path.write_text("# no relevant settings\n")
        self.assertIsNone(self.receipt()["substituter_hosts"])
        self.path.write_text("substituters =\ntrusted-public-keys =\n")
        r = self.receipt()
        self.assertEqual(r["substituter_hosts"], [])
        self.assertEqual(r["trusted_key_names"], [])

    def test_conflicts_includes_and_bad_values_fail_closed(self):
        for content, state in (
            ("substituters = https://a.example\nsubstituters = https://b.example\n", "ambiguous"),
            ("!include /private/secret.conf\nsubstituters = https://a.example\n", "ambiguous"),
            ("substituters = https://user:secret@a.example\n", "malformed"),
            ("substituters = https://a.example/?token=secret\n", "malformed"),
            ("trusted-public-keys = invalid:!!!!\n", "malformed"),
            (f"trusted-public-keys = dup:{KEY}\nextra-trusted-public-keys = dup:{base64.b64encode(b'q' * 32).decode()}\n", "ambiguous"),
            ("substituters = file:///private/cache\n", "malformed"),
            ("substituters = https://[fe80::1%private-zone]/\n", "malformed"),
            ("extra-substituters = https://a.example " + chr(92) + "\n https://b.example\n", "ambiguous"),
        ):
            with self.subTest(state=state, content=content[:16]):
                self.path.write_text(content)
                r = self.receipt()
                self.assertEqual(r["state"], state)
                self.assertIsNone(r["substituter_hosts"])
                self.assertIsNone(r["trusted_key_names"])
                self.assertNotIn("secret", json.dumps(r))

    def test_symlink_special_file_denied_and_over_limit(self):
        other = self.root / "outside"
        other.write_text("substituters = https://private.example\n")
        self.path.symlink_to(other)
        self.assertEqual(self.receipt()["state"], "ambiguous")
        self.path.unlink()
        os.mkfifo(self.path)
        self.assertEqual(self.receipt()["state"], "ambiguous")
        self.path.unlink()
        self.path.write_text("x" * (128 * 1024))
        self.assertEqual(self.receipt()["state"], "over-limit")
        with patch("egrit_preflight.nix_cache._read_config", side_effect=PermissionError):
            self.assertEqual(self.receipt()["state"], "denied")

    def test_changing_file_is_not_reported_as_a_stable_declaration(self):
        for mutation in ("truncate", "rewrite", "replace"):
            with self.subTest(mutation=mutation):
                self.path.write_text("substituters = https://first.example\n")
                original = self.path.stat()
                read = os.read
                changed = False

                def mutate_on_read(fd, size):
                    nonlocal changed
                    data = read(fd, size)
                    if not changed and os.fstat(fd).st_ino == original.st_ino:
                        changed = True
                        if mutation == "truncate":
                            self.path.write_bytes(b"")
                        elif mutation == "rewrite":
                            self.path.write_text("substituters = https://other.example\n")
                            os.utime(self.path, ns=(original.st_atime_ns, original.st_mtime_ns + 10**9))
                        else:
                            staged = self.path.with_name("staged")
                            staged.write_text("substituters = https://other.example\n")
                            staged.replace(self.path)
                    return data

                with patch("egrit_preflight.nix_cache.os.read", side_effect=mutate_on_read):
                    r = inspect_cache_configuration(self.root, self.root / "etc")
                self.assertTrue(changed)
                self.assertEqual(r["state"], "ambiguous")
                self.assertIsNone(r["substituter_hosts"])
                self.assertIsNone(r["trusted_key_names"])
                self.assertFalse(r["effective_configuration_verified"])
                self.assertFalse(r["cache_trust_verified"])

    def test_replaced_parent_directory_is_not_a_visible_declaration(self):
        for directory in ("nix", "etc"):
            for symlink in (False, True):
                with self.subTest(directory=directory, symlink=symlink), tempfile.TemporaryDirectory() as work:
                    root = Path(work)
                    path = root / "etc/nix/nix.conf"
                    path.parent.mkdir(parents=True)
                    path.write_text("substituters = https://first.example\n")
                    original = path.stat()
                    target = root / "etc" if directory == "etc" else path.parent
                    moved = root / "moved"
                    read = os.read
                    changed = False

                    def move_on_read(fd, size):
                        nonlocal changed
                        data = read(fd, size)
                        if not changed and os.fstat(fd).st_ino == original.st_ino:
                            changed = True
                            target.rename(moved)
                            if symlink:
                                target.symlink_to(moved, target_is_directory=True)
                            else:
                                path.parent.mkdir(parents=True)
                                path.write_text("substituters = https://other.example\n")
                        return data

                    with patch("egrit_preflight.nix_cache.os.read", side_effect=move_on_read):
                        receipt = inspect_cache_configuration(root, root / "etc")
                    self.assertTrue(changed)
                    self.assertEqual(receipt["state"], "ambiguous")
                    self.assertIsNone(receipt["substituter_hosts"])
                    self.assertIsNone(receipt["trusted_key_names"])
                    self.assertFalse(receipt["cache_trust_verified"])

    def test_alternate_root_symlink_or_substitution_is_ambiguous(self):
        with tempfile.TemporaryDirectory() as work:
            work = Path(work)
            real = work / "real"
            path = real / "etc/nix/nix.conf"
            path.parent.mkdir(parents=True)
            path.write_text("substituters = https://outside.example\n")
            alias = work / "alias"
            alias.symlink_to(real, target_is_directory=True)
            receipt = inspect_cache_configuration(alias, alias / "etc")
            self.assertEqual(receipt["state"], "ambiguous")
            self.assertIsNone(receipt["substituter_hosts"])

            original = path.stat()
            moved = work / "moved"
            read = os.read
            changed = False

            def swap_root_on_read(fd, size):
                nonlocal changed
                data = read(fd, size)
                if not changed and os.fstat(fd).st_ino == original.st_ino:
                    changed = True
                    real.rename(moved)
                    real.symlink_to(moved, target_is_directory=True)
                return data

            with patch("egrit_preflight.nix_cache.os.read", side_effect=swap_root_on_read):
                receipt = inspect_cache_configuration(real, real / "etc")
            self.assertTrue(changed)
            self.assertEqual(receipt["state"], "ambiguous")
            self.assertIsNone(receipt["substituter_hosts"])
            self.assertIsNone(receipt["trusted_key_names"])
            self.assertFalse(receipt["cache_trust_verified"])

    def test_capture_paste_restore_preserves_redacted_declarations(self):
        with Session() as session:
            path = session.root / "etc/nix/nix.conf"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"substituters = https://cache.example/secret\ntrusted-public-keys = example-1:{KEY}\n")
            code, pasted, err = session.run("-d", "bundle", "--paste")
            self.assertEqual((code, err), (0, ""))
            (session.work / "paste.txt").write_text(pasted)
            code, _, err = session.run("--restore", "paste.txt", "-d", "restored")
            self.assertEqual((code, err), (0, ""))
            original = session.work / "bundle/device-inventory.json"
            restored = session.work / "restored/device-inventory.json"
            self.assertEqual(original.read_bytes(), restored.read_bytes())
            r = json.loads(restored.read_bytes())["inventory"]["facts"]["nix"]["value"]["cache_configuration"]
            self.assertEqual(r["substituter_hosts"], ["cache.example"])
            self.assertEqual(r["trusted_key_names"], ["example-1"])
            self.assertNotIn("secret", json.dumps(r))
            self.assertNotIn(KEY, json.dumps(r))
