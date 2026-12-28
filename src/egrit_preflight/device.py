"""Read the Jetson software versions visible in the current filesystem."""

import platform
import re
from pathlib import Path

from . import safe
from .libversions import ABSENT, library_version
from .opkg import OpkgStatus, opkg_version
from .runner import run


JETPACK = re.compile(r"(?:unknown|install|hold|deinstall|purge) ok installed\t"
                     r"(?:(?P<epoch>[0-9]+):)?(?P<numeric>[0-9]+(?:\.[0-9]+)*)"
                     r"(?P<suffix>[-+][0-9A-Za-z.+~:-]+)?(?:\r?\n)?")
RUNTIME_PACKAGES = {"cuda": "cuda-cudart-*", "tensorrt": "libnvinfer[0-9]*"}
LIBRARY_PACKAGES = {**RUNTIME_PACKAGES, "cudnn": "libcudnn[0-9]*", "vpi": "libnvvpi[0-9]*"}


def jetpack_package_complete(package):
    """Only a complete successful dpkg command receipt can supply a package version."""
    return (type(package.returncode) is int and package.returncode == 0
            and getattr(package, "not_found", None) is False
            and getattr(package, "timed_out", None) is False
            and getattr(package, "truncated", None) is False)


def command_absent(result):
    """Only a complete, self-consistent receipt shows that a command is not present. A contradictory one does not."""
    return (getattr(result, "not_found", None) is True
            and type(result.returncode) is int and result.returncode == 127
            and result.stdout == ""
            and getattr(result, "timed_out", None) is False
            and getattr(result, "truncated", None) is False)


def jetpack_version(package):
    """Project one exact ASCII dpkg row; do not repair padding or extra delimiters."""
    if not jetpack_package_complete(package) or not isinstance(package.stdout, str):
        return None
    match = JETPACK.fullmatch(package.stdout)
    if not match:
        return None
    suffix = match["suffix"] or ""
    upstream_suffix, separator, revision = suffix.rpartition("-")
    if ((separator and not re.fullmatch(r"[0-9A-Za-z.+~]+", revision))
            or (":" in (upstream_suffix if separator else suffix) and match["epoch"] is None)):
        return None
    return match["numeric"]


def _bound_package_receipt(result, requested):
    """A package observation must belong to its exact query, with typed streams and status."""
    return (type(getattr(result, "returncode", None)) is int
            and isinstance(getattr(result, "stdout", None), str)
            and isinstance(getattr(result, "stderr", None), str)
            and isinstance(getattr(result, "argv", None), (list, tuple))
            and all(isinstance(arg, str) for arg in result.argv)
            and tuple(result.argv) == requested)


def package_version(runner, pattern):
    """The single installed version of the packages matching `pattern`, as an inventory fact."""
    source = "dpkg-query " + pattern
    requested = ("dpkg-query", "-W", "-f=${Status}\t${Version}\n", pattern)
    result = runner(list(requested), timeout=5)
    # Do not accept a package observation or trigger an alternate database
    # lookup using a receipt for a different command or malformed streams.
    if not _bound_package_receipt(result, requested):
        return {"value": None, "source": source, "status": "unknown",
                "reason": "package query returned a malformed or unrelated receipt"}
    if command_absent(result):
        return {"value": None, "source": source, "status": "unknown", "reason": ABSENT}
    if not jetpack_package_complete(result):
        return {"value": None, "source": source, "status": "unknown",
                "reason": "package query failed, timed out or was truncated"}
    # Only ASCII dpkg output with LF/CRLF row boundaries is evidence. Do
    # not let Python's broader splitlines grammar invent a package row.
    stdout = result.stdout
    if not isinstance(stdout, str) or not stdout.isascii() or re.search(
        r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]|\r(?!\n)", stdout
    ):
        return {"value": None, "source": source, "status": "unknown",
                "reason": "package query returned malformed row boundaries or non-ASCII text"}
    versions = set()
    for line in stdout.splitlines():
        status, separator, version = line.partition("\t")
        installed = " ok installed"
        # Every row is part of the receipt, including packages not installed.
        if status.endswith(installed) and status.removesuffix(installed) not in {
            "unknown", "install", "hold", "deinstall", "purge"
        }:
            return {"value": None, "source": source, "status": "unknown",
                    "reason": "an installed package has an unrecognised status"}
        if not separator or "\t" in version or not re.fullmatch(
            r"(?:unknown|install|hold|deinstall|purge) (?:ok|reinstreq) "
            r"(?:not-installed|config-files|half-installed|unpacked|half-configured|triggers-awaited|triggers-pending|installed)",
            status,
        ):
            return {"value": None, "source": source, "status": "unknown",
                    "reason": "package query returned an unrecognised status row"}
        if not status.endswith(installed):
            continue
        match = re.fullmatch(r"(?:(?P<epoch>[0-9]+):)?(?P<numeric>[0-9]+(?:\.[0-9]+)+)"
                             r"(?P<suffix>[-+][0-9A-Za-z.+~:-]+)?", version)
        if match:
            suffix = match["suffix"] or ""
            upstream_suffix, separator, revision = suffix.rpartition("-")
            # dpkg splits at the last hyphen. A revision must have its own
            # alphabet; upstream colons need an explicitly supplied epoch.
            if ((separator and not re.fullmatch(r"[0-9A-Za-z.+~]+", revision))
                    or (":" in (upstream_suffix if separator else suffix) and match["epoch"] is None)):
                match = None
        if not match:
            return {"value": None, "source": source, "status": "unknown",
                    "reason": "an installed package has an unrecognised version"}
        versions.add(match["numeric"])
    value = next(iter(versions)) if len(versions) == 1 else None
    return {"value": value, "source": source, "status": "observed" if value is not None else "unknown",
            "reason": None if value is not None else "no installed version or multiple installed versions"}


