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


def run_with(info, *, truncated=False):
    def runner(argv, _timeout):
        if argv[:2] == ["docker", "--version"]:
            return CmdResult(argv, 0, "Docker version 27.0.1, build fictional")
        if argv[:2] == ["docker", "info"]:
            return CmdResult(argv, 0, json.dumps(info), truncated=truncated)
        raise AssertionError("unexpected command")
    with patch.object(doctor, "environment", return_value=ENVIRONMENT), \
            patch.object(doctor.hostmod, "binfmt_status", return_value="absent"), \
            patch.dict(doctor.os.environ, {"DOCKER_HOST": ""}, clear=True):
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
