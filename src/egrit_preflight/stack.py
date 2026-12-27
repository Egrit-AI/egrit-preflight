"""Declared versus observed software-stack evidence (#197 P1).

Grades each layer of the Jetson software stack by what produced its value. A running kernel or a loaded driver's
own interface is observed. A package database entry, a release file or a device-tree compatible string is declared:
something states the value, nothing here shows that it is the one in use. Nothing is inferred from another layer or
from the module identity. Where no other source names CUDA or TensorRT and the operator supplied a Nix closure, the one
version its store names state is taken as declared, basis `nix-store-name` (#268, decided 2026-12-23); the live Nix
store is never searched. No command is run: the layer values come from facts the inventory has
already collected, plus one bounded read of the NVIDIA driver version interface.
"""

import re
from pathlib import Path

from . import catalogue, safe
from .libversions import LIBRARIES, SILENT

SCHEMA_VERSION = 1
DRIVER_INTERFACE = "/proc/driver/nvidia/version"
# The first line of the RM driver's interface. Only the version is kept: the line also names the build host.
DRIVER_LINE = re.compile(
    r"NVRM version: NVIDIA UNIX (?:Open )?(?:[A-Za-z0-9_]+ )?Kernel Module(?: for [A-Za-z0-9_]+)?"
    r"[ \t]+([0-9]{1,4}(?:\.[0-9]{1,4}){1,3})(?:[ \t].*)?"
)
SCOPE = ("Each layer records whether the running system reported its value (observed) or a file, package record or "
         "device tree states it (declared). Declared layers do not show what is loaded or in use. No layer is "
         "inferred from another or from the module identity. A Nix store name counts only from a closure the "
         "operator supplied, as a declared value; the live Nix store is never searched.")

# What produced each inventory fact. A layer is never graded more strongly than its basis allows.
LAYERS = (
    ("jetpack", "jetpack", "package-database", "declared"),
    ("jetson_linux", "jetson_linux", "release-file", "declared"),
    ("kernel", "kernel", "running-kernel", "observed"),
    ("cuda", "cuda", "package-database", "declared"),
    ("tensorrt", "tensorrt", "package-database", "declared"),
)


STORE_NAME_LAYERS = ("cuda", "tensorrt")


def _layer(value, evidence, basis, source, reason=None):
    known = value is not None
    return {"value": value, "evidence": evidence if known else "none", "basis": basis, "source": source,
            "reason": None if known else (reason or "unavailable or unreadable")}


def read_driver_version(root, live):
    """The loaded RM driver's version from its own interface, or unknown. Never inferred from a module's presence."""
    source = DRIVER_INTERFACE
    basis = "loaded-driver-interface"
    try:
        text = safe.read_small_file(Path(root) / DRIVER_INTERFACE.lstrip("/"), limit=4096)
    except FileNotFoundError:
        return _layer(None, "observed", basis, source,
                      "no NVIDIA RM driver version interface visible (an integrated Orin GPU exposes none); "
                      "a version is not inferred from a loaded module")
    except PermissionError:
        return _layer(None, "observed", basis, source, "permission denied")
    except OSError:
        return _layer(None, "observed", basis, source, "unavailable or unreadable")
    try:
        capture = text.decode("ascii").replace("\r\n", "\n")
    except UnicodeDecodeError:
        capture = ""
    # An interface capture has printable ASCII, tabs and real line endings.
    # Do not promote a version after a synthetic control-character line break
    # or hide malformed bytes in the unused build-information suffix.
    lines = capture.split("\n")
    well_formed = all(c in "\n\t" or " " <= c <= "~" for c in capture)
    another_version = any(line.lstrip(" \t").startswith("NVRM version:") for line in lines[1:])
    match = DRIVER_LINE.fullmatch(lines[0]) if well_formed and not another_version else None
    if not match:
        return _layer(None, "observed", basis, source, "no single recognised NVRM version line")
    if not live:
        # A file under an alternate root is a copy or a mount, not this system's loaded driver.
        return _layer(match.group(1), "declared", "driver-interface-file", source)
    return _layer(match.group(1), "observed", basis, source)


def _carrier_layer(carrier):
    fact = (carrier or {}).get("carrier") or {}
    value = fact.get("value")
    identity = None
    if isinstance(value, dict):
        identity = {key: value.get(key) for key in ("vendor", "id") if value.get(key) is not None} or None
    # Carrier discovery grades a recognised compatible as declared and leaves a module-only compatible unknown.
    return _layer(identity, "declared", "device-tree-compatible", fact.get("source") or "device-tree compatible",
                  fact.get("reason") or "no recognised carrier identity")


def _bundled_pairing(jetpack, jetson_linux):
    """Compare the two declared release values with the bundled records. Absent records leave the pairing unknown."""
    check = {"layers": ["jetpack", "jetson_linux"], "state": "unknown", "record": None, "reason": None}
    if jetpack is None or jetson_linux is None:
        return dict(check, reason="one or both declared values are unknown")
    ours = catalogue.parse_l4t(jetson_linux)
    rows = [row for row in catalogue.listing() if row["jetpack"] == jetpack]
    if ours is None or not rows:
        return dict(check, reason="no bundled target record for this JetPack version")
    row = rows[0]
    same = catalogue.parse_l4t(row["jetson_linux"]) == ours
    return dict(check, state="consistent" if same else "conflicting", record=row["id"],
                reason=None if same else (f"the bundled {row['id']} record pairs JetPack {jetpack} with Jetson Linux "
                                          f"{row['jetson_linux']}; the release file states {jetson_linux}"))


def collect_stack_evidence(facts, carrier, root=Path("/")):
    """Grade the stack layers from collected inventory facts and carrier discovery, without running anything."""
    root = Path(root)
    live = root == Path("/")
    layers = {}
    for name, key, basis, evidence in LAYERS:
        fact = facts.get(key) or {}
        layers[name] = _layer(fact.get("value"), evidence, fact.get("basis", basis), fact.get("source"), fact.get("reason"))
        if fact.get("partial"):
            layers[name]["partial"] = True
    supplied = (((facts.get("nix") or {}).get("value") or {}).get("closure") or {}).get("store_name_versions") or {}
    for name in STORE_NAME_LAYERS:
        entry = supplied.get(name) or {}
        # Only where every other source was read and was silent. A denied, malformed or conflicting one stays unknown.
        if (layers[name]["value"] is None and layers[name]["reason"] == SILENT
                and entry.get("state") == "single" and isinstance(entry.get("value"), str)):
            # What the supplied closure carries, not a system-wide installation and not what is loaded.
            layers[name] = _layer(entry["value"], "declared", "nix-store-name",
                                  "store names in the supplied Nix closure")
            if entry["value"].count(".") + 1 < LIBRARIES[name][1]:
                layers[name]["partial"] = True
    if not live:
        # platform.release() describes the running kernel, not the filesystem under inspection.
        layers["kernel"] = _layer(None, "observed", "running-kernel", "platform.release",
                                  "alternate root: the running kernel does not describe the inspected filesystem")
    layers["gpu_driver"] = read_driver_version(root, live)
    layers["carrier"] = _carrier_layer(carrier)
    return {
        "schema_version": SCHEMA_VERSION,
        "scope": SCOPE,
        "layers": layers,
        "checks": [_bundled_pairing(layers["jetpack"]["value"], layers["jetson_linux"]["value"])],
    }
