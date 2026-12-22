"""Synthetic Toolkit version observations. No toolkit, daemon or device is run."""

import unittest

from egrit_preflight.readiness import inspect_readiness
from egrit_preflight.runner import CmdResult


CLI = ("nvidia-ctk", "--version")
RUNTIMES = ("docker", "info", "--format", "{{json .Runtimes}}")
CDI = ("nvidia-ctk", "cdi", "list")


def inspect(stdout, runtime='{"runc": {}}', **flags):
    calls = []
    replies = {CLI: CmdResult(list(CLI), 0, stdout, **flags),
               RUNTIMES: CmdResult(list(RUNTIMES), 0, runtime),
               CDI: CmdResult(list(CDI), 0, "nvidia.com/gpu=0\n")}

    def runner(argv, timeout):
        if timeout != 5:
            raise AssertionError("unexpected timeout")
        calls.append(tuple(argv))
        return replies[tuple(argv)]

    result = inspect_readiness(runner)
    return result, {check["id"]: check for check in result["checks"]}, calls


class ToolkitVersionReceiptTests(unittest.TestCase):
    def test_ambiguous_or_missing_version_never_triggers_cdi(self):
        for stdout in ("", " \t\r\n", "wrong binary", "unknown",
                       "NVIDIA Container Toolkit CLI version ", "1.18 extra",
                       "\x001.18", "１.18", "NVIDIA Container Toolkit CLI version 1.18\n"
                       "commit: not hexadecimal", "1.18\n1.19", "1.18\r"):
            with self.subTest(stdout=stdout):
                result, checks, calls = inspect(stdout)
                self.assertEqual(checks["nvidia.toolkit"]["outcome"], "UNKNOWN")
                self.assertEqual(checks["nvidia.toolkit"]["evidence"], "none")
                self.assertEqual(calls, [CLI, RUNTIMES])
                self.assertFalse(result["hardware_verified"])

    def test_named_bare_release_and_named_development_forms_are_kept(self):
        prefix = "NVIDIA Container Toolkit CLI version "
        for version in ("1.18", "1.18.0\n", prefix + "1.18.0",
                        prefix + "v1.20.0-rc.1+build\r\ncommit: abcdef1234567\r\n",
                        prefix + "unknown\ncommit: abcdef1234567\n"):
            with self.subTest(version=version):
                result, checks, calls = inspect(version)
                self.assertEqual(checks["nvidia.toolkit"]["outcome"], "PASS")
                self.assertEqual(checks["nvidia.cdi"]["outcome"], "PASS")
                self.assertEqual(checks["nvidia.gpu"]["outcome"], "REQUIRES_HARDWARE")
                self.assertEqual(calls, [CLI, RUNTIMES, CDI])
                self.assertFalse(result["hardware_verified"])

    def test_toolkit_invalidity_does_not_erase_independent_runtime_registration(self):
        result, checks, calls = inspect("", runtime='{"nvidia": {"path": "fixture"}}')
        self.assertEqual(checks["nvidia.toolkit"]["outcome"], "UNKNOWN")
        self.assertEqual(checks["nvidia.runtime"]["outcome"], "PASS")
        self.assertEqual(checks["nvidia.runtime"]["evidence"], "declared")
        self.assertEqual(calls, [CLI, RUNTIMES])
        self.assertFalse(result["hardware_verified"])

    def test_upstream_dirtiness_suffix_is_literal_and_optional(self):
        prefix = "NVIDIA Container Toolkit CLI version 1.18.0\ncommit: "
        for tail in ("", "-dirty"):
            _, checks, calls = inspect(prefix + "a" * 40 + tail + "\n")
            self.assertEqual(checks["nvidia.toolkit"]["outcome"], "PASS")
            self.assertEqual(calls, [CLI, RUNTIMES, CDI])
        for tail in ("-dirty-dirty", "-DIRTY", "-d\u0131rty", "_dirty", " dirty",
                     "-dirty ", "-dirty!", "-dirty junk", "-dirty\nnotice"):
            with self.subTest(tail=tail):
                _, checks, calls = inspect(prefix + "a" * 40 + tail + "\n")
                self.assertEqual(checks["nvidia.toolkit"]["outcome"], "UNKNOWN")
                self.assertEqual(calls, [CLI, RUNTIMES])
