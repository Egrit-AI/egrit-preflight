"""Bounded, read-only facts visible to this process. No hardware qualification."""

import platform
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path

from . import safe
from .carrier import _read_model, collect_carrier_discovery
from .context import collect_context
from .device import RUNTIME_PACKAGES, inspect_device, runtime_version
from .opkg import OpkgStatus
from .update_client import collect_update_clients
from .envid import environment, scope_facts
from .nix import collect_nix_capability, read_os_release
from .runner import run
from .stack import collect_stack_evidence
from .network import check_network_hosts


def _fact(value, source, reason="unavailable or unreadable"):
    return {"value": value, "source": source,
            "status": "observed" if value is not None else "unknown",
            "reason": None if value is not None else reason}


def _read(root, path):
    """Read bounded memory data from the inspected root, not a sibling's.

    Alternate-root reads use resolved-path containment, not a race-safe open.
    """
    try:
        if Path(root) == Path("/"):
            raw = safe.read_small_file(root / path.lstrip("/"), limit=65536)
        else:
            raw = safe.read_inside(root, path, limit=65536)
        return raw.decode("utf-8", errors="replace")
    except OSError:
        return ""


def _os_display_name(release):
    """Read one static PRETTY_NAME receipt without shell evaluation."""
    lines = safe.os_release_assignment_lines(release)
    if lines is None:
        return None
    records = [line for line in lines if re.match(r"PRETTY_NAME[ \t]*=", line)]
    if (len(records) != 1 or not records[0].startswith("PRETTY_NAME=")
            or not all(safe._static_os_assignment(line) for line in lines)):
        return None
    value = records[0].partition("=")[2]
    if value.startswith("'"):
        value = value[1:-1]
    elif value.startswith('"'):
        value = re.sub(r'\\(["\\$`])', r'\1', value[1:-1])
    else:
        value = re.sub(r'\\(.)', r'\1', value)
    return value if value.strip() else None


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


def _complete_command_receipt(result, requested):
    """Only a typed, complete success for this exact query may supply an observation."""
    return (type(getattr(result, "returncode", None)) is int and result.returncode == 0
            and getattr(result, "not_found", None) is False
            and getattr(result, "timed_out", None) is False
            and getattr(result, "truncated", None) is False
            and isinstance(getattr(result, "stdout", None), str)
            and isinstance(getattr(result, "stderr", None), str)
            and isinstance(getattr(result, "argv", None), (list, tuple))
            and all(isinstance(arg, str) for arg in result.argv)
            and tuple(result.argv) == requested)


def _opencv_build(runner):
    source = "opencv_version --verbose"
    version = cuda = None
    requested = ("opencv_version", "--verbose")
    result = runner(list(requested), timeout=5)
    if _complete_command_receipt(result, requested):
        lines = [line.strip(" \t") for line in result.stdout.replace("\r\n", "\n").split("\n")]
        headers = [line for line in lines if line.startswith("General configuration for OpenCV ")]
        if len(headers) == 1:
            match = re.fullmatch(r"General configuration for OpenCV ([0-9]{1,3}(?:\.[0-9]{1,4}){2}(?:-dev)?) +=+",
                                 headers[0])
            if match:
                version = match.group(1)
        records = [line.partition(":")[2].strip() for line in lines if line.startswith("NVIDIA CUDA:")]
        if version and len(records) == 1:
            if records[0] == "NO":
                cuda = False
            elif re.fullmatch(r"YES(?:[ \t]+\([^()\r\n]*\))?", records[0]):
                cuda = True
    return (_fact(version, source, "no complete recognised OpenCV build header"),
            _fact(cuda, source, "CUDA build setting unavailable or unclear"))


def collect_inventory(runner=run, root=Path("/"), workspace=Path("."), disk_usage=shutil.disk_usage,
                      check_sudo=False, context_hooks=None, check_network=False, flake_lock_path=None, closure_path=None):
    database = OpkgStatus(root)
    runtimes = {key: runtime_version(runner, key, root, database) for key in RUNTIME_PACKAGES}
    record = inspect_device(runner, runtime_facts=runtimes, inspected_root=root)
    facts = {
        "architecture": _fact(record["architecture"], "platform.machine"),
        "kernel": _fact(platform.release() or None, "platform.release"),
        "jetpack": _fact(record["software"]["jetpack"], "dpkg-query nvidia-jetpack"),
        "jetson_linux": _fact(record["software"]["jetson_linux"], "/etc/nv_tegra_release"),
    }
    model = _read_model(root, "/proc/device-tree/model", limit=65536)
    model = model.strip(" ") if model is not None else None
    facts["model"] = _fact(safe.as_str(model) if model else None, "/proc/device-tree/model")
    os_release, _, release_path = read_os_release(root)
    os_name = _os_display_name(os_release)
    facts["os"] = _fact(safe.as_str(os_name), release_path)
    memory = _read(root, "/proc/meminfo")
    total = _memory_bytes(memory, "MemTotal")
    available = _memory_bytes(memory, "MemAvailable")
    facts["ram_total_bytes"] = _fact(total, "/proc/meminfo MemTotal")
    if total is not None and available is not None and available > total:
        facts["ram_available_bytes"] = _fact(None, "/proc/meminfo MemAvailable",
                                             "available RAM exceeds observed total RAM")
    else:
        facts["ram_available_bytes"] = _fact(available, "/proc/meminfo MemAvailable")
    facts["swap_total_bytes"] = _fact(_memory_bytes(memory, "SwapTotal"), "/proc/meminfo SwapTotal")
    try:
        free = getattr(disk_usage(workspace), "free", None)
    except OSError:
        free = None
    if free is not None and (type(free) is not int or free < 0):
        facts["workspace_free_bytes"] = _fact(None, "workspace filesystem",
                                               "free space was not a nonnegative byte count")
    else:
        facts["workspace_free_bytes"] = _fact(free, "workspace filesystem")
    facts["cuda"], facts["tensorrt"] = runtimes["cuda"], runtimes["tensorrt"]
    facts["cudnn"] = runtime_version(runner, "cudnn", root, database)
    facts["vpi"] = runtime_version(runner, "vpi", root, database)
    facts["opencv_version"], facts["opencv_cuda_build"] = _opencv_build(runner)
    requested = ("nvpmodel", "-q")
    mode = runner(list(requested), timeout=5)
    mode_value = None
    if _complete_command_receipt(mode, requested):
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
    if check_network:
        facts["network"] = check_network_hosts(runner)
    facts["nix"] = collect_nix_capability(runner=runner, root=root, flake_lock_path=flake_lock_path,
                                          closure_path=closure_path)
    # Scope and environment identity (#131): optional, additive fields.
    scope_facts(facts, root)
    record["environment"] = environment(root)
    record["carrier"] = collect_carrier_discovery(root=root)
    # Declared versus observed stack layers (#197 P1): additive, read only, outside the strict fact set.
    record["software_stack"] = collect_stack_evidence(facts, record["carrier"], root=root)
    # Update-client markers (#268): additive, read only, outside the strict fact set.
    record["update_clients"] = collect_update_clients(root)
    container = facts["container"]["value"]
    record["inventory"] = {
        "schema_version": 1,
        "collected_at": datetime.now(timezone.utc).isoformat(),
        "context": "container" if container else "unestablished",
        "scope": "Facts visible to this process. Host context and runtime execution require separate verification.",
        "facts": facts,
    }
    return record
