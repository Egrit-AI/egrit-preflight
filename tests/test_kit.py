"""The board kit (#122): its sample inputs, run-kit.sh off a Jetson, and a reproducible tarball. Not hardware."""

import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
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
                    "PYTHONPATH": str(ROOT / "src"), "LANG": "C.UTF-8"}

    def tearDown(self):
        self.scratch.cleanup()

    def kit(self, *args):
        return subprocess.run(["bash", str(SCRIPT), *args], cwd=self.work, env=self.env, capture_output=True,
                              text=True, timeout=600)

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
        self.assertIn("=== observe", results)
        self.assertIn("SKIPPED: needs a Jetson", results)
        self.assertIn("SKIPPED: no reachable Docker daemon", results)
        for block in ("doctor", "device", "inventory", "target", "assess", "pack", "verify", "engine"):
            self.assertIn(f"=== {block} ", results)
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
        self.assertEqual(first, second)
        with tarfile.open(fileobj=io.BytesIO(first)) as tar:
            members = tar.getmembers()
        names = [m.name for m in members]
        self.assertEqual(names, sorted(names))
        self.assertIn("egrit-preflight-kit/run-kit.sh", names)
        self.assertIn("egrit-preflight-kit/inputs/sample-pack.json", names)
        self.assertTrue(all(m.mtime == 1796001683 and m.uid == 0 for m in members))
        self.assertEqual(next(m for m in members if m.name.endswith("run-kit.sh")).mode, 0o755)


if __name__ == "__main__":
    unittest.main()
