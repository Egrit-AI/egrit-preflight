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
        with patch.object(context, "_tegrastats_binary", return_value="/synthetic/tegrastats"), \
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

            result = SimpleNamespace(returncode=-9, stdout=stdout, stderr=stderr, timed_out=True, not_found=False)
            runner = RecordingRunner([(("/synthetic/tegrastats",), result)])
            with self.subTest(label=label), \
                    patch.object(context, "_tegrastats_binary", return_value="/synthetic/tegrastats"), \
                    patch.object(context.tempfile, "TemporaryDirectory", return_value=nullcontext("/synthetic/scratch")), \
                    patch.object(context.safe, "read_small_file", side_effect=read):
                facts = collect_context(runner, root, **hooks_2026_12_04())
                self.assertEqual(runner.timeouts, [3])
                self.assertEqual((facts["telemetry"]["value"], facts["telemetry"]["status"],
                                  facts["telemetry"]["reason"]), (value, status, reason))
                self.assertEqual(facts["shm_total_bytes"]["value"], 64 * 1024 * 1024)
                self.assertNotIn("private sample path", json.dumps(facts))
                self.assertNotIn("private-sample", json.dumps(facts))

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
        with patch.object(context, "_find_binary", return_value="/usr/bin/sudo"):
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

    def test_socket_metadata_separates_absence_from_failed_inspection(self):
        root = Path("/staged")
        attempted = []

        def unknown(path):
            if path.name == "docker.sock":
                raise PermissionError(13, "Permission denied")
            raise OSError(5, "Input/output error")

        with patch.object(context, "_find_binary", return_value="/usr/bin/runtime"):
            report = context._container_runtime(root, "/usr/bin", attempted.append, unknown)
            self.assertEqual(report["sockets"], {
                "/var/run/docker.sock": "metadata unreadable: permission denied",
                "/run/containerd/containerd.sock": "metadata unreadable: Input/output error",
            })
            self.assertFalse(report["daemon_reachable"])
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


if __name__ == "__main__":
    unittest.main()
