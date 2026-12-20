"""Read-only readiness receipt tests with an inert scripted runner."""
import unittest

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
        return replies[tuple(argv)]

    record = readiness.inspect_readiness(runner)
    return {c["id"]: c for c in record["checks"]}, calls, record["hardware_verified"]


class ReadinessObservationIntegrity(unittest.TestCase):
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
