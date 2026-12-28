import io
import json
import unittest
from dataclasses import replace
from unittest.mock import patch

from egrit_preflight import cli
from egrit_preflight.readiness import inspect_readiness
from tests.fakes import FakeRunner, ok, bad


class ReadinessTests(unittest.TestCase):
    def test_configured_still_requires_hardware(self):
        runner = FakeRunner([(("nvidia-ctk",), ok("NVIDIA Container Toolkit CLI version 1.18")),
                             (("docker", "info"), ok('{"nvidia": {"path": "nvidia-container-runtime"}}'))])
        result = inspect_readiness(runner)
        self.assertEqual([c["outcome"] for c in result["checks"]], ["PASS", "PASS", "REQUIRES_HARDWARE"])
        self.assertFalse(result["hardware_verified"])
        self.assertEqual(result["checks"][1]["evidence"], "declared")
        self.assertEqual(runner.calls, [["nvidia-ctk", "--version"],
                                       ["docker", "info", "--format", "{{json .Runtimes}}"]])

    def test_missing_malformed_and_cdi_remain_unknown(self):
        for response in (bad(), ok("null"), ok('{"runc": {}}'), ok('{"nvidia": true}')):
            result = inspect_readiness(FakeRunner([(("docker",), response)]))
            self.assertEqual([c["outcome"] for c in result["checks"]], ["UNKNOWN", "UNKNOWN", "REQUIRES_HARDWARE"])
            self.assertEqual(result["checks"][0]["evidence"], "none")

    def test_local_cdi_fallback_requires_a_complete_listing_of_the_probe_device(self):
        from egrit_preflight.runner import CmdResult

        cases = ((ok("nvidia.com/gpu=0\nnvidia.com/gpu=all\n"), True),
                 (ok("nvidia.com/gpu=01\n"), False), (ok(""), False),
                 (bad(stdout="nvidia.com/gpu=0"), False),
                 (CmdResult([], 0, "nvidia.com/gpu=0", timed_out=True), False),
                 (CmdResult([], 0, "nvidia.com/gpu=0", truncated=True), False))
        for listing, declared in cases:
            with self.subTest(listing=listing):
                def runner(argv, timeout):
                    self.assertEqual(timeout, 5)
                    result = {("nvidia-ctk", "--version"): ok("1.18"),
                              ("docker", "info", "--format", "{{json .Runtimes}}"): ok('{"runc": {}}'),
                              ("nvidia-ctk", "cdi", "list"): listing}[tuple(argv)]
                    return replace(result, argv=list(argv))

                record = inspect_readiness(runner)
                checks = {c["id"]: c for c in record["checks"]}
                self.assertEqual(checks["nvidia.cdi"]["outcome"], "PASS" if declared else "UNKNOWN")
                self.assertEqual(checks["nvidia.cdi"]["evidence"], "declared" if declared else "none")
                self.assertEqual(checks["nvidia.runtime"]["outcome"], "UNKNOWN")
                self.assertEqual(checks["nvidia.gpu"]["outcome"], "REQUIRES_HARDWARE")
                self.assertFalse(record["hardware_verified"])

    def test_cli_json_and_strict(self):
        device = {"software": {"jetpack": "6.2", "jetson_linux": "36.4.3"}}
        with patch.object(cli, "inspect_device", return_value=device):
            out = io.StringIO()
            self.assertEqual(cli.main(["device", "--container-readiness", "--json", "--strict"],
                                      out=out, runner=FakeRunner([])), 3)
            record = json.loads(out.getvalue())
            self.assertFalse(record["container_readiness"]["hardware_verified"])

    def test_strict_success_does_not_verify_hardware(self):
        runner = FakeRunner([(("nvidia-ctk",), ok("NVIDIA Container Toolkit CLI version 1.18")),
                             (("docker", "info"), ok('{"nvidia": {"path": "nvidia-container-runtime"}}'))])
        device = {"software": {"jetpack": "6.2", "jetson_linux": "36.4.3"}}
        out = io.StringIO()
        with patch.object(cli, "inspect_device", return_value=device):
            self.assertEqual(cli.main(["device", "--container-readiness", "--json", "--strict"],
                                      out=out, runner=runner), 0)
        readiness = json.loads(out.getvalue())["container_readiness"]
        self.assertFalse(readiness["hardware_verified"])
        self.assertIn("REQUIRES_HARDWARE", [check["outcome"] for check in readiness["checks"]])


class NoDaemonReadiness(unittest.TestCase):
    def test_no_daemon_is_named_rather_than_described(self):
        from egrit_preflight.readiness import inspect_readiness
        from egrit_preflight.runner import CmdResult
        from tests.fakes import FakeRunner, bad
        cases = ((bad("Cannot connect to the Docker daemon"), "no daemon reachable"),
                 (bad("permission denied while trying to connect"), "permission denied"),
                 (CmdResult([], 127, "", "not found", not_found=True), "No Docker CLI here"))
        for answer, expected in cases:
            result = inspect_readiness(FakeRunner([(("docker", "info"), answer)]))
            check = next(c for c in result["checks"] if c["id"] == "nvidia.runtime")
            self.assertEqual(check["outcome"], "UNKNOWN")
            self.assertIn(expected, check["summary"])
