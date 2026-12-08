"""Telemetry readability (#114), from planted binaries and a scripted runner. Not hardware verification."""

import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

from egrit_preflight import context
from egrit_preflight.context import collect_context, summary
from egrit_preflight.runner import CmdResult, run
from tests.fakes import FakeRunner
from tests.test_context import ContainerCase, hooks_2026_12_04, plant

# A tegrastats record as Jetson Linux 36 prints it; the numbers are chosen to be easy to search for.
SAMPLE = ("12-04-2026 18:10:01 RAM 4321/7620MB (lfb 5x4MB) SWAP 0/3810MB (cached 0MB) "
          "CPU [17%@1510,9%@1510,off,off,23%@1510,11%@1510] EMC_FREQ 0% GR3D_FREQ 42% "
          "cpu@51.875C soc2@49.5C tj@52.75C VDD_IN 5432mW/5432mW VDD_CPU_GPU_CV 987mW/987mW\n")
NUMBERS = ("4321", "7620", "51.875", "5432", "987", "42%")
FIELDS = ("value", "source", "status", "reason")


def _logfile(argv):
    return argv[argv.index("--logfile") + 1]


def tegrastats(stdout="", log=None, code=124, timed_out=True, stderr="", not_found=False):
    """A scripted tegrastats; None leaves no log, while an empty string writes a readable empty log."""
    def answer(argv):
        if log is not None:
            Path(_logfile(argv)).write_text(log)
        return CmdResult(argv, code, stdout, stderr, timed_out, 0.01, not_found)
    return answer


class Recording(FakeRunner):
    def __init__(self, rules):
        super().__init__(rules)
        self.timeouts = []

    def __call__(self, argv, timeout=30.0):
        self.timeouts.append(timeout)
        return super().__call__(argv, timeout)


def telemetry(rule=None, executable=True):
    runner = Recording([(("/usr/bin/tegrastats",), rule)] if rule else [])
    with ContainerCase() as root:
        if executable:
            plant(root, {}, executables=("usr/bin/tegrastats",))
        facts = collect_context(runner, root, **hooks_2026_12_04())
    return facts, runner


