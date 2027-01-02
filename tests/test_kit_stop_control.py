"""Off-board shell contract tests; no runtime, GPU or network."""
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

RUNNER = Path(__file__).resolve().parents[1] / "scripts/run-kit.sh"


@unittest.skipUnless(shutil.which("bash") and shutil.which("timeout"), "GNU timeout and bash required")
class KitStopControlTests(unittest.TestCase):
    def test_cleanup_marker_and_resume(self):
        # Execute the actual block function and startup guard, not a reimplementation.
        source = RUNNER.read_text()
        prefix = source[:source.index("if [ ! -d \"$OUT\" ]; then")]
        block = source[source.index("block() {"):source.index("fetch() {")]
        for name, status in [(n, s) for n in ("runc", "runc-gpu") for s in (0, 1, 3, 4, 5, 137)]:
            with self.subTest(name=name, status=status), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                out = root / "results"
                out.mkdir()
                (out / "done.txt").touch()
                script = root / "fixture.sh"
                script.write_text(prefix + "\n" + block + """
selected() { return 0; }
missing() { :; }
block "$FIXTURE_BLOCK" 2 any -- bash -c 'exit "$1"' bash "$FIXTURE_STATUS"
echo subsequent >> "$RESULTS"
""")
                env = dict(os.environ, KIT_RESULTS=str(out), KIT_ONLY="gpu-container",
                           FIXTURE_BLOCK=name, FIXTURE_STATUS=str(status))
                result = subprocess.run(["bash", str(script)], env=env, capture_output=True,
                                        text=True, timeout=8)
                # 3 is the GPU helper's own status; from the plain block it means nothing.
                held = status not in ((0, 3, 5) if name == "runc-gpu" else (0, 5))
                self.assertEqual((out / "cleanup-unconfirmed").exists(), held)
                self.assertEqual(result.returncode, 4 if held else 0)
                self.assertEqual("subsequent" in (out / "results.txt").read_text(), not held)
                if held:
                    for flags in ([], ["--clean"]):
                        refused = subprocess.run(["bash", str(RUNNER), *flags], env=env,
                                                 capture_output=True, text=True, timeout=8)
                        self.assertEqual(refused.returncode, 4)
                        self.assertTrue((out / "cleanup-unconfirmed").exists())

    def test_held_run_and_clean_keep_prior_evidence_byte_identical(self):
        # Execute the real startup gate, stopping before any board block.
        source = RUNNER.read_text()
        startup = source[:source.index("# Every run block uses this form.")]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out = root / "results"
            out.mkdir()
            prior = {
                "cleanup-unconfirmed": b"synthetic recovery marker\n",
                "results.txt": b"prior synthetic evidence\n",
                "created.txt": f"{out / 'artifact.bin'}\n".encode(),
                "done.txt": b"device\n",
                "artifact.bin": b"synthetic fixture payload",
            }
            for name, data in prior.items():
                (out / name).write_bytes(data)
            runner = root / "held-startup.sh"
            runner.write_text(startup + "\nexit 98\n")
            env = dict(os.environ, KIT_RESULTS=str(out), KIT_ONLY="", KIT_OFFLINE="1")
            for flags in ((), ("--clean",)):
                with self.subTest(flags=flags):
                    done = subprocess.run(["bash", str(runner), *flags], env=env,
                                          capture_output=True, text=True, timeout=8)
                    self.assertEqual(done.returncode, 4, done.stdout + done.stderr)
                    self.assertIn("unresolved OCI cleanup", done.stderr)
                    self.assertEqual({p.name: p.read_bytes() for p in out.iterdir()}, prior)
