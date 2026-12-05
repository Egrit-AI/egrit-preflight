"""scripts/runc_gpu.py (#49): the rootless GPU container's spec, outcome and refusals. Not hardware."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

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
                rehearse_device=None, timeout=10.0, keep=False)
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


if __name__ == "__main__":
    unittest.main()
