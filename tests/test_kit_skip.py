"""The board kit honours explicit skips before invoking prerequisite commands."""

import hashlib
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "run-kit.sh"
OTHER_BLOCKS = "device,fetch-rootfs,unpack-rootfs,rootfs,runc,runc-gpu"


class SkipPrerequisites(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)
        self.out = self.work / "results"
        self.witness = self.work / "calls.txt"
        fake = self.work / "preflight"
        fake.write_text(
            '#!/bin/sh\nprintf "%s\\n" "$*" >> "$KIT_TEST_WITNESS"\n'
            'if [ "$2" = "--help" ]; then echo --paste; fi\n'
        )
        fake.chmod(0o755)
        self.env = {
            "HOME": str(self.work),
            "PATH": os.environ["PATH"],
            "KIT_ONLY": "gpu-container",
            "KIT_OFFLINE": "1",
            "KIT_RESULTS": str(self.out),
            "EGRIT_PREFLIGHT": str(fake),
            "KIT_TEST_WITNESS": str(self.witness),
        }

    def run_kit(self, skip):
        result = subprocess.run(["bash", str(SCRIPT)], cwd=self.work,
                                env={**self.env, "KIT_SKIP": skip}, capture_output=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        raw = (self.out / "results.txt").read_bytes()
        lines = raw.splitlines(keepends=True)
        digest = hashlib.sha256(b"".join(lines[:-1])).hexdigest()
        self.assertEqual(lines[-1], f"sha256 {digest} (of every line above this one)\n".encode())
        return raw

    def test_skipped_capture_does_not_probe_help_on_start_or_resume(self):
        skip = OTHER_BLOCKS + ",capture"
        first = self.run_kit(skip)
        self.assertIn(b"\nSKIPPED: left out by KIT_SKIP\n", first.split(b"=== capture ", 1)[1])
        self.assertEqual(self.run_kit(skip), first)
        self.assertFalse(self.witness.exists(), self.witness.read_text() if self.witness.exists() else "")

    def test_unskipped_capture_checks_help_once_and_runs(self):
        first = self.run_kit(OTHER_BLOCKS)
        self.assertIn(b"\nexit 0\n", first.split(b"=== capture ", 1)[1])
        self.assertEqual(self.run_kit(OTHER_BLOCKS), first)
        self.assertEqual(self.witness.read_text().splitlines(),
                         ["capture --help", f"capture -d {self.out / 'capture'}"])
