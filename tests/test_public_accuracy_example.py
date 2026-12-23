"""The public accuracy example (examples/public-accuracy): the files are the published bytes and hang together.

These scripts run on a board, not in this suite. This checks only what can be checked without numpy, TensorRT or a
network: the recorded hashes, the copy of acc.py inside board-block.sh, and that each Python file compiles.
"""

import hashlib
import re
import unittest
from pathlib import Path

FOLDER = Path(__file__).resolve().parent.parent / "examples" / "public-accuracy"
FILES = ("board-block.sh", "acc.py", "native.py", "evidence.py", "full_run.py")


def sha256(data):
    return hashlib.sha256(data).hexdigest()


class PublicAccuracyExample(unittest.TestCase):
    def test_sums_list_exactly_the_five_files_and_match(self):
        listed = dict(reversed(line.split("  ", 1)) for line in (FOLDER / "SHA256SUMS").read_text().splitlines())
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
