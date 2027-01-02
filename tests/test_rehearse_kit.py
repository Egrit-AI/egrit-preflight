"""The published-kit rehearsal must receive the archive made by its own run.

The kit here is entirely synthetic: a text file in place of the wheel and a
stand-in run-kit.sh create inert records using the shipped transfer helper.
No device detection, model, container, or external connection is exercised.
"""

import hashlib
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ("bash", "realpath", "sha256sum", "sed", "cmp", "sort", "xargs")

STAND_IN = r"""#!/usr/bin/env bash
set -euo pipefail
test "${KIT_OFFLINE:-}" = 1
python3 - <<'SYNTHETIC'
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
root = Path("kit-results")
capture = root / "capture"
capture.mkdir(parents=True)
(root / "device.json").write_text("{}")
body = b"=== doctor example\nexit 0\n=== capture example\nexit 0\n"
(root / "results.txt").write_bytes(body + b"sha256 " + hashlib.sha256(body).hexdigest().encode()
                                   + b" (of every line above this one)\n")
payload = b"{}"
(capture / "device-inventory.json").write_bytes(payload)
digest = hashlib.sha256(payload).hexdigest()
manifest = json.dumps({"files": {"device-inventory.json": "sha256:" + digest}}).encode()
(capture / "manifest.json").write_bytes(manifest)
(capture / "SHA256SUMS").write_text(digest + "  device-inventory.json\n")
(root / "measure").mkdir()
(root / "measure" / "invented.json").write_text("{}")
(root / "measure" / "ignored.part").write_text("not returned")
mode = os.environ["REHEARSE_STAND_IN"]
if mode == "missing-archive":
    sys.exit(0)
if mode == "missing-member":
    (root / "device.json").rename(root / "saved")
subprocess.run([sys.executable, "egrit-preflight-kit/kit_transfer.py", "bundle", str(root)], check=True)
if mode == "missing-member":
    (root / "saved").rename(root / "device.json")
if mode == "changed-device":
    (root / "device.json").write_text('{"synthetic":"different"}')
if mode == "changed-capture":
    (capture / "device-inventory.json").write_text('{"synthetic":"different"}')
SYNTHETIC
"""


@unittest.skipUnless(sys.platform.startswith("linux") and all(shutil.which(p) for p in TOOLS),
                     "published-kit rehearsal uses Linux CLI tools")
class RehearseActualArchive(unittest.TestCase):
    def run_rehearsal(self, mode):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            kit = root / "egrit-preflight-kit"
            kit.mkdir()
            wheel = b"synthetic wheel stand-in"
            (kit / "egrit_preflight-0.8.0-py3-none-any.whl").write_bytes(wheel)
            (kit / "run-kit.sh").write_text(STAND_IN)
            shutil.copyfile(ROOT / "scripts/kit_transfer.py", kit / "kit_transfer.py")
            path = root / "kit.tar"
            with tarfile.open(path, "w") as archive:
                archive.add(kit, arcname=kit.name)
            env = dict(os.environ, REHEARSE_STAND_IN=mode)
            return subprocess.run(
                ["bash", str(ROOT / "scripts/rehearse_kit.sh"), str(path),
                 hashlib.sha256(wheel).hexdigest()],
                env=env, capture_output=True, text=True, timeout=30)

    def test_actual_archive_and_truncated_text(self):
        done = self.run_rehearsal("complete")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("Original kit result archive SHA-256:", done.stdout)
        self.assertIn("Receiver refused truncated result text.", done.stdout)
        self.assertIn("results log sealed and intact", done.stdout)
        self.assertIn("Receiver rejected the one-byte change", done.stdout)

    def test_source_records_without_the_actual_archive_are_refused(self):
        done = self.run_rehearsal("missing-archive")
        self.assertNotEqual(done.returncode, 0, done.stdout + done.stderr)

    def test_coherent_archive_missing_an_original_member_is_refused(self):
        done = self.run_rehearsal("missing-member")
        self.assertNotEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("Returned member roster differs from source", done.stderr)


    def test_returned_member_bytes_match_the_producer_records(self):
        for mode, filename in (("changed-device", "device.json"),
                               ("changed-capture", "capture/device-inventory.json")):
            with self.subTest(mode=mode):
                done = self.run_rehearsal(mode)
                self.assertNotEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertIn("Original kit result archive SHA-256:", done.stdout)
                self.assertIn(f"AssertionError: {filename}", done.stderr)


if __name__ == "__main__":
    unittest.main()
