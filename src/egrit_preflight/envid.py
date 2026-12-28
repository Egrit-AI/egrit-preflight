"""Scope and environment identity (#131): what a result is about, and which environment it was taken in.

Optional, additive fields on report version 1, the target record, the inventory and the capture manifest. Nothing is
removed or renamed, so a reader that does not know them is unaffected.

- `environment` names the process's own container or host: its kind, when it started where readable, and an `id`, a
  SHA-256 of facts read locally (host name, boot id, start time). Two outputs from one environment share the id;
  outputs from different environments do not. The inputs are named, never included, and the id compares Preflight
  outputs with each other: it does not authenticate a host.
- `scope` says what a fact or check describes: `device`, `environment`, `image` or `declared-target`, with a
  `scope_reason` where that is not obvious. A scope that cannot be decided is `unknown`, never a guess, and a fact that
  was not read carries no scope.
"""

import hashlib
import os
import re
import socket
from datetime import datetime, timezone
from pathlib import Path

from . import safe
from .context import CONTAINER_MARKERS, container_markers
from .observe import mount_evidence

SCOPES = ("device", "environment", "image", "declared-target", "unknown")
ID_PREFIX = "egrit-preflight environment id v1"
NOTE = ("For comparing Preflight outputs with each other: two outputs with the same id came from one environment. "
        "The id is a SHA-256 of the inputs named; it includes none of them and does not authenticate a host.")

# Facts the kernel gives every process alike, so in a container they still describe the device.
KERNEL_FACTS = {"model": "/proc/device-tree/model", "kernel": "the running kernel",
                "ram_total_bytes": "/proc/meminfo", "ram_available_bytes": "/proc/meminfo",
                "swap_total_bytes": "/proc/meminfo", "clocks_locked": "sysfs and debugfs",
                "throttling": "sysfs thermal zones"}
KERNEL_REASON = "kernel interface, which a container shares with the device"


def _read(root, path, limit=4096):
    try:
        if root == Path("/"):
            raw = safe.read_small_file(root / path, limit=limit)
        else:
            raw = safe.read_inside(root, path, limit=limit)
        return raw.decode("ascii", errors="replace")
    except safe.OutsideRootError:
        raise
    except OSError:
        return ""


def _started_at(root, clock_ticks):
    """When process 1 started: the container's start inside a container, the boot on a host. None if unreadable."""
    stat = _read(root, "proc/1/stat")
    # More CPU rows can make /proc/stat larger than 4 KiB; a bounded complete read
    # avoids treating a prefix as a complete boot time, even if that prefix parses.
    boot_rows = [line for line in _read(root, "proc/stat", limit=safe.MAX_FILE_BYTES).split("\n")
                 if line == "btime" or line.startswith(("btime ", "btime\t"))]
    if len(boot_rows) != 1 or type(clock_ticks) is not int or clock_ticks <= 0:
        return None
    boot = re.fullmatch(r"btime[ \t]+([0-9]+)[ \t]*", boot_rows[0])
    if boot is None:
        return None
    try:
        # Field 22 (starttime) counts from the closing parenthesis of the command name, which may contain spaces.
        ticks = stat[stat.rindex(")") + 2:].split()[19]
        if not re.fullmatch(r"[0-9]+", ticks):
            return None
        # Whole seconds are sufficient; avoid floating-point rounding in the timestamp.
        seconds = int(boot[1]) + int(ticks) // clock_ticks
        return datetime.fromtimestamp(seconds, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (ValueError, IndexError, TypeError, OverflowError, OSError):
        return None


def environment(root=Path("/"), hostname=None, clock_ticks=None):
    root = Path(root)
    markers, complete = container_markers(root)
    if hostname is None:
        hostname = socket.gethostname() if root == Path("/") else ""
    if clock_ticks is None:
        try:
            clock_ticks = os.sysconf("SC_CLK_TCK")
        except (AttributeError, ValueError, OSError):
            clock_ticks = 100
    refused = False
    try:
        started = _started_at(root, clock_ticks)
    except safe.OutsideRootError:
        started = None
        refused = True
    try:
        boot_id = _read(root, "proc/sys/kernel/random/boot_id").strip()
    except safe.OutsideRootError:
        boot_id = ""
        refused = True
    # Missing ordinary inputs retain the comparison contract. Explicit path refusal must
    # not manufacture a seemingly comparable partial identity from the remaining inputs.
    inputs = [] if refused else [
        (name, value) for name, value in (("hostname", hostname), ("boot_id", boot_id), ("started_at", started))
        if value]
    identity = None
    if inputs:
        text = ID_PREFIX + "".join(f"\n{name}={value}" for name, value in inputs)
        identity = "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()
    return {"kind": "container" if markers else ("host" if complete else "unknown"),
            "kind_source": "container markers " + ", ".join("/" + m for m in CONTAINER_MARKERS)
                           + ("; found " + ", ".join("/" + m for m in markers) if markers else
                              "; none found" if complete else "; lookup incomplete"),
            "started_at": started,
            "started_at_source": "start time of process 1 (/proc/1/stat and /proc/stat)" if started else None,
            "id": identity, "id_inputs": [name for name, _ in inputs],
            "note": NOTE + (" Comparison id withheld: a process identity receipt escapes the inspected root."
                            if refused else "")}


def _set(fact, scope, reason=None):
    fact["scope"] = scope
    fact["scope_reason"] = reason


def scope_facts(facts, root=Path("/")):
    """Add `scope` and `scope_reason` to every inventory fact that was read. A fact not read gets neither."""
    in_container = (facts.get("container") or {}).get("value")
    release = None
    if in_container:
        evidence = mount_evidence(Path(root))
        release = "unreadable" if evidence is None else evidence["release_file"]
    for name, fact in facts.items():
        if not isinstance(fact, dict) or fact.get("status") != "observed":
            continue
        if name == "jetson_linux":
            if in_container is None:
                _set(fact, "unknown", "container markers could not be fully checked")
            elif not in_container:
                _set(fact, "device")
            elif release == "unreadable":
                _set(fact, "unknown", "inside a container, and the mount table could not be read")
            elif release:
                _set(fact, "device", f"read-only host file from {release['device']}, seen from inside a container")
            else:
                _set(fact, "environment", "the container's own file; it may not describe the device")
        elif name in KERNEL_FACTS:
            _set(fact, "device", KERNEL_REASON if in_container else None)
        else:
            _set(fact, "environment", None)
    return facts


def scope_check(check):
    """The scope of a report check, from its section and id."""
    section, cid = check.get("section"), check.get("id", "")
    if cid.startswith("target."):
        return "declared-target"
    if section in ("image", "smoke"):
        return "image"
    if cid == "jetson.gpu":
        return "device"
    if section == "doctor":
        return "environment"
    return "unknown"