class TelemetryTests(unittest.TestCase):
    def test_binary_absent_is_unknown_and_nothing_runs(self):
        facts, runner = telemetry(executable=False)
        fact = facts["telemetry"]
        self.assertEqual(tuple(fact), FIELDS)
        self.assertEqual((fact["value"], fact["status"]), (None, "unknown"))
        self.assertIn("tegrastats not found", fact["reason"])
        self.assertEqual(runner.calls, [])

    def test_parseable_line_in_the_log_file(self):
        facts, runner = telemetry(tegrastats(log=SAMPLE))
        fact = facts["telemetry"]
        self.assertEqual((fact["value"], fact["status"], fact["reason"]), (True, "observed", None))
        self.assertIn("tegrastats", fact["source"])
        (call,) = runner.calls
        self.assertEqual(call[:3], ["/usr/bin/tegrastats", "--interval", "1000"])
        self.assertEqual(runner.timeouts, [context.TELEMETRY_SECONDS])

    def test_line_on_stdout_alone_is_enough(self):
        facts, _ = telemetry(tegrastats(stdout=SAMPLE))
        self.assertIs(facts["telemetry"]["value"], True)

    def test_buffered_pipe_and_empty_readable_log_are_observed_false(self):
        facts, _ = telemetry(tegrastats(log=""))
        fact = facts["telemetry"]
        self.assertEqual((fact["value"], fact["status"]), (False, "observed"))
        self.assertEqual(fact["reason"], f"no output within {context.TELEMETRY_SECONDS} seconds")

    def test_unparseable_output_with_readable_log_is_observed_false(self):
        facts, _ = telemetry(tegrastats(stdout="tegrastats: something else entirely\n", log=""))
        fact = facts["telemetry"]
        self.assertEqual((fact["value"], fact["status"], fact["reason"]),
                         (False, "observed", "output did not parse as a tegrastats record"))

    def test_complete_cpu_groups_are_recognised(self):
        for cpu in ("[1%@102, off]", "[1%, off]@102", "[off,off]", "[1%@102]"):
            with self.subTest(cpu=cpu):
                facts, _ = telemetry(tegrastats(stdout="RAM 123/456MB CPU " + cpu))
                fact = facts["telemetry"]
                self.assertEqual((fact["value"], fact["status"], fact["reason"]), (True, "observed", None))

    def test_incomplete_cpu_groups_are_not_records(self):
        for cpu in ("[", "[1%@102, off", "[1%, off]@", "[1%, off]", "[]", "[ ]",
                    "[bogus]", "[1%@102,]", "[1%@102]broken"):
            sample = "RAM 123/456MB CPU " + cpu
            for stdout, log, expected in ((sample, "", (False, "observed")),
                                          ("", sample, (False, "observed")),
                                          (sample, None, (None, "unknown"))):
                with self.subTest(cpu=cpu, stdout=bool(stdout), log=log is not None):
                    facts, _ = telemetry(tegrastats(stdout=stdout, log=log))
                    fact = facts["telemetry"]
                    self.assertEqual((fact["value"], fact["status"]), expected)
                    self.assertIn("did not parse" if log is not None else "log was unavailable", fact["reason"])

    def test_missing_log_without_a_recognisable_stdout_record_is_unknown(self):
        for stdout in ("", "tegrastats: something else entirely\n"):
            with self.subTest(stdout=bool(stdout)):
                facts, _ = telemetry(tegrastats(stdout=stdout))
                fact = facts["telemetry"]
                self.assertEqual((fact["value"], fact["status"]), (None, "unknown"))
                self.assertIn("tegrastats log was unavailable", fact["reason"])

    def test_permission_denied_is_false_with_that_reason(self):
        facts, _ = telemetry(tegrastats(code=1, timed_out=False, stderr="open /sys/...: Permission denied"))
        self.assertEqual((facts["telemetry"]["value"], facts["telemetry"]["reason"]), (False, "permission denied"))

    def test_no_sampled_number_is_kept(self):
        facts, _ = telemetry(tegrastats(stdout=SAMPLE, log=SAMPLE))
        text = json.dumps(facts) + "\n".join(summary(facts))
        for number in NUMBERS:
            self.assertNotIn(number, text)

    def test_summary_lines(self):
        cases = ((tegrastats(log=SAMPLE), "  [ok] Read board telemetry: tegrastats readable"),
                 (tegrastats(log=""), "  [x] Read board telemetry: tegrastats is present but not readable here"),
                 (tegrastats(), "  [!] Read board telemetry: tegrastats log was unavailable"),
                 (None, "  [!] Read board telemetry: tegrastats not found"))
        for rule, expected in cases:
            facts, _ = telemetry(rule, executable=rule is not None)
            self.assertIn(expected, "\n".join(summary(facts)))

    def test_scratch_log_is_removed(self):
        seen = []

        def answer(argv):
            seen.append(_logfile(argv))
            return tegrastats(log=SAMPLE)(argv)
        telemetry(answer)
        self.assertFalse(Path(seen[0]).parent.exists())


@unittest.skipUnless(sys.platform.startswith("linux"), "process reaping is checked through /proc")
class ReapingTests(unittest.TestCase):
    def test_a_sampler_that_never_stops_is_killed_and_reaped(self):
        with tempfile.TemporaryDirectory() as scratch:
            pidfile = Path(scratch) / "pid"
            stand_in = Path(scratch) / "tegrastats"
            stand_in.write_text(f"#!{sys.executable}\nimport os,time\n"
                                f"open({str(pidfile)!r},'w').write(str(os.getpid()))\ntime.sleep(60)\n")
            stand_in.chmod(0o755)
            started = time.monotonic()
            fact = context._telemetry(run, Path("/"), scratch)
            self.assertLess(time.monotonic() - started, context.TELEMETRY_SECONDS + 10)
            self.assertEqual((fact["value"], fact["status"]), (None, "unknown"))
            self.assertIn("tegrastats log was unavailable", fact["reason"])
            pid = int(pidfile.read_text())
            with self.assertRaises(ProcessLookupError):
                os.kill(pid, 0)


if __name__ == "__main__":
    unittest.main()
