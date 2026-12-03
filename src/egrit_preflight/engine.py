"""Compare declared engine-build facts with a saved device inventory, offline."""
import hashlib
import os
import stat

from . import outcomes as o, safe


def document(path):
    data = safe.loads(safe.read_small_file(path).decode("utf-8"))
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
