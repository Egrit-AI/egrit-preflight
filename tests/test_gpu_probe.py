import io
import json
import unittest
from egrit_preflight.cli import main
from egrit_preflight.gpu_probe import probe, build_probe_argv, PROBE_CODE
from egrit_preflight.runner import CmdResult
from tests.fakes import FakeRunner, ok, bad, inspect_rule, DIGEST

REF = "example/probe@" + DIGEST
SUCCESS = '{"init":0,"query":0,"device_count":1}'


class ProbeTests(unittest.TestCase):
    def test_no_consent_or_mutable_reference_never_calls_docker(self):
        runner = FakeRunner([])
        self.assertEqual(probe(REF, runner=runner)["outcome"], "FAIL")
        self.assertEqual(probe("example:latest", consent=True, runner=runner)["outcome"], "FAIL")
        self.assertEqual(main(["gpu-probe", "--image", REF], err=io.StringIO(), runner=runner), 2)
        self.assertEqual(runner.calls, [])

    def test_cli_pull_still_requires_consent(self):
        runner, out, err = FakeRunner([]), io.StringIO(), io.StringIO()
        status = main(["gpu-probe", "--image", REF, "--pull", "--json"], out=out, err=err, runner=runner)
        self.assertEqual(status, 2)
        self.assertIn("--yes", err.getvalue())
        self.assertEqual(out.getvalue(), "")
        self.assertEqual(runner.calls, [])

    def test_cli_local_image_failure_does_not_pull_or_run(self):
        for diagnostic, reason in (("No such image", "missing"), ("permission denied", "unreadable")):
            with self.subTest(diagnostic=diagnostic):
                runner = FakeRunner([(("docker", "image", "inspect"), bad(diagnostic))])
                out = io.StringIO()
                status = main(["gpu-probe", "--image", REF, "--yes", "--json"], out=out, runner=runner)
                result = json.loads(out.getvalue())
                self.assertEqual(status, 1)
                self.assertEqual(result["outcome"], "UNKNOWN")
                self.assertIn(reason, result["reason"])
                self.assertFalse(result["command_attempted"])
                self.assertFalse(result["hardware_verified"])
                self.assertEqual([call[:3] for call in runner.calls], [["docker", "image", "inspect"]] * 2)

    def test_cli_explicit_pull_failure_stops_before_probe(self):
        pull_argv = ["docker", "pull", "--platform", "linux/arm64", REF]
        runner = FakeRunner([(tuple(pull_argv), CmdResult([], 124, timed_out=True))])
        out = io.StringIO()
        status = main(["gpu-probe", "--image", REF, "--yes", "--pull", "--json"], out=out, runner=runner)
        result = json.loads(out.getvalue())
        self.assertEqual(status, 1)
        self.assertEqual(result["outcome"], "UNKNOWN")
        self.assertTrue(result["command"]["timed_out"])
        self.assertFalse(result["command_attempted"])
        self.assertFalse(result["hardware_verified"])
        self.assertEqual(runner.calls, [pull_argv])

    def test_cli_cleanup_failure_keeps_diagnostic_without_claiming_hardware(self):
        for json_output in (False, True):
            with self.subTest(json_output=json_output):
                runner = FakeRunner([inspect_rule(), (("docker", "run"), CmdResult([], 124, timed_out=True)),
                                     (("docker", "rm"), bad("permission denied"))])
                out = io.StringIO()
                args = ["gpu-probe", "--image", REF, "--yes"]
                if json_output:
                    args.append("--json")
                self.assertEqual(main(args, out=out, runner=runner), 1)
                run_argv = runner.calls[1]
                remove_argv = runner.calls[2:]
                name = run_argv[run_argv.index("--name") + 1]
                self.assertEqual(remove_argv, [["docker", "rm", "-f", name]] * 2)
                self.assertEqual(run_argv[run_argv.index("--pull") + 1], "never")
                if not json_output:
                    self.assertIn("Cleanup failed; inspect container " + name, out.getvalue())
                else:
                    result = json.loads(out.getvalue())
                    self.assertEqual(result["schema_version"], "gpu-probe/1")
                    self.assertEqual(result["outcome"], "FAIL")
                    self.assertTrue(result["command"]["timed_out"])
                    self.assertFalse(result["cleanup_succeeded"])
                    self.assertEqual(result["container_name"], name)
                    self.assertFalse(result["hardware_verified"])

    def test_sandbox_for_both_routes(self):
        for access in ("nvidia", "cdi"):
            argv = build_probe_argv(REF, "test", access, ["/data"])
            self.assertIn("--read-only", argv)
            self.assertIn("--cap-drop", argv)
            self.assertIn("NVIDIA_DRIVER_CAPABILITIES=compute,utility", argv)
            self.assertNotIn("--privileged", argv)
            self.assertEqual(argv[argv.index("--network")+1], "none")
            self.assertIn("/data:rw,noexec,nosuid,size=16m", argv)
            self.assertEqual(argv[-1], PROBE_CODE)
            if access == "cdi":
                self.assertIn("nvidia.com/gpu=0", argv)
                self.assertIn("NVIDIA_VISIBLE_DEVICES=void", argv)
            else:
                self.assertIn("NVIDIA_VISIBLE_DEVICES=0", argv)

    def test_success_is_scoped(self):
        result = probe(REF, consent=True, runner=FakeRunner([inspect_rule(), (("docker", "run"), ok(SUCCESS))]))
        self.assertEqual(result["outcome"], "PASS")
        self.assertFalse(result["hardware_verified"])

    def test_timeout_cleanup(self):
        runner = FakeRunner([inspect_rule(), (("docker", "run"), CmdResult([],124,timed_out=True)),
                             (("docker", "rm"), ok())])
        result = probe(REF, consent=True, runner=runner)
        self.assertEqual(result["outcome"], "FAIL")
        self.assertTrue(result["cleanup_succeeded"])
        self.assertEqual(runner.calls[-1][:3], ["docker","rm","-f"])

    def test_failures_and_output_are_never_pass(self):
        for response in (bad("unknown runtime"), bad("permission denied"), bad("exec format error"),
                         ok('{"init":false,"query":0,"device_count":1}'), ok("not json"),
                         ok('{"init":0,"query":0,"device_count":0}')):
            result = probe(REF, consent=True, runner=FakeRunner([inspect_rule(), (("docker", "run"), response)]))
            self.assertEqual(result["outcome"], "FAIL")

    def test_interrupt_removes_owned_container(self):
        def interrupt(argv):
            raise KeyboardInterrupt
        runner = FakeRunner([inspect_rule(), (("docker", "run"), interrupt), (("docker","rm"),ok())])
        with self.assertRaises(KeyboardInterrupt):
            probe(REF, consent=True, runner=runner)
        self.assertEqual(runner.calls[-1][:3], ["docker","rm","-f"])