def runtime_version(runner, key, root=Path("/"), database=None):
    """The package record's version; only where dpkg-query is not present, an opkg status record, then what the
    library or CUDA files state."""
    fact = package_version(runner, LIBRARY_PACKAGES[key])
    if fact["reason"] != ABSENT:
        return fact
    # An opkg package record (#268) before a library file name. A denied, malformed or conflicting database is an
    # unknown fact of its own and ends the search.
    return opkg_version(key, root, database) or library_version(key, root)


def l4t_release(raw):
    """Project the bounded first ASCII release header, not an invented control-character row."""
    if not isinstance(raw, bytes):
        return None
    line, separator, _rest = raw.partition(b"\n")
    if separator and line.endswith(b"\r"):
        line = line[:-1]
    if (not line or len(line) > 1024 or re.search(rb"[^\t -~]", line)
            # Recognise duplicate field names at comma boundaries even if
            # their delimiter is malformed; the first field stays strict.
            or len(re.findall(rb"(?:^|,)[ \t]*REVISION[ \t]*:", line)) != 1):
        return None
    match = re.match(rb"^#[ \t]*R([0-9]+)[ \t]*\(release\),[ \t]*REVISION:[ \t]*"
                     rb"([0-9]+(?:\.[0-9]+)*)(?=[ \t]*,|[ \t]*$)", line)
    return b".".join(match.groups()).decode("ascii") if match else None


def read_l4t_bytes(root):
    """Read the canonical release receipt inside its inspected root.

    Use the existing resolved-path containment check for alternate roots, not
    a race-safe open. Ordinary slash-root reads remain unchanged.
    """
    root = Path(root)
    if root == Path("/"):
        return safe.read_small_file(root / "etc/nv_tegra_release", limit=65536)
    return safe.read_inside(root, "/etc/nv_tegra_release", limit=65536)


def inspect_device(runner=run, release_file=Path("/etc/nv_tegra_release"), runtime_facts=None, *, inspected_root=None):
    """Inspect software; rooted callers use the canonical contained release.

    Without an inspected root, preserve the standalone release_file input.
    """
    try:
        # Match the bounded observation read and reject non-regular files
        # without a blocking open. Never parse a truncated first line.
        raw = (safe.read_small_file(release_file, limit=65536) if inspected_root is None
               else read_l4t_bytes(inspected_root))
    except OSError:
        raw = None
    l4t = l4t_release(raw)

    requested = ("dpkg-query", "-W", "-f=${Status}\t${Version}", "nvidia-jetpack")
    package = runner(list(requested), timeout=5)
    jetpack = jetpack_version(package) if _bound_package_receipt(package, requested) else None

    # The CUDA runtime and TensorRT library package versions (#123), so `image --target` can compare them. The record
    # stays declared: image grades a target's runtimes as declared values, at major version.
    if runtime_facts is None:
        database = OpkgStatus()
        runtime_facts = {key: runtime_version(runner, key, database=database) for key in RUNTIME_PACKAGES}
    return {"name": "Local software inventory", "status": "declared",
            "architecture": platform.machine() or None,
            "software": {"jetpack": jetpack, "jetson_linux": l4t},
            "runtimes": {key: fact["value"] for key, fact in runtime_facts.items()},
            "runtime_sources": {key: {name: fact[name] for name in ("source", "status", "reason", "basis", "partial")
                                      if name in fact}
                                for key, fact in runtime_facts.items()}}
