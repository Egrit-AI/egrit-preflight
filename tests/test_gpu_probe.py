import io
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
