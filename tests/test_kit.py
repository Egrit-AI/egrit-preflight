"""The board kit (#122): its sample inputs, run-kit.sh off a Jetson, and a reproducible tarball. Not hardware."""

import hashlib
import io
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
from pathlib import Path

from egrit_preflight import cli

ROOT = Path(__file__).resolve().parent.parent
KIT = ROOT / "examples/kit"
SCRIPT = ROOT / "scripts/run-kit.sh"


def run(argv):
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(argv, out=out, err=err)
    return code, out.getvalue(), err.getvalue()


class KitInputTests(unittest.TestCase):
    def test_workload_is_read_by_assess(self):
        code, out, err = run(["assess", "--target", "kp-labs-serval-nano", "--workload", str(KIT / "workload.json")])
        self.assertIn(code, (0, 1), err)
        self.assertEqual(json.loads(out)["format"], "egrit-preflight.target-assessment/2")

    def test_sample_pack_is_usable(self):
        code, out, err = run(["pack", str(KIT / "sample-pack.json"), "--json"])
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["records"], ["jetpack-6.2.1"])

    def test_sample_pack_verifies_against_the_test_roots(self):
        try:
            import cryptography  # noqa: F401
        except ImportError:
            self.skipTest("the signature library is not installed")
        code, out, err = run(["verify", "pack", str(KIT / "sample-pack.json"), "--trust-roots",
                              str(KIT / "test-trust-roots.json"), "--json"])
        self.assertEqual(json.loads(out)["state"], "trusted", out + err)

    def test_build_record_template_reads_as_unknown_never_fail(self):
        with tempfile.TemporaryDirectory() as d:
            target = Path(d) / "device.json"
            target.write_text(json.dumps({"software": {"jetpack": "6.2.1", "jetson_linux": "36.4.4"}}))
            code, out, err = run(["engine", "--engine", str(KIT / "workload.json"), "--build-record",
                                  str(KIT / "build-record.template.json"), "--target", str(target), "--json"])
        result = json.loads(out)
        self.assertNotIn("FAIL", {c["outcome"] for c in result["checks"]})
        self.assertEqual(code, 0, err)

    def test_pinned_references_are_digests(self):
        pins = json.loads((KIT / "pinned-references.json").read_text())
        for ref in pins["images"].values():
            self.assertRegex(ref, r"@sha256:[0-9a-f]{64}$")

    def test_every_fetched_file_is_pinned_by_address_and_hash(self):
        pins = json.loads((KIT / "pinned-references.json").read_text())
        self.assertEqual(sorted(pins["fetched_files"]), ["model", "model-resnet50", "rootfs-amd64", "rootfs-arm64"])
        for name, pin in pins["fetched_files"].items():
            self.assertRegex(pin["url"], r"^https://[a-z0-9.-]+/", name)
            self.assertRegex(pin["sha256"], r"^[0-9a-f]{64}$", name)
            self.assertTrue(pin["source"], name)


@unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("bash") and shutil.which("timeout")
                     and shutil.which("tac"), "run-kit.sh is for Linux boards")
