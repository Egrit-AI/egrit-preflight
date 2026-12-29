"""The machine-readable report. Same inputs and SOURCE_DATE_EPOCH give byte-identical output."""

import datetime
import hashlib
import json
import os
import platform
from copy import deepcopy

from .envid import scope_check
from . import __version__
from . import outcomes as o
from . import safe

SCHEMA_VERSION = "1"
STANDING_LIMITS = [
    "ARM64 user-space emulation or a native ARM64 run is not a Jetson run.",
    "CUDA, TensorRT, the NVIDIA driver, device nodes and GPU performance are not tested.",
    "Declared versions (target records, image tags and labels) are not observed on a device.",
    "A mocked or emulated result is never hardware verification.",
]

# Exact, unambiguous model strings only. Device-tree model text often omits a
# memory size, so a generic "Orin Nano" or "AGX Orin" string must not be
# guessed into a size-specific target module id (#213).
BOARD_MODULE_IDS = {
    "nvidia jetson orin nano 8gb developer kit": "jetson-orin-nano-8gb-devkit",
    "nvidia jetson agx orin 64gb": "jetson-agx-orin-64gb",
    "nvidia jetson agx thor developer kit": "jetson-agx-thor-devkit",
}


class InvalidSourceDateEpoch(ValueError):
    """The requested reproducible report timestamp cannot be represented."""


def timestamp(env=os.environ, now=None):
    epoch = env.get("SOURCE_DATE_EPOCH")
    if epoch is None:
        t = now or datetime.datetime.now(datetime.timezone.utc)
    else:
        message = "SOURCE_DATE_EPOCH must be an ASCII integer from 0 to 253402300799 (UTC seconds)."
        if not epoch.isascii() or not epoch.isdecimal():
            raise InvalidSourceDateEpoch(message)
        digits = epoch.lstrip("0") or "0"
        if len(digits) > 12 or int(digits) > 253402300799:
            raise InvalidSourceDateEpoch(message)
        # Avoid platform-dependent time_t bounds.
        start = datetime.datetime(1970, 1, 1, tzinfo=datetime.timezone.utc)
        t = start + datetime.timedelta(seconds=int(digits))
    return t.replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


def file_sha256(path):
    try:
        return "sha256:" + hashlib.sha256(safe.read_small_file(path)).hexdigest()
    except OSError:
        return None


def _target_sha256(image, target_path):
    """The digest of the target file as the checks read it; read again only when no image inspection read it."""
    if image and "target_input_sha256" in image:
        return image["target_input_sha256"]
    return file_sha256(target_path) if target_path else None


def _version(value):
    """A bounded numeric release tuple, or empty when the text is not one."""
    text = value.strip() if isinstance(value, str) else ""
    if text.startswith(("r", "R")):
        text = text[1:]
    parts = text.split(".")
    return tuple(int(part) for part in parts) if 1 <= len(parts) <= 6 and all(
        part.isascii() and part.isdecimal() and len(part) <= 9 for part in parts
    ) else ()


def _visible_environment(doctor):
    visible = doctor.get("environment")
    return visible if isinstance(visible, dict) else {}


def _board_checks(doctor, image):
    """Keep the two board facts doctor already read; do not read anything else."""
    visible = _visible_environment(doctor)
    target = (image or {}).get("target")
    target = target if isinstance(target, dict) else {}
    checks = []

    board = visible.get("board") if isinstance(visible.get("board"), str) else None
    target_module = target.get("module_id") if isinstance(target.get("module_id"), str) else None
    if board:
        observed_module = BOARD_MODULE_IDS.get(" ".join(board.casefold().split()))
        if target_module and observed_module:
            match = observed_module == target_module
            checks.append(o.check(
                "board.module", o.PASS if match else o.FAIL,
                f"Board: {board} (read from /proc/device-tree/model); "
                f"{'matches' if match else 'differs from'} declared target module {target_module}.",
                evidence=o.OBSERVED,
            ))
        else:
            reason = ("no target module was declared" if not target_module else
                      "the exact model text is not in the unambiguous module mapping")
            checks.append(o.check(
                "board.module", o.PASS,
                f"Board: {board} (read from /proc/device-tree/model); not compared because {reason}.",
                evidence=o.OBSERVED,
            ))
    else:
        checks.append(o.check(
            "board.module", o.REQUIRES_HARDWARE,
            "Board model was not readable from /proc/device-tree/model; no board match is claimed.",
            available_when="run on a Jetson where /proc/device-tree/model is visible to this process",
        ))

    release = visible.get("jetson_linux") if isinstance(visible.get("jetson_linux"), str) else None
    target_release = target.get("jetson_linux") if isinstance(target.get("jetson_linux"), str) else None
    container = visible.get("container")
    container_note = (" Visible in this container; it may describe the container rather than the underlying device."
                      if container is True else "" if container is False else
                      " The container status is unknown; no underlying device release is claimed.")
    if release:
        observed_version, declared_version = _version(release), _version(target_release)
        if declared_version and observed_version:
            match = observed_version[:len(declared_version)] == declared_version
            checks.append(o.check(
                "board.jetson_linux", o.PASS if match else o.FAIL,
                f"Jetson Linux {release} read from /etc/nv_tegra_release; "
                f"{'matches' if match else 'differs from'} declared target {target_release}." + container_note,
                evidence=o.OBSERVED,
            ))
        else:
            if not observed_version:
                reason = "the observed release was not numeric"
            elif not target_release:
                reason = "no target release was declared"
            else:
                reason = "the target release was not numeric"
            checks.append(o.check(
                "board.jetson_linux", o.PASS,
                f"Jetson Linux {release} read from /etc/nv_tegra_release; not compared because {reason}." +
                container_note,
                evidence=o.OBSERVED,
            ))
    else:
        checks.append(o.check(
            "board.jetson_linux", o.REQUIRES_HARDWARE,
            "Jetson Linux was not readable from /etc/nv_tegra_release; no release match is claimed.",
            available_when="run on a Jetson where /etc/nv_tegra_release is visible to this process",
        ))
    return checks


