"""scripts/runc_gpu.py (#49): the rootless GPU container's spec, outcome and refusals. Not hardware."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from egrit_preflight import gpu_probe

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
try:
    import runc_gpu
finally:
    sys.path.pop(0)


def done(stdout="", returncode=0, stderr=""):
    return subprocess.CompletedProcess([], returncode, stdout, stderr)


def args(**overrides):
    base = dict(rootfs="/nonexistent", bundle="/nonexistent", state="/nonexistent", dev="/nonexistent",
                rehearse_device=None, timeout=10.0, deadline=110.0, keep=False)
    base.update(overrides)
    return SimpleNamespace(**base)


class ProbeTests(unittest.TestCase):
    def test_the_probe_is_the_one_gpu_probe_runs(self):
        self.assertEqual(runc_gpu.PROBE_CODE, gpu_probe.PROBE_CODE)


class DeviceTests(unittest.TestCase):
    def test_only_character_devices_with_gpu_names_count(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "nvmap").write_text("a regular file, not a device")
            (Path(d) / "nvgpu" / "igpu0").mkdir(parents=True)
            (Path(d) / "nvgpu" / "igpu0" / "ctrl").write_text("")
            os.symlink("/dev/null", Path(d) / "nvhost-ctrl")  # a link to a character device counts
            os.symlink("/dev/null", Path(d) / "null")          # not named nv
            self.assertEqual(runc_gpu.gpu_devices(d), [str(Path(d) / "nvhost-ctrl")])

    def test_storage_and_other_nv_names_are_never_taken(self):
        # Seen on a CI runner (2026-12-05): a prefix match took /dev/nvme0 and /dev/nvme-fabrics as GPU nodes.
        with tempfile.TemporaryDirectory() as d:
            for name in ("nvme0", "nvme0n1", "nvme-fabrics", "nvram", "nvhost", "nvmapx", "nvidia",
                         "nvidia0", "nvidiactl", "nvidia-uvm", "nvhost-ctrl-gpu", "nvmap", "nvsciipc"):
                os.symlink("/dev/null", Path(d) / name)
            found = [Path(p).name for p in runc_gpu.gpu_devices(d)]
        self.assertEqual(found, ["nvhost-ctrl-gpu", "nvidia", "nvidia-uvm", "nvidia0", "nvidiactl", "nvmap",
                                 "nvsciipc"])

    def test_a_missing_dev_folder_gives_nothing(self):
        self.assertEqual(runc_gpu.gpu_devices("/nonexistent"), [])


class LibraryTests(unittest.TestCase):
    def fake_ldd(self, text, code=0):
        d = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(d))
        out = Path(d) / "out.txt"
        out.write_text(text)
        script = Path(d) / "ldd"
        script.write_text(f"#!/bin/sh\ncat {out}\nexit {code}\n")
        script.chmod(0o755)
        return str(script)

    def test_reads_libraries_and_the_loader(self):
        ldd = self.fake_ldd("\tlinux-vdso.so.1 (0x0000ffff8a1c0000)\n"
                            "\tlibm.so.6 => /lib/aarch64-linux-gnu/libm.so.6 (0x0000ffff8a0f0000)\n"
                            "\tlibc.so.6 => /lib/aarch64-linux-gnu/libc.so.6 (0x0000ffff89f40000)\n"
                            "\t/lib/ld-linux-aarch64.so.1 (0x0000ffff8a183000)\n")
        libraries, loader = runc_gpu.shared_libraries(["/usr/bin/python3.10", "/x/_ctypes.so"], ldd=ldd)
        self.assertEqual(loader, "/lib/ld-linux-aarch64.so.1")
        self.assertEqual(libraries, ["/lib/aarch64-linux-gnu/libm.so.6", "/lib/aarch64-linux-gnu/libc.so.6",
                                     "/lib/ld-linux-aarch64.so.1"])  # once each, though read twice

    def test_no_loader_is_refused(self):
        ldd = self.fake_ldd("\tlibc.so.6 => /lib/libc.so.6 (0x0000ffff89f40000)\n")
        with self.assertRaisesRegex(RuntimeError, "no dynamic loader"):
            runc_gpu.shared_libraries(["/bin/x"], ldd=ldd)

    def test_an_ldd_failure_is_refused(self):
        ldd = self.fake_ldd("not a dynamic executable\n", code=1)
        with self.assertRaisesRegex(RuntimeError, "could not read"):
            runc_gpu.shared_libraries(["/bin/x"], ldd=ldd)


class SpecTests(unittest.TestCase):
    def spec(self):
        base = {"process": {"terminal": True, "args": ["sh"], "env": ["PATH=/usr/bin", "PYTHONPATH=/x"]},
                "mounts": [{"destination": "/proc", "type": "proc", "source": "proc"}]}
        built = runc_gpu.build_spec(base, devices=["/dev/nvmap", "/dev/nvgpu/igpu0/ctrl"],
                                    libraries=["/lib/aarch64-linux-gnu/libc.so.6", "/lib/ld-linux-aarch64.so.1"],
                                    loader="/lib/ld-linux-aarch64.so.1", binary="/usr/bin/python3.10",
                                    stdlib="/usr/lib/python3.10", drivers=["/usr/lib/aarch64-linux-gnu/nvidia"],
                                    version="3.10")
        return base, built

    def test_the_base_spec_is_not_changed(self):
        base, built = self.spec()
        self.assertEqual(len(base["mounts"]), 1)
        self.assertEqual(base["process"]["args"], ["sh"])
        self.assertIsNot(built, base)

    def test_devices_are_bound_read_write_and_everything_else_read_only(self):
        _, built = self.spec()
        mounts = {m["destination"]: m for m in built["mounts"]}
        for node in ("/dev/nvmap", "/dev/nvgpu/igpu0/ctrl"):
            self.assertEqual(mounts[node]["source"], node)
            self.assertIn("rw", mounts[node]["options"])
            self.assertNotIn("nodev", mounts[node]["options"])
        for destination, source in (("/usr/lib/aarch64-linux-gnu/nvidia", "/usr/lib/aarch64-linux-gnu/nvidia"),
                                    ("/opt/egrit-host/lib/libc.so.6", "/lib/aarch64-linux-gnu/libc.so.6"),
                                    ("/opt/egrit-host/bin/python3", "/usr/bin/python3.10"),
                                    ("/opt/egrit-host/lib/python3.10", "/usr/lib/python3.10")):
            self.assertEqual(mounts[destination]["source"], source)
            self.assertIn("ro", mounts[destination]["options"])
        for mount in built["mounts"][1:]:
            self.assertEqual(mount["type"], "bind")
            self.assertIn("nosuid", mount["options"])

    def test_the_probe_starts_through_the_interpreters_own_loader_after_the_node_check(self):
        _, built = self.spec()
        argv = built["process"]["args"]
        self.assertEqual(argv[:2], ["/bin/sh", "-c"])
        self.assertIn("for d in /dev/nvmap /dev/nvgpu/igpu0/ctrl;", argv[2])
        self.assertIn('exec "$@"', argv[2])
        handed = argv[4:]
        self.assertEqual(handed[:3], ["/opt/egrit-host/lib/ld-linux-aarch64.so.1", "--library-path",
                                      "/opt/egrit-host/lib:/usr/lib/aarch64-linux-gnu/nvidia"])
        self.assertEqual(handed[3:7], ["/opt/egrit-host/bin/python3", "-B", "-S", "-c"])
        self.assertEqual(handed[7], gpu_probe.PROBE_CODE)
        self.assertFalse(built["process"]["terminal"])
        env = built["process"]["env"]
        self.assertIn("PYTHONHOME=/opt/egrit-host", env)
        self.assertNotIn("PYTHONPATH=/x", env)

    def test_the_node_check_runs_in_a_real_shell(self):
        _, built = self.spec()
        check = built["process"]["args"][2].replace("/dev/nvmap /dev/nvgpu/igpu0/ctrl", "/dev/null /nonexistent")
        out = subprocess.run(["/bin/sh", "-c", check, "sh", "echo", "reached"], capture_output=True, text=True)
        self.assertEqual(out.returncode, 4)
        self.assertEqual(json.loads(out.stdout), {"missing_node": "/nonexistent"})
        check = built["process"]["args"][2].replace("/dev/nvmap /dev/nvgpu/igpu0/ctrl", "/dev/null")
        out = subprocess.run(["/bin/sh", "-c", check, "sh", "echo", "reached"], capture_output=True, text=True)
        self.assertEqual((out.returncode, out.stdout), (0, "reached\n"))


class JudgeTests(unittest.TestCase):
    def test_pass_needs_init_and_a_device(self):
        outcome, reported, _ = runc_gpu.judge(done('{"init": 0, "query": 0, "device_count": 1}\n'), rehearsal=False)
        self.assertEqual((outcome, reported["device_count"]), ("PASS", 1))

    def test_no_device_counted_fails(self):
        outcome, _, _ = runc_gpu.judge(done('{"init": 0, "query": 0, "device_count": 0}\n', 1), rehearsal=False)
        self.assertEqual(outcome, "FAIL")

    def test_init_error_fails(self):
        outcome, _, summary = runc_gpu.judge(done('{"init": 100, "query": null, "device_count": 0}\n', 1),
                                             rehearsal=False)
        self.assertEqual(outcome, "FAIL")
        self.assertIn("did not initialise", summary)

    def test_no_driver_library_fails(self):
        outcome, _, summary = runc_gpu.judge(done('{"error": "libcuda.so.1: cannot open"}\n', 2), rehearsal=False)
        self.assertEqual(outcome, "FAIL")
        self.assertIn("could not be loaded", summary)

    def test_a_missing_node_fails_even_in_a_rehearsal(self):
        for rehearsal in (False, True):
            outcome, _, _ = runc_gpu.judge(done('{"missing_node": "/dev/nvmap"}\n', 4), rehearsal=rehearsal)
            self.assertEqual(outcome, "FAIL")

    def test_a_rehearsal_never_passes(self):
        outcome, _, _ = runc_gpu.judge(done('{"init": 0, "query": 0, "device_count": 1}\n'), rehearsal=True)
        self.assertEqual(outcome, "REQUIRES_HARDWARE")

    def test_no_result_line_is_unknown(self):
        for text in ("", "container_linux.go: permission denied\n", "[1, 2]\n"):
            outcome, reported, _ = runc_gpu.judge(done(text, 1), rehearsal=False)
            self.assertEqual((outcome, reported), ("UNKNOWN", None))


class RunTests(unittest.TestCase):
    def refuse(self, *a, **k):
        raise AssertionError("nothing should be started")

    def test_no_gpu_node_starts_nothing(self):
        record = runc_gpu.run(args(), runner=self.refuse)
        self.assertEqual(record["outcome"], "REQUIRES_HARDWARE")
        self.assertFalse(record["hardware_verified"])
        self.assertEqual(record["available_when"], "a GPU device node exists under /dev")

    def test_a_stand_in_must_be_a_character_device(self):
        with tempfile.NamedTemporaryFile() as f:
            record = runc_gpu.run(args(rehearse_device=f.name), runner=self.refuse)
        self.assertEqual(record["outcome"], "FAIL")
        self.assertTrue(record["rehearsal"] is False)

    def test_no_unpacked_base_starts_nothing(self):
        record = runc_gpu.run(args(rehearse_device="/dev/null"), runner=self.refuse)
        self.assertEqual(record["outcome"], "UNKNOWN")
        self.assertIn("unpack-rootfs", record["reason"])
        self.assertTrue(record["rehearsal"])

    def test_exit_status_follows_the_outcome(self):
        with tempfile.TemporaryDirectory() as d:
            code = subprocess.run([sys.executable, str(ROOT / "scripts/runc_gpu.py"), "--rootfs", d, "--bundle", d,
                                   "--state", d, "--dev", "/nonexistent"], capture_output=True, text=True)
        self.assertEqual(code.returncode, 3)
        self.assertEqual(json.loads(code.stdout)["outcome"], "REQUIRES_HARDWARE")


# What `runc spec --rootless` gives, as far as the clean-up reads it, and what runc 1.5.3 says of any ID it cannot load.
SPEC = json.dumps({"process": {"args": ["sh"], "env": []}, "mounts": [],
                   "linux": {"namespaces": [{"type": "pid"}, {"type": "mount"}, {"type": "user"}]}})
ABSENT = 'time="2026-12-08T22:51:05Z" level=error msg="container does not exist"'


def ended_pid():
    process = subprocess.Popen([sys.executable, "-c", ""])
    process.wait()
    return process.pid


class ConfirmEndedTests(unittest.TestCase):
    """runc's "does not exist" and a delete that exits 0 are both given for a container that is still running."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        self.bundle, self.state = self.tmp / "bundle", self.tmp / "state"
        self.bundle.mkdir()
        self.state.mkdir()
        (self.bundle / "config.json").write_text(SPEC)
        (self.bundle / runc_gpu.PID_FILE).write_text(str(ended_pid()))

    def ask(self):
        return runc_gpu.confirm_ended(self.bundle, self.state, "c1", attempts=2, pause=0)

    def test_all_three_facts_confirm(self):
        self.assertTrue(self.ask()["confirmed"])

    def test_no_or_malformed_pid_is_not_evidence(self):
        for text in (None, "", "0", "-1", "12x", "1 2"):
            with self.subTest(text=text):
                path = self.bundle / runc_gpu.PID_FILE
                path.unlink(missing_ok=True)
                if text is not None:
                    path.write_text(text)
                self.assertFalse(self.ask()["confirmed"])

    def test_a_spec_without_its_own_pid_namespace_is_not_evidence(self):
        for namespaces in ([], [{"type": "mount"}], [{"type": "pid", "path": "/proc/1/ns/pid"}], None, ["pid"]):
            with self.subTest(namespaces=namespaces):
                (self.bundle / "config.json").write_text(json.dumps({"linux": {"namespaces": namespaces}}))
                self.assertFalse(self.ask()["confirmed"])
        (self.bundle / "config.json").unlink()
        self.assertFalse(self.ask()["confirmed"])

    def test_leftover_or_unreadable_state_is_not_absence(self):
        (self.state / "c1").mkdir()
        self.assertFalse(self.ask()["confirmed"])
        (self.state / "c1").rmdir()
        self.state.rmdir()
        self.assertFalse(self.ask()["confirmed"])

    def test_a_live_init_is_never_confirmed(self):
        with mock.patch.object(runc_gpu, "init_ended", return_value=False):
            self.assertFalse(self.ask()["confirmed"])
        with mock.patch.object(runc_gpu, "init_ended", return_value=None):
            self.assertFalse(self.ask()["confirmed"])

    def test_init_is_told_from_a_reused_pid_by_its_namespace(self):
        for status, expected in (("NSpid:\t4242\t1\n", False), ("NSpid:\t4242\n", True),
                                 ("NSpid:\t4242\t7\n", True), ("Name:\tx\n", None), ("NSpid:\tx\n", None)):
            for kill in (None, PermissionError()):
                with self.subTest(status=status, kill=kill), \
                        mock.patch.object(runc_gpu.os, "kill", side_effect=kill), \
                        mock.patch.object(runc_gpu.Path, "read_text", return_value="Name:\tx\n" + status):
                    self.assertIs(runc_gpu.init_ended(4242), expected)
        with mock.patch.object(runc_gpu.os, "kill"), \
                mock.patch.object(runc_gpu.Path, "read_text", side_effect=OSError("hidden")):
            self.assertIsNone(runc_gpu.init_ended(4242))

    def test_the_command_the_kit_calls(self):
        def call(*argv):
            return subprocess.run([sys.executable, str(ROOT / "scripts/runc_gpu.py"), "--confirm-ended", *argv],
                                  capture_output=True, text=True)
        gone = call(str(self.bundle), str(self.state), "c1")
        self.assertEqual((gone.returncode, json.loads(gone.stdout)["confirmed"]), (0, True))
        (self.state / "c1").mkdir()
        self.assertEqual(call(str(self.bundle), str(self.state), "c1").returncode, 4)
        self.assertEqual(call(str(self.bundle)).returncode, 2)


