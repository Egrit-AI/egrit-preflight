import io
import json
import unittest
from contextlib import redirect_stdout
from types import SimpleNamespace
from unittest.mock import Mock, patch
from egrit_preflight.cli import main
from egrit_preflight.gpu_probe import probe, build_probe_argv, PROBE_CODE
from egrit_preflight.runner import CmdResult
from tests.fakes import FakeRunner, ok, bad, inspect_rule, DIGEST

REF = "example/probe@" + DIGEST
DAEMON = (("docker", "info"), ok("27.0.1"))
SUCCESS = '{"init":0,"query":0,"device_count":1}'


class ProbeTests(unittest.TestCase):
    def test_no_consent_or_mutable_reference_never_calls_docker(self):
        runner = FakeRunner([])
        self.assertEqual(probe(REF, runner=runner)["outcome"], "FAIL")
        self.assertEqual(probe("example:latest", consent=True, runner=runner)["outcome"], "FAIL")
        self.assertEqual(main(["gpu-probe", "--image", REF], err=io.StringIO(), runner=runner), 2)
        self.assertEqual(runner.calls, [])

    def test_unavailable_daemon_blocks_smoke_and_probe_before_any_image_operation(self):
        for error, cause in (("Cannot connect to the Docker daemon", "docker.daemon.unreachable"),
                             ("permission denied", "docker.daemon.permission")):
            for cmd in ("gpu-probe", "smoke"):
                for as_json in (False, True):
                    with self.subTest(error=error, cmd=cmd, as_json=as_json):
                        fake = FakeRunner([(("docker", "info"), bad(error))])
                        out = io.StringIO()
                        args = [cmd, "--yes", "--image", REF, "--pull"]
                        main(args + (["--json"] if as_json else []), out=out, runner=fake)
                        output = out.getvalue()
                        self.assertNotIn("reports CUDA driver initialisation", output)
                        self.assertEqual(fake.calls[0][:2], ["docker", "info"])
                        self.assertFalse(any(c[1] in ("image", "run", "pull") for c in fake.calls))
                        if not as_json:
                            self.assertIn("Nothing was run:", output.splitlines()[0])
                            self.assertIn("Docker daemon", output.splitlines()[0])
                        elif cmd == "gpu-probe":
                            result = json.loads(output)
                            self.assertEqual(result["cause"], cause)
                            self.assertFalse(result["command_attempted"])
                            self.assertFalse(result["probe_reported"])
                        else:
                            result = json.loads(output)
                            self.assertFalse(result["provenance"]["smoke_executed"])
                            self.assertIn(cause, [c["id"] for c in result["checks"] if c["section"] == "smoke"])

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
                runner = FakeRunner([DAEMON, (("docker", "image", "inspect"), bad(diagnostic))])
                out = io.StringIO()
                status = main(["gpu-probe", "--image", REF, "--yes", "--json"], out=out, runner=runner)
                result = json.loads(out.getvalue())
                self.assertEqual(status, 1)
                self.assertEqual(result["outcome"], "UNKNOWN")
                self.assertIn(reason, result["reason"])
                self.assertFalse(result["command_attempted"])
                self.assertFalse(result["hardware_verified"])
                self.assertEqual([call[:3] for call in runner.calls[1:]], [["docker", "image", "inspect"]] * 2)

    def test_cli_explicit_pull_failure_stops_before_probe(self):
        pull_argv = ["docker", "pull", "--platform", "linux/arm64", REF]
        runner = FakeRunner([DAEMON, (tuple(pull_argv), CmdResult([], 124, timed_out=True))])
        out = io.StringIO()
        status = main(["gpu-probe", "--image", REF, "--yes", "--pull", "--json"], out=out, runner=runner)
        result = json.loads(out.getvalue())
        self.assertEqual(status, 1)
        self.assertEqual(result["outcome"], "UNKNOWN")
        self.assertTrue(result["command"]["timed_out"])
        self.assertFalse(result["command_attempted"])
        self.assertFalse(result["hardware_verified"])
        self.assertEqual(runner.calls[1:], [pull_argv])

    def test_cli_cleanup_failure_keeps_diagnostic_without_claiming_hardware(self):
        for json_output in (False, True):
            with self.subTest(json_output=json_output):
                runner = FakeRunner([DAEMON, inspect_rule(), (("docker", "run"), CmdResult([], 124, timed_out=True)),
                                     (("docker", "rm"), bad("permission denied"))])
                out = io.StringIO()
                args = ["gpu-probe", "--image", REF, "--yes"]
                if json_output:
                    args.append("--json")
                self.assertEqual(main(args, out=out, runner=runner), 1)
                run_argv = runner.calls[2]
                remove_argv = runner.calls[3:]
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
        result = probe(REF, consent=True, runner=FakeRunner([DAEMON, inspect_rule(), (("docker", "run"), ok(SUCCESS))]))
        self.assertEqual(result["outcome"], "PASS")
        self.assertFalse(result["hardware_verified"])

    def test_timeout_cleanup(self):
        runner = FakeRunner([DAEMON, inspect_rule(), (("docker", "run"), CmdResult([],124,timed_out=True)),
                             (("docker", "rm"), ok())])
        result = probe(REF, consent=True, runner=runner)
        self.assertEqual(result["outcome"], "FAIL")
        self.assertTrue(result["cleanup_succeeded"])
        self.assertEqual(runner.calls[-1][:3], ["docker","rm","-f"])

    def test_failures_and_output_are_never_pass(self):
        for response in (bad("unknown runtime"), bad("permission denied"), bad("exec format error"),
                         ok('{"init":false,"query":0,"device_count":1}'), ok("not json"),
                         ok('{"init":0,"query":0,"device_count":0}')):
            result = probe(REF, consent=True, runner=FakeRunner([DAEMON, inspect_rule(), (("docker", "run"), response)]))
            self.assertEqual(result["outcome"], "FAIL")

    def _run_scripted_probe(self, response, *, json_output=True):
        fake = FakeRunner([DAEMON, inspect_rule(), (("docker", "run"), response),
                           (("docker", "rm"), ok())])

        def runner(argv, timeout=30.0):
            result = fake(argv, timeout)
            if argv[:2] == ["docker", "run"]:
                # FakeRunner does not normally carry this optional flag.
                result.truncated = response.truncated
            return result

        out = io.StringIO()
        args = ["gpu-probe", "--image", REF, "--yes"]
        status = main(args + (["--json"] if json_output else []), out=out, runner=runner)
        return status, out.getvalue(), fake.calls

    def test_scripted_driver_failures_at_cli(self):
        failures = (
            (2, '{"error":"library-load"}', "CUDA driver library libcuda.so.1 could not be loaded."),
            (2, '{"error":"symbol-missing"}', "CUDA driver library is missing a required symbol."),
            (1, '{"init":100,"query":null,"device_count":0}', "CUDA driver initialisation failed."),
            (1, '{"init":0,"query":3,"device_count":0}', "CUDA device count query failed."),
            (1, '{"init":0,"query":0,"device_count":0}', "CUDA reported no visible compute devices."),
        )
        for code, record, reason in failures:
            for json_output in (True, False):
                with self.subTest(record=record, json_output=json_output):
                    status, out, calls = self._run_scripted_probe(CmdResult([], code, record), json_output=json_output)
                    self.assertEqual(status, 1)
                    if json_output:
                        result = json.loads(out)
                        self.assertEqual((result["schema_version"], result["outcome"], result["reason"]),
                                         ("gpu-probe/1", "FAIL", reason))
                        self.assertTrue(result["command_attempted"])
                        self.assertFalse(result["probe_reported"])
                        self.assertFalse(result["hardware_verified"])
                        self.assertNotIn("probe", result)
                        self.assertTrue(result["cleanup_succeeded"])
                    else:
                        self.assertIn(reason, out.splitlines()[0])
                    launch = calls[2]
                    name = launch[launch.index("--name") + 1]
                    self.assertEqual(launch[launch.index("--pull") + 1], "never")
                    self.assertEqual(calls[3:], [["docker", "rm", "-f", name]])

    def test_scripted_failure_diagnostics_require_intact_matching_child_output(self):
        record = '{"error":"library-load"}'
        generic = "Container or CUDA driver probe failed; see command output."
        malformed = ("GPU probe run receipt was incomplete or malformed; execution is unverified. "
                     "Cleanup reported removal.")
        failures = (
            (CmdResult([], 125, record), generic),
            (CmdResult([], 1, record), generic),
            (CmdResult([], 2, record, not_found=True), malformed),
            (CmdResult([], 2, record, truncated=True), malformed),
            (CmdResult([], 2, record, timed_out=True), malformed),
            (CmdResult([], 124, record, timed_out=True), "Probe timed out."),
            (CmdResult([], 2, '{"error":"library-load","error":"library-load"}'), generic),
            (CmdResult([], 2, '{"error":[]}'), generic),
            (CmdResult([], 2, '{"error":"older arbitrary driver error"}'), generic),
            (CmdResult([], 2, " " * 256 + record), generic),
            (CmdResult([], 2, '{"error":"library-load"'), generic),
            (CmdResult([], 1, '{"init":0,"query":false,"device_count":0}'), generic),
            (CmdResult([], 1, '{"init":0,"query":0,"device_count":false}'), generic),
            (CmdResult([], 1, '{"init":true,"query":null,"device_count":0}'), generic),
            (CmdResult([], 1, '{"init":0,"query":null,"device_count":0}'), generic),
            (CmdResult([], 1, '{"init":0,"query":3,"device_count":1}'), generic),
            (CmdResult([], 1, '{"init":0,"query":0,"device_count":-1}'), generic),
            (CmdResult([], 1, SUCCESS), generic),
        )
        for response, reason in failures:
            with self.subTest(response=response):
                status, out, _ = self._run_scripted_probe(response)
                result = json.loads(out)
                self.assertEqual(status, 1)
                self.assertEqual(result["reason"], reason)
                self.assertFalse(result["probe_reported"])
                self.assertFalse(result["hardware_verified"])

    def test_probe_child_produces_typed_results_without_real_driver(self):
        def fake_count(status, value):
            def query(count):
                count.value = value
                return status
            return Mock(side_effect=query)

        class FakeInt:
            def __init__(self, value):
                self.value = value

        cases = (
            (Mock(side_effect=OSError("local library detail")), 2, {"error": "library-load"}),
            (Mock(return_value=SimpleNamespace(cuInit=Mock())), 2, {"error": "symbol-missing"}),
            (Mock(return_value=SimpleNamespace(cuInit=Mock(return_value=3), cuDeviceGetCount=Mock())),
             1, {"init": 3, "query": None, "device_count": 0}),
            (Mock(return_value=SimpleNamespace(cuInit=Mock(return_value=0), cuDeviceGetCount=fake_count(7, 8))),
             1, {"init": 0, "query": 7, "device_count": 0}),
            (Mock(return_value=SimpleNamespace(cuInit=Mock(return_value=0), cuDeviceGetCount=fake_count(0, 0))),
             1, {"init": 0, "query": 0, "device_count": 0}),
            (Mock(return_value=SimpleNamespace(cuInit=Mock(return_value=0), cuDeviceGetCount=fake_count(0, 1))),
             0, {"init": 0, "query": 0, "device_count": 1}),
        )
        for cdll, code, record in cases:
            with self.subTest(record=record):
                ctypes = SimpleNamespace(CDLL=cdll, c_uint=object(), c_int=FakeInt,
                                         POINTER=lambda value: value, byref=lambda value: value)
                out = io.StringIO()
                with patch.dict("sys.modules", {"ctypes": ctypes}), redirect_stdout(out):
                    with self.assertRaises(SystemExit) as raised:
                        exec(PROBE_CODE, {})
                self.assertEqual(raised.exception.code, code)
                self.assertEqual(json.loads(out.getvalue()), record)
                cdll.assert_called_once_with("libcuda.so.1")

    def test_interrupt_removes_owned_container(self):
        def interrupt(argv):
            raise KeyboardInterrupt
        runner = FakeRunner([DAEMON, inspect_rule(), (("docker", "run"), interrupt), (("docker","rm"),ok())])
        with self.assertRaises(KeyboardInterrupt):
            probe(REF, consent=True, runner=runner)
        self.assertEqual(runner.calls[-1][:3], ["docker","rm","-f"])