def build_report(doctor, image=None, smoke=None, target_path=None, env=os.environ, now=None, environment=None):
    """`environment` (#131) adds check scopes and, for known contexts, the optional report identity block.
    Live runs supply it. Stored fixtures and examples are built without it and stay unchanged."""
    sections = {"doctor": list(doctor["checks"]) + _board_checks(doctor, image)}
    if image:
        sections["image"] = image["checks"]
    if smoke:
        sections["smoke"] = smoke["checks"]
    checks = [dict(c, section=s) for s, cs in sections.items() for c in cs]
    uncertain = [{"id": c["id"], "section": c["section"], "outcome": c["outcome"], "summary": c["summary"]}
                 for c in checks if c["outcome"] in (o.UNKNOWN, o.REQUIRES_HARDWARE)]
    # One standing GPU entry is enough; the same line three times adds nothing.
    seen, dedup = set(), []
    for u in uncertain:
        key = (u["id"], u["outcome"])
        if key not in seen:
            seen.add(key)
            dedup.append(u)
    ref = (image or smoke or {}).get("reference")
    report = {
        "schema_version": SCHEMA_VERSION,
        "tool": {"name": "egrit-preflight", "version": __version__},
        "timestamp": timestamp(env, now),
        "host": dict(doctor["host"], execution_mode=doctor["arm64_execution_mode"],
                     binfmt_qemu_aarch64=doctor["binfmt_qemu_aarch64"]),
        "docker": doctor["docker"],
        "target": {"architecture": "linux/arm64", "record": (image or {}).get("target")},
        "image": {"reference": ref, "digest": (image or smoke or {}).get("digest"),
                  "architecture": (image or {}).get("architecture"),
                  "platforms": (image or {}).get("platforms"),
                  "declared_dependencies": (image or {}).get("declared_dependencies"),
                  "provenance": (image or {}).get("provenance")} if ref else None,
        "checks": checks,
        "commands": [c["command"] for c in checks if "command" in c],
        "overall": o.overall(checks),
        # Always false. `overall` can be PASS while checks still need a device, so this says it outright.
        "hardware_verified": False,
        "requires_hardware": sorted({c["id"] for c in checks if c["outcome"] == o.REQUIRES_HARDWARE}),
        "uncertainties": dedup,
        "limitations": STANDING_LIMITS,
        "provenance": {
            "generated_by": f"egrit-preflight {__version__}", "python": platform.python_version(),
            "inputs": {"image_reference": ref, "target_record_sha256": _target_sha256(image, target_path)},
            "smoke_executed": bool(smoke and smoke.get("executed")),
            "telemetry": "none; this tool sends nothing anywhere",
        },
    }
    if environment is not None:
        # Report v1 can identify a container or host. An incomplete marker lookup
        # has neither identity, but its per-check scope can still be reported.
        if isinstance(environment, dict) and environment.get("kind") in ("host", "container"):
            report["environment"] = environment
        for c in report["checks"]:
            if c["id"] == "board.module":
                c["scope"] = "device"
            elif c["id"] == "board.jetson_linux":
                container = _visible_environment(doctor).get("container")
                c["scope"] = "environment" if container is True else "device" if container is False else "unknown"
            else:
                c["scope"] = scope_check(c)
    # Keep this evidence snapshot separate from the caller's mutable input and the standing defaults.
    return deepcopy(report)


def dumps(report):
    # ASCII only: every control character, C1 code and bidi override is escaped, so `cat report.json` is inert.
    return json.dumps(report, indent=2, sort_keys=True, ensure_ascii=True) + "\n"
