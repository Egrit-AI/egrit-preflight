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

    def test_only_a_sample_row_can_establish_readability(self):
        plain = "RAM 123/456MB CPU [1%@102,off]"
        diagnostics = (
            "tegrastats: could not decode last sample " + plain,
            "error output from " + SAMPLE,
            "12-04-2026 18:10:01 tegrastats: invalid row: " + plain,
        )
        for diagnostic in diagnostics:
            for stdout, log in ((diagnostic, ""), ("", diagnostic)):
                with self.subTest(stdout=bool(stdout), diagnostic=diagnostic[:32]):
                    facts, _ = telemetry(tegrastats(stdout=stdout, log=log))
                    fact = facts["telemetry"]
                    self.assertEqual((fact["value"], fact["status"]), (False, "observed"))
        for sample in (plain, " \t" + plain, SAMPLE, diagnostics[0] + "\n" + SAMPLE):
            with self.subTest(sample=sample[:32]):
                facts, _ = telemetry(tegrastats(stdout=sample))
                self.assertEqual((facts["telemetry"]["value"], facts["telemetry"]["status"]), (True, "observed"))
                self.assertNotIn("123/456MB", json.dumps(facts["telemetry"]))

    def test_ram_and_cpu_are_separate_sample_fields(self):
        malformed = (
            "RAM 123/456MB-extra CPU [1%@102,off]",
            "RAM 123/456MB/extra CPU [1%@102,off]",
            "RAM 123/456MB GPU-CPU [1%@102,off]",
            "RAM 123/456MB label:CPU [1%@102,off]",
        )
        for row in malformed:
            for stdout, log in ((row, ""), ("", row)):
                with self.subTest(row=row, stdout=bool(stdout)):
                    facts, _ = telemetry(tegrastats(stdout=stdout, log=log))
                    fact = facts["telemetry"]
                    self.assertEqual((fact["value"], fact["status"]), (False, "observed"))
        for row in (
            "RAM 123/456MB CPU [1%@102,off]",
            "RAM 123/456MB\tCPU [1%,off]@102",
            "RAM 123/456MB (lfb 3x4MB)\tCPU [1%@102,off]",
            malformed[0] + "\n" + SAMPLE,
        ):
            with self.subTest(row=row):
                facts, _ = telemetry(tegrastats(stdout=row))
                self.assertIs(facts["telemetry"]["value"], True)

    def test_repeated_cpu_fields_do_not_establish_readability(self):
        malformed = (
            "RAM 123/456MB CPU [invalid] CPU [1%@102,off]",
            "RAM 123/456MB CPU [1%@102,off] CPU [invalid]",
            "RAM 123/456MB CPU [1%@102,off]\tCPU [1%,off]@102",
            "12-04-2026 18:10:01 RAM 123/456MB CPU [off] CPU",
        )
        for row in malformed:
            for stdout, log in ((row, ""), ("", row)):
                with self.subTest(row=row, stdout=bool(stdout)):
                    facts, _ = telemetry(tegrastats(stdout=stdout, log=log))
                    fact = facts["telemetry"]
                    self.assertEqual((fact["value"], fact["status"]), (False, "observed"))
                    self.assertNotIn("123/456MB", json.dumps(fact))
        for row in (SAMPLE, "RAM 123/456MB CPU [off] FOO_CPU 2% cpu@50C",
                    "RAM 123/456MB CPU [1%,off]@102", malformed[0] + "\n" + SAMPLE):
            for stdout, log in ((row, ""), ("", row)):
                with self.subTest(row=row, stdout=bool(stdout)):
                    facts, _ = telemetry(tegrastats(stdout=stdout, log=log))
                    self.assertIs(facts["telemetry"]["value"], True)

    def test_legacy_cpu_power_rail_is_distinct_from_cpu_utilization(self):
        utilization = "RAM 123/456MB (lfb 3x4MB) CPU [1%@102,off]"
        legacy = utilization + " GR3D_FREQ 4%@102 CPU@39.5C GPU 0/0 CPU 468/469 SOC 937/938"
        cases = (
            (legacy, True),
            ("RAM 123/456MB CPU [1%,off]@102\tCPU\t468/469", True),
            ("RAM 123/456MB CPU 468/469 CPU [1%@102,off]", False),
            (utilization + " CPU 468/469mW", False),
            (utilization + " CPU 468/469 CPU 470/471", False),
            (utilization + " CPU 468/469 CPU [off]", False),
            (utilization + " CPU [off] CPU 468/469", False),
            (utilization + " CPU 468/469mW\n" + legacy, True),
        )
        for row, expected in cases:
            for stdout, log in ((row, ""), ("", row)):
                with self.subTest(row=row, stdout=bool(stdout)):
                    facts, _ = telemetry(tegrastats(stdout=stdout, log=log))
                    fact = facts["telemetry"]
                    self.assertEqual((fact["value"], fact["status"]), (expected, "observed"))
                    self.assertNotIn("468/469", json.dumps(fact))

    def test_repeated_ram_fields_do_not_establish_readability(self):
        ambiguous = (
            "RAM 123/456MB RAM 223/456MB CPU [1%@102,off]",
            "RAM 123/456MB CPU [1%@102,off] RAM 223/456MB",
            "RAM 123/456MB RAM 223/456MB CPU [1%@102,off] CPU 468/469",
        )
        single = "RAM 123/456MB IRAM 0/256kB SWAP 0/512MB CPU [1%@102,off]"
        cases = tuple((row, False) for row in ambiguous) + ((single, True), (ambiguous[0] + "\n" + single, True))
        for row, expected in cases:
            for stdout, log in ((row, ""), ("", row)):
                with self.subTest(row=row, stdout=bool(stdout)):
                    facts, _ = telemetry(tegrastats(stdout=stdout, log=log))
                    self.assertEqual((facts["telemetry"]["value"], facts["telemetry"]["status"]),
                                     (expected, "observed"))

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

    def test_telemetry_requires_exact_complete_sampler_receipt(self):
        cases = ("other_command", "other_log", "mutation", "empty_args", "nontext_args",
                 "truncated", "nonbool_truncated", "nontext_stdout", "nontext_stderr",
                 "nonint_status", "nonbool_timeout", "nonbool_missing", "bad_timeout",
                 "missing_and_sample", "missing_and_timeout", "missing_wrong_code", "not_found",
                 "unlaunchable", "ambiguous_absence", "none",
                 "unrelated_denial", "missing_log", "stdout", "log", "tuple", "denied", "empty_log")
        for variant in cases:
            with self.subTest(variant=variant):
                seen = []
                def runner(argv, timeout):
                    seen.append((tuple(argv), timeout))
                    # A fresh synthetic logfile alone may not rescue an unbound receipt.
                    sample = SAMPLE if variant not in ("denied", "empty_log", "missing_log", "unrelated_denial", "not_found") else ""
                    if variant not in ("missing_log", "stdout", "denied", "unrelated_denial", "not_found"):
                        Path(_logfile(argv)).write_text(sample)
                    result = CmdResult(list(argv), 124, sample if variant != "log" else "", timed_out=True)
                    if variant == "other_command":
                        result.argv[0] = "/other"
                    elif variant == "other_log":
                        result.argv[-1] = "/other/sample.log"
                    elif variant == "mutation":
                        argv[-1] = "/other/sample.log"
                        result.argv = argv
                    elif variant == "empty_args":
                        result.argv = []
                    elif variant == "nontext_args":
                        result.argv[-1] = None
                    elif variant == "truncated":
                        result.truncated = True
                    elif variant == "nonbool_truncated":
                        result.truncated = 0
                    elif variant == "nontext_stdout":
                        result.stdout = b"sample"
                    elif variant == "nontext_stderr":
                        result.stderr = None
                    elif variant == "nonint_status":
                        result.returncode = True
                    elif variant == "nonbool_timeout":
                        result.timed_out = 1
                    elif variant == "nonbool_missing":
                        result.not_found = 0
                    elif variant == "bad_timeout":
                        result.returncode = 0
                    elif variant == "missing_and_sample":
                        result.returncode, result.timed_out, result.not_found = 127, False, True
                    elif variant == "missing_and_timeout":
                        result.not_found = True
                    elif variant == "missing_wrong_code":
                        result.returncode, result.timed_out, result.not_found = 1, False, True
                    elif variant == "not_found":
                        result.returncode, result.timed_out, result.not_found = 127, False, True
                    elif variant in ("unlaunchable", "ambiguous_absence"):
                        result.returncode, result.timed_out = 126 if variant == "unlaunchable" else 127, False
                    elif variant == "none":
                        return None
                    elif variant == "tuple":
                        result.argv = tuple(argv)
                    elif variant in ("denied", "unrelated_denial"):
                        result = CmdResult(list(argv), 1, stderr="Permission denied (private fixture)")
                        if variant == "unrelated_denial":
                            result.argv[0] = "/other"
                    return result
                with ContainerCase() as root:
                    plant(root, {}, executables=("usr/bin/tegrastats",))
                    fact = collect_context(runner, root, **hooks_2026_12_04())["telemetry"]
                expected = True if variant in ("stdout", "log", "tuple") else False if variant in ("denied", "empty_log") else None
                self.assertEqual((fact["value"], fact["status"]),
                                 (expected, "unknown" if expected is None else "observed"))
                self.assertNotIn("private fixture", json.dumps(fact))
                self.assertEqual(len(seen), 1)
                request, timeout = seen[0]
                self.assertEqual(request[:4], ("/usr/bin/tegrastats", "--interval", "1000", "--logfile"))
                self.assertEqual(Path(request[-1]).name, "sample.log")
                self.assertEqual(timeout, context.TELEMETRY_SECONDS)
                self.assertFalse(Path(request[-1]).parent.exists())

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
