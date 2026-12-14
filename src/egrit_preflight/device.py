"""Read the Jetson software versions visible in the current filesystem."""

import platform
import re
from pathlib import Path

from .runner import run


JETPACK = re.compile(r"\S+ ok installed\t(?:\d+:)?(\d+(?:\.\d+)*)(?:[-+][\w.+~:-]+)?")
RUNTIME_PACKAGES = {"cuda": "cuda-cudart-*", "tensorrt": "libnvinfer[0-9]*"}


def package_version(runner, pattern):
    """The single installed version of the packages matching `pattern`, as an inventory fact."""
    source = "dpkg-query " + pattern
    result = runner(["dpkg-query", "-W", "-f=${Status}\t${Version}\n", pattern], timeout=5)
    if result.returncode or result.timed_out or result.truncated:
        return {"value": None, "source": source, "status": "unknown",
                "reason": "package query failed, timed out or was truncated"}
    versions = set()
    for line in result.stdout.splitlines():
        status, _, version = line.partition("\t")
        if not re.fullmatch(r"\S+ ok installed", status):
            continue
        match = re.fullmatch(r"(?:\d+:)?(\d+(?:\.\d+)+)(?:[-+][\w.+~:-]+)?", version)
        if not match:
            return {"value": None, "source": source, "status": "unknown",
                    "reason": "an installed package has an unrecognised version"}
        versions.add(match.group(1))
    value = next(iter(versions)) if len(versions) == 1 else None
    return {"value": value, "source": source, "status": "observed" if value is not None else "unknown",
            "reason": None if value is not None else "no installed version or multiple installed versions"}


def inspect_device(runner=run, release_file=Path("/etc/nv_tegra_release"), runtime_facts=None):
    try:
        with release_file.open(encoding="ascii", errors="replace") as stream:
            release = stream.readline(1024)
    except OSError:
        release = ""
    match = re.match(r"^#\s*R(\d+)\s*\(release\),\s*REVISION:\s*(\d+(?:\.\d+)*)(?=\s*,|\s*$)", release)
    l4t = ".".join(match.groups()) if match else None

    package = runner(["dpkg-query", "-W", "-f=${Status}\t${Version}", "nvidia-jetpack"], timeout=5)
    jetpack = None
    if package.returncode == 0 and not package.timed_out and not package.truncated:
        version = JETPACK.fullmatch(package.stdout.strip())
        if version:
            jetpack = version.group(1)

    # The CUDA runtime and TensorRT library package versions (#123), so `image --target` can compare them. The record
    # stays declared: image grades a target's runtimes as declared values, at major version.
    if runtime_facts is None:
        runtime_facts = {key: package_version(runner, pattern) for key, pattern in RUNTIME_PACKAGES.items()}
    return {"name": "Local software inventory", "status": "declared",
            "architecture": platform.machine() or None,
            "software": {"jetpack": jetpack, "jetson_linux": l4t},
            "runtimes": {key: fact["value"] for key, fact in runtime_facts.items()},
            "runtime_sources": {key: {"source": fact["source"], "status": fact["status"], "reason": fact["reason"]}
                                for key, fact in runtime_facts.items()}}
