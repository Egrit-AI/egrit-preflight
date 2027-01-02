"""The public accuracy example (examples/public-accuracy): the files are the published bytes and hang together.

These scripts run on a board, not in this suite. This checks only what can be checked without numpy, TensorRT or a
network: the recorded hashes, the copy of acc.py inside board-block.sh, and that each Python file compiles.
"""

import hashlib
import json
import re
import unittest
from pathlib import Path

FOLDER = Path(__file__).resolve().parent.parent / "examples" / "public-accuracy"
FILES = ("board-block.sh", "acc.py", "native.py", "evidence.py", "full_run.py")


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def checksum_rows(path):
    listed = {}
    for number, line in enumerate(path.read_text().splitlines(), 1):
        digest, name = line.split("  ", 1)
        if name in listed:
            raise ValueError(f"{path.name}:{number}: duplicate file {name}")
        listed[name] = digest
    return listed


class PublicAccuracyExample(unittest.TestCase):
    def test_sums_list_exactly_the_five_files_and_match(self):
        listed = checksum_rows(FOLDER / "SHA256SUMS")
        self.assertEqual(sorted(listed), sorted(FILES))
        for name in FILES:
            self.assertEqual(listed[name], sha256((FOLDER / name).read_bytes()), name)

    def test_block_carries_the_same_acc_py_and_pins_its_hash(self):
        block = (FOLDER / "board-block.sh").read_text()
        embedded = re.search(r"<<'ACC_EOF'\n(.*?\n)ACC_EOF\n", block, re.S).group(1)
        acc = (FOLDER / "acc.py").read_bytes()
        self.assertEqual(embedded.encode(), acc)
        pinned = re.search(r"printf '%s  %s\\n' ([0-9a-f]{64}) \"\$S/acc.py\"", block).group(1)
        self.assertEqual(pinned, sha256(acc))

    def test_prepared_session_matches_its_sums_and_the_hashes_evidence_py_requires(self):
        listed = checksum_rows(FOLDER / "session.SHA256SUMS")
        session = FOLDER / "session"
        present = sorted(str(p.relative_to(session)).replace("\\", "/") for p in session.rglob("*") if p.is_file())
        self.assertEqual(sorted(listed), present)
        for name, digest in listed.items():
            self.assertEqual(digest, sha256((session / name).read_bytes()), name)
        source = (FOLDER / "evidence.py").read_text()
        pinned = {k: re.search(k + r' = "([0-9a-f]{64})"', source).group(1)
                  for k in ("MODEL_SHA256", "INPUTS_SHA256", "INPUTS_FILE_SHA256", "REFERENCE_SHA256")}
        record = json.loads((session / "session.json").read_text())
        self.assertEqual(record["builds"], [])
        self.assertEqual(record["runs"], [])
        self.assertEqual(record["reference"]["outputs_sha256"], pinned["REFERENCE_SHA256"])
        a6 = json.loads((session / "policies" / "a6-policy.json").read_text())
        self.assertEqual(a6["scope"]["model_sha256"], pinned["MODEL_SHA256"])
        self.assertEqual(a6["scope"]["inputs_file_sha256"], pinned["INPUTS_FILE_SHA256"])
        self.assertEqual(a6["inputs_sha256"], pinned["INPUTS_SHA256"])
        self.assertEqual(a6["precisions"]["fp16"],
                         {"max_abs_error_max": 0.05, "top1_agreement_min": 0.995, "top5_agreement_min": 0.99})

    def test_python_files_compile(self):
        for name in FILES:
            if name.endswith(".py"):
                compile((FOLDER / name).read_text(), name, "exec")

    def test_nothing_fetched_without_a_pinned_hash_host_list_is_public(self):
        hosts = set()
        for name in FILES:
            hosts.update(re.findall(r"https://([A-Za-z0-9.-]+)/", (FOLDER / name).read_text()))
        self.assertEqual(hosts, {"github.com", "files.pythonhosted.org", "thumb.wikimedia.org",
                                 "media.githubusercontent.com"})


if __name__ == "__main__":
    unittest.main()