class RunKitTests(unittest.TestCase):
    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory()
        base = Path(self.scratch.name)
        self.home, self.work = base / "home", base / "work"
        self.home.mkdir()
        self.work.mkdir()
        # A Docker endpoint that cannot exist, so the container blocks are skipped rather than run, even on a CI
        # runner whose own Docker works.
        self.env = {"HOME": str(self.home), "PATH": "/usr/bin:/bin", "KIT_INPUTS": str(KIT),
                    "DOCKER_HOST": "unix://" + str(Path(self.scratch.name) / "no-such.sock"),
                    "EGRIT_PREFLIGHT": f"{sys.executable} -m egrit_preflight",
                    "PYTHONPATH": str(ROOT / "src"), "LANG": "C.UTF-8", "KIT_OFFLINE": "1"}

    def tearDown(self):
        self.scratch.cleanup()

    def kit(self, *args):
        return subprocess.run(["bash", str(SCRIPT), *args], cwd=self.work, env=self.env, capture_output=True,
                              text=True, timeout=600)

    def test_unusable_timeout_refuses_before_recording_any_blocks(self):
        tools = self.work / "tools"
        tools.mkdir()
        timeout = tools / "timeout"
        timeout.write_text("#!/bin/sh\nexit 127\n")
        timeout.chmod(0o755)
        self.env["PATH"] = f"{tools}:{self.env['PATH']}"
        result = self.kit()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("timeout --kill-after", result.stderr)
        out = self.work / "kit-results"
        self.assertFalse(out.exists())

        out.mkdir()
        partial = {"done.txt": b"doctor\n", "results.txt": b"prior partial run\n"}
        for name, data in partial.items():
            (out / name).write_bytes(data)
        resumed = self.kit()
        self.assertNotEqual(resumed.returncode, 0)
        self.assertIn("timeout --kill-after", resumed.stderr)
        self.assertEqual({f.name: f.read_bytes() for f in out.iterdir()}, partial)

    def test_log_check_requires_both_doctor_outcome_and_intact_bytes(self):
        path = self.work / "results.txt"
        body = b"=== doctor (limit 60s)\nEnvironment (read from this process):\n  [FAIL] fixture: unavailable\n"
        checker = [sys.executable, str(ROOT / "scripts/check_kit_log.py"), str(path)]
        for exit_code, tamper, valid in ((1, False, True), (0, False, False), (1, True, False)):
            with self.subTest(exit_code=exit_code, tamper=tamper):
                data = body + f"exit {exit_code}\n".encode()
                trailer = f"sha256 {hashlib.sha256(data).hexdigest()} (of every line above this one)\n".encode()
                path.write_bytes((b"changed\n" if tamper else b"") + data + trailer)
                result = subprocess.run(checker, capture_output=True)
                self.assertEqual(result.returncode == 0, valid, result.stderr)

    def test_syntax(self):
        self.assertEqual(subprocess.run(["bash", "-n", str(SCRIPT)]).returncode, 0)

    def test_runs_off_a_jetson_and_cleans_only_what_it_created(self):
        mine = self.work / "my-notes.txt"
        mine.write_text("not the kit's")
        done = self.kit()
        self.assertEqual(done.returncode, 0, done.stderr)
        results = (self.work / "kit-results/results.txt").read_text()
        lines = results.splitlines()
        self.assertRegex(lines[-1], r"^sha256 [0-9a-f]{64} ")
        body = "".join(line + "\n" for line in lines[:-1])
        self.assertEqual(lines[-1].split()[1], hashlib.sha256(body.encode()).hexdigest())
        doctor = results.split("=== doctor (", 1)[1].split("=== ", 1)[0]
        self.assertIn("Environment (read from this process):", doctor)
        expected_exit = 1 if "[FAIL]" in doctor else 0
        self.assertEqual(doctor.rstrip().splitlines()[-1], f"exit {expected_exit}")
        self.assertIn("=== observe", results)
        self.assertIn("SKIPPED: needs a Jetson", results)
        for block in ("doctor", "device", "inventory", "target", "assess", "pack", "verify", "engine", "reach",
                      "userns", "preflight-in-userns", "fetch-rootfs", "unpack-rootfs", "rootfs", "runc", "runc-gpu",
                      "fetch-model", "build-engine", "engine-record", "engine-built", "image", "gpu-probe", "capture"):
            self.assertIn(f"=== {block} ", results)
        # Offline, nothing is fetched and no host is asked anything.
        for name in ("reach", "fetch-model", "fetch-model-resnet50", "fetch-rootfs", "image", "gpu-probe"):
            record = results.split(f"=== {name} (", 1)[1].split("=== ", 1)[0]
            self.assertIn("SKIPPED: KIT_OFFLINE is set, so nothing is fetched", record)
        self.assertNotIn("fetching ", results)
        self.assertNotRegex(results, r"(?m)^\S+: (NOT )?reachable")
        self.assertNotIn("TIMED OUT", results)

        again = self.kit()
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertEqual((self.work / "kit-results/results.txt").read_text(), results, "a finished run resumes as done")

        created = (self.work / "kit-results/created.txt").read_text().splitlines()
        for path in created:
            self.assertTrue(path.startswith((str(self.work / "kit-results"), str(self.home / ".docker"))), path)
        (self.home / ".docker").mkdir()  # as if the Docker client had created it during the run
        self.assertEqual(self.kit("--clean").returncode, 0)
        self.assertFalse((self.work / "kit-results").exists())
        self.assertFalse((self.home / ".docker").exists())
        self.assertEqual(mine.read_text(), "not the kit's")
        self.assertEqual(sorted(p.name for p in self.work.iterdir()), ["my-notes.txt"])

    def test_an_existing_docker_folder_is_never_removed(self):
        (self.home / ".docker").mkdir()
        (self.home / ".docker/config.json").write_text("{}")
        self.assertEqual(self.kit().returncode, 0)
        self.assertEqual(self.kit("--clean").returncode, 0)
        self.assertTrue((self.home / ".docker/config.json").exists())

    def test_selected_cleanup_preserves_later_unrelated_files(self):
        self.env["KIT_ONLY"] = "gpu-container"
        out = self.work / "kit-results"
        self.assertEqual(self.kit().returncode, 0)
        self.assertTrue((out / "capture/manifest.json").is_file())
        retained = {"operator-note.txt": b"my private note\n", "model.onnx": b"not fetched by this run\n"}
        for name, data in retained.items():
            (out / name).write_bytes(data)
        self.assertEqual(self.kit("--clean").returncode, 0)
        self.assertTrue(out.is_dir())
        self.assertEqual({path.name: path.read_bytes() for path in out.iterdir()}, retained)

    def test_cleanup_preserves_a_preexisting_results_directory_when_empty(self):
        self.env["KIT_ONLY"] = "gpu-container"
        out = self.work / "kit-results"
        out.mkdir()
        self.assertEqual(self.kit().returncode, 0)
        self.assertEqual(self.kit("--clean").returncode, 0)
        self.assertTrue(out.is_dir())
        self.assertEqual(list(out.iterdir()), [])

    def fetching_kit(self, model_sha256):
        """Run only the fetch blocks, against a local file in place of the public addresses."""
        payload = Path(self.scratch.name) / "payload.bin"
        payload.write_bytes(b"a small public file\n")
        inputs = Path(self.scratch.name) / "inputs"
        shutil.copytree(KIT, inputs)
        pins = json.loads((inputs / "pinned-references.json").read_text())
        for name, pin in pins["fetched_files"].items():
            pin["url"] = payload.as_uri()
            pin["sha256"] = "0" * 64
        pins["fetched_files"]["model"]["sha256"] = model_sha256 or hashlib.sha256(payload.read_bytes()).hexdigest()
        (inputs / "pinned-references.json").write_text(json.dumps(pins))
        out = self.work / "kit-results"
        out.mkdir()
        (out / "results.txt").write_text("KIT_MODE only= offline=0\n")
        # Every block but the two fetches is marked done, so nothing else runs and no host is contacted.
        (out / "done.txt").write_text("".join(name + "\n" for name in (
            "doctor", "device", "inventory", "observe", "container-readiness", "target", "assess", "pack", "verify",
            "save-device-record", "engine", "reach", "userns", "preflight-in-userns", "unpack-rootfs", "rootfs",
            "runc", "runc-gpu", "build-engine", "engine-record", "engine-built", "image", "gpu-probe", "capture")))
        env = dict(self.env, KIT_INPUTS=str(inputs))
        del env["KIT_OFFLINE"]
        done = subprocess.run(["bash", str(SCRIPT)], cwd=self.work, env=env, capture_output=True, text=True,
                              timeout=120)
        self.assertEqual(done.returncode, 0, done.stderr)
        return out, (out / "results.txt").read_text()

    def test_a_fetched_file_is_kept_only_when_its_hash_is_the_recorded_one(self):
        out, results = self.fetching_kit(model_sha256=None)
        self.assertIn(f"kept {out / 'model.onnx'}", results)
        self.assertEqual((out / "model.onnx").read_bytes(), b"a small public file\n")
        # The root filesystem's pin does not match the bytes served: refused, deleted, and said so.
        self.assertIn("REFUSED:", results)
        self.assertFalse((out / "rootfs.tar.gz").exists())
        self.assertEqual([p.name for p in out.iterdir() if p.name.endswith(".part")], [])

    def test_a_wrong_hash_never_leaves_the_model_behind(self):
        out, results = self.fetching_kit(model_sha256="f" * 64)
        self.assertEqual(results.count("REFUSED:"), 2, results)
        self.assertFalse((out / "model.onnx").exists())

    def test_gpu_container_runs_only_its_own_blocks(self):
        self.env["KIT_ONLY"] = "gpu-container"
        result = self.kit()
        self.assertEqual(result.returncode, 0, result.stderr)
        results = (self.work / "kit-results" / "results.txt").read_text()
        ran = re.findall(r"^=== (\S+) ", results, re.M)
        self.assertEqual(ran, ["device", "fetch-rootfs", "unpack-rootfs", "rootfs", "runc", "runc-gpu", "capture"])
        # Offline here, so the one network block says why it fetched nothing, and nothing after it starts a container.
        self.assertIn("SKIPPED: KIT_OFFLINE is set, so nothing is fetched", results)
        for name in ("fetch-model", "build-engine", "image", "gpu-probe", "reach"):
            self.assertNotIn(f"=== {name} ", results)
        self.assertRegex(results.splitlines()[-1], r"^sha256 [0-9a-f]{64} ")

    def test_an_unknown_selection_is_refused_before_anything_is_recorded(self):
        self.env["KIT_ONLY"] = "everything"
        result = self.kit()
        self.assertEqual(result.returncode, 2)
        self.assertIn("KIT_ONLY=everything", result.stderr)
        self.assertFalse((self.work / "kit-results").exists())

    def test_changing_selection_preserves_existing_results_and_checkpoint(self):
        out = self.work / "kit-results"
        for first, second in (("", "gpu-container"), ("gpu-container", "")):
            with self.subTest(first=first):
                self.env["KIT_ONLY"] = first
                self.assertEqual(self.kit().returncode, 0)
                files = (out / "results.txt", out / "done.txt", out / "created.txt")
                original = [path.read_bytes() for path in files]
                self.env["KIT_ONLY"] = second
                result = self.kit()
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("fresh KIT_RESULTS", result.stderr)
                self.assertEqual([path.read_bytes() for path in files], original)
                self.env["KIT_ONLY"] = first
                self.assertEqual(self.kit().returncode, 0)
                self.assertEqual([path.read_bytes() for path in files], original)
                self.assertEqual(self.kit("--clean").returncode, 0)

    def test_changing_offline_mode_preserves_existing_results_and_checkpoint(self):
        out = self.work / "kit-results"
        self.env["KIT_ONLY"] = "gpu-container"
        self.assertEqual(self.kit().returncode, 0)
        self.assertEqual((out / "results.txt").read_text().splitlines()[0], "KIT_MODE only=gpu-container offline=1")
        files = (out / "results.txt", out / "done.txt", out / "created.txt")
        original = [path.read_bytes() for path in files]
        # Offline then online: the blocks skipped offline are in done.txt and must not count as run.
        del self.env["KIT_OFFLINE"]
        result = self.kit()
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("fresh KIT_RESULTS", result.stderr)
        self.assertEqual([path.read_bytes() for path in files], original)
        # Online then offline, from a log the online run would have started.
        self.assertEqual(self.kit("--clean").returncode, 0)
        out.mkdir()
        online = {"results.txt": b"KIT_MODE only=gpu-container offline=0\n=== device (limit 30s)\nexit 0\n",
                  "done.txt": b"device\n"}
        for name, data in online.items():
            (out / name).write_bytes(data)
        self.env["KIT_OFFLINE"] = "1"
        result = self.kit()
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertEqual({f.name: f.read_bytes() for f in out.iterdir()}, online)

    def test_unidentified_checkpoints_require_fresh_results(self):
        # An old offline fetch may already be marked done. Its mode cannot be proved.
        out = self.work / "kit-results"
        out.mkdir()
        (out / "done.txt").write_bytes(b"fetch-rootfs\n")
        del self.env["KIT_OFFLINE"]
        for header in (None, "=== doctor (limit 60s)", "KIT_ONLY=gpu-container"):
            with self.subTest(header=header):
                if header is not None:
                    (out / "results.txt").write_text(header + "\n")
                prior = {f.name: f.read_bytes() for f in out.iterdir()}
                for selection in ("", "gpu-container"):
                    self.env["KIT_ONLY"] = selection
                    result = self.kit()
                    self.assertEqual(result.returncode, 2, result.stderr)
                    self.assertIn("fresh KIT_RESULTS", result.stderr)
                    self.assertEqual({f.name: f.read_bytes() for f in out.iterdir()}, prior)

    def test_gpu_container_capture_asks_only_this_boards_docker_socket(self):
        tools = self.work / "tools"
        tools.mkdir()
        seen = self.work / "docker-env.txt"
        docker = tools / "docker"
        docker.write_text(f'#!/bin/sh\necho "host=${{DOCKER_HOST-}} context=${{DOCKER_CONTEXT-}}" >> {seen}\nexit 1\n')
        docker.chmod(0o755)
        self.env.update(PATH=f"{tools}:{self.env['PATH']}", KIT_ONLY="gpu-container",
                        DOCKER_HOST="tcp://192.0.2.1:2376", DOCKER_CONTEXT="remote")
        self.assertEqual(self.kit().returncode, 0)
        calls = seen.read_text().splitlines()
        self.assertTrue(calls)
        self.assertEqual(set(calls), {"host=unix:///var/run/docker.sock context="})

    def test_stopping_the_kit_stops_the_running_block_and_leaves_an_unsealed_partial_log(self):
        # A planted preflight whose `doctor` hangs far past this test, under a name nothing else uses.
        tools = self.work / "tools"
        tools.mkdir()
        fake = tools / "fake-preflight"
        fake.write_text('#!/bin/sh\n[ "$1" = doctor ] && exec sleep 603\nexit 0\n')
        fake.chmod(0o755)
        self.env["EGRIT_PREFLIGHT"] = str(fake)
        kit = subprocess.Popen(["bash", str(SCRIPT)], cwd=self.work, env=self.env, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL)
        results = self.work / "kit-results" / "results.txt"
        for _ in range(100):
            if results.exists() and "=== doctor" in results.read_text():
                break
            time.sleep(0.1)
        time.sleep(0.5)
        kit.send_signal(signal.SIGTERM)
        self.assertEqual(kit.wait(timeout=30), 143)
        left = subprocess.run(["pgrep", "-f", "sleep 603"], capture_output=True, text=True)
        self.assertEqual(left.stdout, "", "the block outlived the stop of the kit")
        text = results.read_text()
        self.assertIn("INTERRUPTED: the kit was stopped during this block", text)
        self.assertTrue(text.rstrip().splitlines()[-1].startswith("INTERRUPTED:"))
        self.assertNotRegex(text, r"(?m)^sha256 [0-9a-f]{64} ")
        self.assertNotIn("doctor", (self.work / "kit-results" / "done.txt").read_text().split())

    def test_never_uses_sudo_or_logs_in(self):
        text = SCRIPT.read_text()
        for word in ("sudo ", "docker login", "read -s", "password"):
            self.assertNotIn(word, text.lower().replace("never uses sudo", ""))


