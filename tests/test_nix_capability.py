"""CPU-only unit tests for read-only Nix and NixOS capability discovery (#197)."""

import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from egrit_preflight.inventory import collect_inventory
from egrit_preflight.nix import collect_nix_capability, inspect_flake_lock
from tests.test_capture import Session


def _ok(stdout="", stderr="", returncode=0):
    return SimpleNamespace(argv=[], returncode=returncode, stdout=stdout, stderr=stderr, timed_out=False, truncated=False)


def _timeout():
    return SimpleNamespace(argv=[], returncode=-1, stdout="", stderr="", timed_out=True, truncated=False)


class NixCapabilityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def _make_nix_bin(self, rel_path="/usr/local/bin/nix"):
        p = self.root / rel_path.lstrip("/")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("#!/bin/sh\n")
        p.chmod(0o755)
        return rel_path

    def _collect_on_mock_host(self, runner, **options):
        # Keep the live-root code path but serve its filesystem reads from the fixture.
        with patch("egrit_preflight.nix._under", side_effect=lambda _, path: self.root / path.lstrip("/")):
            return collect_nix_capability(runner=runner, root=Path("/"), **options)

    def test_non_executable_candidate_preserves_uncertainty_and_allows_fallback(self):
        candidate = self._make_nix_bin("/usr/local/bin/nix")
        (self.root / candidate.lstrip("/")).chmod(0o644)
        value = collect_nix_capability(root=self.root)["value"]
        self.assertIsNone(value["nix_installed"])
        self.assertEqual(value["nix_version_state"], "denied")

        fallback = self._make_nix_bin("/usr/bin/nix")
        value = collect_nix_capability(root=self.root)["value"]
        self.assertTrue(value["nix_installed"])
        self.assertEqual(value["nix_binary"], fallback)
        self.assertEqual(value["nix_version_state"], "unknown")

    def test_nix_absent_non_nixos(self):
        (self.root / "etc").mkdir()
        (self.root / "etc/os-release").write_text('ID=ubuntu\nPRETTY_NAME="Ubuntu 22.04"\n')
        (self.root / "proc/1").mkdir(parents=True)
        (self.root / "proc/1/cgroup").write_text("0::/init.scope\n")

        fact = collect_nix_capability(runner=lambda *a, **k: _ok(), root=self.root)
        val = fact["value"]
        self.assertEqual(fact["status"], "observed")
        self.assertEqual(val["state"], "missing")
        self.assertFalse(val["nix_installed"])
        self.assertFalse(val["nixos"]["detected"])
        self.assertEqual(val["scope"]["scope"], "unestablished")

    def test_unreadable_nixos_marker_cannot_confirm_absence(self):
        (self.root / "etc").mkdir()
        (self.root / "etc/os-release").write_text("ID=ubuntu\n")
        marker = self.root / "etc/NIXOS"
        marker.symlink_to(marker.name)
        fact = collect_nix_capability(root=self.root)
        os_record = fact["value"]["nixos"]
        self.assertIs(os_record["os_release_nixos"], False)
        self.assertIsNone(os_record["etc_nixos_marker"])
        self.assertIsNone(os_record["detected"])
        self.assertEqual(os_record["state"], "error")
        self.assertEqual(fact["status"], "unknown")

        marker.unlink()
        os_record = collect_nix_capability(root=self.root)["value"]["nixos"]
        self.assertIs(os_record["etc_nixos_marker"], False)
        self.assertIs(os_record["detected"], False)
        self.assertEqual(os_record["state"], "missing")

    def test_vendor_os_release_fallback_preserves_etc_precedence(self):
        vendor = self.root / "usr/lib/os-release"
        vendor.parent.mkdir(parents=True)
        vendor.write_text("ID=nixos\n")
        fact = collect_nix_capability(root=self.root)
        self.assertIs(fact["value"]["nixos"]["detected"], True)
        self.assertIn("/usr/lib/os-release", fact["source"])

        override = self.root / "etc/os-release"
        override.parent.mkdir()
        for content, expected in (("ID=ubuntu\n", False), ("ID=\n", None)):
            with self.subTest(content=content):
                override.write_text(content)
                fact = collect_nix_capability(root=self.root)
                self.assertIs(fact["value"]["nixos"]["detected"], expected)
                self.assertNotIn("/usr/lib/os-release", fact["source"])

        override.unlink()
        override.mkdir()
        fact = collect_nix_capability(root=self.root)
        self.assertIsNone(fact["value"]["nixos"]["detected"])
        self.assertNotIn("/usr/lib/os-release", fact["source"])

    def test_nix_on_non_nixos(self):
        self._make_nix_bin("/nix/var/nix/profiles/default/bin/nix")
        (self.root / "nix/store").mkdir(parents=True)
        (self.root / "etc").mkdir()
        (self.root / "etc/os-release").write_text("ID=debian\n")
        (self.root / "proc/1").mkdir(parents=True)
        (self.root / "proc/1/cgroup").write_text("0::/init.scope\n")

        fact = self._collect_on_mock_host(lambda argv, **k: _ok("nix (Nix) 2.24.9\n"))
        val = fact["value"]
        self.assertEqual(val["state"], "observed")
        self.assertTrue(val["nix_installed"])
        self.assertEqual(val["nix_version"], "2.24.9")
        self.assertEqual(val["nix_version_state"], "observed")
        self.assertFalse(val["nixos"]["detected"])
        self.assertEqual(val["nixos"]["state"], "missing")

    def test_nixos_detected_with_active_system(self):
        self._make_nix_bin("/nix/var/nix/profiles/default/bin/nix")
        self._make_nix_bin("/nix/store/abc123-nixos-system-test/sw/bin/nix")
        (self.root / "etc").mkdir()
        (self.root / "etc/os-release").write_text('ID=nixos\nPRETTY_NAME="NixOS 24.11"\n')
        (self.root / "etc/NIXOS").write_text("")
        (self.root / "run").mkdir(exist_ok=True)
        os.symlink("/nix/store/abc123-nixos-system-test", self.root / "run/current-system")

        fact = collect_nix_capability(
            runner=lambda argv, **k: _ok("nix (Nix) 2.24.10\n"),
            root=self.root,
        )
        val = fact["value"]
        self.assertTrue(val["nix_installed"])
        self.assertTrue(val["nixos"]["detected"])
        self.assertEqual(val["nixos"]["state"], "observed")
        self.assertEqual(val["nixos"]["active_system_path"], "/run/current-system")
        self.assertNotIn("abc123-nixos-system-test", json.dumps(fact))
        self.assertEqual(val["nixos"]["active_system_state"], "observed")

    def test_active_system_link_reports_only_a_canonical_generation_reference(self):
        link = self.root / "run/current-system"
        link.parent.mkdir()
        for target, expected in (
            ("/nix/var/nix/profiles/system-42-link", 42),
            ("/private/site/system-42-link", None),
            ("../private/site", None),
            ("/nix/var/nix/profiles/system-42-link/other", None),
        ):
            with self.subTest(target=target):
                link.symlink_to(target)
                fact = collect_nix_capability(root=self.root)
                system = fact["value"]["nixos"]
                self.assertEqual(system["active_system_path"], "/run/current-system")
                self.assertEqual(system["referenced_system_generation"], expected)
                self.assertNotIn(target, json.dumps(fact))
                self.assertIsNone(system["detected"])
                link.unlink()

    def test_unreadable_store_does_not_establish_nix_absence(self):
        (self.root / "etc").mkdir()
        (self.root / "etc/os-release").write_text("ID=ubuntu\n")
        store = self.root / "nix/store"
        store.parent.mkdir()
        store.symlink_to("store")
        fact = collect_nix_capability(root=self.root)
        self.assertEqual(fact["status"], "unknown")
        self.assertEqual(fact["value"]["state"], "error")
        self.assertEqual(fact["value"]["nix_store_state"], "error")
        self.assertIsNone(fact["value"]["nix_installed"])

        store.unlink()
        absent = collect_nix_capability(root=self.root)
        self.assertEqual(absent["value"]["nix_store_state"], "missing")
        self.assertIs(absent["value"]["nix_installed"], False)

    def test_store_and_current_system_alone_do_not_establish_installation_or_os(self):
        (self.root / "nix/store").mkdir(parents=True)
        (self.root / "run/current-system").mkdir(parents=True)
        fact = collect_nix_capability(root=self.root)
        value = fact["value"]
        self.assertEqual(value["nix_store_state"], "observed")
        self.assertIsNone(value["nix_installed"])
        self.assertEqual(value["nixos"]["active_system_state"], "observed")
        self.assertIsNone(value["nixos"]["detected"])
        self.assertEqual(fact["status"], "unknown")

    def test_conflicting_os_identifiers_leave_detection_unknown(self):
        (self.root / "etc").mkdir()
        (self.root / "etc/NIXOS").touch()
        for release in ("ID=ubuntu\n", "ID=nixos\nID=ubuntu\n"):
            with self.subTest(release=release):
                (self.root / "etc/os-release").write_text(release)
                value = collect_nix_capability(root=self.root)["value"]["nixos"]
                self.assertIsNone(value["detected"])
                self.assertEqual(value["state"], "ambiguous")

    def test_unreadable_marker_does_not_discard_nix_observations(self):
        self._make_nix_bin()
        original_stat = Path.stat

        def stat_path(path, *args, **kwargs):
            if path == self.root / "run/.containerenv":
                raise PermissionError("marker unavailable")
            return original_stat(path, *args, **kwargs)

        with patch.object(Path, "stat", stat_path):
            value = collect_nix_capability(root=self.root)["value"]
            self.assertIs(value["nix_installed"], True)
            self.assertEqual(value["scope"]["scope"], "unestablished")
            inventory = collect_inventory(runner=lambda *a, **k: _ok(), root=self.root, workspace=self.root)
            self.assertIsNone(inventory["inventory"]["facts"]["container"]["value"])
            self.assertEqual(inventory["environment"]["kind"], "unknown")
            (self.root / ".dockerenv").touch()
            value = collect_nix_capability(root=self.root)["value"]
            self.assertEqual(value["scope"], {"scope": "ambiguous", "state": "ambiguous",
                                             "markers": ["/.dockerenv"]})

    def test_container_and_ambiguous_scope(self):
        (self.root / ".dockerenv").write_text("")
        (self.root / "proc/1").mkdir(parents=True)
        (self.root / "proc/1/cgroup").write_text("0::/docker/123456\n")
        fact_container = collect_nix_capability(runner=lambda *a, **k: _ok(), root=self.root)
        self.assertEqual(fact_container["value"]["scope"]["scope"], "container")
        self.assertEqual(fact_container["value"]["scope"]["state"], "observed")

        (self.root / "proc/1/cgroup").write_text("0::/init.scope\n")
        fact_ambiguous = collect_nix_capability(runner=lambda *a, **k: _ok(), root=self.root)
        self.assertEqual(fact_ambiguous["value"]["scope"]["scope"], "ambiguous")
        self.assertEqual(fact_ambiguous["value"]["scope"]["state"], "ambiguous")

    def test_cgroup_v2_root_alone_cannot_establish_host_scope(self):
        (self.root / "proc/1").mkdir(parents=True)
        (self.root / "proc/1/cgroup").write_text("0::/\n")
        inventory = collect_inventory(runner=lambda *a, **k: _ok(), root=self.root, workspace=self.root)
        scope = inventory["inventory"]["facts"]["nix"]["value"]["scope"]
        self.assertEqual(scope, {"scope": "unestablished", "state": "unknown", "markers": []})

    def test_container_marker_requires_corroborating_cgroup_membership(self):
        (self.root / ".dockerenv").touch()
        cgroup = self.root / "proc/1/cgroup"
        cgroup.parent.mkdir(parents=True)
        for record, expected in (
            ("0::/system.slice/docker.service", "ambiguous"),
            ("0::/system.slice/containerd.service", "ambiguous"),
            ("4:name=docker:/user.slice", "ambiguous"),
            ("0::/user.slice/my-podman-work", "ambiguous"),
            ("malformed /docker/123456", "ambiguous"),
            ("4:cpu,cpuacct:/docker/123456", "container"),
            ("0::/system.slice/libpod-deadbeef.scope", "container"),
            ("0::/kubepods.slice/kubepods-burstable.slice/cri-containerd-deadbeef.scope", "container"),
        ):
            with self.subTest(record=record):
                cgroup.write_text(record + "\n")
                scope = collect_nix_capability(root=self.root)["value"]["scope"]
                self.assertEqual(scope["scope"], expected)

    def test_timeout_and_malformed_version(self):
        self._make_nix_bin("/usr/local/bin/nix")
        fact_to = self._collect_on_mock_host(lambda *a, **k: _timeout())
        self.assertEqual(fact_to["status"], "unknown")
        self.assertEqual(fact_to["value"]["state"], "timeout")
        self.assertEqual(fact_to["value"]["nix_version_state"], "timeout")

        fact_bad = self._collect_on_mock_host(lambda *a, **k: _ok("garbage output\n"))
        self.assertEqual(fact_bad["value"]["nix_version"], None)
        self.assertEqual(fact_bad["value"]["nix_version_state"], "error")

    def test_multiline_version_output_does_not_establish_a_version(self):
        self._make_nix_bin()
        for extra in ("nix (Nix) 2.25.0", "site-private diagnostic"):
            with self.subTest(extra=extra):
                result = _ok(f"nix (Nix) 2.24.9\n{extra}\n")
                fact = self._collect_on_mock_host(lambda *args, **kwargs: result)
                self.assertTrue(fact["value"]["nix_installed"])
                self.assertIsNone(fact["value"]["nix_version"])
                self.assertEqual(fact["value"]["nix_version_state"], "error")
                self.assertNotIn(extra, json.dumps(fact))

    def test_permission_denied_runner(self):
        self._make_nix_bin("/usr/local/bin/nix")

        def _denied(*a, **k):
            raise PermissionError("denied")

        fact = self._collect_on_mock_host(_denied)
        self.assertEqual(fact["status"], "unknown")
        self.assertEqual(fact["value"]["state"], "denied")
        self.assertEqual(fact["value"]["nix_version_state"], "denied")

    def test_binary_lookup_distinguishes_unreadable_from_absent_and_checks_fallback(self):
        blocked = self.root / "run/current-system/sw/bin/nix"
        original_stat = Path.stat
        for error, expected in ((PermissionError, "denied"), (OSError, "error")):
            (self.root / "usr/bin/nix").unlink(missing_ok=True)
            def stat_path(path, *args, **kwargs):
                if path == blocked:
                    raise error("private diagnostic")
                return original_stat(path, *args, **kwargs)

            with self.subTest(expected=expected), patch.object(Path, "stat", stat_path):
                fact = collect_nix_capability(root=self.root)
                self.assertIsNone(fact["value"]["nix_installed"])
                self.assertEqual(fact["value"]["state"], expected)
                self.assertNotIn("private diagnostic", json.dumps(fact))
                self._make_nix_bin("/usr/bin/nix")
                found = collect_nix_capability(root=self.root)
                self.assertTrue(found["value"]["nix_installed"])
                self.assertEqual(found["value"]["nix_binary"], "/usr/bin/nix")

    def test_path_only_binary_is_observed_without_querying_or_sharing_its_location(self):
        self._make_nix_bin("/site-private/bin/nix")
        def unexpected(*args, **kwargs):
            self.fail("queried a binary from the caller's search path")

        fact = self._collect_on_mock_host(unexpected, path_env="/site-private/bin")
        self.assertTrue(fact["value"]["nix_installed"])
        self.assertIsNone(fact["value"]["nix_binary"])
        self.assertEqual(fact["value"]["nix_version_state"], "unknown")
        self.assertNotIn("site-private", json.dumps(fact))
        self.assertNotIn("nix --offline --version", fact["source"])

    def test_version_failure_does_not_disclose_diagnostic_text(self):
        self._make_nix_bin()
        def failed(*args, **kwargs):
            raise OSError("site-private detail")

        for runner, state in ((failed, "error"), (lambda *a, **k: _ok(stderr="permission denied: site-private",
                                                                      returncode=1), "denied")):
            with self.subTest(state=state):
                fact = self._collect_on_mock_host(runner)
                self.assertEqual(fact["value"]["nix_version_state"], state)
                self.assertNotIn("site-private", json.dumps(fact))

    def test_system_query_uses_isolated_environment_or_stays_passive(self):
        self._make_nix_bin("/usr/bin/nix")
        self._make_nix_bin("/custom/bin/nix")

        def isolated(argv, timeout, *, env):
            self.assertEqual(argv, ["/usr/bin/nix", "--offline", "--version"])
            self.assertGreater(timeout, 0)
            self.assertNotIn("NIX_CONFIG", env)
            self.assertNotIn("site-private", json.dumps(env))
            self.assertEqual(env["NIX_USER_CONF_FILES"], "/dev/null")
            return _ok("nix (Nix) 2.24.9\n")

        with patch.dict(os.environ, {"NIX_CONFIG": "site-private", "HOME": "/site-private"}):
            fact = self._collect_on_mock_host(isolated, path_env="/custom/bin")
        self.assertEqual(fact["value"]["nix_version"], "2.24.9")

        def legacy(argv, timeout):
            self.fail("runner cannot accept an isolated environment")

        fact = self._collect_on_mock_host(legacy)
        self.assertEqual(fact["value"]["nix_version_state"], "unknown")
        self.assertNotIn("nix --offline --version", fact["source"])

    def test_alternate_root_does_not_query_the_running_host(self):
        self._make_nix_bin()
        def unexpected(*args, **kwargs):
            self.fail("alternate-root inspection queried the running host")

        with patch("egrit_preflight.nix.platform.machine", side_effect=unexpected):
            fact = collect_nix_capability(runner=unexpected, root=self.root)
        self.assertTrue(fact["value"]["nix_installed"])
        self.assertIsNone(fact["value"]["architecture"])
        self.assertIsNone(fact["value"]["nix_version"])
        self.assertEqual(fact["value"]["nix_version_state"], "unknown")
        self.assertNotIn("nix --offline --version", fact["source"])

    def test_flake_lock_digest_and_malformed(self):
        lock_file = self.root / "flake.lock"
        payload = json.dumps({"version": 7, "root": "root", "nodes": {"root": {}, "nixpkgs": {}}}).encode("utf-8")
        lock_file.write_bytes(payload)
        res = inspect_flake_lock(lock_file)
        self.assertEqual(res["state"], "observed")
        self.assertEqual(res["sha256"], hashlib.sha256(payload).hexdigest())
        self.assertEqual(res["node_count"], 2)
        self.assertEqual(res["scope"], "digest-and-header")
        self.assertNotIn(str(self.root), json.dumps(res))

        bad_file = self.root / "bad.lock"
        bad_file.write_text("{not-json")
        res_bad = inspect_flake_lock(bad_file)
        self.assertEqual(res_bad["state"], "error")

        res_missing = inspect_flake_lock(self.root / "nonexistent.lock")
        self.assertEqual(res_missing["state"], "missing")
        self.assertNotIn(str(self.root), json.dumps(res_missing))

    def test_invalid_lock_retains_only_bounded_byte_evidence(self):
        path = self.root / "site-private.lock"
        for payload in (
            b'{"version":7,"nodes":{"root":{},"root":{}},"root":"root"}',
            b'{"version":7,"nodes":{"root":{}},"root":"absent"}',
            b'{"version":7,"nodes":{"root":[]}, "root":"root"}',
            b'{"version":true,"nodes":{"root":{}},"root":"root"}',
            b'{"version":7,"nodes":{"root":{"data":NaN}},"root":"root"}',
            b"[" * 2000 + b"]" * 2000,
        ):
            with self.subTest(payload=payload[:80]):
                path.write_bytes(payload)
                result = inspect_flake_lock(path)
                self.assertEqual(result["state"], "error")
                self.assertEqual(result["scope"], "digest-only")
                self.assertEqual(result["sha256"], hashlib.sha256(payload).hexdigest())
                self.assertNotIn(str(path), json.dumps(result))
                self.assertNotIn("node_count", result)

    def test_capture_scopes_observed_nix_to_environment(self):
        with Session() as session:
            nix = session.root / "usr/bin/nix"
            nix.parent.mkdir(parents=True, exist_ok=True)
            nix.touch(mode=0o755)
            code, output, err = session.run("-d", "bundle", "--paste")
            self.assertEqual(code, 0, err)
            (session.work / "paste.txt").write_text(output)
            code, _, err = session.run("--restore", "paste.txt", "-d", "restored")
            self.assertEqual(code, 0, err)
            member = session.work / "restored/device-inventory.json"
            fact = json.loads(member.read_bytes())["inventory"]["facts"]["nix"]
            self.assertEqual(fact["status"], "observed")
            self.assertEqual(fact["scope"], "environment")
            self.assertIsNone(fact["value"]["nix_version"])

    def test_unknown_nix_fact_has_no_observed_scope(self):
        inventory = collect_inventory(runner=lambda *a, **k: _ok(), root=self.root, workspace=self.root)
        fact = inventory["inventory"]["facts"]["nix"]
        self.assertEqual(fact["status"], "unknown")
        self.assertNotIn("scope", fact)

    def test_deterministic_json_and_inventory_integration(self):
        self._make_nix_bin("/usr/local/bin/nix")
        f1 = collect_nix_capability(runner=lambda *a, **k: _ok("nix (Nix) 2.24.9\n"), root=self.root)
        f2 = collect_nix_capability(runner=lambda *a, **k: _ok("nix (Nix) 2.24.9\n"), root=self.root)
        self.assertEqual(json.dumps(f1, sort_keys=True), json.dumps(f2, sort_keys=True))

        with patch("egrit_preflight.inventory.check_network_hosts"):
            inv = collect_inventory(runner=lambda *a, **k: _ok("nix (Nix) 2.24.9\n"), root=self.root, workspace=self.root)
        self.assertIn("nix", inv["inventory"]["facts"])


if __name__ == "__main__":
    unittest.main()
