"""Bounded, read-only facts visible to this process. No hardware qualification."""

import platform
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path

from . import safe
from .context import collect_context
from .device import inspect_device
from .runner import run


def _fact(value, source, reason="unavailable or unreadable"):
    return {"value": value, "source": source,
            "status": "observed" if value is not None else "unknown",
            "reason": None if value is not None else reason}


def _read(root, path):
    try:
        return safe.read_small_file(root / path.lstrip("/"), limit=65536).decode("utf-8", errors="replace")
    except OSError:
        return ""


def _package_version(runner, pattern):
    result = runner(["dpkg-query", "-W", "-f=${Status}\t${Version}\n", pattern], timeout=5)
    if result.returncode or result.timed_out or result.truncated:
        return _fact(None, "dpkg-query " + pattern, "package query failed, timed out or was truncated")
    versions = set()
    for line in result.stdout.splitlines():
        match = re.fullmatch(r"\S+ ok installed\t(?:\d+:)?(\d+(?:\.\d+)+)(?:-[\w.+~:-]+)?", line)
        if match:
            versions.add(match.group(1))
    value = next(iter(versions)) if len(versions) == 1 else None
    return _fact(value, "dpkg-query " + pattern, "no installed version or multiple installed versions")


def _memory_bytes(text, field):
    prefix = field + ":"
    records = [line[len(prefix):] for line in text.replace("\r\n", "\n").split("\n")
               if line.startswith(prefix)]
    if len(records) != 1:
        return None
    match = re.fullmatch(r"[ \t]+([0-9]{1,17})[ \t]+kB", records[0])
    if not match:
        return None
    value = int(match.group(1)) * 1024
    return value if value < 2**64 else None


def collect_inventory(runner=run, root=Path("/"), workspace=Path("."), disk_usage=shutil.disk_usage,
                      check_sudo=False, context_hooks=None):
    record = inspect_device(runner, root / "etc/nv_tegra_release")
    facts = {
        "architecture": _fact(record["architecture"], "platform.machine"),
        "kernel": _fact(platform.release() or None, "platform.release"),
        "jetpack": _fact(record["software"]["jetpack"], "dpkg-query nvidia-jetpack"),
        "jetson_linux": _fact(record["software"]["jetson_linux"], "/etc/nv_tegra_release"),
    }
    model = _read(root, "/proc/device-tree/model").strip("\x00\n ")
    facts["model"] = _fact(safe.as_str(model) if model else None, "/proc/device-tree/model")
    os_release = _read(root, "/etc/os-release")
    os_match = re.search(r'^PRETTY_NAME=(?:"([^"\n]+)"|([^\n]+))$', os_release, re.MULTILINE)
    os_name = (os_match.group(1) or os_match.group(2)) if os_match else None
    facts["os"] = _fact(safe.as_str(os_name), "/etc/os-release")
    memory = _read(root, "/proc/meminfo")
    for key, field in (("ram_total_bytes", "MemTotal"), ("ram_available_bytes", "MemAvailable")):
        facts[key] = _fact(_memory_bytes(memory, field), "/proc/meminfo " + field)
    try:
        free = disk_usage(workspace).free
    except OSError:
        free = None
    facts["workspace_free_bytes"] = _fact(free, "workspace filesystem")
    facts["cuda"] = _package_version(runner, "cuda-cudart-*")
    facts["tensorrt"] = _package_version(runner, "libnvinfer[0-9]*")
    mode = runner(["nvpmodel", "-q"], timeout=5)
    mode_value = None
    if mode.returncode == 0 and not mode.timed_out and not mode.truncated:
        # A single complete record is evidence; do not pick one out of mixed output.
        mode_match = re.fullmatch(r"NV Power Mode:[ \t]*([^ \t\r\n][^\r\n]*)\r?\n([0-9]{1,10})",
                                  mode.stdout.strip())
        if mode_match:
            mode_name = safe.as_str(mode_match.group(1).rstrip())
            if mode_name:
                mode_value = {"name": mode_name, "id": int(mode_match.group(2))}
    facts["power_mode"] = _fact(mode_value, "nvpmodel -q", "power mode query unavailable or unrecognised")
    # Execution context (#115): additive facts, read only; sudo only with check_sudo.
    facts.update(collect_context(runner, root, check_sudo=check_sudo, **(context_hooks or {})))
    container = facts["container"]["value"]
    record["runtimes"] = {key: facts[key]["value"] for key in ("cuda", "tensorrt")}
    record["inventory"] = {
        "schema_version": 1,
        "collected_at": datetime.now(timezone.utc).isoformat(),
        "context": "container" if container else "unestablished",
        "scope": "Facts visible to this process. Host context and runtime execution require separate verification.",
        "facts": facts,
    }
    return record
