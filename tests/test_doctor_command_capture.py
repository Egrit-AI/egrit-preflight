"""Docker doctor output checks with injected observations and an inert runner."""

import json
import unittest
from unittest.mock import patch

from egrit_preflight import doctor
from egrit_preflight.runner import CmdResult


ENVIRONMENT = {"sudo_may_work": False, "jetson_linux": None,
               "gpu_device_nodes_openable": [], "docker_socket_present": False}
STAGES = {
    ("docker", "--version"): ("docker.cli", "Docker version 27.0.1, build synthetic"),
    ("docker", "info"): ("docker.daemon", json.dumps({
        "ServerVersion": "27.0.1", "Architecture": "aarch64", "OSType": "linux",
        "OperatingSystem": "Synthetic Linux",
    })),
    ("docker", "buildx"): ("docker.buildx", "github.com/docker/buildx v0.18.0 synthetic"),
}


def result_in_stage(stage=None, flags=None, stdout_override=None):
    calls = []

    def runner(argv, _timeout):
        key = tuple(argv[:2])
        calls.append(key)
        _, stdout = STAGES[key]
        if stage == key and stdout_override is not None:
            stdout = stdout_override
        return CmdResult(argv, stdout=stdout, **({"returncode": 0} | (flags or {} if stage == key else {})))

    with patch.object(doctor, "environment", return_value=ENVIRONMENT), \
            patch.object(doctor.hostmod, "binfmt_status", return_value="absent"), \
            patch.dict(doctor.os.environ, {"DOCKER_HOST": ""}, clear=True):
        result = doctor.run_doctor(runner, "Linux", "aarch64")
    return result, calls


class DoctorCommandCapture(unittest.TestCase):
    def test_incomplete_results_do_not_supply_success_receipts(self):
        for stage, (check, _) in STAGES.items():
            for flags in ({"truncated": True}, {"timed_out": True},
                          {"returncode": False}, {"returncode": 0.0}):
                with self.subTest(stage=stage, flags=flags):
                    result, calls = result_in_stage(stage, flags)
                    verdict = next(c for c in result["checks"] if c["id"] == check)
                    self.assertNotEqual(verdict["outcome"], "PASS")
                    if check == "docker.cli":
                        self.assertEqual(calls, [stage])
                    if check == "docker.daemon":
                        self.assertNotIn("smoke", result["usable_here"]["available"])
                        self.assertIsNone(result["docker"]["daemon_version"])

    def test_consistent_captured_commands_keep_distinct_observations(self):
        result, calls = result_in_stage()
        self.assertEqual(calls, list(STAGES))
        outputs = {c["id"]: c["outcome"] for c in result["checks"]}
        self.assertTrue(all(outputs[k] == "PASS" for k, _ in STAGES.values()))
        self.assertIn("smoke", result["usable_here"]["available"])
        self.assertNotIn("gpu-probe", result["usable_here"]["available"])

    def test_zero_exit_with_missing_or_unrecognised_versions_stays_unknown(self):
        for stage in (("docker", "--version"), ("docker", "buildx")):
            for output in ("", " \n\t ", "generic output",
                           "different tool version 27.1.2", "v27.1.2 arbitrary text", "unexpected\nDocker version 27.0.1, build synthetic"):
                with self.subTest(stage=stage, output=output):
                    result, calls = result_in_stage(stage, stdout_override=output)
                    check_id = STAGES[stage][0]
                    verdict = next(c for c in result["checks"] if c["id"] == check_id)
                    self.assertEqual(verdict["outcome"], "UNKNOWN")
                    if check_id == "docker.cli":
                        self.assertIsNone(result["docker"]["cli_version"])
                        self.assertEqual(calls, [stage])
                    else:
                        self.assertIsNone(result["docker"]["buildx_version"])

    def test_shipped_formats_and_documented_version_suffixes_remain_recognised(self):
        for stage, output, key, version in (
                (("docker", "--version"), "Docker version 28.0.1-beta.1, build synthetic", "cli_version", "28.0.1-beta.1"),
                (("docker", "--version"), "Docker version 20.10.24+dfsg1, build synthetic", "cli_version", "20.10.24+dfsg1"),
                (("docker", "buildx"), "github.com/docker/buildx v0.18.0 synthetic", "buildx_version", "0.18.0"),
                (("docker", "buildx"), "v0.18.0", "buildx_version", "0.18.0")):
            with self.subTest(stage=stage, output=output):
                result, _ = result_in_stage(stage, stdout_override=output)
                self.assertEqual(result["docker"][key], version)
