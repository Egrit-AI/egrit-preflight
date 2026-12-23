"""Runtime versions from an opkg status file, where dpkg-query is not present (#268).

A Yocto image built with ipk packages and package management kept on the image has its package database at
/var/lib/opkg/status, in the same stanza form as dpkg's. Only that one file is read, bounded, and only where
`dpkg-query` is absent. No command is run, no package is queried, and a database that is missing, unreadable,
ambiguous or silent about a runtime leaves the caller to its next source. Package names are the ones the
OE4T meta-tegra recipes use (read on 2026-12-23), with NVIDIA's Debian names beside them. Planted files only; no
Yocto image or board has been tested, and the path was not checked against Yocto's documentation.
"""

import re
from pathlib import Path

from . import safe

STATUS = "var/lib/opkg/status"
SOURCE = "opkg status file /" + STATUS
BASIS = "opkg-status-file"
MAX_STATUS_BYTES = 32 * 1024 * 1024
MAX_STANZAS = 65536

PACKAGES = {
    "cuda": re.compile(r"cuda-cudart(?:-[0-9]{1,3}-[0-9]{1,3})?"),
    "tensorrt": re.compile(r"tensorrt(?:-core)?|libnvinfer[0-9]{1,3}"),
    "cudnn": re.compile(r"cudnn|libcudnn[0-9]{1,3}"),
    "vpi": re.compile(r"libnvvpi[0-9]{1,3}"),
}
# want, flags, state. Only an installed package counts; a flag list may hold several comma-separated words.
INSTALLED = re.compile(r"[a-z]{1,16} [a-z]{1,16}(?:,[a-z]{1,16}){0,7} installed")
VERSION = re.compile(r"(?:[0-9]{1,6}:)?([0-9]{1,4}(?:\.[0-9]{1,6}){1,4})(?:[-+~][0-9A-Za-z.+~-]{0,64})?")
EVIDENCE_FIELDS = {"package", "version", "status"}


def _read(root):
    """The status file's text, or None when it is missing, unreadable, malformed or outside an alternate root."""
    try:
        # A link may not lead out of an alternate root: that would read this machine's database as the target's.
        text = safe.read_inside(root, STATUS, limit=MAX_STATUS_BYTES).decode("ascii")
    except (OSError, ValueError):
        return None
    if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]|\r(?!\n)", text):
        return None
    return text.replace("\r\n", "\n")


def _installed(text):
    """[(name, version)] for installed packages, or None when a stanza states an evidence field twice."""
    stanzas = re.split(r"\n[ \t]*\n", text)
    if len(stanzas) > MAX_STANZAS:
        return None
    rows = []
    for stanza in stanzas:
        fields = {}
        for line in stanza.split("\n"):
            if line[:1] in (" ", "\t") or ":" not in line:
                continue
            key, _, value = line.partition(":")
            key = key.strip().lower()
            if key in EVIDENCE_FIELDS:
                if key in fields:
                    return None
                fields[key] = value.strip()
        if len(fields) == 3 and INSTALLED.fullmatch(fields["status"]):
            rows.append((fields["package"], fields["version"]))
    return rows


def opkg_version(key, root=Path("/")):
    """One runtime's version as an inventory fact from the opkg status file, or None to try the next source."""
    text = _read(root)
    rows = None if text is None else _installed(text)
    if not rows:
        return None
    versions = set()
    for name, version in rows:
        if PACKAGES[key].fullmatch(name):
            match = VERSION.fullmatch(version)
            if not match:
                return None
            versions.add(match.group(1))
    if len(versions) != 1:
        return None
    return {"value": versions.pop(), "source": SOURCE, "status": "observed", "reason": None, "basis": BASIS,
            "partial": False}
