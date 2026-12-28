"""Read-only readiness receipt tests with an inert scripted runner."""
import unittest
from dataclasses import replace

from egrit_preflight import readiness
from egrit_preflight.runner import CmdResult


def result(stdout="", code=0, **flags):
    return CmdResult([], code, stdout, **flags)


def inspect(toolkit=None, runtime=None, cdi=None):
    replies = {
        ("nvidia-ctk", "--version"): toolkit if toolkit is not None else result("1.18"),
        ("docker", "info", "--format", "{{json .Runtimes}}"):
            runtime if runtime is not None else result('{"nvidia": {"path": "fixture"}}'),
        ("nvidia-ctk", "cdi", "list"):
            cdi if cdi is not None else result("nvidia.com/gpu=0"),
    }
    calls = []

    def runner(argv, timeout):
        assert timeout == 5
        calls.append(tuple(argv))
        return replace(replies[tuple(argv)], argv=list(argv))

    record = readiness.inspect_readiness(runner)
    return {c["id"]: c for c in record["checks"]}, calls, record["hardware_verified"]


class ReadinessObservationIntegrity(unittest.TestCase):
    def test_each_readiness_receipt_requires_its_exact_immutable_request(self):
        toolkit = ("nvidia-ctk", "--version")
        runtime = ("docker", "info", "--format", "{{json .Runtimes}}")
        cdi = ("nvidia-ctk", "cdi", "list")
        routes = ((toolkit, "nvidia.toolkit"), (runtime, "nvidia.runtime"), (cdi, "nvidia.cdi"))
        for route, check_id in routes:
            for variant in ("empty", "wrong_command", "wrong_arg", "mutation", "nontext",
                            "unrelated_absence", "none_result", "list", "tuple"):
                with self.subTest(route=route, variant=variant):
                    calls = []
                    def runner(argv, timeout):
                        self.assertEqual(timeout, 5)
                        requested = tuple(argv)
                        calls.append(requested)
                        outputs = {toolkit: "1.18", runtime: ('{"nvidia": {}}' if route == runtime else '{"runc": {}}'),
                                   cdi: "nvidia.com/gpu=0"}
                        receipt = CmdResult(list(argv), 0, outputs[requested])
                        if requested == route:
                            if variant == "empty":
                                receipt.argv = []
                            elif variant == "wrong_command":
                                receipt.argv[0] = "other"
                            elif variant == "wrong_arg":
                                receipt.argv[-1] = "--other"
                            elif variant == "mutation":
                                argv[-1] = "--other"
                                receipt.argv = argv
                            elif variant == "nontext":
                                receipt.argv[-1] = None
                            elif variant == "unrelated_absence":
                                receipt = CmdResult(["other"], 127, stderr="missing", not_found=True)
                            elif variant == "none_result":
                                return None
                            elif variant == "tuple":
                                receipt.argv = tuple(argv)
                        return receipt
                    result_record = readiness.inspect_readiness(runner)
                    checks = {c["id"]: c for c in result_record["checks"]}
                    valid = variant in ("list", "tuple")
                    self.assertEqual(checks[check_id]["outcome"], "PASS" if valid else "UNKNOWN")
                    self.assertEqual(checks[check_id]["evidence"],
                                     ("observed" if route == toolkit else "declared") if valid else "none")
                    self.assertNotIn("available_when", checks[check_id])
                    if route == toolkit and not valid:
                        self.assertEqual(calls, [toolkit, runtime])
                        self.assertNotIn("nvidia.cdi", checks)
                    if route == runtime and not valid:
                        self.assertEqual(calls, [toolkit, runtime, cdi])
                        self.assertEqual(checks["nvidia.cdi"]["outcome"], "PASS")
                    self.assertEqual(checks["nvidia.gpu"]["outcome"], "REQUIRES_HARDWARE")
                    self.assertFalse(result_record["hardware_verified"])

    def test_missing_or_malformed_toolkit_cannot_be_pass_or_authorize_cdi_listing(self):
        for kwargs in ({"not_found": True}, {"code": False}, {"timed_out": 0}):
            with self.subTest(kwargs=kwargs):
                checks, calls, hardware = inspect(toolkit=result("1.18", **kwargs),
                                                   runtime=result('{"runc": {}}'))
                self.assertEqual(checks["nvidia.toolkit"]["outcome"], "UNKNOWN")
                self.assertEqual(checks["nvidia.toolkit"]["evidence"], "none")
                self.assertNotIn(("nvidia-ctk", "cdi", "list"), calls)
                self.assertFalse(hardware)

    def test_invalid_daemon_receipt_cannot_erase_independent_cdi_configuration(self):
        for kwargs in ({"not_found": True}, {"code": False}, {"truncated": 0}):
            with self.subTest(kwargs=kwargs):
                checks, calls, hardware = inspect(runtime=result('{"nvidia": {}}', **kwargs))
                self.assertEqual(checks["nvidia.runtime"]["outcome"], "UNKNOWN")
                self.assertEqual(checks["nvidia.runtime"]["evidence"], "none")
                self.assertEqual(checks["nvidia.cdi"]["outcome"], "PASS")
                self.assertEqual(checks["nvidia.cdi"]["evidence"], "declared")
                self.assertEqual(len(calls), 3)
                self.assertFalse(hardware)

    def test_invalid_cdi_stdout_or_status_stays_unknown(self):
        for row in (result("nvidia.com/gpu=0", not_found=True), result("nvidia.com/gpu=0", code=False),
                    result("nvidia.com/gpu=0", timed_out=0), result(None)):
            with self.subTest(row=row):
                checks, _, hardware = inspect(runtime=result('{"runc": {}}'), cdi=row)
                self.assertEqual(checks["nvidia.cdi"]["outcome"], "UNKNOWN")
                self.assertEqual(checks["nvidia.cdi"]["evidence"], "none")
                self.assertEqual(checks["nvidia.gpu"]["outcome"], "REQUIRES_HARDWARE")
                self.assertFalse(hardware)

    def test_malformed_receipts_do_not_invent_a_daemon_diagnosis_or_raise(self):
        for row in (result(code="1"), result(not_found="false"), result(timed_out=1),
                    result(code=1, stderr=5), result(code=0, stdout=5),
                    result(not_found=True), result(timed_out=True),
                    result(code=127, not_found=True, timed_out=True)):
            with self.subTest(row=row):
                checks, _, hardware = inspect(runtime=row)
                runtime = checks["nvidia.runtime"]
                self.assertEqual(runtime["outcome"], "UNKNOWN")
                self.assertIn("malformed", runtime["summary"])
                self.assertFalse(hardware)

    def test_failure_flags_must_agree_with_actual_runner_outcome(self):
        for malformed in (result(code=1, not_found=True),
                          result(code=126, not_found=True),
                          result(code=127, not_found=True, truncated=True),
                          result(stdout="unexpected output", code=127, not_found=True),
                          result(code=1, timed_out=True),
                          result(code=127, timed_out=True)):
            with self.subTest(malformed=malformed):
                checks, calls, hardware = inspect(toolkit=malformed, runtime=malformed)
                self.assertEqual(checks["nvidia.toolkit"]["outcome"], "UNKNOWN")
                self.assertNotIn("available_when", checks["nvidia.toolkit"])
                self.assertEqual(checks["nvidia.runtime"]["outcome"], "UNKNOWN")
                self.assertIn("malformed", checks["nvidia.runtime"]["summary"])
                self.assertNotIn("available_when", checks["nvidia.runtime"])
                self.assertEqual(len(calls), 2)
                self.assertFalse(hardware)

    def test_genuine_missing_and_timeout_receipts_keep_distinct_observations(self):
        missing = result(code=127, stderr="not found", not_found=True)
        checks, _, hardware = inspect(toolkit=missing, runtime=missing)
        self.assertIn("available_when", checks["nvidia.toolkit"])
        self.assertIn("available_when", checks["nvidia.runtime"])
        self.assertIn("No Docker CLI here", checks["nvidia.runtime"]["summary"])
        timeout = result(stdout="partial", code=124, timed_out=True)
        checks, _, _ = inspect(runtime=timeout)
        self.assertIn("timed out", checks["nvidia.runtime"]["summary"])
        self.assertEqual(checks["nvidia.runtime"]["outcome"], "UNKNOWN")
        self.assertEqual(checks["nvidia.cdi"]["outcome"], "PASS")
        self.assertFalse(hardware)

    def test_runtime_listing_must_be_unambiguous_strict_json(self):
        for text in ('{"nvidia": null, "nvidia": {}}',
                     '{"nvidia": {"path": "a", "path": "b"}}',
                     '{"nvidia": {"path": NaN}}', '{"nvidia": {"path": Infinity}}'):
            with self.subTest(text=text):
                checks, _, hardware = inspect(runtime=result(text))
                self.assertEqual(checks["nvidia.runtime"]["outcome"], "UNKNOWN")
                self.assertEqual(checks["nvidia.cdi"]["evidence"], "declared")
                self.assertFalse(hardware)
        checks, calls, hardware = inspect(runtime=result('{"runc": {}, "nvidia": {"path": "fixture"}}'))
        self.assertEqual(checks["nvidia.runtime"]["evidence"], "declared")
        self.assertEqual(len(calls), 2)
        self.assertFalse(hardware)
