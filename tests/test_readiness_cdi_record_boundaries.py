"""Scripted CDI stdout; no toolkit, runtime, or hardware is used."""

import unittest

from egrit_preflight.readiness import CDI_DEVICE, inspect_readiness
from egrit_preflight.runner import CmdResult


TOOLKIT = ("nvidia-ctk", "--version")
RUNTIMES = ("docker", "info", "--format", "{{json .Runtimes}}")
CDI = ("nvidia-ctk", "cdi", "list")


def report(stdout, runtime='{"runc": {}}', **flags):
    calls = []
    outputs = {TOOLKIT: CmdResult(list(TOOLKIT), 0, "1.18"),
               RUNTIMES: CmdResult(list(RUNTIMES), 0, runtime),
               CDI: CmdResult(list(CDI), 0, stdout, **flags)}

    def run(argv, timeout):
        if timeout != 5:
            raise AssertionError("unexpected timeout")
        calls.append(tuple(argv))
        return outputs[tuple(argv)]

    result = inspect_readiness(run)
    return result, {c["id"]: c for c in result["checks"]}, calls


class CdiRecordBoundaries(unittest.TestCase):
    def test_non_line_separators_cannot_create_a_cdi_declaration(self):
        for separator in ("\r", "\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029"):
            for stdout in (f"{CDI_DEVICE}{separator}", f"other{separator}{CDI_DEVICE}",
                           f"{CDI_DEVICE}{separator}other",
                           f"other{separator}{CDI_DEVICE}{separator}different"):
                with self.subTest(stdout=stdout):
                    result, facts, calls = report(stdout)
                    self.assertEqual(facts["nvidia.cdi"]["outcome"], "UNKNOWN")
                    self.assertEqual(facts["nvidia.cdi"]["evidence"], "none")
                    self.assertEqual(calls, [TOOLKIT, RUNTIMES, CDI])
                    self.assertFalse(result["hardware_verified"])

    def test_lf_crlf_and_final_unterminated_device_line_are_accepted(self):
        for stdout in (CDI_DEVICE, CDI_DEVICE + "\n", CDI_DEVICE + "\r\n",
                       f"other\r\n{CDI_DEVICE}\r\nanother\r\n",
                       f"another\n{CDI_DEVICE}", f"other\n{CDI_DEVICE}\nother\x0bfragment"):
            with self.subTest(stdout=stdout):
                result, facts, _ = report(stdout)
                self.assertEqual(facts["nvidia.cdi"]["outcome"], "PASS")
                self.assertEqual(facts["nvidia.cdi"]["evidence"], "declared")
                self.assertEqual(facts["nvidia.gpu"]["outcome"], "REQUIRES_HARDWARE")
                self.assertFalse(result["hardware_verified"])

    def test_prefix_suffix_and_truncated_receipts_stay_unknown(self):
        for stdout, flags in ((f"before {CDI_DEVICE}", {}), (f"{CDI_DEVICE}1", {}),
                              (f" {CDI_DEVICE}", {}), (f"{CDI_DEVICE} ", {}),
                              (f"{CDI_DEVICE}\n", {"truncated": True})):
            with self.subTest(stdout=stdout, flags=flags):
                _, facts, _ = report(stdout, **flags)
                self.assertEqual(facts["nvidia.cdi"]["outcome"], "UNKNOWN")

    def test_existing_configured_runtime_does_not_require_cdi_listing(self):
        _, facts, calls = report(CDI_DEVICE + "\u2028", runtime='{"nvidia": {}}')
        self.assertEqual(facts["nvidia.runtime"]["outcome"], "PASS")
        self.assertNotIn("nvidia.cdi", facts)
        self.assertEqual(calls, [TOOLKIT, RUNTIMES])
