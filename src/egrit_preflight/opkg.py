"""Runtime versions from an opkg status file, where dpkg-query is not present (#268).

A Yocto image built with ipk packages and package management kept on the image has its package database at
/var/lib/opkg/status, in the same stanza form as dpkg's. Only that one file is read, bounded, and only where
`dpkg-query` is absent. No command is run and no package is queried. Only a database that is missing, or that is well
formed and does not name a runtime, leaves the caller to its next source. One that is denied, malformed, or
contradicts itself about a runtime gives an unknown fact with the reason, so a library file name cannot hide it. Package names are the ones the
OE4T meta-tegra recipes use (read on 2026-12-23), with NVIDIA's Debian names beside them. Planted files only; no
Yocto image or board has been tested. Yocto's reference manual (read 2026-12-24) confirms that the database is kept
only with the `package-management` image feature; it does not state the path, which is OpenEmbedded's convention.
"""

import os
import re
from pathlib import Path

from . import safe
from .libversions import ABSENT, LIBRARIES

STATUS = "var/lib/opkg/status"
SOURCE = "opkg status file /" + STATUS
BASIS = "opkg-status-file"
MAX_STATUS_BYTES = 32 * 1024 * 1024
MAX_STANZAS = 65536

# Numbers in a package name are captured: the package's version must start with them.
PACKAGES = {
    "cuda": re.compile(r"cuda-cudart(?:-([0-9]{1,3})-([0-9]{1,3}))?"),
    "tensorrt": re.compile(r"tensorrt(?:-core)?|libnvinfer([0-9]{1,3})"),
    "cudnn": re.compile(r"cudnn|libcudnn([0-9]{1,3})"),
    "vpi": re.compile(r"libnvvpi([0-9]{1,3})"),
}
# Want, flags, state. Use the emitted token vocabulary in opkg v0.6.0
# (libopkg/pkg.c and pkg.h, read 2026-12-24):
# https://github.com/oe-mirrors/opkg/blob/v0.6.0/libopkg/pkg.c#L52-L79
# https://github.com/oe-mirrors/opkg/blob/v0.6.0/libopkg/pkg.h#L46-L80
# The status writer emits "ok" or a list of nonvolatile flags, not temporary
# flags. Other versions/variants are not qualified; unrecognised tokens are
# uncertainty, not an installed or absent indication.
STATUS_LINE = re.compile(r"([a-z]{1,16}) ([a-z]{1,16}(?:,[a-z]{1,16}){0,7}) ([a-z-]{1,20})")
WANTS = {"unknown", "install", "deinstall", "purge"}
FLAGS = {"hold", "noprune", "prefer", "obsolete", "user"}
STATES = {"not-installed", "unpacked", "half-configured", "installed", "half-installed",
          "config-files", "post-inst-failed", "removal-failed"}
NOT_INSTALLED = {"not-installed", "config-files"}
# A release: epoch, numbers, build metadata, then revisions that start with a digit and BitBake's -r<N>. A
# pre-release such as 10.3~rc1 or 10.3-rc1 is not that release, so it is not recognised.
VERSION = re.compile(r"(?:[0-9]{1,6}:)?([0-9]{1,4}(?:\.[0-9]{1,6}){1,4})(?:\+[0-9A-Za-z.]{1,64}){0,3}"
                     r"(?:-[0-9][0-9A-Za-z.+]{0,63}){0,2}(?:-r[0-9]{1,6}(?:\.[0-9]{1,6}){0,2})?")
FIELD = re.compile(r"([A-Za-z0-9][A-Za-z0-9_-]{0,63}):(.*)")
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9+._-]{0,254}")
PRERELEASE = re.compile(r"(?<![A-Za-z])(?:rc|alpha|beta|pre|preview|prerelease|nightly|snapshot|dev)(?![A-Za-z])", re.IGNORECASE)
EVIDENCE_FIELDS = {"package", "version", "status"}


class _Unusable(Exception):
    """A database that is present but cannot be used as evidence."""


def _read(root):
    """The status file's text, or None when there is no such file."""
    try:
        # A link may not lead out of an alternate root: that would read this machine's database as the target's.
        text = safe.read_inside(root, STATUS, limit=MAX_STATUS_BYTES).decode("utf-8")
    except (FileNotFoundError, NotADirectoryError):
        parts = STATUS.split("/")
        paths = [os.path.join(str(root), *parts[:count]) for count in range(1, len(parts) + 1)]
        if any(os.path.islink(path) and not os.path.exists(path) for path in paths):
            raise _Unusable("the opkg status file is a link that leads nowhere")
        return None
    except PermissionError:
        raise _Unusable("permission to read the opkg status file was denied")
    except OSError:
        raise _Unusable("the opkg status file could not be read")
    except ValueError:
        raise _Unusable("the opkg status file is malformed")
    if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]|\r(?!\n)", text):
        raise _Unusable("the opkg status file is malformed")
    if text and not text.endswith("\n"):
        raise _Unusable("the opkg status file is cut off")
    return text.replace("\r\n", "\n")