class BuildKitTests(unittest.TestCase):
    def test_the_tarball_is_reproducible(self):
        sys.path.insert(0, str(ROOT / "scripts"))
        try:
            import build_kit
        finally:
            sys.path.pop(0)
        with tempfile.TemporaryDirectory() as d:
            wheel = Path(d) / "egrit_preflight-0.0.0-py3-none-any.whl"
            wheel.write_bytes(b"not really a wheel")
            first = build_kit.build(wheel, 1796001683, "egrit-preflight-kit")
            os.utime(SCRIPT)  # a newer file time must not change the bytes
            second = build_kit.build(wheel, 1796001683, "egrit-preflight-kit")
            # The release form is uncompressed, so its bytes do not depend on the machine's compression library.
            plain = build_kit.build(wheel, 1796001683, "egrit-preflight-kit", compress=False)
            again = build_kit.build(wheel, 1796001683, "egrit-preflight-kit", compress=False)
        self.assertEqual(first, second)
        self.assertEqual(plain, again)
        self.assertEqual(plain[257:262], b"ustar")
        with tarfile.open(fileobj=io.BytesIO(plain)) as tar:
            self.assertIn("egrit-preflight-kit/inputs/pinned-references.json", tar.getnames())
        with tarfile.open(fileobj=io.BytesIO(first)) as tar:
            members = tar.getmembers()
        names = [m.name for m in members]
        self.assertEqual(names, sorted(names))
        self.assertIn("egrit-preflight-kit/run-kit.sh", names)
        self.assertIn("egrit-preflight-kit/runc_gpu.py", names)
        for helper in ("board_offers.py", "measure.py", "kit_transfer.py"):
            self.assertIn("egrit-preflight-kit/" + helper, names)
        self.assertIn("egrit-preflight-kit/inputs/sample-pack.json", names)
        self.assertTrue(all(m.mtime == 1796001683 and m.uid == 0 for m in members))
        self.assertEqual(next(m for m in members if m.name.endswith("run-kit.sh")).mode, 0o755)


if __name__ == "__main__":
    unittest.main()
