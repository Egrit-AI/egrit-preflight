"""Synthetic Docker metadata checks in doctor; no daemon is contacted."""

import json
import unittest
from unittest.mock import patch

from egrit_preflight import doctor, host
from egrit_preflight.runner import CmdResult


BASE = {"ServerVersion": "27.0.1", "Architecture": "aarch64",
        "OSType": "linux", "OperatingSystem": "Synthetic Linux"}
ENVIRONMENT = {"sudo_may_work": False, "jetson_linux": None,
               "gpu_device_nodes_openable": [], "docker_socket_present": False}


def run_with(info, *, socket_present=False, docker_host="", returncode=0, stderr="",
             truncated=False, timed_out=False, not_found=False, raw=None):
    def runner(argv, _timeout):
        if argv[:2] == ["docker", "--version"]:
            return CmdResult(argv, 0, "Docker version 27.0.1, build fictional")
        if argv[:2] == ["docker", "info"]:
            return CmdResult(argv, returncode, json.dumps(info) if raw is None else raw,
                             stderr=stderr, truncated=truncated,
                             timed_out=timed_out, not_found=not_found)
        raise AssertionError("unexpected command")
    with patch.object(doctor, "environment", return_value=dict(ENVIRONMENT, docker_socket_present=socket_present)), \
            patch.object(doctor.hostmod, "binfmt_status", return_value="absent"), \
            patch.dict(doctor.os.environ, {"DOCKER_HOST": docker_host}, clear=True):
        return doctor.run_doctor(runner, "Linux", "aarch64", local_only=True)


