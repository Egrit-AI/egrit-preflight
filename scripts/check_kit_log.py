"""Check the doctor block and final checksum in a run-kit.sh results log."""

import hashlib
from pathlib import Path
import sys


def check(path):
    lines = path.read_bytes().splitlines(keepends=True)
    if not lines:
        raise ValueError("empty kit log")
    digest = hashlib.sha256(b"".join(lines[:-1])).hexdigest()
    if lines[-1].rstrip(b"\n") != f"sha256 {digest} (of every line above this one)".encode():
        raise ValueError("kit log checksum mismatch")

    headings = [i for i, line in enumerate(lines[:-1]) if line.startswith(b"=== doctor (")]
    if len(headings) != 1:
        raise ValueError("expected one doctor block")
    start = headings[0] + 1
    end = next((i for i in range(start, len(lines) - 1) if lines[i].startswith(b"=== ")), len(lines) - 1)
    block = lines[start:end]
    expected = b"exit 1\n" if any(line.startswith(b"  [FAIL] ") for line in block) else b"exit 0\n"
    exit_lines = [line for line in block if line.startswith(b"exit ")]
    if (block.count(b"Environment (read from this process):\n") != 1
            or exit_lines != [expected] or block[-1] != expected):
        raise ValueError("doctor output or exit status does not match its diagnostics")


if __name__ == "__main__":
    try:
        check(Path(sys.argv[1]))
    except (ValueError, OSError) as exc:
        sys.exit(str(exc))
