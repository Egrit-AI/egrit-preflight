"""Execution-context facts (#115), from planted files and a scripted runner. Not hardware verification."""

import errno
import io
import json
import os
import socket
import stat
import subprocess
import tempfile
import unittest
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from egrit_preflight import cli, context
from egrit_preflight.context import collect_context, decode_capabilities, summary
from egrit_preflight.inventory import collect_inventory
from egrit_preflight.runner import CmdResult
from tests.fakes import FakeRunner, ok, bad

IST = timezone(timedelta(hours=5, minutes=30), "IST")
STATUS_NO_CAPS = "Name:\tpython3\nCapInh:\t0000000000000000\nCapPrm:\t0000000000000000\n" \
                 "CapEff:\t0000000000000000\nCapBnd:\t00000000a80425fb\n"
FIELDS = ("value", "source", "status", "reason")


class RecordingRunner(FakeRunner):
    """A FakeRunner that also records each call's timeout."""

    def __init__(self, rules):
        super().__init__(rules)
        self.timeouts = []

    def __call__(self, argv, timeout=30.0):
        self.timeouts.append(timeout)
        return super().__call__(argv, timeout)


def plant(root, files, executables=()):
    for name, data in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(data)
    for name in executables:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("#!/bin/sh\nexit 1\n")
        path.chmod(0o755)


def fixture_stat(path):
    """Model the character-device metadata for staged fixture files only."""
    meta = path.stat()
    if path.parent.name == "dev" and stat.S_ISREG(meta.st_mode):
        return SimpleNamespace(st_mode=stat.S_IFCHR)
    return meta


def hooks_2026_12_04(**overrides):
    hooks = {"path_env": "/usr/local/bin:/usr/bin:/bin",
             "stat_path": fixture_stat,
             "find_spec": lambda name: None,
             "statvfs": lambda path: SimpleNamespace(f_frsize=4096, f_blocks=16384),
             "now": lambda: datetime(2026, 12, 4, 18, 10, tzinfo=IST)}
    hooks.update(overrides)
    return hooks


class ContainerCase:
    """The hosted container of 2026-12-04: both markers, no capabilities, no venv or pip, Docker and containerd
    binaries but no socket, the four GPU device nodes passed in, UTC+05:30."""

    def __enter__(self):
        self.directory = tempfile.TemporaryDirectory()
        root = Path(self.directory.name)
        plant(root, {".dockerenv": "", "run/.containerenv": "", "proc/self/status": STATUS_NO_CAPS,
                     "etc/nv_tegra_release": "# R36 (release), REVISION: 4.4,",
                     "dev/nvhost-ctrl-gpu": "", "dev/nvidia0": "", "dev/nvidiactl": "", "dev/nvmap": ""},
              executables=("usr/bin/docker", "usr/bin/containerd", "usr/bin/sudo"))
        return root

    def __exit__(self, *exc):
        self.directory.cleanup()


