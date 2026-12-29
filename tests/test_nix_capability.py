"""CPU-only unit tests for read-only Nix and NixOS capability discovery (#197)."""

import hashlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from egrit_preflight import cli, safe, update
from egrit_preflight.inventory import collect_inventory
from egrit_preflight.evidence_validation import validate_evidence
from egrit_preflight.nix import _detect_nixos, collect_nix_capability, inspect_flake_lock, inspect_closure_paths
from egrit_preflight.smoke import _os_release_has_id
from tests.fakes import FakeRunner
from tests.test_capture import Session
from tests.test_update import OLD, NEW, inventory as update_inventory, outcomes


def _ok(stdout="", stderr="", returncode=0, argv=()):
    return SimpleNamespace(argv=list(argv), returncode=returncode, stdout=stdout, stderr=stderr, timed_out=False, truncated=False, not_found=False)


def _timeout(argv=()):
    return SimpleNamespace(argv=list(argv), returncode=-1, stdout="", stderr="", timed_out=True, truncated=False, not_found=False)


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

    def test_alternate_root_rejects_foreign_nix_presence_receipts(self):
        with tempfile.TemporaryDirectory() as outside:
            foreign = Path(outside)
            binary = foreign / "nix"
            binary.touch(mode=0o755)
            store = foreign / "store"
            store.mkdir()
            marker = foreign / "NIXOS"
            marker.touch()
            (foreign / "current-system").symlink_to("/nix/var/nix/profiles/system-42-link")
            for name, target in (("usr/local/bin/nix", binary), ("nix/store", store), ("etc/NIXOS", marker),
                                 ("run", foreign)):
                path = self.root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.symlink_to(target)
            (self.root / "etc/os-release").write_text("ID=ubuntu\n")

            def forbidden(*args, **kwargs):
                self.fail("alternate-root discovery must not execute Nix")

            value = collect_nix_capability(runner=forbidden, root=self.root)["value"]
            for name, expected in (("nix_installed", None), ("nix_binary", None), ("nix_store_state", "error"),
                                   ("nix_version_state", "error")):
                with self.subTest(name=name):
                    self.assertEqual(value[name], expected)
            nixos = value["nixos"]
            for name, expected in (("etc_nixos_marker", None), ("active_system_state", "error"),
                                   ("referenced_system_generation", None), ("active_system_path", None)):
                with self.subTest(name=name):
                    self.assertEqual(nixos[name], expected)

    def test_alternate_root_retains_contained_nix_metadata(self):
        self._make_nix_bin("/bin/real-nix")
        binary = self.root / "usr/local/bin/nix"
        binary.parent.mkdir(parents=True)
        binary.symlink_to(self.root / "bin/real-nix")
        (self.root / "contents/store").mkdir(parents=True)
        (self.root / "nix").mkdir()
        (self.root / "nix/store").symlink_to("../contents/store")
        (self.root / "etc").mkdir()
        (self.root / "etc/os-release").write_text("ID=nixos\n")
        (self.root / "contents/marker").touch()
        (self.root / "etc/NIXOS").symlink_to("../contents/marker")
        (self.root / "run").symlink_to("contents")
        (self.root / "contents/current-system").symlink_to("/nix/var/nix/profiles/system-42-link")
        value = collect_nix_capability(root=self.root)["value"]
        self.assertIs(value["nix_installed"], True)
        self.assertEqual(value["nix_binary"], "/usr/local/bin/nix")
        self.assertEqual(value["nix_store_state"], "observed")
        self.assertIs(value["nixos"]["etc_nixos_marker"], True)
        self.assertEqual(value["nixos"]["referenced_system_generation"], 42)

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

        fact = self._collect_on_mock_host(lambda argv, **k: _ok("nix (Nix) 2.24.9\n", argv=argv))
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

    def test_direct_system_link_identity_does_not_claim_a_live_target(self):
        link = self.root / "run/current-system"
        link.parent.mkdir()
        target = "/nix/store/" + "0" * 32 + "-private-system"
        link.symlink_to(target)
        fact = collect_nix_capability(root=self.root)
        record = fact["value"]["nixos"]
        self.assertEqual(record["referenced_system_store_path_sha256"], hashlib.sha256(target.encode()).hexdigest())
        self.assertIsNone(record["referenced_system_generation"])
        self.assertIsNone(record["detected"])
        self.assertNotIn("private", json.dumps(fact))
        link.unlink()
        link.symlink_to(target + "/bin/nix")
        record = collect_nix_capability(root=self.root)["value"]["nixos"]
        self.assertIsNone(record["referenced_system_store_path_sha256"])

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

    def test_nixos_id_and_cpu_smoke_share_complete_non_shell_receipt_grammar(self):
        config = self.root / "etc/os-release"
        config.parent.mkdir()
        vendor = self.root / "usr/lib/os-release"
        vendor.parent.mkdir(parents=True)
        vendor.write_text("ID=nixos\n")
        cases = (
            ("bare", b"ID=nixos", True, "observed"),
            ("lf", b"ID=nixos\n", True, "observed"),
            ("quoted", b'ID="nixos"\r\n', True, "observed"),
            ("single_quote", b"ID='debian'\n", False, "missing"),
            ("non_nixos", b"ID=ubuntu\n", False, "missing"),
            ("leading_spaces", b"  ID=nixos\n", True, "observed"),
            ("comment", b"# ID=nixos\nID=ubuntu\n", False, "missing"),
            ("display", b'PRETTY_NAME="ID=nixos"\nID=ubuntu\n', False, "missing"),
            ("duplicate", b"ID=nixos\nID=ubuntu\n", None, "ambiguous"),
            ("duplicate_padded", b"ID=nixos\n  ID=ubuntu\n", None, "ambiguous"),
            ("duplicate_bad_delimiter", b"ID=nixos\nID =ubuntu\n", None, "ambiguous"),
            ("duplicate_same", b"ID=nixos\nID=nixos\n", None, "ambiguous"),
            ("form_feed", b"PRETTY_NAME=foo\fID=nixos\n", None, "unknown"),
            ("vertical_tab", b"PRETTY_NAME=foo\vID=nixos\n", None, "unknown"),
            ("unicode_separator", "PRETTY_NAME=foo\u2028ID=nixos\n".encode(), None, "unknown"),
            ("bare_cr", b"ID=nixos\r", None, "unknown"),
            ("embedded_cr", b"NAME=foo\rID=nixos\n", None, "unknown"),
            ("multiline_quote", b'PRETTY_NAME="foo\nID=nixos\n"\n', None, "unknown"),
            ("continued_assignment", b"PRETTY_NAME=foo\\\nID=nixos\n", None, "unknown"),
            ("unterminated_metadata", b'ID=nixos\nNAME="foo\n', None, "unknown"),
            ("invalid_utf8", b"ID=nixos\nNAME=\xff\n", None, "unknown"),
            ("nul", b"ID=nixos\nNAME=\0\n", None, "unknown"),
            ("after_equal_padding", b"ID= nixos\n", None, "unknown"),
            ("empty", b"ID=\n", None, "unknown"),
            ("not_id", b"VERSION_ID=nixos\n", None, "unknown"),
            ('bare_word', b'ID=nixos\nnot_assignment\n', None, 'unknown'),
            ('unquoted_words', b'ID=nixos\nNAME=two words\n', None, 'unknown'),
            ('shell_separator', b'ID=nixos\nNAME=ordinary; echo irrelevant\n', None, 'unknown'),
            ('command_substitution', b'ID=nixos\nNAME=$(echo irrelevant)\n', None, 'unknown'),
            ('export_competing_id', b'ID=nixos\nexport ID=debian\n', None, 'unknown'),
            ('double_expansion', b'ID=nixos\nNAME="ordinary $UNRELATED"\n', None, 'unknown'),
            ('bare_expansion', b'ID=nixos\nNAME=$UNRELATED\n', None, 'unknown'),
            ('concatenated_values', b'ID=nixos\nNAME="one"two\n', None, 'unknown'),
            ('quoted_semicolon', b'ID=nixos\nNAME="literal; quoted"\n', True, 'observed'),
            ('single_literal', b"ID=nixos\nNAME='literal $UNRELATED; text'\n", True, 'observed'),
            ('escaped_double', b'ID=nixos\nNAME="literal \\$UNRELATED; text"\n', True, 'observed'),
            ('escaped_space', b'ID=nixos\nNAME=literal\\ space\n', True, 'observed'),
            ('escaped_semicolon', b'ID=nixos\nNAME=literal\\;text\n', True, 'observed'),
            ('escaped_trailing_space', b'ID=nixos\nNAME=literal\\ \n', True, 'observed'),
            ('escaped_trailing_with_padding', b'ID=nixos\nNAME=literal\\  \n', True, 'observed'),
            ('escaped_id_space', b'ID=nixos\\ \n', None, 'unknown'),
            ('empty_metadata', b'ID=nixos\nNAME=\nBUILD_ID=""\n', True, 'observed'),
            ('ordinary_url', b'ID=nixos\nHOME_URL="https://example.invalid/foo?a=b"\n', True, 'observed'),
        )
        for label, raw, expected, state in cases:
            with self.subTest(label=label):
                config.write_bytes(raw)
                result, source = _detect_nixos(self.root)
                self.assertEqual(source, "/etc/os-release")
                self.assertIs(result["detected"], expected)
                self.assertEqual(result["state"], state)
                self.assertIs(result["os_release_nixos"], expected)
                self.assertIs(result["etc_nixos_marker"], False)
                self.assertEqual(result["active_system_state"], "missing")
                try:
                    text = raw.decode("utf-8")
                except UnicodeDecodeError:
                    continue
                self.assertEqual(_os_release_has_id(text, None), expected is not None)
        config.unlink()
        result, source = _detect_nixos(self.root)
        self.assertEqual(source, "/usr/lib/os-release")
        self.assertIs(result["detected"], True)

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

    def test_container_scope_cgroup_receipt_stays_inside_inspected_root(self):
        for case, corroborating in (
            ("ordinary", True),
            ("contained-relative", True),
            ("contained-absolute", True),
            ("contained-parent", True),
            ("escaping-absolute", False),
            ("escaping-relative", False),
            ("escaping-parent", False),
            ("escaping-missing", False),
            ("missing", False),
            ("not-container", False),
            ("malformed", False),
        ):
            for marked in (False, True):
                with self.subTest(case=case, marked=marked), tempfile.TemporaryDirectory() as directory:
                    base = Path(directory)
                    root = base / "inspected"
                    cgroup = root / "proc/1/cgroup"
                    cgroup.parent.mkdir(parents=True)
                    local_dir = root / "local"
                    local_dir.mkdir()
                    inside = local_dir / "cgroup"
                    raw = "0::/docker/fictional-container\n"
                    inside.write_text(raw)
                    outside_dir = base / "sibling"
                    outside_dir.mkdir()
                    external = outside_dir / "cgroup"
                    external.write_text(raw)
                    release = root / "etc/os-release"
                    release.parent.mkdir()
                    release.write_text("ID=nixos\n")
                    (root / "nix/store").mkdir(parents=True)
                    if marked:
                        (root / ".dockerenv").touch()
                    if case == "ordinary":
                        cgroup.write_text(raw)
                    elif case == "contained-relative":
                        cgroup.symlink_to("../../local/cgroup")
                    elif case == "contained-absolute":
                        cgroup.symlink_to(inside)
                    elif case == "contained-parent":
                        cgroup.parent.rmdir()
                        cgroup.parent.symlink_to(local_dir, target_is_directory=True)
                    elif case == "escaping-absolute":
                        cgroup.symlink_to(external)
                    elif case == "escaping-relative":
                        cgroup.symlink_to("../../../sibling/cgroup")
                    elif case == "escaping-parent":
                        cgroup.parent.rmdir()
                        cgroup.parent.symlink_to(outside_dir, target_is_directory=True)
                    elif case == "escaping-missing":
                        cgroup.symlink_to(outside_dir / "missing")
                    elif case == "not-container":
                        cgroup.write_text("0::/init.scope\n")
                    elif case == "malformed":
                        cgroup.write_text("malformed /docker/fictional-container\n")
                    with patch.object(safe, "read_small_file", wraps=safe.read_small_file) as reader:
                        result = collect_nix_capability(runner=FakeRunner([]), root=root)
                        inventory = collect_inventory(FakeRunner([]), root, workspace=root,
                                                      context_hooks={"path_env": "/nonexistent",
                                                                     "opener": lambda _: self.fail("unexpected device open"),
                                                                     "connect": lambda _: self.fail("unexpected socket")})
                    refused_source = case.startswith("escaping-")
                    board_admitted = not (marked or corroborating or refused_source)
                    # Carry the actual produced scope/container/context through
                    # the native saved-inventory consumer with independent
                    # positive *synthetic* staging/rollback/cache/base receipts.
                    saved = json.loads(update_inventory())
                    saved["inventory"]["context"] = inventory["inventory"]["context"]
                    saved["inventory"]["facts"]["container"] = inventory["inventory"]["facts"]["container"]
                    saved["inventory"]["facts"]["nix"]["value"]["scope"] = inventory["inventory"]["facts"]["nix"]["value"]["scope"]
                    saved["update_clients"] = inventory["update_clients"]
                    saved_raw = json.dumps(saved).encode("utf-8")
                    self.assertEqual(update.parse_inventory(saved_raw, "fixture") is not update.NOT_HOST,
                                     board_admitted)
                    self.assertIs(update.parse_update_clients(saved_raw, "fixture")[1], board_admitted)
                    assessment = update.assess(OLD, NEW, saved_raw)
                    assessed = outcomes(assessment)
                    for check in ("staging_space", "rollback", "cache_keys", "base"):
                        self.assertEqual(assessed["update." + check], "PASS" if board_admitted else "UNKNOWN")
                    self.assertEqual(assessed["update.candidate_closure"], "PASS")
                    self.assertFalse(assessment["hardware_verified"])
                    expected_scope = "container" if marked and corroborating else (
                        "ambiguous" if marked or corroborating or refused_source else "unestablished")
                    expected_state = {"container": "observed", "ambiguous": "ambiguous",
                                      "unestablished": "unknown"}[expected_scope]
                    expected = {"scope": expected_scope, "state": expected_state,
                                "markers": ["/.dockerenv"] if marked else []}
                    if refused_source:
                        expected["cgroup_state"] = "outside_root"
                    self.assertEqual(result["value"]["scope"], expected)
                    self.assertEqual(inventory["inventory"]["facts"]["nix"]["value"]["scope"], expected)
                    self.assertEqual(result["value"]["nix_store_state"], "observed")
                    self.assertIs(result["value"]["nixos"]["detected"], True)
                    self.assertEqual(result["status"], "observed")
                    self.assertFalse(any(Path(call.args[0]).resolve() in (external, outside_dir / "missing")
                                         for call in reader.call_args_list))

    def test_timeout_and_malformed_version(self):
        self._make_nix_bin("/usr/local/bin/nix")
        fact_to = self._collect_on_mock_host(lambda argv, **k: _timeout(argv))
        self.assertEqual(fact_to["status"], "unknown")
        self.assertEqual(fact_to["value"]["state"], "timeout")
        self.assertEqual(fact_to["value"]["nix_version_state"], "timeout")

        fact_bad = self._collect_on_mock_host(lambda argv, **k: _ok("garbage output\n", argv=argv))
        self.assertEqual(fact_bad["value"]["nix_version"], None)
        self.assertEqual(fact_bad["value"]["nix_version_state"], "error")

    def test_version_observation_requires_complete_typed_receipt(self):
        self._make_nix_bin()
        base = dict(returncode=0, stdout="nix (Nix) 2.24.9\n", stderr="",
                    timed_out=False, truncated=False, not_found=False)
        for change in ({}, {"returncode": False}, {"returncode": 0.0},
                       {"not_found": True}, {"not_found": None}, {"not_found": 0},
                       {"timed_out": None}, {"timed_out": 0},
                       {"truncated": None}, {"truncated": 0},
                       {"stdout": b"nix (Nix) 2.24.9"}, {"stdout": None},
                       {"stderr": b"bad"}, {"stderr": None}):
            with self.subTest(change=change):
                def runner(argv, **kwargs):
                    return SimpleNamespace(**{"argv": list(argv), **base, **change})
                fact = self._collect_on_mock_host(runner)
                value = fact["value"]
                self.assertTrue(value["nix_installed"])
                self.assertEqual(value["nix_version"], None if change else "2.24.9")
                self.assertEqual(value["nix_version_state"], "error" if change else "observed")

    def test_version_receipt_requires_exact_immutable_offline_query(self):
        self._make_nix_bin()
        for variant in ("empty", "wrong_binary", "wrong_flag", "mutation", "nontext",
                        "unrelated_timeout", "unrelated_denied", "list", "tuple"):
            with self.subTest(variant=variant):
                def runner(argv, timeout, *, env):
                    receipt = _ok("nix (Nix) 2.24.9\n", argv=argv)
                    if variant == "empty":
                        receipt.argv = []
                    elif variant == "wrong_binary":
                        receipt.argv[0] = "/other/bin/nix"
                    elif variant == "wrong_flag":
                        receipt.argv[1] = "--other"
                    elif variant == "mutation":
                        argv[-1] = "--other"
                        receipt.argv = argv
                    elif variant == "nontext":
                        receipt.argv[-1] = None
                    elif variant == "unrelated_timeout":
                        receipt = _timeout(["unrelated"])
                    elif variant == "unrelated_denied":
                        receipt = _ok(stderr="permission denied: site-private", returncode=1,
                                      argv=["unrelated"])
                    elif variant == "tuple":
                        receipt.argv = tuple(argv)
                    return receipt
                fact = self._collect_on_mock_host(runner)
                value = fact["value"]
                # Binary still exists; an unrelated receipt cannot establish its version or status.
                self.assertTrue(value["nix_installed"])
                valid = variant in ("list", "tuple")
                self.assertEqual(value["nix_version"], "2.24.9" if valid else None)
                self.assertEqual(value["nix_version_state"], "observed" if valid else "error")
                self.assertNotIn("site-private", json.dumps(fact))

    def test_multiline_version_output_does_not_establish_a_version(self):
        self._make_nix_bin()
        for extra in ("nix (Nix) 2.25.0", "site-private diagnostic"):
            with self.subTest(extra=extra):
                fact = self._collect_on_mock_host(
                    lambda argv, **kwargs: _ok(f"nix (Nix) 2.24.9\n{extra}\n", argv=argv))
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

        for runner, state in ((failed, "error"), (lambda argv, **k: _ok(stderr="permission denied: site-private",
                                                                      returncode=1, argv=argv), "denied")):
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
            return _ok("nix (Nix) 2.24.9\n", argv=argv)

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

    def test_supplied_closure_reports_static_presence_and_missing_without_paths(self):
        first = "/nix/store/" + "0" * 32 + "-private-workload"
        second = "/nix/store/" + "1" * 32 + "-private-runtime"
        manifest = self.root / "private-list.txt"
        payload = (second + "\n" + first + "\n").encode()
        manifest.write_bytes(payload)
        local = self.root / first.lstrip("/")
        local.mkdir(parents=True)
        with patch("egrit_preflight.nix.run", side_effect=AssertionError("ran Nix")):
            result = inspect_closure_paths(manifest, self.root)
        self.assertEqual(result["state"], "incomplete")
        self.assertEqual(result["sha256"], hashlib.sha256(payload).hexdigest())
        self.assertEqual(result["entries"], [
            {"path_sha256": hashlib.sha256(path.encode()).hexdigest(), "state": state}
            for path, state in ((first, "present"), (second, "missing"))
        ])
        self.assertIsNone(result["closure_complete"])
        self.assertFalse(result["byte_identity_verified"])
        self.assertFalse(result["execution_verified"])
        self.assertNotIn("private", json.dumps(result))
        self.assertEqual(result, inspect_closure_paths(manifest, self.root))

        (self.root / second.lstrip("/")).touch()
        all_present = inspect_closure_paths(manifest, self.root)
        self.assertEqual(all_present["state"], "observed")
        self.assertTrue(all(row["state"] == "present" for row in all_present["entries"]))
        self.assertIsNone(all_present["closure_complete"])
        self.assertFalse(all_present["byte_identity_verified"])

    def test_closure_rejects_malformed_lists_before_store_lookups(self):
        path = "/nix/store/" + "0" * 32 + "-private"
        manifest = self.root / "closure.txt"
        for payload in (b"", b"not-a-store-path", (path + "/bin/exe").encode(),
                        (path + "\n" + path).encode(), (path + "\n\n").encode(),
                        (path + "\r").encode(), b"\xff", b"x" * (1024 * 1024 + 1),
                        ("\n".join("/nix/store/" + "0" * 32 + "-path" + str(i)
                                    for i in range(1025))).encode()):
            with self.subTest(payload=payload[:70]), patch("egrit_preflight.nix._open_nix_directory",
                                                           side_effect=AssertionError("opened Nix directory")):
                manifest.write_bytes(payload)
                result = inspect_closure_paths(manifest, self.root)
                self.assertEqual(result["state"], "error")
                self.assertEqual(result["entries"], [])
                self.assertNotIn("private", json.dumps(result))
        self.assertEqual(inspect_closure_paths(self.root / "missing", self.root)["state"], "missing")
        self.assertEqual(inspect_closure_paths(self.root, self.root)["state"], "error")
        for invalid in ("-", "https://example.invalid/closure", "//example.invalid/closure", ""):
            with patch("egrit_preflight.safe.read_small_file", side_effect=AssertionError("read non-local input")):
                self.assertEqual(inspect_closure_paths(invalid, self.root)["state"], "error")
                self.assertEqual(inspect_flake_lock(invalid)["state"], "error")

    def test_closure_unknown_for_unreadable_or_redirected_entries(self):
        store_path = "/nix/store/" + "0" * 32 + "-private"
        manifest = self.root / "closure.txt"
        manifest.write_text(store_path + "\n")
        local = self.root / store_path.lstrip("/")
        local.parent.mkdir(parents=True)
        local.symlink_to("/private/possibly-external")
        result = inspect_closure_paths(manifest, self.root)
        self.assertEqual(result["state"], "unknown")
        self.assertEqual(result["entries"][0]["state"], "ambiguous")
        local.unlink()
        original = os.stat
        for error, expected in ((PermissionError, "denied"), (OSError, "error")):
            def lookup(path, *args, **kwargs):
                if path == local.name and kwargs.get("dir_fd") is not None:
                    self.assertIs(kwargs.get("follow_symlinks"), False)
                    raise error("private diagnostic")
                return original(path, *args, **kwargs)
            with self.subTest(expected=expected), patch.object(os, "stat", lookup), \
                    patch.object(os, "supports_dir_fd", os.supports_dir_fd | {lookup}), \
                    patch.object(os, "supports_follow_symlinks", os.supports_follow_symlinks | {lookup}):
                result = inspect_closure_paths(manifest, self.root)
                self.assertEqual(result["state"], "unknown")
                self.assertEqual(result["entries"][0]["state"], expected)
                self.assertNotIn("private", json.dumps(result))
        local.parent.rmdir()
        local.parent.symlink_to("/nix/store")
        result = inspect_closure_paths(manifest, self.root)
        self.assertEqual(result["entries"][0]["state"], "ambiguous")
        self.assertEqual(result["state"], "unknown")

    def test_closure_selected_root_symlink_does_not_establish_presence(self):
        store_path = "/nix/store/" + "0" * 32 + "-private"
        real = self.root / "real"
        (real / store_path.lstrip("/")).mkdir(parents=True)
        alias = self.root / "alias"
        alias.symlink_to(real, target_is_directory=True)
        manifest = self.root / "closure.txt"
        for payload in (store_path + "\n",
                        json.dumps([{"path": store_path, "references": []}])):
            manifest.write_text(payload)
            self.assertEqual(inspect_closure_paths(manifest, real)["state"], "observed")
            with self.subTest(payload=payload):
                result = inspect_closure_paths(manifest, alias)
                self.assertEqual(result["state"], "unknown")
                self.assertEqual(result["entries"][0]["state"], "ambiguous")
                self.assertFalse(result["execution_verified"])
                self.assertFalse(result["byte_identity_verified"])
                self.assertNotIn("private", json.dumps(result))

    def test_closure_without_nofollow_lookup_support_cannot_claim_presence(self):
        store_path = "/nix/store/" + "0" * 32 + "-workload"
        (self.root / store_path.lstrip("/")).mkdir(parents=True)
        manifest = self.root / "closure.txt"
        manifest.write_text(store_path + "\n")
        with patch.object(os, "supports_follow_symlinks", set()), \
                patch("egrit_preflight.nix._store_path_state", side_effect=AssertionError("unsafe lookup")):
            result = inspect_closure_paths(manifest, self.root)
        self.assertEqual(result["state"], "unknown")
        self.assertEqual(result["entries"][0]["state"], "error")
        self.assertFalse(result["execution_verified"])

    def test_operator_inputs_through_device_inventory_cli(self):
        lock = self.root / "private.lock"
        lock.write_text('{"version":7,"root":"root","nodes":{"root":{}}}')
        closure = self.root / "private-paths"
        store_path = "/nix/store/" + "0" * 32 + "-private"
        closure.write_text(store_path + "\n")
        self._make_nix_bin()
        def fixture_inventory(**kwargs):
            record = collect_inventory(root=self.root, **kwargs)
            # Isolate strict status of these two inputs from unrelated CPU-only
            # unknown JetPack/driver facts; do not edit nested Nix observations.
            for fact in record["inventory"]["facts"].values():
                fact["status"] = "observed"
            return record

        def run(*args):
            out, err = io.StringIO(), io.StringIO()
            with patch.object(cli, "collect_inventory", side_effect=fixture_inventory):
                code = cli.main(["device", *args], out=out, err=err, runner=FakeRunner([]))
            return code, out.getvalue(), err.getvalue()

        options = ("--flake-lock", str(lock), "--nix-closure", str(closure))
        for flag in ("--json", "--observe"):
            code, out, err = run(flag, *options)
            self.assertEqual((code, out), (2, ""))
            self.assertIn("inventory" if flag == "--json" else "stands alone", err)

        code, out, err = run("--inventory", "--json", "--strict", *options)
        self.assertEqual((code, err), (3, ""))
        fact = json.loads(out)["inventory"]["facts"]["nix"]
        self.assertEqual(fact["value"]["flake_lock"]["state"], "observed")
        self.assertEqual(fact["value"]["closure"]["state"], "incomplete")
        self.assertNotIn("private", json.dumps(fact))
        (self.root / store_path.lstrip("/")).mkdir(parents=True)
        code, _, err = run("--inventory", "--json", "--strict", *options)
        self.assertEqual((code, err), (0, ""))
        lock.write_text("{broken")
        code, out, err = run("--inventory", "--json", "--strict", *options)
        self.assertEqual((code, err), (3, ""))
        lock_record = json.loads(out)["inventory"]["facts"]["nix"]["value"]["flake_lock"]
        self.assertEqual(lock_record["state"], "error")
        self.assertEqual(lock_record["scope"], "digest-only")

    def test_capture_replays_supplied_inputs_without_copying_contents(self):
        with Session() as session:
            lock = session.work / "private.lock"
            lock.write_text('{"version":7,"root":"root","nodes":{"root":{"hidden":"private-origin"}}}')
            closure = session.work / "private-paths"
            store_path = "/nix/store/" + "0" * 32 + "-private-workload"
            closure.write_text(store_path + "\n")
            (session.root / store_path.lstrip("/")).mkdir(parents=True)
            safe_generation_links = (hasattr(os, "O_DIRECTORY") and hasattr(os, "O_NOFOLLOW")
                                     and os.open in os.supports_dir_fd and os.scandir in os.supports_fd
                                     and os.readlink in os.supports_dir_fd)
            if safe_generation_links:
                profiles = session.root / "nix/var/nix/profiles"
                profiles.mkdir(parents=True)
                (profiles / "system-4-link").symlink_to(store_path)
            args = ("--flake-lock", str(lock), "--nix-closure", str(closure))
            code, pasted, err = session.run("-d", "bundle", "--paste", *args)
            self.assertEqual((code, err), (0, ""))
            (session.work / "paste.txt").write_text(pasted)
            code, _, err = session.run("--restore", "paste.txt", "-d", "restored", *args)
            self.assertEqual(code, 2)
            code, _, err = session.run("--restore", "paste.txt", "-d", "restored")
            self.assertEqual((code, err), (0, ""))
            original = session.work / "bundle/device-inventory.json"
            restored = session.work / "restored/device-inventory.json"
            self.assertEqual(original.read_bytes(), restored.read_bytes())
            for member in (session.work / "bundle").iterdir():
                self.assertEqual(member.read_bytes(), (session.work / "restored" / member.name).read_bytes())
            validation = validate_evidence((session.work / "restored/manifest.json").read_bytes())
            self.assertTrue(validation["valid"], validation)
            fact = json.loads(restored.read_bytes())["inventory"]["facts"]["nix"]
            self.assertEqual(fact["value"]["closure"]["state"], "observed")
            self.assertEqual(fact["value"]["flake_lock"]["sha256"], hashlib.sha256(lock.read_bytes()).hexdigest())
            space = fact["value"]["staging_space"]
            self.assertEqual(space["scope"], "alternate-root-filesystem")
            if hasattr(os, "fstatvfs") and hasattr(os, "O_DIRECTORY") and hasattr(os, "O_NOFOLLOW") and os.open in os.supports_dir_fd:
                self.assertEqual(space["nix"]["state"], "observed")
                self.assertEqual(space["store"]["state"], "observed")
                self.assertGreaterEqual(space["store"]["available_bytes"], 0)
            generations = fact["value"]["retained_system_generations"]
            self.assertEqual(generations["scope"], "alternate-root-profile-links")
            if safe_generation_links:
                self.assertEqual(generations["state"], "observed")
                self.assertEqual(generations["generations"], [
                    {"generation": 4, "state": "observed",
                     "store_path_sha256": hashlib.sha256(store_path.encode("ascii")).hexdigest()}])
            self.assertNotIn("private", json.dumps(fact))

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
