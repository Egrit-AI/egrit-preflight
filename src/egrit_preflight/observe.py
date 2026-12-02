"""An observed target record: the Jetson software versions this tool read from the filesystem it runs on.

`observed` here means read by this tool, on this filesystem, at the recorded time, from the files named with their
hashes. It does not authenticate the host, it establishes nothing about the GPU, CUDA or TensorRT at run time, and a
report that reads the record still grades its `target.*` checks `declared`, because they compare stated values.

The record is written only when every fact it carries was read: the architecture is aarch64, `/etc/nv_tegra_release`
names a Jetson Linux release, the `nvidia-jetpack` package names a JetPack release, and `/proc/device-tree/model` names
the board. A container marker refuses it, because a container's files need not be the device's. Anything missing is a
refusal with its reason, never a partial record. Reads only; nothing on the device is changed.
"""

import hashlib
import platform
import re
from datetime import datetime, timezone
from pathlib import Path

from . import __version__, safe
from .runner import run

RELEASE = re.compile(r"^#\s*R(\d+)\s*\(release\),\s*REVISION:\s*(\d+(?:\.\d+)*)(?=\s*,|\s*$)")
JETPACK = re.compile(r"\S+ \S+ installed\t(?:\d+:)?(\d+(?:\.\d+)*)(?:-[\w.+~:-]+)?")
SCOPE = ("Read by egrit-preflight from this filesystem at the recorded time. The host is not authenticated, and "
         "nothing about GPU, CUDA or TensorRT behaviour is established. Keep the raw outputs with this record.")


class Refused(Exception):
    """No observed record: every reason it could not be written."""

    def __init__(self, reasons):
        super().__init__("; ".join(reasons))
        self.reasons = reasons


def _sha(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _read(root, path):
    try:
        return safe.read_small_file(root / path.lstrip("/"), limit=65536)
    except OSError:
        return None


def observe_device(runner=run, root=Path("/"), machine=platform.machine, now=None):
    """The observed target record, or Refused with every reason. Reads files under `root` and one package query."""
    reasons, sources = [], []
    for marker in (".dockerenv", "run/.containerenv"):
        if (root / marker).exists():
            reasons.append(f"a container marker (/{marker}) is present: these files need not be the device's")
    arch = machine() or None
    if arch != "aarch64":
        reasons.append(f"the architecture is {arch or 'unknown'}, not aarch64")

    release = _read(root, "/etc/nv_tegra_release")
    l4t = None
    if release is None:
        reasons.append("/etc/nv_tegra_release could not be read")
    else:
        sources.append({"source": "/etc/nv_tegra_release", "sha256": _sha(release)})
        match = RELEASE.match(release.decode("ascii", errors="replace").splitlines()[0] if release else "")
        l4t = ".".join(match.groups()) if match else None
        if l4t is None:
            reasons.append("/etc/nv_tegra_release names no Jetson Linux release this tool recognises")

    query = ["dpkg-query", "-W", "-f=${Status}\t${Version}", "nvidia-jetpack"]
    package = runner(query, timeout=5)
    jetpack = None
    if package.returncode or getattr(package, "timed_out", False) or getattr(package, "truncated", False):
        reasons.append("the nvidia-jetpack package query failed, timed out or was truncated")
    else:
        sources.append({"source": " ".join(query), "sha256": _sha(package.stdout.encode("utf-8"))})
        version = JETPACK.fullmatch(package.stdout.strip())
        jetpack = version.group(1) if version else None
        if jetpack is None:
            reasons.append("no installed nvidia-jetpack version was found")

    raw_model = _read(root, "/proc/device-tree/model")
    model = None
    if raw_model is None:
        reasons.append("/proc/device-tree/model could not be read")
    else:
        sources.append({"source": "/proc/device-tree/model", "sha256": _sha(raw_model)})
        try:
            model_text = raw_model.decode("utf-8").rstrip("\x00").strip("\n ")
        except UnicodeDecodeError:
            model_text = None
        if model_text == "":
            reasons.append("/proc/device-tree/model is empty")
        elif model_text is None or not model_text.isprintable() or safe.as_str(model_text) != model_text:
            reasons.append("/proc/device-tree/model is not a valid printable model name")
        else:
            model = model_text

    if reasons:
        raise Refused(reasons)
    collected = (now or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"name": f"Observed: {model}", "status": "observed", "architecture": arch,
            "software": {"jetpack": jetpack, "jetson_linux": l4t},
            "observation": {"schema_version": 1, "collected_at": collected,
                            "tool": f"egrit-preflight {__version__}", "model": model,
                            "context": "no container marker found", "sources": sources, "scope": SCOPE}}
