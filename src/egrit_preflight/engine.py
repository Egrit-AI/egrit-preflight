"""Compare declared engine-build facts with a saved device inventory, offline."""
import hashlib
import json
import os
import stat

from . import outcomes as o, safe


def _unique_object(pairs):
    """Refuse ambiguous declaration fields, including nested JSON objects."""
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("duplicate JSON key in engine comparison input")
        obj[key] = value
    return obj


def document(path):
    try:
        data = json.loads(safe.read_small_file(path).decode("utf-8"), object_pairs_hook=_unique_object)
    except (json.JSONDecodeError, RecursionError):
        raise ValueError("expected a JSON object") from None
    if not isinstance(data, dict):
        raise ValueError("expected a JSON object")
    return data


def digest(path):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK), "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError("engine must be a regular file")
        hashed = hashlib.sha256()
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            hashed.update(block)
        return "sha256:" + hashed.hexdigest()


def field(record, path):
    for part in path.split("."):
        if not isinstance(record, dict):
            return None
        record = record.get(part)
    if isinstance(record, str) and record.strip().lower() not in ("", "unknown", "none", "n/a"):
        return record
    return None


def display(value):
    """Quote supplied text on a single terminal line. JSON detail retains the exact value."""
    return ascii(value) if value is not None else "unknown"


def compare(engine_path, build_path, target_path):
    build, target = document(build_path), document(target_path)
    if target.get("format") in ("egrit-preflight.target-list/1", "egrit-preflight.target-nearest/1"):
        raise ValueError("navigation output is not a target record; select one with target --jetpack VERSION")
    actual = digest(engine_path)
    expected = field(build, "engine_sha256")
    bound = actual == expected
    binding = o.UNKNOWN if expected is None else o.PASS if bound else o.FAIL
    checks = [o.check("engine.digest", binding,
                      f"Engine file {actual}, build record engine_sha256={display(expected)}.",
                      evidence=o.OBSERVED, detail={"actual": actual, "recorded": expected})]
    for name, path in (("module", "inventory.facts.model.value"), ("jetpack", "software.jetpack"),
                       ("l4t", "software.jetson_linux"), ("tensorrt", "runtimes.tensorrt")):
        built, installed = field(build, name), field(target, path)
        outcome = o.UNKNOWN
        if bound and built and installed:
            outcome = o.PASS if built == installed else o.FAIL
        summary = f"Build {name}={display(built)}, target {path}={display(installed)}."
        if not bound:
            summary += " Comparison requires a matching engine digest."
        checks.append(o.check("engine." + name, outcome, summary,
                              evidence=o.DECLARED, detail={"build": built, "target": installed,
                                                          "target_field": path, "bound": bound}))
    checks.append(o.check("engine.inference", o.REQUIRES_HARDWARE,
                          "Load the engine and run representative inference on the target configuration."))
    return checks


RECORD_FORMAT = "egrit-preflight.engine-build-record/1"
RECORD_SCOPE = ("Facts read on the machine that ran engine --record, at recorded_at. They say where and when the facts "
                "were read; they do not prove that the engine was built on this machine or with these versions. The "
                "engine file was only hashed: it was not loaded or run.")


def record(engine_path, runner=None, root=None, now=None):
    """A build record written on the building machine (#127), from the readers `device --inventory` uses.

    TensorRT comes from the package record only (#265): a library file name can lack the build part `compare` needs.

    A fact that cannot be read is null with its reason, and `compare` grades it UNKNOWN. Nothing is installed, loaded
    or executed apart from the read-only package queries `device` already makes.
    """
    from datetime import datetime, timezone
    from pathlib import Path

    from .device import RUNTIME_PACKAGES, inspect_device, package_version
    from .inventory import _fact, _read
    from .runner import run

    runner, root = runner or run, Path(root or "/")
    engine_sha256 = digest(engine_path)
    tensorrt = package_version(runner, RUNTIME_PACKAGES["tensorrt"])
    device = inspect_device(runner, root / "etc/nv_tegra_release", runtime_facts={"tensorrt": tensorrt})
    model = _read(root, "/proc/device-tree/model").strip("\x00\n ")
    facts = {
        "module": _fact(safe.as_str(model) if model else None, "/proc/device-tree/model"),
        "jetpack": _fact(device["software"]["jetpack"], "dpkg-query nvidia-jetpack",
                         "nvidia-jetpack package not installed or unreadable"),
        "l4t": _fact(device["software"]["jetson_linux"], "/etc/nv_tegra_release"),
        "tensorrt": tensorrt,
    }
    out = {"format": RECORD_FORMAT, "engine_sha256": engine_sha256}
    out.update({name: fact["value"] for name, fact in facts.items()})
    out.update({"facts": facts, "written_by": "egrit-preflight engine --record",
                "recorded_at": (now or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "scope": RECORD_SCOPE})
    return out