def _status(text):
    """Recognised state, or None for an unsupported or malformed status."""
    match = STATUS_LINE.fullmatch(text)
    if not match or match.group(1) not in WANTS or match.group(3) not in STATES:
        return None
    flags = match.group(2).split(",")
    if flags != ["ok"] and (len(flags) != len(set(flags)) or not set(flags) <= FLAGS):
        return None
    return match.group(3)


def _stanzas(text):
    """The evidence fields of each runtime package's entry. Any malformed entry makes the whole database unusable."""
    blocks = re.split(r"\n[ \t]*\n", text)
    if len(blocks) > MAX_STANZAS:
        raise _Unusable("the opkg status file has too many entries")
    entries = []
    for block in blocks:
        fields, last = {}, None
        for line in block.split("\n"):
            if not line.strip(" \t"):
                continue
            if line[0] in " \t":
                # A continuation belongs to a field before it, and no evidence field has one.
                if last is None or last in EVIDENCE_FIELDS:
                    raise _Unusable("the opkg status file is malformed")
                continue
            match = FIELD.fullmatch(line)
            if not match:
                raise _Unusable("the opkg status file is malformed")
            last = match.group(1).lower()
            if last in EVIDENCE_FIELDS:
                if last in fields:
                    raise _Unusable("an opkg package entry repeats a field")
                fields[last] = match.group(2).strip(" \t")
        if last is None:
            continue
        status = _status(fields.get("status", ""))
        if (not NAME.fullmatch(fields.get("package", "")) or "status" not in fields
                or ("version" not in fields and status not in NOT_INSTALLED)):
            raise _Unusable("the opkg status file is malformed")
        runtime = any(pattern.fullmatch(fields["package"]) for pattern in PACKAGES.values())
        if status is None:
            if runtime:
                raise _Unusable("a runtime package is not recorded as fully installed by opkg (invalid status)")
            raise _Unusable("the opkg status file is malformed (invalid status)")
        if not runtime and status not in NOT_INSTALLED and not fields.get("version"):
            raise _Unusable("the opkg status file is malformed")
        if runtime:
            entries.append(fields)
    return entries


def _version(key, entries):
    """The one version the installed packages for a runtime state, or None when none is installed."""
    names, versions = set(), set()
    for fields in entries:
        named = PACKAGES[key].fullmatch(fields["package"])
        if not named:
            continue
        if fields["package"] in names:
            raise _Unusable("the opkg status file lists a runtime package more than once")
        names.add(fields["package"])
        status = _status(fields.get("status", ""))
        if status in NOT_INSTALLED:
            continue
        if status != "installed":
            raise _Unusable("a runtime package is not recorded as fully installed by opkg")
        match = VERSION.fullmatch(fields.get("version", ""))
        if not match or PRERELEASE.search(fields["version"]):
            raise _Unusable("an installed runtime package has an unrecognised version in the opkg status file")
        stated = [int(part) for part in named.groups() if part is not None]
        if [int(part) for part in match.group(1).split(".")][:len(stated)] != stated:
            raise _Unusable("a runtime package's name and version disagree in the opkg status file")
        versions.add(match.group(1))
    if len(versions) > 1:
        raise _Unusable("the opkg status file gives several different versions")
    return next(iter(versions), None)


class OpkgStatus:
    """One root's opkg status file, read and parsed at most once however many runtimes are asked for."""

    def __init__(self, root=Path("/")):
        self.root, self._entries, self._problem = root, None, None

    def entries(self):
        if self._entries is None and self._problem is None:
            try:
                text = _read(self.root)
                self._entries = [] if text is None else _stanzas(text)
            except _Unusable as exc:
                self._problem = str(exc)
        if self._problem is not None:
            raise _Unusable(self._problem)
        return self._entries


def opkg_version(key, root=Path("/"), database=None):
    """One runtime's version as an inventory fact from the opkg status file: known, or unknown with the reason.

    None, for the caller to try its next source, only when there is no database or it names no installed package."""
    try:
        value = _version(key, (database or OpkgStatus(root)).entries())
    except _Unusable as exc:
        return {"value": None, "source": SOURCE, "status": "unknown", "reason": f"{ABSENT}; {exc}"}
    if value is None:
        return None
    return {"value": value, "source": SOURCE, "status": "observed", "reason": None, "basis": BASIS,
            "partial": value.count(".") + 1 < LIBRARIES[key][1]}