class DoctorDaemonMetadata(unittest.TestCase):
    def test_invalid_metadata_never_claims_a_reachable_arm64_daemon(self):
        cases = [{}]
        for field in ("ServerVersion", "Architecture", "OSType", "OperatingSystem"):
            cases.extend(dict(BASE, **{field: invalid}) for invalid in
                         (None, 27, [], {}, "", " \t", "incomplete\nfield"))
        for info in cases:
            with self.subTest(info=info):
                result = run_with(info)
                checks = {c["id"]: c["outcome"] for c in result["checks"]}
                self.assertEqual(checks["docker.daemon"], "UNKNOWN")
                self.assertEqual(checks["arm64.execution"], "UNKNOWN")
                self.assertNotIn("smoke", result["usable_here"]["available"])
                self.assertIsNone(result["docker"]["daemon_version"])

    def test_well_formed_native_legacy_and_non_linux_are_preserved(self):
        variants = [BASE, {k: v for k, v in BASE.items() if k not in ("OSType", "OperatingSystem")},
                    dict(BASE, OSType="windows")]
        for info in variants:
            with self.subTest(info=info):
                self.assertEqual(host.parse_docker_info(json.dumps(info)), info)
                result = run_with(info)
                checks = {c["id"]: c["outcome"] for c in result["checks"]}
                self.assertEqual(checks["docker.daemon"], "PASS")
                self.assertEqual(checks["arm64.execution"], "UNKNOWN" if info.get("OSType") == "windows" else "PASS")

    def test_complete_capture_and_valid_metadata_are_independent_gates(self):
        for info, truncated, invoked in ((BASE, True, False),
                                         (dict(BASE, Architecture=42), True, False),
                                         (dict(BASE, Architecture=42), False, True)):
            with self.subTest(info=info, truncated=truncated):
                with patch.object(host, "parse_docker_info", wraps=host.parse_docker_info) as parser:
                    result = run_with(info, truncated=truncated)
                self.assertEqual(parser.called, invoked)
                checks = {c["id"]: c for c in result["checks"]}
                for key in ("docker.daemon", "arm64.execution"):
                    self.assertEqual(checks[key]["outcome"], "UNKNOWN")
                self.assertTrue(checks["docker.daemon"]["command"]["output_omitted"])
                self.assertNotIn("smoke", result["usable_here"]["available"])

    def test_configured_endpoints_keep_inconclusive_metadata_unknown(self):
        endpoints = ({"socket_present": True}, {"docker_host": "unix:///synthetic/docker.sock"})
        # Bound but inconclusive captures retain a privacy-filtered command record.
        # Malformed typed receipts and contradictory absence with stdout are not receipts.
        incomplete = ((dict(BASE, Architecture=None), {}, True),
                      (BASE, {"truncated": True, "stderr": "permission denied"}, True),
                      (BASE, {"timed_out": True, "returncode": 124}, True),
                      (BASE, {"not_found": True, "returncode": 127, "raw": ""}, True),
                      (BASE, {"not_found": True, "returncode": 127}, False),
                      (BASE, {"returncode": False}, False),
                      (BASE, {"returncode": 0.0}, False))
        for endpoint in endpoints:
            for info, flags, retain_command in incomplete:
                with self.subTest(endpoint=endpoint, flags=flags, info=info):
                    result = run_with(info, **endpoint, **flags)
                    checks = {c["id"]: c for c in result["checks"]}
                    daemon = checks["docker.daemon"]
                    self.assertEqual(daemon["outcome"], "UNKNOWN")
                    self.assertNotIn("remediation", daemon)
                    if retain_command:
                        self.assertTrue(daemon["command"]["output_omitted"])
                        self.assertNotIn("stdout", daemon["command"])
                        self.assertNotIn("stderr", daemon["command"])
                    else:
                        self.assertNotIn("command", daemon)
                    self.assertNotIn("not reachable", daemon["summary"])
                    self.assertNotIn("no output", daemon.get("detail", ""))
                    self.assertEqual(checks["arm64.execution"]["outcome"], "UNKNOWN")
                    self.assertNotIn("smoke", result["usable_here"]["available"])
                    self.assertIsNone(result["docker"]["daemon_version"])

    def test_configured_endpoints_keep_complete_success_and_failure_distinct(self):
        for endpoint in ({"socket_present": True}, {"docker_host": "unix:///synthetic/docker.sock"}):
            for returncode, stderr, outcome, summary in (
                    (0, "", "PASS", "reachable."),
                    (1, "Cannot connect", "FAIL", "is not reachable"),
                    (1, "permission denied", "FAIL", "permission denied")):
                with self.subTest(endpoint=endpoint, returncode=returncode, stderr=stderr):
                    result = run_with(BASE, **endpoint, returncode=returncode, stderr=stderr)
                    checks = {c["id"]: c for c in result["checks"]}
                    daemon = checks["docker.daemon"]
                    self.assertEqual(daemon["outcome"], outcome)
                    self.assertIn(summary, daemon["summary"])
                    self.assertTrue(daemon["command"]["output_omitted"])
                    self.assertEqual(checks["arm64.execution"]["outcome"],
                                     "PASS" if outcome == "PASS" else "UNKNOWN")

    def test_duplicate_identity_keys_are_not_daemon_evidence(self):
        contradictory = (
            '{"ServerVersion":"27.0.1","Architecture":"x86_64","Architecture":"aarch64","OSType":"linux"}',
            '{"ServerVersion":"27.0.1","Architecture":"aarch64","OSType":"windows","OSType":"linux"}',
        )
        for raw in contradictory:
            for endpoint in ({}, {"socket_present": True}, {"docker_host": "unix:///synthetic/docker.sock"}):
                with self.subTest(raw=raw, endpoint=endpoint):
                    result = run_with(None, raw=raw, **endpoint)
                    checks = {c["id"]: c for c in result["checks"]}
                    self.assertEqual((checks["docker.daemon"]["outcome"], checks["arm64.execution"]["outcome"]),
                                     ("UNKNOWN", "UNKNOWN"))
                    self.assertIsNone(host.parse_docker_info(raw))
                    self.assertTrue(checks["docker.daemon"]["command"]["output_omitted"])
                    self.assertNotIn("remediation", checks["docker.daemon"])
                    self.assertNotIn("smoke", result["usable_here"]["available"])
                    self.assertIsNone(result["docker"]["daemon_version"])

    def test_unique_nested_metadata_still_parses_and_establishes_success(self):
        info = dict(BASE, Plugins={"Volume": ["local"], "Network": ["bridge"]})
        self.assertEqual(host.parse_docker_info(json.dumps(info)), info)
        result = run_with(info, socket_present=True)
        checks = {c["id"]: c for c in result["checks"]}
        self.assertEqual(checks["docker.daemon"]["outcome"], "PASS")
        self.assertEqual(checks["arm64.execution"]["outcome"], "PASS")
        self.assertIn("smoke", result["usable_here"]["available"])
