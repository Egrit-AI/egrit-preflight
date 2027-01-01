"""The board-kit builder must keep the wheel it was asked to package."""

from hashlib import sha256
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "build_kit.py"
WHEEL_BYTES = b"synthetic wheel input"


class KitBuilderOutputTests(unittest.TestCase):
    def build(self, wheel, output):
        return subprocess.run(
            [sys.executable, SCRIPT, "--wheel", wheel, "--epoch", "1798124045", "-o", output],
            capture_output=True, text=True, timeout=30, check=False,
        )

    def test_input_wheel_and_existing_aliases_are_preserved(self):
        for kind in ("same path", "hard link", "symbolic link"):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as scratch:
                work = Path(scratch)
                wheel = work / "egrit_preflight-test-py3-none-any.whl"
                wheel.write_bytes(WHEEL_BYTES)
                output = work / "kit.tar"
                if kind == "same path":
                    output = wheel
                elif kind == "hard link":
                    os.link(wheel, output)
                else:
                    output.symlink_to(wheel.name)
                done = self.build(wheel, output)
                self.assertEqual(wheel.read_bytes(), WHEEL_BYTES)
                self.assertTrue(output.samefile(wheel))
                self.assertEqual((done.returncode, done.stdout), (2, ""))
                self.assertIn("must not refer to the input wheel", done.stderr)
                self.assertNotIn("Traceback", done.stderr)

    def test_distinct_output_remains_reproducible_and_retains_input_bytes(self):
        with tempfile.TemporaryDirectory() as scratch:
            work = Path(scratch)
            wheel = work / "egrit_preflight-test-py3-none-any.whl"
            wheel.write_bytes(WHEEL_BYTES)
            output = work / "kit.tar"
            done = self.build(wheel, output)
            self.assertEqual(done.returncode, 0, done.stderr)
            archive_bytes = output.read_bytes()
            self.assertEqual(done.stdout.strip(), f"{sha256(archive_bytes).hexdigest()}  kit.tar")
            self.assertEqual(self.build(wheel, output).returncode, 0)
            self.assertEqual(output.read_bytes(), archive_bytes)
            self.assertEqual(wheel.read_bytes(), WHEEL_BYTES)
            with tarfile.open(output) as archive:
                with archive.extractfile(f"egrit-preflight-kit/{wheel.name}") as packaged:
                    self.assertEqual(packaged.read(), WHEEL_BYTES)