class ContextTests(unittest.TestCase):
    def test_binary_lookup_refuses_external_leaf_and_directory(self):
        with tempfile.TemporaryDirectory() as scratch, tempfile.TemporaryDirectory() as outside:
            root, external = Path(scratch), Path(outside)
            plant(external, {}, executables=("docker", "sudo", "tegrastats"))
            (root / "usr/bin").mkdir(parents=True)
            (root / "usr/bin/docker").symlink_to(external / "docker")
            (root / "bin").symlink_to(external, target_is_directory=True)
            (root / "usr/bin/tegrastats").symlink_to(external / "tegrastats")
            for tool, path in (("docker", "/usr/bin"), ("sudo", "/bin")):
                with self.subTest(tool=tool):
                    self.assertIsNone(context._find_binary(root, tool, path))
            with self.subTest(tool="tegrastats"):
                self.assertEqual(context._tegrastats_binary(root, "/usr/local/bin"), (None, False))
            with self.subTest(tool="telemetry runner"):
                runner = RecordingRunner([])
                context._telemetry(runner, root, "/usr/local/bin")
                self.assertEqual(runner.calls, [])

    def test_binary_lookup_keeps_contained_alias_and_later_path_candidate(self):
        with tempfile.TemporaryDirectory() as scratch, tempfile.TemporaryDirectory() as outside:
            root, external = Path(scratch), Path(outside)
            plant(root, {}, executables=("tools/docker", "tools/tegrastats"))
            plant(external, {}, executables=("docker",))
            (root / "usr/local/bin").mkdir(parents=True)
            (root / "usr/bin").mkdir(parents=True)
            (root / "usr/local/bin/docker").symlink_to(external / "docker")
            (root / "usr/bin/docker").symlink_to(root / "tools/docker")
            (root / "usr/bin/tegrastats").symlink_to(root / "tools/tegrastats")
            self.assertEqual(context._find_binary(root, "docker", "/usr/local/bin:/usr/bin"), "/usr/bin/docker")
            self.assertEqual(context._tegrastats_binary(root, "/bin"), ("/usr/bin/tegrastats", True))

    def test_inventory_distinguishes_refused_runtime_tools_from_absent_tools(self):
        with tempfile.TemporaryDirectory() as local, tempfile.TemporaryDirectory() as outside:
            root = Path(local)
            external = Path(outside)
            plant(external, {}, executables=("docker", "sudo", "tegrastats"))
            absent_runner = RecordingRunner([])
            absent = collect_inventory(absent_runner, root, check_sudo=True,
                                       context_hooks=hooks_2026_12_04())["inventory"]["facts"]
            self.assertEqual(absent["container_runtime"]["status"], "observed")
            self.assertIs(absent["container_runtime"]["value"]["docker"], False)
            self.assertIs(absent["admin_without_password"]["value"], False)
            self.assertIn("not found", absent["telemetry"]["reason"])

            for tool in ("docker", "sudo", "tegrastats"):
                path = root / "usr/bin" / tool
                path.parent.mkdir(parents=True, exist_ok=True)
                path.symlink_to(external / tool)

            runner = RecordingRunner([])
            refused = collect_inventory(runner, root, check_sudo=True,
                                        context_hooks=hooks_2026_12_04())["inventory"]["facts"]
            for fact in ("container_runtime", "admin_without_password", "telemetry"):
                with self.subTest(fact=fact):
                    self.assertEqual(refused[fact]["status"], "unknown")
                    self.assertNotIn("scope", refused[fact])
                    self.assertIn("lookup incomplete", refused[fact]["reason"])
            self.assertIsNone(refused["container_runtime"]["value"]["docker"])
            self.assertIs(refused["container_runtime"]["value"]["containerd"], False)
            self.assertIsNone(refused["admin_without_password"]["value"])
            text = "\n".join(summary(refused))
            self.assertIn("[!] Run containers: runtime presence not established", text)
            self.assertNotIn("no Docker or containerd found", text)
            self.assertFalse([call for call in runner.calls + absent_runner.calls
                              if call[0] in ("sudo", "/usr/bin/tegrastats")])

    def test_shared_memory_refuses_paths_outside_inspected_root(self):
        for scenario in ("absolute leaf", "relative leaf", "dangling leaf", "parent"):
            with self.subTest(scenario=scenario), tempfile.TemporaryDirectory() as directory:
                work = Path(directory)
                root = work / "root"
                foreign = work / "foreign"
                root.mkdir()
                foreign.mkdir()
                (foreign / "shm").mkdir()
                if scenario == "parent":
                    (root / "dev").symlink_to(foreign, target_is_directory=True)
                else:
                    (root / "dev").mkdir()
                    target = {
                        "absolute leaf": foreign / "shm",
                        "relative leaf": "../../foreign/shm",
                        "dangling leaf": foreign / "missing",
                    }[scenario]
                    (root / "dev/shm").symlink_to(target, target_is_directory=True)
                statvfs = lambda path: self.fail("foreign shared-memory path reached statvfs")
                facts = collect_context(RecordingRunner([]), root, **hooks_2026_12_04(statvfs=statvfs))
                self.assertIsNone(facts["shm_total_bytes"]["value"])
                self.assertEqual(facts["shm_total_bytes"]["status"], "unknown")
                self.assertFalse(facts["container"]["value"])

    def test_shared_memory_preserves_contained_link_and_zero_measurement(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "dev").mkdir()
            (root / "shared").mkdir()
            (root / "dev/shm").symlink_to("../shared", target_is_directory=True)
            observed = []

            def statvfs(path):
                observed.append(path.resolve())
                return SimpleNamespace(f_frsize=4096, f_blocks=0)

            facts = collect_context(RecordingRunner([]), root, **hooks_2026_12_04(statvfs=statvfs))
            self.assertEqual(observed, [root / "shared"])
            self.assertEqual(facts["shm_total_bytes"]["value"], 0)
            self.assertEqual(facts["shm_total_bytes"]["status"], "observed")

    def test_shared_memory_requires_valid_filesystem_geometry(self):
        cases = (
            (SimpleNamespace(f_frsize=True, f_blocks=20), None),
            (SimpleNamespace(f_frsize=4096, f_blocks=False), None),
            (SimpleNamespace(f_frsize=-1, f_blocks=20), None),
            (SimpleNamespace(f_frsize=4096, f_blocks=-1), None),
            (SimpleNamespace(f_frsize=0, f_blocks=20), None),
            (SimpleNamespace(f_frsize=4096, f_blocks=2.5), None),
            (SimpleNamespace(f_frsize=4096), None),
            (SimpleNamespace(f_frsize=4096, f_blocks=0), 0),
            (SimpleNamespace(f_frsize=4096, f_blocks=16), 65536),
        )
        for receipt, expected in cases:
            with self.subTest(receipt=receipt), tempfile.TemporaryDirectory() as directory:
                facts = collect_context(RecordingRunner([]), Path(directory), **hooks_2026_12_04(
                    statvfs=lambda path: receipt))
                fact = facts["shm_total_bytes"]
                self.assertEqual(fact["value"], expected)
                self.assertEqual(fact["status"], "unknown" if expected is None else "observed")
                if expected is None:
                    self.assertIn("Shared memory: /dev/shm could not be read", "\n".join(summary(facts)))

    def test_container_case_of_2026_12_04(self):
        runner = RecordingRunner([])
        with ContainerCase() as root:
            facts = collect_context(runner, root, **hooks_2026_12_04())
        for name, fact in facts.items():
            self.assertEqual(tuple(fact), FIELDS, name)
            self.assertTrue(fact["source"], name)
        self.assertIs(facts["container"]["value"], True)
        self.assertIn("/.dockerenv", facts["container"]["source"])
        self.assertIn("/run/.containerenv", facts["container"]["source"])
        self.assertEqual(facts["capabilities"]["value"], [])
        self.assertEqual(facts["capabilities"]["status"], "observed")
        self.assertEqual(facts["admin_without_password"],
                         {"value": None, "source": "sudo -n true (not run)", "status": "unknown",
                          "reason": "not checked (use --check-sudo)"})
        self.assertEqual(facts["python_environments"]["value"], {"venv": False, "ensurepip": False, "pip": False})
        runtime = facts["container_runtime"]["value"]
        self.assertEqual((runtime["docker"], runtime["containerd"], runtime["dockerd"]), (True, True, False))
        self.assertEqual(set(runtime["sockets"].values()), {"absent"})
        self.assertIs(runtime["daemon_reachable"], False)
        self.assertEqual(facts["gpu_device_nodes"]["value"],
                         {p: "openable" for p in context.GPU_DEVICE_NODES})
        self.assertEqual(facts["clock"]["value"], {"utc_offset": "UTC+05:30", "time_zone": "IST"})
        self.assertEqual(facts["shm_total_bytes"]["value"], 64 * 1024 * 1024)
        self.assertEqual(runner.calls, [])

    def test_telemetry_scratch_failure_retains_inventory_context(self):
        root = Path("/__synthetic_egrit_context_115__")
        runner = RecordingRunner([])
        with patch.object(context, "_tegrastats_binary", return_value=("/synthetic/tegrastats", True)), \
                patch.object(context.tempfile, "TemporaryDirectory",
                             side_effect=OSError(errno.ENOSPC, "private scratch location")):
            facts = collect_context(runner, root, **hooks_2026_12_04())
        self.assertEqual(runner.calls, [])
        self.assertEqual(facts["shm_total_bytes"]["value"], 64 * 1024 * 1024)
        self.assertEqual(facts["clock"]["value"]["utc_offset"], "UTC+05:30")
        self.assertEqual(facts["telemetry"], {
            "value": None, "source": "tegrastats (not run)", "status": "unknown",
            "reason": "could not create a temporary directory for tegrastats",
        })
        self.assertNotIn("private scratch location", json.dumps(facts))

    def test_telemetry_distinguishes_unavailable_log_from_observed_outcome(self):
        root = Path("/__synthetic_egrit_context_115__")
        private_sample = "RAM 123/456MB CPU [10%@100,off] GPU 78% private-sample\n"
        cases = (
            ("unreadable", OSError(errno.EACCES, "private sample path"), "", "", None, "unknown",
             "tegrastats log was unavailable and stdout had no recognisable record"),
            ("missing", FileNotFoundError("private sample path"), "", "", None, "unknown",
             "tegrastats log was unavailable and stdout had no recognisable record"),
            ("readable empty", b"", "", "", False, "observed", "no output within 3 seconds"),
            ("stderr denied", OSError(errno.EACCES, "private sample path"), "", "Permission denied: private sample path",
             False, "observed", "permission denied"),
            ("stdout fallback", OSError(errno.EACCES, "private sample path"), private_sample, "",
             True, "observed", None),
            ("readable record", private_sample.encode(), "", "", True, "observed", None),
        )
        real_read = context.safe.read_small_file
        for label, log, stdout, stderr, value, status, reason in cases:
            def read(path, *args, **kwargs):
                if Path(path).name != "sample.log":
                    return real_read(path, *args, **kwargs)
                if isinstance(log, OSError):
                    raise log
                return log

            result = SimpleNamespace(returncode=124, stdout=stdout, stderr=stderr, timed_out=True, not_found=False)
            runner = RecordingRunner([(("/synthetic/tegrastats",), result)])
            with self.subTest(label=label), \
                    patch.object(context, "_tegrastats_binary", return_value=("/synthetic/tegrastats", True)), \
                    patch.object(context.tempfile, "TemporaryDirectory", return_value=nullcontext("/synthetic/scratch")), \
                    patch.object(context.safe, "read_small_file", side_effect=read):
                facts = collect_context(runner, root, **hooks_2026_12_04())
                self.assertEqual(runner.timeouts, [3])
                self.assertEqual((facts["telemetry"]["value"], facts["telemetry"]["status"],
                                  facts["telemetry"]["reason"]), (value, status, reason))
                self.assertEqual(facts["shm_total_bytes"]["value"], 64 * 1024 * 1024)
                self.assertNotIn("private sample path", json.dumps(facts))
                self.assertNotIn("private-sample", json.dumps(facts))

    def test_telemetry_does_not_treat_a_damaged_sample_as_a_readable_record(self):
        sample = "RAM 123/456MB CPU [10%@100,off] GPU 78%\n"
        damaged = sample.replace(" CPU", " \ufffd CPU")
        for logged, stdout, expected in (
            (damaged.encode().replace(b"\xef\xbf\xbd", b"\xff"), "", False),
            (b"", damaged, False),
            ((damaged + sample).encode(), "", True),
            (damaged.encode(), sample, True),
        ):
            result = SimpleNamespace(returncode=124, stdout=stdout, stderr="", timed_out=True, not_found=False)
            runner = RecordingRunner([(("/synthetic/tegrastats",), result)])
            with self.subTest(expected=expected, stdout=bool(stdout)), \
                    patch.object(context, "_tegrastats_binary", return_value=("/synthetic/tegrastats", True)), \
                    patch.object(context.tempfile, "TemporaryDirectory", return_value=nullcontext("/synthetic/scratch")), \
                    patch.object(context.safe, "read_small_file", return_value=logged):
                fact = context._telemetry(runner, Path("/synthetic"), "")
                self.assertIs(fact["value"], expected)
                self.assertEqual(fact["status"], "observed")
                self.assertNotIn("123/456MB", json.dumps(fact))

    def test_telemetry_requires_native_line_boundaries(self):
        sample = "RAM 123/456MB CPU [10%@100,off] GPU 78%"
        cases = [
            ("\ufffd" + separator + sample + "\n", "", False)
            for separator in ("\r", "\v", "\x1e", "\x85", "\u2028")
        ] + [
            ("", sample.replace(" CPU", " \x00 CPU"), False),
            ("\ufffd\u2028" + sample + "\n" + sample + "\r\n", "", True),
            ("", sample.replace("100,off", "100,\toff"), True),
        ]
        for logged, stdout, expected in cases:
            result = SimpleNamespace(returncode=124, stdout=stdout, stderr="", timed_out=True, not_found=False)
            runner = RecordingRunner([(("/synthetic/tegrastats",), result)])
            with self.subTest(logged=logged, stdout=stdout), \
                    patch.object(context, "_tegrastats_binary", return_value=("/synthetic/tegrastats", True)), \
                    patch.object(context.tempfile, "TemporaryDirectory", return_value=nullcontext("/synthetic/scratch")), \
                    patch.object(context.safe, "read_small_file", return_value=logged.encode()):
                fact = context._telemetry(runner, Path("/synthetic"), "")
                self.assertIs(fact["value"], expected)
                self.assertEqual(fact["status"], "observed")
                self.assertNotIn("123/456MB", json.dumps(fact))

    def test_summary_of_2026_12_04(self):
        with ContainerCase() as root:
            lines = summary(collect_context(RecordingRunner([]), root, **hooks_2026_12_04()))
        self.assertEqual(lines[0], "What this environment lets you do "
                                   "(read from this process, not verified about the host)")
        text = "\n".join(lines)
        for expected in (
            "  [!] This is a container: these facts describe it, not necessarily the device",
            "  [x] Admin rights: not checked (run with --check-sudo to check)",
            "  [x] Privileged operations: this process has no Linux capabilities",
            "  [x] Install Python packages: no venv or pip in this Python",
            "  [x] Run containers: Docker and containerd are installed but no daemon is reachable (no daemon socket",
            "  [ok] GPU device node access: reported character devices are openable; GPU execution not checked",
            "  [!] Clock: local time is UTC+05:30 (IST), not UTC",
            "  [!] Shared memory: /dev/shm is 64 MiB",
        ):
            self.assertIn(expected, text)
        for line in lines[1:-1]:
            self.assertRegex(line, r"^  \[(ok|x|!)\] ")
            if line.startswith("  [x]") and "not checked" not in line:
                self.assertIn("changes", line)
        for word in ("apt", "pip install", "apt-get", "systemctl", "\u2014", "\u2013"):
            self.assertNotIn(word, text)

    def test_cli_prints_summary_first(self):
        with ContainerCase() as root:
            record = collect_inventory(RecordingRunner([]), root, disk_usage=lambda p: SimpleNamespace(free=1),
                                       context_hooks=hooks_2026_12_04())
        with patch.object(cli, "collect_inventory", return_value=record):
            out = io.StringIO()
            self.assertEqual(cli.main(["device", "--inventory"], out=out), 0)
            lines = out.getvalue().splitlines()
            self.assertTrue(lines[0].startswith("What this environment lets you do"))
            self.assertIn("admin_without_password: UNKNOWN, not checked (use --check-sudo)", lines)
            out = io.StringIO()
            self.assertEqual(cli.main(["device", "--inventory", "--json"], out=out), 0)
            data = json.loads(out.getvalue())
        self.assertNotIn("What this environment", out.getvalue())
        self.assertEqual(data["inventory"]["schema_version"], 1)
        self.assertEqual(data["inventory"]["context"], "container")
        self.assertEqual(data["inventory"]["facts"]["gpu_device_nodes"]["status"], "observed")

    def test_sudo_is_never_run_without_the_option(self):
        runner = RecordingRunner([(("sudo",), ok())])
        with ContainerCase() as root:
            collect_context(runner, root, **hooks_2026_12_04())
            collect_inventory(runner, root, disk_usage=lambda p: SimpleNamespace(free=1),
                              context_hooks=hooks_2026_12_04())
        self.assertFalse([c for c in runner.calls if "sudo" in c[0]])
        runner = RecordingRunner([(("sudo",), ok())])
        out = io.StringIO()
        self.assertEqual(cli.main(["device", "--inventory", "--json"], out=out, runner=runner), 0)
        self.assertFalse([c for c in runner.calls if "sudo" in c[0]])
        self.assertEqual(json.loads(out.getvalue())["inventory"]["facts"]["admin_without_password"]["reason"],
                         "not checked (use --check-sudo)")

    def test_check_sudo_runs_only_sudo_n_true_with_a_timeout(self):
        for result, expected, status in ((ok(), True, "observed"), (bad("a password is required"), False, "observed"),
                                         (SimpleNamespace(returncode=-9, stdout="", stderr="", timed_out=True,
                                                          not_found=False), None, "unknown")):
            runner = RecordingRunner([(("sudo",), result)])
            with ContainerCase() as root:
                fact = collect_context(runner, root, check_sudo=True, **hooks_2026_12_04())["admin_without_password"]
            self.assertEqual(runner.calls, [["sudo", "-n", "true"]])
            self.assertEqual(runner.timeouts, [context.SUDO_TIMEOUT])
            self.assertLessEqual(context.SUDO_TIMEOUT, 10)
            self.assertEqual((fact["value"], fact["status"]), (expected, status))

    def test_check_sudo_does_not_turn_incomplete_command_receipts_into_privilege_facts(self):
        base = dict(returncode=0, stdout="", stderr="", timed_out=False, not_found=False)
        malformed = ({"returncode": False}, {"returncode": 0.0}, {"returncode": None},
                     {"timed_out": 0}, {"not_found": 0}, {"not_found": True},
                     {"timed_out": True, "not_found": True, "returncode": 127},
                     {"returncode": 126}, {"returncode": 127}, {"returncode": -9})
        for override in malformed:
            with self.subTest(override=override):
                result = SimpleNamespace(**dict(base, **override))
                runner = RecordingRunner([(("sudo",), result)])
                with ContainerCase() as root:
                    fact = collect_context(runner, root, check_sudo=True, **hooks_2026_12_04())["admin_without_password"]
                self.assertEqual(runner.calls, [["sudo", "-n", "true"]])
                self.assertEqual(runner.timeouts, [context.SUDO_TIMEOUT])
                self.assertIsNone(fact["value"])
                self.assertEqual(fact["status"], "unknown")

    def test_check_sudo_privilege_fact_requires_exact_bound_complete_receipt(self):
        for variant in ("empty", "wrong_command", "wrong_argument", "mutation", "nontext_argv",
                        "truncated", "nonbool_truncated", "nontext_stdout", "nontext_stderr",
                        "unrelated_denial", "unrelated_missing", "contradictory_missing",
                        "none_result", "list", "tuple", "denied", "missing", "timeout"):
            with self.subTest(variant=variant):
                calls = []
                def runner(argv, timeout):
                    calls.append(tuple(argv))
                    self.assertEqual(timeout, context.SUDO_TIMEOUT)
                    receipt = CmdResult(list(argv), 0)
                    if variant == "empty":
                        receipt.argv = []
                    elif variant == "wrong_command":
                        receipt.argv[0] = "other"
                    elif variant == "wrong_argument":
                        receipt.argv[-1] = "other"
                    elif variant == "mutation":
                        argv[-1] = "other"
                        receipt.argv = argv
                    elif variant == "nontext_argv":
                        receipt.argv[-1] = None
                    elif variant == "truncated":
                        receipt.truncated = True
                    elif variant == "nonbool_truncated":
                        receipt.truncated = 0
                    elif variant == "nontext_stdout":
                        receipt.stdout = None
                    elif variant == "nontext_stderr":
                        receipt.stderr = b"bad"
                    elif variant == "unrelated_denial":
                        receipt = CmdResult(["other"], 1, stderr="denied")
                    elif variant == "unrelated_missing":
                        receipt = CmdResult(["other"], 127, not_found=True)
                    elif variant == "contradictory_missing":
                        receipt = CmdResult(list(argv), 127, "unexpected", not_found=True)
                    elif variant == "none_result":
                        return None
                    elif variant == "tuple":
                        receipt.argv = tuple(argv)
                    elif variant == "denied":
                        receipt = CmdResult(list(argv), 1, stderr="password required")
                    elif variant == "missing":
                        receipt = CmdResult(list(argv), 127, not_found=True)
                    elif variant == "timeout":
                        receipt = CmdResult(list(argv), 124, timed_out=True)
                    return receipt
                with patch.object(context, "_binary_lookup", return_value=("/fixture/bin/sudo", True)):
                    fact = context._sudo(runner, Path("/fixture"), "/fixture/bin")
                expected = True if variant in ("list", "tuple") else False if variant in ("denied", "missing") else None
                self.assertEqual(fact["value"], expected)
                self.assertEqual(fact["status"], "observed" if expected is not None else "unknown")
                self.assertEqual(calls, [("sudo", "-n", "true")])

    def test_check_sudo_receipt_of_missing_binary_retains_unavailable_fact(self):
        result = SimpleNamespace(returncode=127, stdout="", stderr="", timed_out=False, not_found=True)
        runner = RecordingRunner([(("sudo",), result)])
        with ContainerCase() as root:
            fact = collect_context(runner, root, check_sudo=True, **hooks_2026_12_04())["admin_without_password"]
        self.assertEqual((fact["value"], fact["status"]), (False, "observed"))
        self.assertEqual(runner.calls, [["sudo", "-n", "true"]])

    def test_check_sudo_without_sudo_binary_runs_nothing(self):
        runner = RecordingRunner([])
        with tempfile.TemporaryDirectory() as directory:
            fact = collect_context(runner, Path(directory), check_sudo=True,
                                   **hooks_2026_12_04())["admin_without_password"]
        self.assertEqual(runner.calls, [])
        self.assertIs(fact["value"], False)

    def test_check_sudo_option_rules(self):
        err = io.StringIO()
        self.assertEqual(cli.main(["device", "--check-sudo"], out=io.StringIO(), err=err), 2)
        self.assertEqual(cli.main(["device", "--observe", "--check-sudo"], out=io.StringIO(), err=err), 2)
        runner = RecordingRunner([(("sudo",), bad("a password is required"))])
        with patch.object(context, "_binary_lookup", return_value=("/usr/bin/sudo", True)):
            self.assertEqual(cli.main(["device", "--inventory", "--check-sudo", "--json"], out=io.StringIO(),
                                      runner=runner), 0)
        self.assertEqual([c for c in runner.calls if c[0] == "sudo"], [["sudo", "-n", "true"]])

    def test_only_read_only_queries_are_run(self):
        allowed = {("dpkg-query", "-W"), ("nvpmodel", "-q"), ("opencv_version", "--verbose"), ("sudo", "-n")}
        opened = []
        real_open = os.open

        def recording_open(path, flags, *args):
            opened.append(flags)
            return real_open(path, flags, *args)

        def no_subprocess(*args, **kwargs):
            raise AssertionError("a subprocess was started outside the runner")

        for check_sudo in (False, True):
            runner = RecordingRunner([(("sudo",), ok())])
            with ContainerCase() as root, patch.object(context.os, "open", recording_open), \
                    patch.object(subprocess, "Popen", no_subprocess):
                collect_inventory(runner, root, disk_usage=lambda p: SimpleNamespace(free=1), check_sudo=check_sudo,
                                  context_hooks=hooks_2026_12_04())
            for call in runner.calls:
                self.assertIn(tuple(call[:2]), allowed, call)
                if call[0] == "sudo":
                    self.assertEqual(call, ["sudo", "-n", "true"])
            self.assertEqual(any(c[0] == "sudo" for c in runner.calls), check_sudo)
        self.assertTrue(opened)
        for flags in opened:
            self.assertEqual(flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND), 0)

    def test_capabilities_decoding(self):
        self.assertEqual(decode_capabilities(STATUS_NO_CAPS), [])
        self.assertEqual(decode_capabilities("CapEff:\t0000000000201000\n"), ["CAP_NET_ADMIN", "CAP_SYS_ADMIN"])
        self.assertEqual(len(decode_capabilities("CapEff:\t000001ffffffffff\n")), 41)
        self.assertEqual(decode_capabilities("CapEff:\t8000000000000000\n"), ["CAP_63"])
        for text in ("", "CapEff:\tzz\n", "CapEff:\t0\nCapEff:\t1\n", "CapEff:\t" + "f" * 17 + "\n"):
            self.assertIsNone(decode_capabilities(text))
        with tempfile.TemporaryDirectory() as directory:
            fact = collect_context(RecordingRunner([]), Path(directory), **hooks_2026_12_04())["capabilities"]
        self.assertEqual((fact["value"], fact["status"]), (None, "unknown"))

    def test_nearly_full_mask_still_reports_limited_capabilities(self):
        caps = [name for name in context.CAPABILITIES if name != "CAP_SYS_ADMIN"]
        caps.append("CAP_63")
        self.assertIn("Privileged operations: limited to", "\n".join(summary({"capabilities": {"value": caps}})))

    def test_python_wheels_observation_is_bounded_to_its_sources(self):
        for source, expected, status in (("contained", True, "observed"), ("missing", False, "observed"),
                                         ("external", None, "unknown"), ("bundled", True, "observed")):
            with self.subTest(source=source), tempfile.TemporaryDirectory() as directory:
                workspace = Path(directory)
                root = workspace / "target"
                root.mkdir()
                bundled = workspace / "interpreter/ensurepip"
                wheels = root / "usr/share/python-wheels"
                if source == "contained":
                    plant(root, {"usr/share/python-wheels/pip-1-py3-none-any.whl": ""})
                if source in ("external", "bundled"):
                    external = workspace / "foreign"
                    plant(external, {"pip-1-py3-none-any.whl": ""})
                    wheels.parent.mkdir(parents=True)
                    wheels.symlink_to(external, target_is_directory=True)
                if source == "bundled":
                    plant(bundled, {"_bundled/pip-1-py3-none-any.whl": ""})

                def find_spec(name):
                    if name == "ensurepip":
                        return SimpleNamespace(origin=str(bundled / "__init__.py"))
                    return object() if name == "venv" else None

                enumerated = []
                iterdir = Path.iterdir

                def record_iterdir(path):
                    enumerated.append(path)
                    return iterdir(path)

                with patch.object(Path, "iterdir", record_iterdir):
                    facts = collect_context(RecordingRunner([]), root, **hooks_2026_12_04(find_spec=find_spec))
                fact = facts["python_environments"]
                self.assertEqual(fact["value"], {"venv": True, "ensurepip": expected, "pip": False})
                self.assertEqual(fact["status"], status)
                if source == "external":
                    self.assertNotIn(wheels, enumerated)
                    self.assertIn("/usr/share/python-wheels", fact["reason"])
                    self.assertNotIn(str(workspace), fact["reason"])
                    self.assertIn("venv with ensurepip availability is unknown", "\n".join(summary(facts)))

    def test_python_wheels_require_contained_regular_metadata_and_keep_unknown(self):
        for source, expected in (("foreign-leaf", None), ("directory-leaf", False),
                                 ("denied-bundled", None), ("contained-leaf", True),
                                 ("denied-then-contained", True), ("foreign-then-contained", True)):
            with self.subTest(source=source), tempfile.TemporaryDirectory() as directory:
                workspace = Path(directory)
                root = workspace / "target"
                target = root / "usr/share/python-wheels"
                interpreter = workspace / "interpreter/ensurepip"
                bundled = interpreter / "_bundled"
                target.mkdir(parents=True)
                bundled.mkdir(parents=True)
                leaf = target / "pip-a.whl"
                if source in ("foreign-leaf", "foreign-then-contained"):
                    foreign = workspace / "foreign.whl"
                    foreign.touch()
                    leaf.symlink_to(foreign)
                if source == "directory-leaf":
                    leaf.mkdir()
                if source in ("contained-leaf", "denied-then-contained", "foreign-then-contained"):
                    wheel = target / "wheel-data"
                    wheel.touch()
                    (target / "pip-z.whl").symlink_to(wheel)

                def find_spec(name):
                    if name == "ensurepip":
                        return SimpleNamespace(origin=str(interpreter / "__init__.py"))
                    return object() if name in ("venv", "pip") else None

                iterdir = Path.iterdir

                def read_directory(path):
                    if path == bundled and source.startswith("denied-"):
                        raise PermissionError("synthetic private interpreter path")
                    if path == target:
                        return iter(sorted(iterdir(path)))
                    return iterdir(path)

                with patch.object(Path, "iterdir", read_directory):
                    facts = collect_context(RecordingRunner([]), root, **hooks_2026_12_04(find_spec=find_spec))
                fact = facts["python_environments"]
                self.assertEqual(fact["value"], {"venv": True, "ensurepip": expected, "pip": True})
                self.assertEqual(fact["status"], "unknown" if expected is None else "observed")
                if expected is None:
                    self.assertIn("permission denied" if source == "denied-bundled" else "OutsideRootError", fact["reason"])
                    self.assertNotIn(str(workspace), fact["reason"])
                    self.assertIn("venv with ensurepip availability is unknown", "\n".join(summary(facts)))

    def test_ensurepip_only_uses_one_specification_lookup_and_distinguishes_refusal(self):
        for mode, expected in (("missing", False), ("import-refused", None), ("origin-error", None),
                               ("permission-refused", None), ("virtual-origin", None),
                               ("one-observed-origin", True), ("virtual-with-target-wheel", True)):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                if mode in ("one-observed-origin", "virtual-with-target-wheel"):
                    plant(root, {"usr/share/python-wheels/pip-1-py3-none-any.whl": ""})
                calls = []

                def find_spec(name):
                    if name != "ensurepip":
                        return object() if name == "venv" else None
                    calls.append(name)
                    if mode == "missing":
                        return None
                    if mode == "import-refused":
                        raise ImportError("private fixture path")
                    if mode == "origin-error":
                        raise ValueError("private fixture path")
                    if mode == "permission-refused":
                        raise PermissionError("private fixture path")
                    if mode.startswith("virtual"):
                        return SimpleNamespace(origin="frozen")
                    return SimpleNamespace(origin=str(root / "ensurepip/__init__.py"))

                facts = collect_context(RecordingRunner([]), root, **hooks_2026_12_04(find_spec=find_spec))
                fact = facts["python_environments"]
                self.assertEqual(fact["value"], {"venv": True, "ensurepip": expected, "pip": False})
                self.assertEqual(fact["status"], "unknown" if expected is None else "observed")
                self.assertEqual(calls, ["ensurepip"])
                if expected is None:
                    self.assertNotIn("private fixture path", fact["reason"])
                    self.assertIn("venv with ensurepip availability is unknown", "\n".join(summary(facts)))

    def test_venv_and_pip_keep_specification_refusal_unknown_with_a_confirmed_wheel(self):
        for name in ("venv", "pip"):
            for refused in (ImportError, ValueError, PermissionError):
                with self.subTest(name=name, refused=refused.__name__), tempfile.TemporaryDirectory() as directory:
                    root = Path(directory)
                    plant(root, {"usr/share/python-wheels/pip-1-py3-none-any.whl": ""})

                    def find_spec(checked):
                        if checked == name:
                            raise refused("private fixture lookup")
                        return SimpleNamespace(origin="frozen")

                    facts = collect_context(RecordingRunner([]), root, **hooks_2026_12_04(find_spec=find_spec))
                    fact = facts["python_environments"]
                    self.assertEqual(fact["value"], {**dict.fromkeys(("venv", "pip", "ensurepip"), True), name: None})
                    self.assertEqual(fact["status"], "unknown")
                    self.assertIn(f"{name} module lookup unavailable", fact["reason"])
                    self.assertNotIn("private fixture lookup", fact["reason"])
                    self.assertIn("availability is unknown", "\n".join(summary(facts)))

    def test_host_like_case(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plant(root, {"proc/self/status": "CapEff:\t000001ffffffffff\n", "dev/nvmap": ""},
                  executables=("usr/bin/docker",))
            sock_path = root / "var/run/docker.sock"
            sock_path.parent.mkdir(parents=True)
            server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                server.bind(str(sock_path))
                server.listen(1)
                facts = collect_context(RecordingRunner([]), root, **hooks_2026_12_04(
                    find_spec=lambda name: object() if name != "ensurepip" else None,
                    statvfs=lambda p: SimpleNamespace(f_frsize=4096, f_blocks=1024 * 1024),
                    now=lambda: datetime(2026, 12, 4, 12, 40, tzinfo=timezone.utc)))
            finally:
                server.close()
        self.assertIs(facts["container"]["value"], False)
        self.assertEqual(facts["container_runtime"]["value"]["sockets"]["/var/run/docker.sock"], "reachable")
        self.assertIs(facts["container_runtime"]["value"]["daemon_reachable"], True)
        self.assertEqual(facts["python_environments"]["value"], {"venv": True, "ensurepip": False, "pip": True})
        self.assertEqual(facts["gpu_device_nodes"]["value"]["/dev/nvmap"], "openable")
        text = "\n".join(summary(facts))
        for expected in ("[!] No container marker found", "[ok] Privileged operations: all capabilities recognised by this inventory are effective",
                         "[ok] Install Python packages: pip is available", "[ok] Run containers",
                         "[!] GPU device node access: not established for all expected nodes",
                         "[ok] Clock: local time is UTC", "[ok] Shared memory: /dev/shm is 4 GiB"):
            self.assertIn(expected, text)

    def test_gpu_node_metadata_rejects_regular_files_and_preserves_unknowns(self):
        root = Path("/staged")
        states = {
            "nvhost-ctrl-gpu": stat.S_IFREG,
            "nvidia0": FileNotFoundError(),
            "nvidiactl": PermissionError(13, "Permission denied"),
            "nvmap": OSError(5, "Input/output error"),
        }
        attempted = []

        def stat_path(path):
            value = states[path.name]
            if isinstance(value, OSError):
                raise value
            return SimpleNamespace(st_mode=value)

        nodes = context._gpu_device_nodes(root, attempted.append, stat_path)
        self.assertEqual(nodes, {
            "/dev/nvhost-ctrl-gpu": "not a character device",
            "/dev/nvidia0": "absent",
            "/dev/nvidiactl": "metadata unreadable: permission denied",
            "/dev/nvmap": "metadata unreadable: Input/output error",
        })
        self.assertEqual(attempted, [])
        text = "\n".join(summary({"gpu_device_nodes": {"value": nodes}}))
        self.assertNotIn("[ok] GPU device node access", text)
        self.assertIn("not a character device", text)
        self.assertIn("metadata unreadable", text)

        states["nvhost-ctrl-gpu"] = stat.S_IFCHR
        nodes = context._gpu_device_nodes(root, attempted.append, stat_path)
        self.assertEqual(attempted, [root / "dev/nvhost-ctrl-gpu"])
        self.assertEqual(nodes["/dev/nvhost-ctrl-gpu"], "openable")

    def test_gpu_node_receipts_validate_root_before_metadata_or_open(self):
        for source in ("dev", "dev/nvidia0"):
            for kind in ("contained", "escape_absolute", "escape_relative", "escape_dangling"):
                with self.subTest(source=source, kind=kind), tempfile.TemporaryDirectory() as directory:
                    base = Path(directory)
                    root = base / "inside"
                    plant(root, {"dev/nvidia0": "fixture", "dev/nvmap": "fixture"})
                    receipt = root / source
                    target = (root if kind == "contained" else base) / "receipt"
                    receipt.rename(base / "unused" if kind == "escape_dangling" else target)
                    receipt.symlink_to(os.path.relpath(target, receipt.parent)
                                       if kind == "escape_relative" else target)
                    reads, opens = [], []
                    def metadata(path):
                        reads.append(Path(path).resolve())
                        path.stat()
                        return SimpleNamespace(st_mode=stat.S_IFCHR)
                    def opener(path):
                        opens.append(Path(path).resolve())
                    nodes = context._gpu_device_nodes(root, opener, metadata)
                    if kind == "contained":
                        self.assertEqual(nodes["/dev/nvidia0"], "openable")
                        self.assertEqual(nodes["/dev/nvmap"], "openable")
                        self.assertEqual(len(opens), 2)
                    else:
                        self.assertIn("OutsideRootError", nodes["/dev/nvidia0"])
                        if source == "dev":
                            self.assertFalse(opens)
                            self.assertFalse(reads)
                        else:
                            self.assertEqual(nodes["/dev/nvmap"], "openable")
                            self.assertEqual(opens, [root / "dev/nvmap"])
                        self.assertFalse(any(path == target or target in path.parents for path in reads + opens))

    def test_context_inventory_keeps_contained_gpu_node_but_not_escaped_peer(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            root = base / "inside"
            plant(root, {"dev/nvmap": "fixture"})
            outside = base / "foreign"
            outside.touch()
            (root / "dev/nvidia0").symlink_to(outside)
            opened = []
            facts = collect_context(RecordingRunner([]), root, **hooks_2026_12_04(
                opener=opened.append, connect=lambda path: self.fail("unexpected connect"),
                list_fds=fds({}), own_pid=1))
            nodes = facts["gpu_device_nodes"]["value"]
            self.assertEqual(nodes["/dev/nvmap"], "openable")
            self.assertIn("OutsideRootError", nodes["/dev/nvidia0"])
            self.assertEqual(opened, [root / "dev/nvmap"])

    def test_socket_metadata_separates_absence_from_failed_inspection(self):
        root = Path("/staged")
        attempted = []

        def unknown(path):
            if path.name == "docker.sock":
                raise PermissionError(13, "Permission denied")
            raise OSError(5, "Input/output error")

        with patch.object(context, "_binary_lookup", return_value=("/usr/bin/runtime", True)):
            report = context._container_runtime(root, "/usr/bin", attempted.append, unknown)
            self.assertEqual(report["sockets"], {
                "/var/run/docker.sock": "metadata unreadable: permission denied",
                "/run/containerd/containerd.sock": "metadata unreadable: Input/output error",
            })
            self.assertIsNone(report["daemon_reachable"])
            text = "\n".join(summary({"container_runtime": {"value": report}}))
            self.assertIn("[!] Run containers: daemon reachability not established", text)
            self.assertNotIn("no daemon socket", text)
            self.assertEqual(attempted, [])

            def partly_reachable(path):
                if path.name == "docker.sock":
                    raise FileNotFoundError()
                return SimpleNamespace(st_mode=stat.S_IFSOCK)

            report = context._container_runtime(root, "/usr/bin", attempted.append, partly_reachable)
        self.assertEqual(report["sockets"]["/var/run/docker.sock"], "absent")
        self.assertTrue(report["daemon_reachable"])
        self.assertEqual(attempted, [root / "run/containerd/containerd.sock"])

    def test_incomplete_or_invalid_stat_metadata_is_unknown_for_sockets_and_devices(self):
        for observation in (None, SimpleNamespace(), SimpleNamespace(st_mode=True),
                            SimpleNamespace(st_mode=-1), SimpleNamespace(st_mode=1 << 80),
                            SimpleNamespace(st_mode="socket")):
            with self.subTest(observation=observation), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                connected, opened = [], []

                def metadata(path):
                    if path.name in {"docker.sock", "nvidia0"}:
                        return observation
                    if path.name == "containerd.sock":
                        return SimpleNamespace(st_mode=stat.S_IFREG)
                    if path.name == "nvmap":
                        return SimpleNamespace(st_mode=stat.S_IFCHR)
                    raise FileNotFoundError()

                facts = collect_context(RecordingRunner([]), root, **hooks_2026_12_04(
                    stat_path=metadata, connect=connected.append, opener=opened.append,
                    list_fds=fds({}), own_pid=1))
                runtime = facts["container_runtime"]
                self.assertEqual(runtime["status"], "unknown")
                self.assertIsNone(runtime["value"]["daemon_reachable"])
                self.assertEqual(runtime["value"]["sockets"], {
                    "/var/run/docker.sock": "metadata unreadable: invalid file mode",
                    "/run/containerd/containerd.sock": "not a socket",
                })
                nodes = facts["gpu_device_nodes"]["value"]
                self.assertEqual(nodes["/dev/nvidia0"], "metadata unreadable: invalid file mode")
                self.assertEqual(nodes["/dev/nvmap"], "openable")
                self.assertEqual(connected, [])
                self.assertEqual(opened, [root / "dev/nvmap"])

    def test_stat_metadata_requires_defined_file_type_bits(self):
        for mode in (0, 0o644, 0xFFFF):
            for peer_mode in (stat.S_IFREG, stat.S_IFSOCK):
                with self.subTest(mode=mode, peer=peer_mode), tempfile.TemporaryDirectory() as directory:
                    root = Path(directory)
                    connected, opened = [], []
                    modes = {"docker.sock": mode, "containerd.sock": peer_mode,
                             "nvidia0": mode, "nvmap": stat.S_IFCHR | 0o660}

                    def metadata(path):
                        if path.name not in modes:
                            raise FileNotFoundError()
                        return SimpleNamespace(st_mode=modes[path.name])

                    facts = collect_context(RecordingRunner([]), root, **hooks_2026_12_04(
                        stat_path=metadata, connect=connected.append, opener=opened.append,
                        list_fds=fds({}), own_pid=1))
                    runtime = facts["container_runtime"]
                    value = runtime["value"]
                    self.assertEqual(value["sockets"]["/var/run/docker.sock"],
                                     "metadata unreadable: invalid file mode")
                    if peer_mode == stat.S_IFSOCK:
                        self.assertEqual(runtime["status"], "observed")
                        self.assertIs(value["daemon_reachable"], True)
                        self.assertEqual(connected, [root / "run/containerd/containerd.sock"])
                    else:
                        self.assertEqual(runtime["status"], "unknown")
                        self.assertIsNone(value["daemon_reachable"])
                        self.assertEqual(value["sockets"]["/run/containerd/containerd.sock"], "not a socket")
                        self.assertEqual(connected, [])
                    nodes = facts["gpu_device_nodes"]["value"]
                    self.assertEqual(nodes["/dev/nvidia0"], "metadata unreadable: invalid file mode")
                    self.assertEqual(nodes["/dev/nvmap"], "openable")
                    self.assertEqual(opened, [root / "dev/nvmap"])

    def test_socket_metadata_gaps_keep_aggregate_unknown_unless_a_peer_connects(self):
        for peer, expected in (("absent", None), ("reachable", True)):
            with self.subTest(peer=peer), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                attempted = []

                def metadata(path):
                    if path.name == "docker.sock":
                        raise PermissionError(13, "unavailable socket metadata")
                    if path.name == "containerd.sock" and peer == "reachable":
                        return SimpleNamespace(st_mode=stat.S_IFSOCK)
                    raise FileNotFoundError()

                facts = collect_context(RecordingRunner([]), root, **hooks_2026_12_04(
                    stat_path=metadata, connect=attempted.append, list_fds=fds({}), own_pid=1))
                fact = facts["container_runtime"]
                self.assertIs(fact["value"]["daemon_reachable"], expected)
                self.assertEqual(fact["status"], "unknown" if expected is None else "observed")
                self.assertEqual(attempted, [] if expected is None else [root / "run/containerd/containerd.sock"])
                self.assertNotIn("unavailable socket metadata", str(fact))
                if expected is None:
                    self.assertIn("daemon reachability not established", fact["reason"])

    def test_runtime_socket_receipts_validate_root_before_metadata_or_connect(self):
        for endpoint in context.RUNTIME_SOCKETS:
            for source in (endpoint.lstrip("/"), str(Path(endpoint.lstrip("/")).parent)):
                for kind in ("contained", "escape_absolute", "escape_relative", "escape_dangling"):
                    with self.subTest(endpoint=endpoint, source=source, kind=kind), tempfile.TemporaryDirectory() as directory:
                        base = Path(directory)
                        root = base / "inside"
                        plant(root, {socket_path.lstrip("/"): "fixture" for socket_path in context.RUNTIME_SOCKETS})
                        receipt = root / source
                        target = (root if kind == "contained" else base) / "receipt"
                        receipt.rename(base / "unused" if kind == "escape_dangling" else target)
                        receipt.symlink_to(os.path.relpath(target, receipt.parent)
                                           if kind == "escape_relative" else target)
                        reads, connects = [], []
                        def metadata(path):
                            reads.append(Path(path).resolve())
                            path.stat()
                            return SimpleNamespace(st_mode=stat.S_IFSOCK)
                        def connect(path):
                            connects.append(Path(path).resolve())
                        report = context._container_runtime(root, "/fixture/bin", connect, metadata)
                        other = next(path for path in context.RUNTIME_SOCKETS if path != endpoint)
                        self.assertEqual(report["sockets"][other], "reachable")
                        self.assertTrue(report["daemon_reachable"])
                        if kind == "contained":
                            self.assertEqual(report["sockets"][endpoint], "reachable")
                            self.assertEqual(len(connects), 2)
                        else:
                            self.assertIn("OutsideRootError", report["sockets"][endpoint])
                            self.assertEqual(connects, [root / other.lstrip("/")])
                            self.assertFalse(any(path == target or target in path.parents for path in reads + connects))

    def test_peripheral_enumeration_stays_inside_alternate_root(self):
        usb = "sys/bus/usb/devices"
        for source in ("dev", usb, usb + "/1-1", usb + "/1-1/idVendor"):
            for kind in ("contained", "escape_absolute", "escape_relative", "escape_dangling"):
                with self.subTest(source=source, kind=kind), tempfile.TemporaryDirectory() as directory:
                    base = Path(directory)
                    root = base / "inside"
                    plant(root, {"dev/video0": "fixture", "dev/video2": "fixture", "dev/notvideo": "",
                                 usb + "/1-1/idVendor": "abcd", usb + "/1-2/idVendor": "1234",
                                 usb + "/interface/other": ""})
                    receipt = root / source
                    target = (root if kind == "contained" else base) / "receipt"
                    receipt.rename(base / "unused" if kind == "escape_dangling" else target)
                    receipt.symlink_to(os.path.relpath(target, receipt.parent)
                                       if kind == "escape_relative" else target)
                    listed, inspected = [], []
                    original_list = Path.iterdir
                    original_stat = Path.stat
                    def listing(path):
                        listed.append(path.resolve())
                        return original_list(path)
                    def metadata(path, *args, **kwargs):
                        inspected.append(Path(os.path.realpath(path)))
                        return original_stat(path, *args, **kwargs)
                    with patch.object(Path, "iterdir", listing), patch.object(Path, "stat", metadata):
                        cameras = context._cameras(root)
                        usb_count = context._usb_devices(root)
                    expected_cameras = None if source == "dev" and kind != "contained" else ["/dev/video0", "/dev/video2"]
                    expected_usb = None if source != "dev" and kind != "contained" else 2
                    self.assertEqual(cameras, expected_cameras)
                    self.assertEqual(usb_count, expected_usb)
                    if kind.startswith("escape"):
                        self.assertFalse(any(path == target or target in path.parents for path in listed + inspected))

    def test_camera_names_only_do_not_follow_device_target(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            root = base / "inside"
            (root / "dev").mkdir(parents=True)
            (root / "dev/video7").symlink_to(base / "unreadable")
            with patch.object(Path, "exists", side_effect=AssertionError("camera target inspected")):
                self.assertEqual(context._cameras(root), ["/dev/video7"])

    def test_usb_count_requires_a_regular_observed_vendor_attribute(self):
        for kind, expected in (("file", 2), ("directory", 1), ("absent", 1), ("denied", None), ("io", None)):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                usb = "sys/bus/usb/devices"
                plant(root, {usb + "/1-1/idVendor": "secret fixture", usb + "/1-2/other": ""})
                other = root / usb / "1-2/idVendor"
                if kind == "file":
                    other.touch()
                elif kind == "directory":
                    other.mkdir()
                calls = []

                original_stat = Path.stat

                def metadata(path, *args, **kwargs):
                    if path.name == "idVendor":
                        calls.append(path)
                    if path == other and kind in ("denied", "io"):
                        error = PermissionError if kind == "denied" else OSError
                        raise error("private fixture diagnostic")
                    return original_stat(path, *args, **kwargs)

                with patch.object(Path, "read_text", side_effect=AssertionError("vendor ID content read")), \
                        patch.object(Path, "stat", metadata):
                    value = context._usb_devices(root)
                self.assertEqual(value, expected)
                self.assertIn(other, calls)

    def test_usb_count_does_not_repeat_aliases_to_one_vendor_attribute(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            usb = root / "sys/bus/usb/devices"
            plant(root, {"sys/devices/usb/first/idVendor": "0955", "sys/devices/usb/second/idVendor": "0955"})
            usb.mkdir(parents=True)
            (usb / "1-1").symlink_to(root / "sys/devices/usb/first", target_is_directory=True)
            (usb / "1-2").symlink_to(root / "sys/devices/usb/second", target_is_directory=True)
            (usb / "alias-of-1-1").symlink_to("1-1", target_is_directory=True)
            with patch.object(Path, "read_text", side_effect=AssertionError("vendor ID content read")):
                self.assertEqual(context._usb_devices(root), 2)

    def test_resource_limits_keep_observed_soft_limit_when_peer_is_unknown(self):
        for state in ("unsupported", "denied", "invalid", "unlimited"):
            with self.subTest(state=state), tempfile.TemporaryDirectory() as directory:
                constants = SimpleNamespace(RLIMIT_NOFILE=1, RLIM_INFINITY=-1)
                if state != "unsupported":
                    constants.RLIMIT_NPROC = 2

                def soft_limit(number):
                    if number == constants.RLIMIT_NOFILE:
                        return 256, 512
                    if state == "denied":
                        raise PermissionError("private fixture")
                    return (True, 512) if state == "invalid" else (-1, -1)

                with patch.dict("sys.modules", {"resource": constants}):
                    fact = collect_context(RecordingRunner([]), Path(directory), **hooks_2026_12_04(
                        getrlimit=soft_limit, list_fds=fds({}), own_pid=1))["limits"]
                if state == "unlimited":
                    self.assertEqual(fact["value"], {"open_files": 256, "processes": None})
                    self.assertEqual(fact["status"], "observed")
                else:
                    self.assertEqual(fact["value"], {"open_files": 256})
                    self.assertEqual(fact["status"], "unknown")
                    self.assertIn("processes", fact["reason"])
                    self.assertNotIn("private fixture", fact["reason"])

    def test_inventory_peripheral_refusal_is_unknown_not_zero(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            root = base / "inside"
            plant(root, {"dev/video0": "fixture", "sys/bus/usb/devices/1-1/idVendor": "abcd"})
            source = root / "sys/bus/usb/devices/1-1/idVendor"
            outside = base / "foreign"
            source.rename(outside)
            source.symlink_to(outside)
            facts = collect_context(RecordingRunner([]), root, **hooks_2026_12_04(list_fds=fds({}), own_pid=1))
            self.assertEqual(facts["cameras"]["value"], ["/dev/video0"])
            self.assertEqual((facts["usb_devices"]["value"], facts["usb_devices"]["status"]), (None, "unknown"))

    def test_unopenable_nodes_and_unreadable_sources(self):
        def refuse(path):
            raise PermissionError(13, "Permission denied")

        def no_statvfs(path):
            raise OSError("gone")

        with ContainerCase() as root:
            facts = collect_context(RecordingRunner([]), root, **hooks_2026_12_04(opener=refuse, statvfs=no_statvfs))
        self.assertEqual(set(facts["gpu_device_nodes"]["value"].values()), {"permission denied"})
        self.assertEqual(facts["shm_total_bytes"]["status"], "unknown")
        text = "\n".join(summary(facts))
        self.assertIn("[!] GPU device node access: not established for all expected nodes", text)
        self.assertIn("[!] Shared memory: /dev/shm could not be read", text)

FREQ, TEMP, TRIP = "1234567", "76543", "98765"  # distinctive figures that must never be reported


def board_sysfs(cpu_min=FREQ, gpu_min=FREQ, temp="45000", emc="1"):
    """An Orin-like sysfs: six online cores and one offline, the ga10b GPU, the EMC lock flag, two thermal zones."""
    files = {}
    for n in range(6):
        files[f"sys/devices/system/cpu/cpu{n}/cpufreq/scaling_min_freq"] = (cpu_min if n == 0 else FREQ) + "\n"
        files[f"sys/devices/system/cpu/cpu{n}/cpufreq/scaling_max_freq"] = FREQ + "\n"
    files["sys/devices/system/cpu/cpu6/online"] = "0\n"
    files["sys/class/devfreq/17000000.ga10b/min_freq"] = gpu_min + "\n"
    files["sys/class/devfreq/17000000.ga10b/max_freq"] = FREQ + "\n"
    files["sys/class/devfreq/other.emc/min_freq"] = "1\n"  # not a GPU: ignored
    files["sys/class/devfreq/other.emc/max_freq"] = "2\n"
    if emc is not None:
        files["sys/kernel/debug/bpmp/debug/clk/emc/mrq_rate_locked"] = emc + "\n"
    for n, (kind, t) in enumerate((("cpu-thermal", "40000"), ("gpu-thermal", temp))):
        zone = f"sys/class/thermal/thermal_zone{n}/"
        files[zone + "type"] = kind + "\n"
        files[zone + "temp"] = t + "\n"
        files[zone + "trip_point_0_type"] = "active\n"
        files[zone + "trip_point_0_temp"] = "30000\n"  # a fan trip: not throttling
        files[zone + "trip_point_1_type"] = "passive\n"
        files[zone + "trip_point_1_temp"] = TRIP + "\n"
    return files


def fds(table):
    """A list_fds hook: pid -> list of link targets, or an exception to raise."""
    def list_fds(pid_dir):
        answer = table.get(pid_dir.name, [])
        if isinstance(answer, Exception):
            raise answer
        return answer
    return list_fds


class BoardStateTests(unittest.TestCase):
    """Clock lock, thermal throttling and other GPU users (#229), from planted sysfs and procfs."""

    def collect(self, files, pids=(), **hooks):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plant(root, files)
            for pid in pids:
                (root / "proc" / pid).mkdir(parents=True, exist_ok=True)
            hooks.setdefault("list_fds", fds({}))
            hooks.setdefault("own_pid", 1)
            return collect_context(RecordingRunner([]), root, **hooks_2026_12_04(**hooks))

    def test_locked_and_cool_board(self):
        facts = self.collect(board_sysfs())
        self.assertEqual(facts["clocks_locked"]["value"], {"cpu": True, "gpu": True, "emc": True})
        self.assertEqual(facts["throttling"]["value"],
                         {"zones_compared": 2, "zones_not_comparable": 0, "zones_without_relevant_trip": 0,
                          "zones_at_or_above_trip": []})
        text = "\n".join(summary(facts))
        self.assertIn("[ok] Clocks: CPU and GPU and EMC locked at their maximum", text)
        self.assertIn("[ok] Thermal trip points: none crossed (2 zones compared); other throttling causes not checked",
                      text)

    def test_clocks_receipts_stay_inside_alternate_root(self):
        candidates = (
            ("cpu", "sys/devices/system/cpu"),
            ("cpu", "sys/devices/system/cpu/cpu0"),
            ("cpu", "sys/devices/system/cpu/cpu0/cpufreq/scaling_min_freq"),
            ("cpu", "sys/devices/system/cpu/cpu6/online"),
            ("gpu", "sys/class/devfreq"),
            ("gpu", "sys/class/devfreq/17000000.ga10b"),
            ("gpu", "sys/class/devfreq/17000000.ga10b/min_freq"),
            ("emc", "sys/kernel/debug/bpmp/debug/clk/emc/mrq_rate_locked"),
        )
        for domain, source in candidates:
            for kind in ("contained", "escape_absolute", "escape_relative", "escape_dangling"):
                with self.subTest(domain=domain, source=source, kind=kind), tempfile.TemporaryDirectory() as directory:
                    base = Path(directory)
                    root = base / "inside"
                    plant(root, board_sysfs())
                    receipt = root / source
                    target = (root if kind == "contained" else base) / "receipt"
                    receipt.rename(base / "unused" if kind == "escape_dangling" else target)
                    receipt.symlink_to(os.path.relpath(target, receipt.parent)
                                       if kind == "escape_relative" else target)
                    accesses = []
                    read = context._read_sys
                    list_dir = Path.iterdir
                    def trace_read(path):
                        accesses.append(Path(path).resolve())
                        return read(path)
                    def trace_dir(path):
                        accesses.append(path.resolve())
                        return list_dir(path)
                    with patch.object(Path, "iterdir", trace_dir):
                        fact = context._clocks_fact(root, trace_read)
                    if kind == "contained":
                        self.assertEqual(fact["status"], "observed")
                        self.assertEqual(fact["value"], {"cpu": True, "gpu": True, "emc": True})
                    else:
                        self.assertEqual(fact["status"], "unknown")
                        self.assertIsInstance(fact["value"][domain], str)
                        self.assertIn("OutsideRootError", fact["reason"])
                        self.assertFalse(any(path == target or target in path.parents for path in accesses))
                        for other in ("cpu", "gpu", "emc"):
                            if other != domain:
                                self.assertIs(fact["value"][other], True)

    def test_clock_refusal_keeps_independent_unlocked_pair(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            root = base / "inside"
            plant(root, board_sysfs(cpu_min="729600"))
            target = base / "foreign"
            receipt = root / "sys/devices/system/cpu/cpu1/cpufreq/scaling_min_freq"
            receipt.rename(target)
            receipt.symlink_to(target)
            facts = collect_context(RecordingRunner([]), root, **hooks_2026_12_04(list_fds=fds({}), own_pid=1))
            fact = facts["clocks_locked"]
            self.assertEqual(fact["status"], "unknown")
            self.assertIs(fact["value"]["cpu"], False)
            self.assertIn("cpu1", fact["reason"])
            self.assertIn("OutsideRootError", fact["reason"])
            self.assertIs(fact["value"]["gpu"], True)
            self.assertIs(fact["value"]["emc"], True)

    def test_unlocked_clocks_say_what_would_change_it(self):
        for kwargs, domain in (({"cpu_min": "729600"}, "CPU"), ({"gpu_min": "306000"}, "GPU"),
                               ({"emc": "0"}, "EMC")):
            with self.subTest(domain=domain):
                facts = self.collect(board_sysfs(**kwargs))
                self.assertIs(facts["clocks_locked"]["value"][domain.lower()], False)
                self.assertEqual(facts["clocks_locked"]["status"], "observed")
                self.assertIn(f"[!] Clocks: {domain} not locked, so timings taken now vary with frequency scaling "
                              "(changes if someone with admin rights runs jetson_clocks)", "\n".join(summary(facts)))

    def test_hosted_container_with_debugfs_denied(self):
        def read(path):
            if "bpmp" in str(path):
                raise PermissionError(errno.EACCES, "Permission denied")
            return context._read_sys(path)

        facts = self.collect(board_sysfs(), read_sys=read)
        self.assertEqual(facts["clocks_locked"]["value"], {"cpu": True, "gpu": True, "emc": "permission denied"})
        self.assertIn("[!] Clocks: CPU and GPU locked; not established for EMC permission denied",
                      "\n".join(summary(facts)))
        self.assertEqual(facts["clocks_locked"]["status"], "unknown")
        self.assertEqual(facts["clocks_locked"]["reason"], "incomplete: emc permission denied")

    def test_nothing_readable_is_unknown_with_reasons(self):
        facts = self.collect({})
        for name in ("clocks_locked", "throttling"):
            self.assertEqual(facts[name]["status"], "unknown", name)
            self.assertIsNone(facts[name]["value"], name)
        self.assertEqual(facts["clocks_locked"]["reason"], "cpu cores absent; gpu absent; emc absent")
        self.assertEqual(facts["throttling"]["reason"], "absent")
        files = board_sysfs()
        files["sys/devices/system/cpu/cpu0/cpufreq/scaling_min_freq"] = "fast\n"
        self.assertEqual(self.collect(files)["clocks_locked"]["value"]["cpu"], "cpu0 invalid frequency pair")

    def test_a_zone_at_its_passive_trip_is_throttling(self):
        facts = self.collect(board_sysfs(temp=TRIP))
        self.assertEqual(facts["throttling"]["value"]["zones_at_or_above_trip"], ["gpu-thermal"])
        self.assertIn("[!] Thermal trip points: gpu-thermal at or above a passive, hot or critical trip point; the "
                      "board may be throttling, so timings taken now are not representative", "\n".join(summary(facts)))

    def test_thermal_receipts_stay_inside_alternate_root(self):
        thermal = "sys/class/thermal"
        sources = (thermal, thermal + "/thermal_zone0", thermal + "/thermal_zone0/type",
                   thermal + "/thermal_zone0/temp", thermal + "/thermal_zone0/trip_point_1_type",
                   thermal + "/thermal_zone0/trip_point_1_temp")
        for source in sources:
            for kind in ("contained", "escape_absolute", "escape_relative", "escape_dangling"):
                with self.subTest(source=source, kind=kind), tempfile.TemporaryDirectory() as directory:
                    base = Path(directory)
                    root = base / "inside"
                    plant(root, board_sysfs(temp=TRIP))
                    receipt = root / source
                    target = (root if kind == "contained" else base) / "receipt"
                    receipt.rename(base / "unused" if kind == "escape_dangling" else target)
                    receipt.symlink_to(os.path.relpath(target, receipt.parent)
                                       if kind == "escape_relative" else target)
                    accesses = []
                    read = context._read_sys
                    list_dir = Path.iterdir
                    def trace_read(path):
                        accesses.append(Path(path).resolve())
                        return read(path)
                    def trace_dir(path):
                        accesses.append(path.resolve())
                        return list_dir(path)
                    with patch.object(Path, "iterdir", trace_dir):
                        value, gaps = context._throttling(root, trace_read)
                    if kind == "contained":
                        self.assertEqual(gaps, [])
                        self.assertEqual(value, {"zones_compared": 2, "zones_not_comparable": 0,
                                                 "zones_without_relevant_trip": 0,
                                                 "zones_at_or_above_trip": ["gpu-thermal"]})
                    elif source == thermal:
                        self.assertIsNone(value)
                        self.assertTrue(any("OutsideRootError" in gap for gap in gaps))
                    else:
                        self.assertTrue(gaps)
                        self.assertEqual(value, {"zones_compared": 1, "zones_not_comparable": 1,
                                                 "zones_without_relevant_trip": 0,
                                                 "zones_at_or_above_trip": ["gpu-thermal"]})
                    if kind.startswith("escape"):
                        self.assertFalse(any(path == target or target in path.parents for path in accesses))

    def test_refused_zone_type_never_labels_contained_crossing(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            root = base / "inside"
            plant(root, board_sysfs(temp=TRIP))
            label = root / "sys/class/thermal/thermal_zone1/type"
            foreign = base / "foreign"
            label.rename(foreign)
            foreign.write_text("foreign-label\n")
            label.symlink_to(foreign)
            facts = collect_context(RecordingRunner([]), root, **hooks_2026_12_04(list_fds=fds({}), own_pid=1))
            fact = facts["throttling"]
            self.assertEqual(fact["status"], "unknown")
            self.assertEqual(fact["value"], {"zones_compared": 2, "zones_not_comparable": 1,
                                             "zones_without_relevant_trip": 0,
                                             "zones_at_or_above_trip": ["thermal_zone1"]})
            self.assertNotIn("foreign-label", json.dumps(fact))
            self.assertNotIn(str(foreign), json.dumps(fact))
            self.assertIn("thermal_zone1 at or above", "\n".join(summary(facts)))

    def test_unusable_zone_type_keeps_observation_incomplete(self):
        for label in (PermissionError("fixture"), "bad\nlabel", "bad\tlabel", "gpu-é", "", "x" * 201):
            for at_trip in (False, True):
                with self.subTest(label=label, at_trip=at_trip):
                    def read(path):
                        if path.name == "type" and path.parent.name == "thermal_zone1":
                            if isinstance(label, OSError):
                                raise label
                            return label
                        return context._read_sys(path)

                    files = board_sysfs(temp=TRIP if at_trip else "1000")
                    fact = self.collect(files, read_sys=read)["throttling"]
                    self.assertEqual(fact["status"], "unknown")
                    self.assertEqual(fact["value"], {"zones_compared": 2 if at_trip else 1,
                                                     "zones_not_comparable": 1,
                                                     "zones_without_relevant_trip": 0,
                                                     "zones_at_or_above_trip": ["thermal_zone1"] if at_trip else []})
        files = board_sysfs(temp=TRIP)
        del files["sys/class/thermal/thermal_zone1/type"]
        fact = self.collect(files)["throttling"]
        self.assertEqual(fact["status"], "observed")
        self.assertEqual(fact["value"]["zones_at_or_above_trip"], ["thermal_zone1"])

    def test_refused_trip_keeps_independent_same_zone_crossing(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            root = base / "inside"
            files = board_sysfs(temp=TRIP)
            zone = "sys/class/thermal/thermal_zone1"
            files[zone + "/trip_point_2_type"] = "critical\n"
            files[zone + "/trip_point_2_temp"] = "105000\n"
            plant(root, files)
            source = root / zone / "trip_point_2_temp"
            target = base / "outside"
            source.rename(target)
            source.symlink_to(target)
            facts = collect_context(RecordingRunner([]), root, **hooks_2026_12_04(list_fds=fds({}), own_pid=1))
            fact = facts["throttling"]
            self.assertEqual((fact["status"], fact["value"]["zones_not_comparable"]), ("unknown", 1))
            self.assertEqual(fact["value"]["zones_at_or_above_trip"], ["gpu-thermal"])

    def test_non_decimal_thermal_receipts_are_not_comparable(self):
        # Python int accepts underscore separators and explicit plus signs,
        # which are not decimal thermal sysfs receipts.
        for leaf in ("temp", "trip_point_1_temp"):
            for malformed in ("98_765", "+98765"):
                with self.subTest(leaf=leaf, malformed=malformed):
                    files = board_sysfs(temp=TRIP)
                    files[f"sys/class/thermal/thermal_zone1/{leaf}"] = malformed + "\n"
                    fact = self.collect(files)["throttling"]
                    self.assertEqual(fact["status"], "unknown")
                    self.assertEqual(fact["value"], {"zones_compared": 1, "zones_not_comparable": 1,
                                                    "zones_without_relevant_trip": 0, "zones_at_or_above_trip": []})

    def test_thermal_values_must_fit_the_bounded_decimal_receipt(self):
        zone = "sys/class/thermal/thermal_zone1"
        cases = (("temp", "9223372036854775808"), ("temp", "-9223372036854775809"),
                 ("temp", "9" * 256), ("trip_point_1_temp", "9223372036854775808"),
                 ("trip_point_1_temp", "9" * 256))
        for leaf, malformed in cases:
            with self.subTest(leaf=leaf, width=len(malformed)):
                files = board_sysfs(temp=TRIP)
                files[f"{zone}/{leaf}"] = malformed + "\n"
                facts = self.collect(files)["throttling"]
                self.assertEqual(facts["status"], "unknown")
                self.assertEqual(facts["value"], {"zones_compared": 1, "zones_not_comparable": 1,
                                                  "zones_without_relevant_trip": 0,
                                                  "zones_at_or_above_trip": []})
        files = board_sysfs(temp=TRIP)
        files[f"{zone}/trip_point_2_type"] = "critical\n"
        files[f"{zone}/trip_point_2_temp"] = "9223372036854775808\n"
        facts = self.collect(files)["throttling"]
        self.assertEqual(facts["status"], "unknown")
        self.assertEqual(facts["value"]["zones_at_or_above_trip"], ["gpu-thermal"])

    def test_unrecognised_trip_indices_preserve_uncertainty_and_independent_crossings(self):
        zone = "sys/class/thermal/thermal_zone1"
        for trip in ("01", "1000", "-1", "٠", ""):
            for at_trip in (False, True):
                with self.subTest(trip=trip, at_trip=at_trip):
                    files = board_sysfs(temp=TRIP if at_trip else "1000")
                    files[f"{zone}/trip_point_{trip}_type"] = "passive\n"
                    files[f"{zone}/trip_point_{trip}_temp"] = "1\n"
                    fact = self.collect(files)["throttling"]
                    self.assertEqual(fact["status"], "unknown")
                    self.assertEqual(fact["value"], {"zones_compared": 2 if at_trip else 1,
                                                    "zones_not_comparable": 1,
                                                    "zones_without_relevant_trip": 0,
                                                    "zones_at_or_above_trip": ["gpu-thermal"] if at_trip else []})

    def test_unrecognised_thermal_zone_indices_do_not_establish_observation(self):
        directory = "sys/class/thermal/"
        source = directory + "thermal_zone1/"
        for index in ("01", "1000", "-1", "٠", ""):
            for at_trip in (False, True):
                with self.subTest(index=index, at_trip=at_trip):
                    files = board_sysfs(temp=TRIP if at_trip else "1000")
                    bogus = directory + "thermal_zone" + index + "/"
                    for path, content in tuple(files.items()):
                        if path.startswith(source):
                            files[bogus + path.removeprefix(source)] = content
                    files[bogus + "type"] = "fixture-private-name\n"

                    def read(path):
                        self.assertNotIn("thermal_zone" + index, path.parts)
                        return context._read_sys(path)

                    fact = self.collect(files, read_sys=read)["throttling"]
                    self.assertEqual(fact["status"], "unknown")
                    self.assertEqual(fact["value"], {"zones_compared": 2, "zones_not_comparable": 1,
                                                     "zones_without_relevant_trip": 0,
                                                     "zones_at_or_above_trip": ["gpu-thermal"] if at_trip else []})
                    self.assertNotIn("fixture-private-name", json.dumps(fact))

    def test_signed_decimal_temperature_and_valid_sibling_crossing_remain_observed(self):
        files = board_sysfs(temp="-1000")
        files["sys/class/thermal/thermal_zone0/temp"] = TRIP + "\n"
        fact = self.collect(files)["throttling"]
        self.assertEqual(fact["status"], "observed")
        self.assertEqual(fact["value"], {"zones_compared": 2, "zones_not_comparable": 0,
                                        "zones_without_relevant_trip": 0, "zones_at_or_above_trip": ["cpu-thermal"]})

    def test_an_unreadable_zone_is_counted_not_guessed(self):
        def read(path):
            if "thermal_zone1" in str(path):
                raise PermissionError(errno.EACCES, "Permission denied")
            return context._read_sys(path)

        facts = self.collect(board_sysfs(temp=TRIP), read_sys=read)
        self.assertEqual(facts["throttling"]["value"],
                         {"zones_compared": 1, "zones_not_comparable": 1, "zones_without_relevant_trip": 0,
                          "zones_at_or_above_trip": []})
        self.assertIn("[!] Thermal trip points: none crossed in 1 zone compared, but 1 could not be compared",
                      "\n".join(summary(facts)))

    def test_a_hot_zone_with_an_unreadable_trip_is_not_reported_cool(self):
        """Review of #230: a denied or missing threshold must not establish a cool zone."""
        def deny(fragment):
            def read(path):
                if fragment in str(path):
                    raise PermissionError(errno.EACCES, "Permission denied")
                return context._read_sys(path)
            return read

        only_hot_zone = {k: v for k, v in board_sysfs(temp="90000").items() if "thermal_zone0" not in k}
        cases = []
        cases.append(("trip temperature denied", only_hot_zone, deny("thermal_zone1/trip_point_1_temp")))
        no_type = dict(only_hot_zone)
        del no_type["sys/class/thermal/thermal_zone1/trip_point_1_type"]
        cases.append(("trip type file removed", no_type, context._read_sys))
        zero = dict(only_hot_zone, **{"sys/class/thermal/thermal_zone1/trip_point_1_temp": "0\n"})
        cases.append(("zero trip temperature", zero, context._read_sys))
        for name, files, read in cases:
            with self.subTest(name):
                facts = self.collect(files, read_sys=read)
                self.assertIsNone(facts["throttling"]["value"])
                self.assertEqual(facts["throttling"]["status"], "unknown")
                line = next(l for l in summary(facts) if "Thermal trip points" in l)
                self.assertTrue(line.startswith("  [!] Thermal trip points: not established"), line)

    def test_positive_trip_evidence_survives_another_unreadable_trip(self):
        files = board_sysfs(temp=TRIP)
        files["sys/class/thermal/thermal_zone1/trip_point_2_type"] = "critical\n"
        files["sys/class/thermal/thermal_zone1/trip_point_2_temp"] = "105000\n"

        def read(path):
            if str(path).endswith("thermal_zone1/trip_point_2_temp"):
                raise PermissionError(errno.EACCES, "Permission denied")
            return context._read_sys(path)

        facts = self.collect(files, read_sys=read)
        self.assertEqual(facts["throttling"]["value"]["zones_at_or_above_trip"], ["gpu-thermal"])

    def test_a_zone_with_only_fan_trips_is_not_a_warning(self):
        files = board_sysfs()
        for f in ("type", "temp"):
            del files[f"sys/class/thermal/thermal_zone0/trip_point_1_{f}"]
        facts = self.collect(files)
        self.assertEqual(facts["throttling"]["value"],
                         {"zones_compared": 1, "zones_not_comparable": 0, "zones_without_relevant_trip": 1,
                          "zones_at_or_above_trip": []})
        self.assertIn("[ok] Thermal trip points: none crossed (1 zone compared)", "\n".join(summary(facts)))

    def test_invalid_frequency_pairs_are_not_observed_locks(self):
        for low, high in (("0", "0"), ("0", "1"), ("2000", "1000"), ("-1", "-1"), ("", "1"), ("1.5", "1.5")):
            with self.subTest(pair=(low, high)):
                files = board_sysfs()
                files["sys/class/devfreq/17000000.ga10b/min_freq"] = low + "\n"
                files["sys/class/devfreq/17000000.ga10b/max_freq"] = high + "\n"
                facts = self.collect(files)
                self.assertEqual(facts["clocks_locked"]["value"]["gpu"], "17000000.ga10b invalid frequency pair")
                self.assertEqual(facts["clocks_locked"]["status"], "unknown")
                self.assertIn("not established for GPU 17000000.ga10b invalid frequency pair", "\n".join(summary(facts)))

    def test_oversized_frequency_receipts_are_unknown_and_keep_independent_values(self):
        cpu = "sys/devices/system/cpu/cpu0/cpufreq/"
        gpu = "sys/class/devfreq/17000000.ga10b/"
        for outside in ("18446744073709551616", "9" * 21):
            for domain, prefix, minimum, maximum in (
                ("cpu", cpu, "scaling_min_freq", "scaling_max_freq"),
                ("gpu", gpu, "min_freq", "max_freq"),
            ):
                for equal in (False, True):
                    with self.subTest(value=outside, domain=domain, equal=equal):
                        files = board_sysfs()
                        files[prefix + maximum] = outside + "\n"
                        if equal:
                            files[prefix + minimum] = outside + "\n"
                        fact = self.collect(files)["clocks_locked"]
                        self.assertEqual(fact["status"], "unknown")
                        self.assertIn("invalid frequency pair", fact["value"][domain])
                        self.assertIs(fact["value"]["gpu" if domain == "cpu" else "cpu"], True)
                        self.assertNotIn(outside, json.dumps(fact))
        files = board_sysfs(gpu_min="18446744073709551615")
        files[gpu + "max_freq"] = "18446744073709551615\n"
        fact = self.collect(files)["clocks_locked"]
        self.assertEqual(fact["status"], "observed")
        self.assertIs(fact["value"]["gpu"], True)

    def test_noncanonical_cpu_indices_do_not_establish_clock_state(self):
        for index in ("01", "+1", "-1", "١", "10000"):
            for reading in (FREQ, "1000"):
                with self.subTest(index=index, reading=reading):
                    files = board_sysfs()
                    prefix = f"sys/devices/system/cpu/cpu{index}/cpufreq/"
                    files[prefix + "scaling_min_freq"] = reading + "\n"
                    files[prefix + "scaling_max_freq"] = FREQ + "\n"
                    fact = self.collect(files)["clocks_locked"]
                    self.assertEqual(fact["status"], "unknown")
                    self.assertIn("unrecognised core index", fact["value"]["cpu"])
                    self.assertIs(fact["value"]["gpu"], True)
                    self.assertIs(fact["value"]["emc"], True)
        files = board_sysfs(cpu_min="1000")
        files["sys/devices/system/cpu/cpu01/online"] = "1\n"
        files["sys/devices/system/cpu/cpufreq/policy0/scaling_min_freq"] = "500\n"
        fact = self.collect(files)["clocks_locked"]
        self.assertEqual(fact["status"], "unknown")
        self.assertIs(fact["value"]["cpu"], False)
        self.assertIn("unrecognised core index", fact["reason"])
        files = board_sysfs()
        files["sys/devices/system/cpu/cpufreq/policy0/scaling_min_freq"] = "500\n"
        self.assertEqual(self.collect(files)["clocks_locked"]["status"], "observed")

    def test_partial_evidence_is_unknown_but_keeps_its_counts(self):
        """Re-review of #230: incomplete evidence keeps its values but is never `observed`."""
        files = board_sysfs()
        del files["sys/class/thermal/thermal_zone1/trip_point_1_temp"]
        fact = self.collect(files)["throttling"]
        self.assertEqual(fact["value"], {"zones_compared": 1, "zones_not_comparable": 1,
                                         "zones_without_relevant_trip": 0, "zones_at_or_above_trip": []})
        self.assertEqual(fact["status"], "unknown")
        self.assertIn("incomplete: 1 zone(s)", fact["reason"])

    def test_a_partial_zone_with_positive_evidence_is_still_counted_incomplete(self):
        files = board_sysfs(temp=TRIP)
        files["sys/class/thermal/thermal_zone1/trip_point_2_type"] = "critical\n"
        facts = self.collect(files)
        value = facts["throttling"]["value"]
        self.assertEqual(value["zones_at_or_above_trip"], ["gpu-thermal"])
        self.assertEqual(value["zones_not_comparable"], 1)
        self.assertEqual(facts["throttling"]["status"], "unknown")
        self.assertIn("[!] Thermal trip points: gpu-thermal at or above", "\n".join(summary(facts)))

    def test_an_unrecognised_trip_type_is_not_a_fan_only_zone(self):
        files = board_sysfs()
        files["sys/class/thermal/thermal_zone0/trip_point_1_type"] = "throttle-soon\n"
        facts = self.collect(files)
        self.assertEqual(facts["throttling"]["value"]["zones_without_relevant_trip"], 0)
        self.assertEqual(facts["throttling"]["value"]["zones_not_comparable"], 1)
        self.assertEqual(facts["throttling"]["status"], "unknown")
        self.assertTrue(any(l.startswith("  [!] Thermal trip points") for l in summary(facts)))

    def test_an_online_core_without_cpufreq_is_a_gap_not_offline(self):
        files = board_sysfs()
        files["sys/devices/system/cpu/cpu6/online"] = "1\n"
        facts = self.collect(files)
        self.assertEqual(facts["clocks_locked"]["value"]["cpu"], "cpu6 absent")
        self.assertEqual(facts["clocks_locked"]["status"], "unknown")
        files["sys/devices/system/cpu/cpu6/online"] = "?\n"
        self.assertEqual(self.collect(files)["clocks_locked"]["value"]["cpu"], "cpu6 online state unrecognised")

    def test_a_core_gap_names_the_core_once(self):
        files = {k: v for k, v in board_sysfs().items() if "cpu1/cpufreq" not in k}
        files["sys/devices/system/cpu/cpu1/online"] = "1\n"
        fact = self.collect(files)["clocks_locked"]
        self.assertIn("cpu1 absent", fact["reason"])
        self.assertNotIn("cpu cpu1", fact["reason"])
        self.assertNotIn("cpu cpu", "\n".join(summary(self.collect({}))))

    def test_every_gpu_pair_is_checked(self):
        files = board_sysfs(gpu_min="306000")
        files["sys/class/devfreq/17100000.ga10b/max_freq"] = FREQ + "\n"  # a later entry with no min_freq
        fact = self.collect(files)["clocks_locked"]
        self.assertIs(fact["value"]["gpu"], False)  # one unlocked GPU is established whatever else is missing
        self.assertEqual(fact["status"], "unknown")
        self.assertIn("gpu 17100000.ga10b absent", fact["reason"])

    def test_an_unlistable_zone_is_not_comparable(self):
        files = board_sysfs()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plant(root, files)
            real = Path.iterdir

            def iterdir(path):
                if path.name == "thermal_zone1":
                    raise PermissionError(errno.EACCES, "Permission denied")
                return real(path)

            with patch.object(Path, "iterdir", iterdir):
                value, gaps = context._throttling(root, context._read_sys)
        self.assertEqual(value["zones_not_comparable"], 1)
        self.assertTrue(gaps)

    def test_strict_exits_3_on_partial_board_state(self):
        files = board_sysfs()
        del files["sys/class/thermal/thermal_zone1/trip_point_1_temp"]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plant(root, files)
            record = collect_inventory(RecordingRunner([]), root, disk_usage=lambda p: SimpleNamespace(free=1),
                                       context_hooks=hooks_2026_12_04(list_fds=fds({}), own_pid=1))
        for name, fact in record["inventory"]["facts"].items():
            if name != "throttling" and fact["status"] == "unknown":
                fact.update(value=0, status="observed", reason=None)  # isolate the partial thermal fact
        with patch.object(cli, "collect_inventory", return_value=record):
            self.assertEqual(cli.main(["device", "--inventory", "--json", "--strict"], out=io.StringIO()), 3)
            record["inventory"]["facts"]["throttling"].update(status="observed", reason=None)
            self.assertEqual(cli.main(["device", "--inventory", "--json", "--strict"], out=io.StringIO()), 0)

    def test_other_gpu_users_counts_visible_holders_only(self):
        table = {"100": ["/dev/nvhost-ctrl-gpu", "/dev/null"], "101": ["/dev/nvmap", "/dev/video0"],
                 "102": PermissionError(errno.EACCES, "Permission denied"), "103": ["/dev/nvgpu/igpu0/ctrl"],
                 "104": ProcessLookupError(), "1": ["/dev/nvidia0"]}
        facts = self.collect({}, pids=("1", "100", "101", "102", "103", "104", "self"), list_fds=fds(table))
        self.assertEqual(facts["gpu_other_users"]["value"], {"holding_gpu_nodes": 2, "processes_not_inspected": 1})
        self.assertIn("[!] Other GPU users: 2 other visible processes hold the GPU open; 1 process could not be "
                      "inspected", "\n".join(summary(facts)))

    def test_gpu_holders_count_only_native_proc_pid_names(self):
        malformed = ("0", "0001", "0100", "١٠٠", "²", "4194304", "99999999")
        ordinary = ("cpu", "self", "thread-self")
        inspected = []

        def list_fds(pid_dir):
            inspected.append(pid_dir.name)
            return ["/dev/nvidia0"]

        facts = self.collect({}, pids=("1", "100", "4194303", *malformed, *ordinary), list_fds=list_fds)
        fact = facts["gpu_other_users"]
        self.assertEqual(set(inspected), {"100", "4194303"})
        self.assertEqual(fact["value"], {"holding_gpu_nodes": 2, "processes_not_inspected": 0})
        self.assertEqual(fact["status"], "observed")

    def test_none_visible_never_claims_exclusive_access(self):
        for table, mark in (({"100": ["/dev/nvmap"]}, "ok"), ({"100": PermissionError()}, "!")):
            facts = self.collect({}, pids=("100",), list_fds=fds(table))
            line = next(l for l in summary(facts) if "Other GPU users" in l)
            self.assertTrue(line.startswith(f"  [{mark}] Other GPU users: none visible to this process"), line)
            self.assertIn("this does not establish exclusive access", line)
        for line in summary(self.collect({}, pids=("100",), list_fds=fds({"100": ["/dev/nvidia0"]}))):
            if "exclusive" in line and "Not visible from here" not in line:
                self.assertIn("not establish exclusive", line)

    def test_gpu_holder_receipts_never_list_outside_inspected_root(self):
        for source in ("proc", "proc/200", "proc/200/fd"):
            for kind in ("contained", "escape_absolute", "escape_relative", "escape_dangling"):
                with self.subTest(source=source, kind=kind), tempfile.TemporaryDirectory() as directory:
                    base = Path(directory)
                    root = base / "inside"
                    for pid, target in (("200", "/dev/nvidia0"), ("201", "/dev/nvhost-ctrl-gpu"),
                                        ("202", "/dev/null"), ("1", "/dev/nvidia0")):
                        fd = root / "proc" / pid / "fd"
                        fd.mkdir(parents=True)
                        (fd / "3").symlink_to(target)
                    receipt = root / source
                    target = (root if kind == "contained" else base) / "receipt"
                    receipt.rename(base / "unused" if kind == "escape_dangling" else target)
                    receipt.symlink_to(os.path.relpath(target, receipt.parent)
                                       if kind == "escape_relative" else target)
                    accesses = []
                    native = os.scandir
                    def list_dir(path):
                        accesses.append(Path(path).resolve())
                        return native(path)
                    with patch.object(os, "scandir", list_dir):
                        value, reason = context._gpu_other_users(root, 1, context._list_fds)
                    if kind == "contained":
                        self.assertEqual((value, reason), ({"holding_gpu_nodes": 2, "processes_not_inspected": 0}, None))
                    elif source == "proc":
                        self.assertIsNone(value)
                        self.assertIn("OutsideRootError", reason)
                    else:
                        self.assertEqual((value, reason), ({"holding_gpu_nodes": 1, "processes_not_inspected": 1}, None))
                    if kind.startswith("escape"):
                        self.assertFalse(any(path == target or target in path.parents for path in accesses))

    def test_aliased_fd_directory_does_not_confirm_a_second_gpu_holder(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            fd = root / "proc/200/fd"
            fd.mkdir(parents=True)
            (fd / "3").symlink_to("/dev/nvidia0")
            alias = root / "proc/201/fd"
            alias.parent.mkdir()
            alias.symlink_to(fd)
            peer = root / "proc/202/fd"
            peer.mkdir(parents=True)
            (peer / "4").symlink_to("/dev/nvhost-ctrl-gpu")
            inspected = []

            def list_fds(pid):
                inspected.append((pid / "fd").resolve())
                return context._list_fds(pid)

            value, reason = context._gpu_other_users(root, 1, list_fds)
        self.assertEqual((value, reason), ({"holding_gpu_nodes": 2, "processes_not_inspected": 1}, None))
        self.assertEqual(inspected.count(fd), 1)
        self.assertIn(peer, inspected)

    def test_alias_to_collectors_descriptor_directory_is_uninspected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            own_fd = root / "proc/200/fd"
            own_fd.mkdir(parents=True)
            (own_fd / "3").symlink_to("/dev/nvidia0")
            alias = root / "proc/201/fd"
            alias.parent.mkdir()
            alias.symlink_to(own_fd)
            peer = root / "proc/202/fd"
            peer.mkdir(parents=True)
            (peer / "4").symlink_to("/dev/nvhost-ctrl-gpu")
            inspected = []

            def list_fds(pid):
                inspected.append(pid.name)
                return context._list_fds(pid)

            value, reason = context._gpu_other_users(root, 200, list_fds)
        self.assertEqual((value, reason), ({"holding_gpu_nodes": 1, "processes_not_inspected": 1}, None))
        self.assertEqual(inspected, ["202"])

    def test_failed_fd_enumeration_does_not_hide_a_readable_alias(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            fd = root / "proc/200/fd"
            fd.mkdir(parents=True)
            (fd / "3").symlink_to("/dev/nvidia0")
            alias = root / "proc/201/fd"
            alias.parent.mkdir()
            alias.symlink_to(fd)
            inspected = []

            def list_fds(pid):
                inspected.append(pid)
                if len(inspected) == 1:
                    raise PermissionError(errno.EACCES, "fixture descriptor enumeration denied")
                return context._list_fds(pid)

            value, reason = context._gpu_other_users(root, 1, list_fds)
        self.assertEqual((value, reason), ({"holding_gpu_nodes": 1, "processes_not_inspected": 1}, None))
        self.assertEqual({pid.name for pid in inspected}, {"200", "201"})

    def test_incomplete_fd_enumeration_does_not_hide_a_readable_alias(self):
        for first, holders, scan_count in (
            ([None, "/dev/null"], 1, 2),
            (["/dev/nvidia0 (deleted)"], 1, 2),
            ([None, "/dev/nvidia0"], 1, 1),
            (["/dev/null"], 0, 1),
        ):
            with self.subTest(first=first), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                fd = root / "proc/200/fd"
                fd.mkdir(parents=True)
                (fd / "3").symlink_to("/dev/nvidia0")
                alias = root / "proc/201/fd"
                alias.parent.mkdir()
                alias.symlink_to(fd)
                scanned = []

                def list_fds(pid):
                    scanned.append(pid)
                    return first if len(scanned) == 1 else context._list_fds(pid)

                value, reason = context._gpu_other_users(root, 1, list_fds)
                self.assertEqual((value, reason), ({"holding_gpu_nodes": holders, "processes_not_inspected": 1}, None))
                self.assertEqual(len(scanned), scan_count)

    def test_default_fd_reader_follows_planted_links(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            fd = root / "proc/200/fd"
            fd.mkdir(parents=True)
            os.symlink("/dev/nvidia0", fd / "3")
            os.symlink("/dev/null", fd / "4")
            value, reason = context._gpu_other_users(root, 1, context._list_fds)
        self.assertEqual((value, reason), ({"holding_gpu_nodes": 1, "processes_not_inspected": 0}, None))

    def test_missing_fd_directory_requires_a_second_look_at_the_pid(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            fd = root / "proc/200/fd"
            fd.mkdir(parents=True)
            (fd / "3").symlink_to("/dev/nvidia0")
            (root / "proc/201").mkdir()  # PID remains visible, but its fd directory is unavailable
            (root / "proc/202").mkdir()

            def list_fds(pid):
                if pid.name == "202":
                    pid.rmdir()  # PID disappeared since roster enumeration
                return context._list_fds(pid)

            value, reason = context._gpu_other_users(root, 1, list_fds)
        self.assertEqual((value, reason), ({"holding_gpu_nodes": 1, "processes_not_inspected": 1}, None))

    def test_gpu_holder_process_limit_stops_enumeration_before_descriptor_reads(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            proc = root / "proc"
            proc.mkdir()
            seen = []

            def names():
                for name in ("self", "100", "101", "102", "103"):
                    seen.append(name)
                    yield name

            # Both directory APIs see the same roster. Only the streaming path should
            # stop after detecting the first process beyond the existing bound.
            with patch.object(context, "MAX_PROCESSES", 2), \
                    patch.object(Path, "iterdir", lambda path: (path / name for name in names())), \
                    patch.object(os, "scandir", lambda _: nullcontext(SimpleNamespace(name=name) for name in names())):
                def no_descriptor(_):
                    raise AssertionError("over-limit process roster was inspected")
                value, reason = context._gpu_other_users(root, 1, no_descriptor)
            self.assertEqual((value, reason), (None, "more than 2 processes"))
            self.assertEqual(seen, ["self", "100", "101", "102"])

            scanned = []
            with patch.object(context, "MAX_PROCESSES", 2), patch.object(
                os, "scandir",
                lambda _: nullcontext(iter([SimpleNamespace(name=name) for name in ("self", "100", "101")])),
            ):
                def descriptor(path):
                    scanned.append(path.name)
                    return ["/dev/nvidia0"] if path.name == "100" else []
                value, reason = context._gpu_other_users(root, 1, descriptor)
            self.assertEqual(scanned, ["100", "101"])
            self.assertEqual((value, reason), ({"holding_gpu_nodes": 1, "processes_not_inspected": 0}, None))

    def test_gpu_holders_ignore_noncanonical_descriptor_entries(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            entries = {
                "200": {"00": "/dev/nvidia0", "+1": "/dev/nvidia0", "-1": "/dev/nvidia0",
                        "１２": "/dev/nvidia0", "2147483648": "/dev/nvidia0"},
                "201": {"not-a-descriptor": None},
                "202": {"0": "/dev/nvidia0"},
                "203": {"2147483647": "/dev/nvhost-ctrl-gpu"},
            }
            for pid, descriptors in entries.items():
                fd = root / "proc" / pid / "fd"
                fd.mkdir(parents=True)
                for name, target in descriptors.items():
                    if target is None:
                        (fd / name).touch()
                    else:
                        (fd / name).symlink_to(target)
            value, reason = context._gpu_other_users(root, 1, context._list_fds)
        self.assertEqual((value, reason), ({"holding_gpu_nodes": 2, "processes_not_inspected": 0}, None))

    def test_gpu_holder_descriptor_limit_preserves_positive_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for pid, targets in (
                ("200", ["/dev/null"] * 3),
                ("201", ["/dev/nvidia0"] * 3),
                ("202", ["/dev/null"] * 2),
                ("203", ["/dev/null", "/dev/nvidia0"]),
            ):
                fd = root / "proc" / pid / "fd"
                fd.mkdir(parents=True)
                for index, target in enumerate(targets):
                    (fd / str(index)).symlink_to(target)
            native = os.readlink
            scanned = {}

            def readlink(path, *args, **kwargs):
                if Path(path).parent.name == "fd":
                    pid = Path(path).parent.parent.name
                    scanned[pid] = scanned.get(pid, 0) + 1
                return native(path, *args, **kwargs)

            with patch.object(context, "MAX_FD_ENTRIES", 2), patch.object(os, "readlink", readlink):
                value, reason = context._gpu_other_users(root, 1, context._list_fds)
        self.assertEqual((value, reason), ({"holding_gpu_nodes": 2, "processes_not_inspected": 1}, None))
        self.assertEqual({pid: scanned[pid] for pid in ("200", "201", "202")},
                         {"200": 2, "201": 1, "202": 2})
        self.assertIn(scanned["203"], (1, 2))

    def test_gpu_holder_stops_inspecting_after_positive_descriptor(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            fd = root / "proc/200/fd"
            fd.mkdir(parents=True)
            actual_scandir = os.scandir

            def descriptor_entries():
                yield SimpleNamespace(name="3")
                yield SimpleNamespace(name="4")
                self.fail("a confirmed holder enumerated another descriptor")

            def scandir(path):
                return nullcontext(descriptor_entries()) if Path(path) == fd else actual_scandir(path)

            def readlink(path):
                if Path(path).name == "3":
                    raise PermissionError()
                self.assertEqual(Path(path).name, "4")
                return "/dev/nvidia0"

            with patch.object(os, "scandir", scandir), patch.object(os, "readlink", readlink):
                result = context._gpu_other_users(root, 1, context._list_fds)
        self.assertEqual(result, ({"holding_gpu_nodes": 1, "processes_not_inspected": 0}, None))

    def test_deleted_gpu_target_remains_unresolved_without_a_confirmed_peer(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for pid in ("200", "201", "202", "203"):
                (root / "proc" / pid / "fd").mkdir(parents=True)
            targets = {
                "200": ["/dev/nvidia0 (deleted)"],
                "201": ["/dev/nvgpu/gpu0 (deleted)"],
                "202": ["/dev/nvidia0 (deleted)", "/dev/nvidia1"],
                "203": ["/tmp/file (deleted)"],
            }
            result = context._gpu_other_users(root, 1, lambda pid: targets[pid.name])
        self.assertEqual(result, ({"holding_gpu_nodes": 1, "processes_not_inspected": 2}, None))

    def test_vanished_or_unreadable_fd_does_not_hide_a_confirmed_gpu_holder(self):
        for failure in (FileNotFoundError, PermissionError):
            for valid_target, expected in (("/dev/nvidia0", (1, 0)), ("/dev/null", (0, 1))):
                with self.subTest(failure=failure, valid_target=valid_target), tempfile.TemporaryDirectory() as directory:
                    root = Path(directory)
                    fd = root / "proc/200/fd"
                    fd.mkdir(parents=True)
                    (fd / "3").symlink_to("/dev/null")
                    (fd / "4").symlink_to(valid_target)
                    native = os.readlink

                    def readlink(path):
                        if Path(path) == fd / "3":
                            raise failure()
                        return native(path)

                    with patch.object(os, "readlink", readlink):
                        value, reason = context._gpu_other_users(root, 1, context._list_fds)
                    self.assertIsNone(reason)
                    self.assertEqual((value["holding_gpu_nodes"], value["processes_not_inspected"]), expected)

    def test_gpu_holder_device_path_components_must_be_canonical(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            targets = ("/dev/nvgpu/igpu0/ctrl", "/dev/nvidia0", "/dev/nvgpu/../null",
                       "/dev/nvgpu/./ctrl", "/dev/nvgpu//igpu0/ctrl", "/dev/nvgpu/igpu0/",
                       "/dev/nvgpu/igpu0/../ctrl")
            for pid, target in enumerate(targets, 100):
                fd = root / "proc" / str(pid) / "fd"
                fd.mkdir(parents=True)
                (fd / "3").symlink_to(target)
            value, reason = context._gpu_other_users(root, 1, context._list_fds)
        self.assertEqual((value, reason), ({"holding_gpu_nodes": 2, "processes_not_inspected": 0}, None))

    def test_no_frequency_or_temperature_is_reported(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plant(root, dict(board_sysfs(temp=TRIP), **{"etc/nv_tegra_release": "# R36 (release), REVISION: 4.7,"}))
            (root / "proc/100").mkdir(parents=True)
            record = collect_inventory(RecordingRunner([]), root, disk_usage=lambda p: SimpleNamespace(free=1),
                                       context_hooks=hooks_2026_12_04(list_fds=fds({}), own_pid=1))
        facts = record["inventory"]["facts"]
        text = json.dumps(record) + "\n".join(summary(facts))
        for figure in (FREQ, TEMP, TRIP, "45000", "40000", "30000"):
            self.assertNotIn(figure, text)
        self.assertEqual(facts["clocks_locked"]["scope"], "device")
        self.assertEqual(facts["throttling"]["scope"], "device")
        self.assertEqual(facts["gpu_other_users"]["scope"], "environment")


if __name__ == "__main__":
    unittest.main()