class FolderTests(unittest.TestCase):
    """--bundle and --state belong to the caller until this tool creates them (review of #149 at 13a1fc9)."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))
        (self.tmp / "rootfs/etc").mkdir(parents=True)
        (self.tmp / "rootfs/etc/os-release").write_text('VERSION_ID="22.04"\n')
        self.bundle, self.state = self.tmp / "bundle", self.tmp / "state"
        for patcher in (mock.patch.object(runc_gpu.shutil, "which", return_value="/usr/bin/runc"),
                        mock.patch.object(runc_gpu, "shared_libraries",
                                          return_value=(["/lib/libc.so.6", "/lib/ld.so"], "/lib/ld.so"))):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.calls = []
        self.init_pid = ended_pid()

    def record_init(self, argv):
        if self.init_pid is not None:
            Path(argv[argv.index("--pid-file") + 1]).write_text(str(self.init_pid))

    def runner(self, run_result=None, delete_code=0, delete_raises=None, delete_removes=None, state_raises=None):
        """A stand-in runc. `runc state` answers from the folder runc keeps per container under --root, so a delete
        is confirmed only if the container is really gone. By default a delete that exits 0 removes it."""
        removes = (delete_code == 0 and not delete_raises) if delete_removes is None else delete_removes
        def fake(argv, **kwargs):
            self.calls.append(argv)
            if argv[1] == "spec":
                (Path(argv[argv.index("--bundle") + 1]) / "config.json").write_text(
                    SPEC)
                return done()
            if "run" in argv:
                (self.state / argv[-1]).mkdir()  # runc keeps a container's state under --root
                self.record_init(argv)
                if run_result is None:
                    raise subprocess.TimeoutExpired(argv, kwargs.get("timeout"))
                return run_result
            if "delete" in argv:
                if removes:
                    (self.state / argv[-1]).rmdir()
                if delete_raises:
                    raise delete_raises
                return done(returncode=delete_code, stderr="container still running" if delete_code else "")
            if "state" in argv:
                if state_raises:
                    raise state_raises
                if (self.state / argv[-1]).exists():
                    return done('{"status": "running"}')
                return done(returncode=1, stderr=ABSENT)
            raise AssertionError(argv)
        return fake

    def go(self, runner, **overrides):
        options = dict(rootfs=str(self.tmp / "rootfs"), bundle=str(self.bundle), state=str(self.state),
                       rehearse_device="/dev/null")
        options.update(overrides)
        return runc_gpu.run(args(**options), runner=runner)

    def test_an_existing_bundle_or_state_is_refused_and_left_alone(self):
        for existing in ("bundle", "state"):
            with self.subTest(existing=existing):
                folder = self.tmp / existing
                folder.mkdir()
                (folder / "config.json").write_text("the caller's own spec")
                (folder / "sentinel").write_text("the caller's")
                record = self.go(self.runner(done('{"error": "x"}', 2)))
                self.assertEqual(record["outcome"], "UNKNOWN")
                self.assertIn("already exists", record["reason"])
                self.assertEqual((folder / "sentinel").read_text(), "the caller's")
                self.assertEqual((folder / "config.json").read_text(), "the caller's own spec")
                self.assertEqual(self.calls, [])
                __import__("shutil").rmtree(folder)

    def test_a_symlinked_path_is_refused(self):
        (self.tmp / "elsewhere").mkdir()
        (self.tmp / "elsewhere/sentinel").write_text("keep")
        os.symlink(self.tmp / "elsewhere", self.state)
        record = self.go(self.runner(done('{"error": "x"}', 2)))
        self.assertIn("already exists", record["reason"])
        self.assertEqual((self.tmp / "elsewhere/sentinel").read_text(), "keep")

    def test_a_finished_run_removes_only_what_it_created(self):
        (self.tmp / "sentinel").write_text("beside, not inside")
        record = self.go(self.runner(done('{"error": "libcuda.so.1: cannot open"}', 2)))
        self.assertEqual(record["outcome"], "REQUIRES_HARDWARE")
        self.assertTrue(record["cleanup"]["removed"])
        self.assertEqual(record["cleanup"]["deletion"], "confirmed")
        self.assertFalse(self.bundle.exists())
        self.assertFalse(self.state.exists())
        self.assertEqual((self.tmp / "sentinel").read_text(), "beside, not inside")

    def test_normal_return_with_surviving_container_is_unconfirmed(self):
        record = self.go(self.runner(done('{"init": 0, "device_count": 1}'), delete_removes=False))
        self.assertEqual(record["outcome"], "UNKNOWN")
        self.assertEqual(record["cleanup"]["deletion"], "unconfirmed")
        self.assertTrue(self.state.is_dir())
        self.assertTrue((self.bundle / "config.json").exists())

    def test_error_return_still_checks_oci_state(self):
        record = self.go(self.runner(done('{"error": "x"}', 2), delete_removes=False))
        self.assertEqual(record["cleanup"]["deletion"], "unconfirmed")
        self.assertTrue(any("state" in call for call in self.calls))

    def test_ambiguous_absence_is_not_confirmation(self):
        fake = self.runner(done('{"error": "x"}', 2))
        def ambiguous(argv, **kwargs):
            if "state" in argv:
                return done(returncode=1, stderr="state directory does not exist")
            return fake(argv, **kwargs)
        record = self.go(ambiguous)
        self.assertEqual(record["cleanup"]["deletion"], "unconfirmed")
        self.assertTrue(self.state.is_dir())

    def test_runc_saying_gone_is_not_enough_while_the_init_may_live(self):
        """runc 1.5.3 deletes incomplete state, exits 0 and then says "does not exist", with the processes alive."""
        for case in ("no pid recorded", "init alive"):
            with self.subTest(case=case), \
                    mock.patch.object(runc_gpu, "init_ended", return_value=False), \
                    mock.patch.object(runc_gpu.time, "sleep"):
                self.init_pid = None if case == "no pid recorded" else 4242
                record = self.go(self.runner(done('{"init": 0, "device_count": 1}')))
                self.assertEqual(record["outcome"], "UNKNOWN")
                self.assertEqual(record["cleanup"]["deletion"], "unconfirmed")
                self.assertTrue(self.state.is_dir())
                self.assertTrue((self.bundle / "config.json").exists())
                __import__("shutil").rmtree(self.bundle)
                __import__("shutil").rmtree(self.state)

    def test_malformed_probe_result_still_checks_cleanup(self):
        # Force the interpretation path to fail after a launch.
        with mock.patch.object(runc_gpu, "judge", side_effect=TypeError("bad probe")):
            record = self.go(self.runner(done("{}")))
        self.assertEqual(record["cleanup"]["deletion"], "confirmed")
        self.assertEqual(record["outcome"], "UNKNOWN")

    def test_keep_leaves_both(self):
        record = self.go(self.runner(done('{"error": "x"}', 2)), keep=True)
        self.assertFalse(record["cleanup"]["removed"])
        self.assertTrue((self.bundle / "config.json").exists())
        self.assertTrue(self.state.is_dir())

    def test_a_timeout_whose_delete_fails_keeps_the_state_and_says_so(self):
        record = self.go(self.runner(None, delete_code=1))
        self.assertEqual(record["outcome"], "FAIL")
        cleanup = record["cleanup"]
        self.assertFalse(cleanup["removed"])
        self.assertEqual(cleanup["kept"], [str(self.bundle), str(self.state)])
        self.assertEqual(cleanup["deletion"], "unconfirmed")
        self.assertIn("container still running", cleanup["evidence"]["delete"]["stderr"])
        self.assertIn("delete --force", cleanup["next"])
        self.assertTrue(any(self.state.iterdir()), "the container's state must survive for recovery")
        self.assertTrue((self.bundle / "config.json").exists())

    def test_a_timeout_whose_delete_cannot_run_keeps_the_state(self):
        record = self.go(self.runner(None, delete_raises=subprocess.TimeoutExpired(["runc"], 30)))
        self.assertFalse(record["cleanup"]["removed"])
        self.assertTrue(self.state.is_dir())

    def test_a_delete_that_exits_0_but_leaves_the_container_is_unconfirmed(self):
        """An exit status is not proof (review of #160 at 3a29aa5): runc state must say the container is gone."""
        record = self.go(self.runner(None, delete_code=0, delete_removes=False))
        cleanup = record["cleanup"]
        self.assertFalse(cleanup["removed"])
        self.assertEqual(cleanup["deletion"], "unconfirmed")
        self.assertEqual(cleanup["evidence"]["delete"]["exit"], 0)
        self.assertEqual(cleanup["evidence"]["state_check"]["exit"], 0)
        self.assertTrue(any(self.state.iterdir()), "the state that finds the container must be kept")
        self.assertTrue((self.bundle / "config.json").is_file(), "the spec is kept as evidence")

    def test_a_state_check_that_cannot_run_leaves_the_deletion_unconfirmed(self):
        record = self.go(self.runner(None, delete_code=0, state_raises=subprocess.TimeoutExpired(["runc"], 5)))
        self.assertEqual(record["cleanup"]["deletion"], "unconfirmed")
        self.assertIn("error", record["cleanup"]["evidence"]["state_check"])
        self.assertTrue(self.state.is_dir())

    def test_a_hung_delete_is_confirmed_only_by_the_state_check(self):
        gone = self.go(self.runner(None, delete_raises=subprocess.TimeoutExpired(["runc"], 18), delete_removes=True))
        self.assertEqual(gone["cleanup"]["deletion"], "confirmed")
        self.assertIn("error", gone["cleanup"]["evidence"]["delete"])

    def test_a_timeout_whose_delete_succeeds_cleans_up(self):
        record = self.go(self.runner(None, delete_code=0))
        self.assertEqual(record["outcome"], "FAIL")
        self.assertTrue(record["cleanup"]["removed"])
        self.assertFalse(self.state.exists())

    def test_a_failed_cleanup_is_reported_not_ignored(self):
        with mock.patch.object(runc_gpu.shutil, "rmtree", side_effect=PermissionError("denied")):
            record = self.go(self.runner(done('{"error": "x"}', 2)))
        self.assertFalse(record["cleanup"]["removed"])
        self.assertIn("denied", record["cleanup"]["problem"])



class TimeBoundTests(unittest.TestCase):
    """--deadline bounds the whole run and keeps a clean-up reserve (Egrit #3540 review)."""

    setUp = FolderTests.setUp
    record_init = FolderTests.record_init

    def clocked_runner(self, *, hang=(), stop_on=None, delete_takes=0.0):
        """Every step listed in `hang` uses its whole timeout; the clock moves by what each step took."""
        self.now, self.timeouts = [0.0], []

        def fake(argv, **kwargs):
            self.calls.append(argv)
            step = "spec" if argv[1] == "spec" else next(s for s in ("run", "delete", "state") if s in argv)
            self.timeouts.append((step, kwargs.get("timeout")))
            if step == "run":
                self.record_init(argv)
            if step == stop_on:
                raise runc_gpu.Stopped()
            if step in hang:
                self.now[0] += kwargs["timeout"]
                raise subprocess.TimeoutExpired(argv, kwargs["timeout"])
            if step == "spec":
                (Path(argv[argv.index("--bundle") + 1]) / "config.json").write_text(
                    SPEC)
                return done()
            if step == "run":
                (self.state / argv[-1]).mkdir()
                return done('{"error": "x"}', 2)
            if step == "state":
                self.now[0] += 1.0
                if (self.state / argv[-1]).exists():
                    return done('{"status": "running"}')
                return done(returncode=1, stderr=ABSENT)
            self.now[0] += delete_takes
            if (self.state / argv[-1]).exists():
                (self.state / argv[-1]).rmdir()
            return done()
        return fake

    def go_clocked(self, runner, **overrides):
        options = dict(rootfs=str(self.tmp / "rootfs"), bundle=str(self.bundle), state=str(self.state),
                       rehearse_device="/dev/null", timeout=60.0, deadline=110.0)
        options.update(overrides)
        return runc_gpu.run(args(**options), runner=runner, clock=lambda: self.now[0])

    def test_a_hung_run_and_its_delete_fit_inside_the_deadline(self):
        record = self.go_clocked(self.clocked_runner(hang=("run",), delete_takes=runc_gpu.CLEANUP_RESERVE - 12))
        self.assertEqual(record["outcome"], "FAIL")
        self.assertTrue(record["cleanup"]["removed"])
        self.assertEqual(record["cleanup"]["deletion"], "confirmed")
        self.assertEqual([s for s, _ in self.timeouts], ["spec", "run", "delete", "state"])
        self.assertLessEqual(sum(t for s, t in self.timeouts if s in ("delete", "state")), runc_gpu.CLEANUP_RESERVE)
        self.assertLessEqual(self.now[0], 110.0)

    def test_cleanup_uses_remaining_absolute_budget(self):
        fake = self.clocked_runner()
        def late_run(argv, **kwargs):
            result = fake(argv, **kwargs)
            if "run" in argv:
                self.now[0] = 105.0
            return result
        record = self.go_clocked(late_run)
        self.assertEqual(record["cleanup"]["deletion"], "unconfirmed")
        self.assertTrue(self.state.is_dir())
        self.assertNotIn("delete", dict(self.timeouts))
        self.assertNotIn("state", dict(self.timeouts))

    def test_a_step_never_gets_more_than_is_left(self):
        start = [0.0]
        budget = runc_gpu.Budget(110.0, clock=lambda: start[0])
        self.assertEqual(budget.limit(60, "runc run"), 60)
        start[0] = 50.0
        self.assertEqual(budget.limit(60, "runc run"), 30.0)
        start[0] = 80.0
        with self.assertRaises(runc_gpu.OutOfTime):
            budget.limit(60, "runc run")

    def test_no_time_left_starts_no_container(self):
        def slow_spec(argv, **kwargs):
            self.calls.append(argv)
            (Path(argv[argv.index("--bundle") + 1]) / "config.json").write_text(
                SPEC)
            self.now[0] += 85.0  # spec returned, but the run would start inside the reserve
            return done()
        self.now = [0.0]
        record = self.go_clocked(slow_spec)
        self.assertEqual(record["outcome"], "UNKNOWN")
        self.assertIn("no time was left for runc run", record["reason"])
        self.assertEqual([c[1] for c in self.calls], ["spec"])
        self.assertTrue(record["cleanup"]["removed"])
        self.assertFalse(self.state.exists())

    def test_a_spec_that_times_out_is_cleaned_up_and_nothing_is_deleted(self):
        record = self.go_clocked(self.clocked_runner(hang=("spec",)))
        self.assertEqual(record["outcome"], "UNKNOWN")
        self.assertIn("runc spec did not finish", record["reason"])
        self.assertEqual([s for s, _ in self.timeouts], ["spec"])
        self.assertTrue(record["cleanup"]["removed"])
        self.assertFalse(self.bundle.exists())

    def test_a_stop_during_the_run_deletes_the_container_within_the_reserve(self):
        record = self.go_clocked(self.clocked_runner(stop_on="run"))
        self.assertEqual(record["outcome"], "UNKNOWN")
        self.assertTrue(record["stopped"])
        self.assertEqual([s for s, _ in self.timeouts], ["spec", "run", "delete", "state"])
        self.assertLessEqual(dict(self.timeouts)["delete"] + dict(self.timeouts)["state"], runc_gpu.CLEANUP_RESERVE)
        self.assertTrue(record["cleanup"]["removed"])

    def test_kit_distinguishes_acknowledged_failure_from_interpreter_error(self):
        argv = ["--rootfs", "x", "--bundle", "y", "--state", "z"]
        for launched, deletion, expected in [(True, "confirmed", 5), (True, "unconfirmed", 4),
                                              (False, None, 5)]:
            record = {"launch_attempted": launched, "cleanup": {"deletion": deletion}, "outcome": "FAIL"}
            with self.subTest(record=record), mock.patch.object(runc_gpu, "run", return_value=record), \
                    mock.patch("signal.signal"), mock.patch("builtins.print"):
                self.assertEqual(runc_gpu.main(argv + ["--kit-exit-status"]), expected)
                self.assertEqual(runc_gpu.main(argv), 4 if expected == 4 else 1)

    def test_a_deadline_inside_the_reserve_is_refused(self):
        with self.assertRaises(SystemExit):
            with mock.patch("sys.stderr"):
                runc_gpu.main(["--rootfs", "x", "--bundle", "y", "--state", "z", "--deadline", "30"])

if __name__ == "__main__":
    unittest.main()
