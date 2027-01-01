"""Check that a release's notes say how to verify its wheel (#136).

    python scripts/check_release_notes.py docs/releases/vX.Y.Z.md

Notes for a version after 0.4.0 must carry a "## Verify the wheel" section with the two commands that check the
wheel's SHA-256 (and the macOS equivalent), and the route for a machine with no pip: the wheel run unpacked. Notes for
0.4.0 and earlier are history and are not checked. Exit 0 when nothing is missing, 1 with one line per missing item.
Standard library only; reads the one file and nothing else.
"""
import re
import sys
from pathlib import Path

LAST_WITHOUT_BLOCK = (0, 4, 0)
HEADING = "## Verify the wheel"
NAME = re.compile(r"^v(\d+)\.(\d+)\.(\d+)\.md$")


def version_of(path):
    """(1, 2, 3) for a path ending v1.2.3.md, or None when the file is not named as release notes."""
    match = NAME.match(Path(path).name)
    return tuple(int(part) for part in match.groups()) if match else None


def required(version):
    """What the section must contain for this version, as (text, what it is) pairs."""
    dotted = ".".join(str(part) for part in version)
    wheel = f"egrit_preflight-{dotted}-py3-none-any.whl"
    return [
        (f"pip download --no-deps egrit-preflight=={dotted}", "the download that installs nothing"),
        (f"sha256sum {wheel}", "the hash command"),
        ("shasum -a 256", "the macOS equivalent of sha256sum"),
        ("- Wheel SHA-256:", "a pointer to the line the hash is compared with"),
        (f"python3 -m zipfile -e {wheel} ", "the unpack command of the route with no pip"),
        ("python3 -m egrit_preflight --version", "the run of the unpacked wheel"),
        ("PYTHONPATH=", "PYTHONPATH on the run of the unpacked wheel"),
    ]


def section(text):
    """The text under the heading, up to the next heading of the same level; None when the heading is absent."""
    lines = text.splitlines()
    start, end, fence = None, None, None
    for i, line in enumerate(lines):
        marker = re.match(r" {0,3}(`{3,}|~{3,})(.*)$", line)
        if fence is not None:
            if marker and marker[1][0] == fence[0] and len(marker[1]) >= len(fence) and not marker[2].strip():
                fence = None
            continue
        if marker and (marker[1][0] == "~" or "`" not in marker[2]):
            fence = marker[1]
            continue
        if line.rstrip() == HEADING:
            if start is not None:
                return None
            start = i + 1
        elif start is not None and end is None and line.startswith("## "):
            end = i
    return None if start is None else "\n".join(lines[start:end])


def problems(text, version):
    """A list of what is missing; empty when the notes pass or the version predates the requirement."""
    if version <= LAST_WITHOUT_BLOCK:
        return []
    body = section(text)
    if body is None:
        return [f"exactly one '{HEADING}' section is needed"]
    return [f"the '{HEADING}' section lacks {what}: {needle!r}" for needle, what in required(version)
            if needle not in body]


def main(argv):
    if len(argv) != 2:
        print(__doc__.strip().splitlines()[2].strip(), file=sys.stderr)
        return 2
    version = version_of(argv[1])
    if version is None:
        print(f"{argv[1]} is not named vX.Y.Z.md", file=sys.stderr)
        return 2
    found = problems(Path(argv[1]).read_text(encoding="utf-8"), version)
    for line in found:
        print(f"{argv[1]}: {line}", file=sys.stderr)
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
