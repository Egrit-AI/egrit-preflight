"""Explicit, bounded driver-initialisation probe in a trusted pinned image."""

import json
import re
import uuid

from . import outcomes as o
from .image import DIGEST_RE, valid_reference
from .runner import run
from .smoke import build_run_argv, daemon_problem, declared_volumes, complete_command_receipt, valid_timeout, _remove

CDI_DEVICE = "nvidia.com/gpu=0"
PLATFORMS = ("linux/arm64", "linux/amd64")

PROBE_CODE = """import ctypes,json,sys
try:
    cuda = ctypes.CDLL("libcuda.so.1")
except OSError:
    print(json.dumps({"error": "library-load"}))
    sys.exit(2)
try:
    cuda.cuInit.argtypes = [ctypes.c_uint]
    cuda.cuInit.restype = ctypes.c_int
    cuda.cuDeviceGetCount.argtypes = [ctypes.POINTER(ctypes.c_int)]
    cuda.cuDeviceGetCount.restype = ctypes.c_int
except AttributeError:
    print(json.dumps({"error": "symbol-missing"}))
    sys.exit(2)
init = cuda.cuInit(0)
count = ctypes.c_int(0)
query = cuda.cuDeviceGetCount(ctypes.byref(count)) if init == 0 else None
# The driver does not establish a usable count on a failed query.
devices = count.value if query == 0 else 0
print(json.dumps({"init": init, "query": query, "device_count": devices}))
sys.exit(0 if init == 0 and query == 0 and devices > 0 else 1)
"""

_GENERIC_FAILURE = "Container or CUDA driver probe failed; see command output."
_LOAD_REASONS = {
    "library-load": "CUDA driver library libcuda.so.1 could not be loaded.",
    "symbol-missing": "CUDA driver library is missing a required symbol.",
}


def _unique_probe_fields(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate probe field")
    return result


def _driver_status(value):
    return type(value) is int and -(1 << 31) <= value < (1 << 31)


def _failure_reason(completed):
    """Interpret only an intact child result that agrees with its observed exit."""
    if (completed.not_found or completed.truncated or type(completed.returncode) is not int
            or completed.returncode not in (1, 2) or len(completed.stdout) > 256):
        return _GENERIC_FAILURE
    try:
        evidence = json.loads(completed.stdout, object_pairs_hook=_unique_probe_fields)
    except (ValueError, TypeError, RecursionError):
        return _GENERIC_FAILURE
    if not isinstance(evidence, dict):
        return _GENERIC_FAILURE
    if completed.returncode == 2:
        code = evidence.get("error")
        return (_LOAD_REASONS.get(code, _GENERIC_FAILURE)
                if set(evidence) == {"error"} and isinstance(code, str) else _GENERIC_FAILURE)
    if set(evidence) != {"init", "query", "device_count"}:
        return _GENERIC_FAILURE
    init, query, count = evidence["init"], evidence["query"], evidence["device_count"]
    if not _driver_status(init) or type(count) is not int or count != 0:
        return _GENERIC_FAILURE
    if init != 0 and query is None:
        return "CUDA driver initialisation failed."
    if init == 0 and _driver_status(query):
        if query != 0:
            return "CUDA device count query failed."
        return "CUDA reported no visible compute devices."
    return _GENERIC_FAILURE


def build_probe_argv(ref, name, access, volumes, *, platform="linux/arm64"):
    argv = build_run_argv(ref, "python-import", name, module="ctypes", volumes=volumes)
    argv[argv.index("--platform") + 1] = platform
    entry = argv.index("--entrypoint")
    argv = argv[:entry] + ["--entrypoint", "python3", ref, "-I", "-B", "-c", PROBE_CODE]
    # Preserve the smoke sandbox while explicitly selecting the GPU access route.
    runtime = argv.index("--runtime") + 1
    if access == "nvidia":
        argv[runtime] = "nvidia"
        argv[argv.index("NVIDIA_VISIBLE_DEVICES=void")] = "NVIDIA_VISIBLE_DEVICES=0"
    elif access == "cdi":
        argv[entry:entry] = ["--device", CDI_DEVICE]
    elif access == "nvidia-void":
        argv[runtime] = "nvidia"
    elif access == "default":
        # Diagnostic has its own consent. Never inherit the image's
        # potentially all-device visibility; explicitly select device 0.
        argv[argv.index("NVIDIA_VISIBLE_DEVICES=void")] = "NVIDIA_VISIBLE_DEVICES=0"
    elif access != "runc":
        raise ValueError("Unsupported access route")
    argv[entry:entry] = ["-e", "NVIDIA_DRIVER_CAPABILITIES=compute,utility"]
    if access == "default":
        del argv[runtime-1:runtime+1]
    return argv


def _default_runtime(runner):
    r = runner(["docker", "info", "--format", "{{.DefaultRuntime}}"], 20)
    # Only a complete known runtime receipt can enable the separately consented
    # default-runtime diagnostic. Padding or ill-typed capture metadata do not.
    if (type(r.returncode) is int and r.returncode == 0
            and r.not_found is False and r.timed_out is False and r.truncated is False
            and isinstance(r.stdout, str)):
        match = re.fullmatch(r"(runc|nvidia)(?:\r?\n)?", r.stdout)
        if match:
            return match.group(1)
    return None


def _unverified_run_reason(runner, name):
    removed = _remove(runner, name)
    return ("GPU probe run receipt was incomplete or malformed; execution is unverified. "
            + ("Cleanup reported removal." if removed else
               f"Cleanup is unresolved: docker rm -f {name}"))


def _control(ref, access, volumes, timeout, runner):
    name = "egrit-gpu-probe-" + uuid.uuid4().hex[:12]
    argv = build_probe_argv(ref, name, access, volumes, platform="linux/amd64")
    requested = tuple(argv)
    try:
        completed = runner(argv, timeout)
    except BaseException:
        _remove(runner, name)
        raise
    if not complete_command_receipt(completed, requested):
        # Keep the existing schema's reason-only UNKNOWN row. Never retain a
        # malformed or unrelated command as evidence of isolation.
        return {"observation": "UNKNOWN", "reason": _unverified_run_reason(runner, name)}, True
    result = {"observation": "UNKNOWN", "command": completed.record(),
              "container_name": name}
    if completed.returncode or completed.timed_out or completed.not_found:
        result["cleanup_succeeded"] = _remove(runner, name)
        if completed.timed_out:
            result["reason"] = "Isolation diagnostic timed out."
        if not completed.timed_out and result["cleanup_succeeded"]:
            reason = _failure_reason(completed)
            result["reason"] = reason
            if reason != _GENERIC_FAILURE:
                result["observation"] = "NO_DRIVER_RESPONSE"
    elif _success_evidence(completed) is not None:
        result["observation"] = "DRIVER_VISIBLE"
    else:
        result["reason"] = "Probe output was malformed or truncated."
    return result, False


def _success_evidence(completed):
    if (completed.not_found or completed.timed_out or completed.truncated
            or type(completed.returncode) is not int or completed.returncode != 0
            or len(completed.stdout) > 256):
        return None
    try:
        evidence = json.loads(completed.stdout, object_pairs_hook=_unique_probe_fields)
    except (ValueError, TypeError, RecursionError):
        return None
    if (isinstance(evidence, dict) and set(evidence) == {"init", "query", "device_count"}
            and all(type(v) is int for v in evidence.values())
            and evidence["init"] == evidence["query"] == 0
            and 0 < evidence["device_count"] < (1 << 31)):
        return evidence
    return None


def probe(ref, *, consent=False, access="nvidia", timeout=30.0, pull=False, runner=run,
          platform="linux/arm64", check_default_runtime=False):
    result = {"schema_version": "gpu-probe/1", "reference": ref, "digest": None,
              "platform": platform, "access": access, "command_attempted": False, "probe_reported": False,
              "outcome": o.UNKNOWN, "hardware_verified": False,
              "scope": "A successful probe can establish CUDA driver initialisation and device enumeration on the selected Docker endpoint. Model, TensorRT and Jetson identity acceptance remain separate."}
    if platform == "linux/amd64":
        result["scope"] = ("AMD64 driver-access diagnostic on the selected Docker endpoint only; "
                           "not Jetson evidence. No model, TensorRT or hardware qualification.")
        result["schema_version"] = "gpu-probe/2"
        result["default_runtime"] = None
        result["default_runtime_consent"] = check_default_runtime is True
        result["isolation_controls"] = {
            control: {"observation": "UNKNOWN", "reason": "Not run."}
            for control in ("runc", "nvidia-void", "default")}
    # Direct callers must provide actual booleans, just like the CLI flags.
    # A truthy string or integer must never authorize a command or be
    # serialized as a positive consent receipt.
    if type(check_default_runtime) is not bool:
        return {**result, "outcome": o.FAIL, "reason": "Default-runtime consent must be a boolean."}
    if consent is not True:
        return {**result, "outcome": o.FAIL, "reason": "Explicit --yes consent is required."}
    if type(pull) is not bool:
        return {**result, "outcome": o.FAIL, "reason": "Explicit pull consent must be a boolean."}
    digest = DIGEST_RE.search(ref) if isinstance(ref, str) else None
    if not isinstance(ref, str) or not valid_reference(ref) or not digest:
        return {**result, "outcome": o.FAIL, "reason": "A valid digest-pinned image reference is required."}
    if (platform not in PLATFORMS or (check_default_runtime and platform != "linux/amd64")
            or access not in ("nvidia", "cdi") or not valid_timeout(timeout)):
        return {**result, "outcome": o.FAIL, "reason": "Unsupported platform, access route, default-runtime option or timeout."}
    result["digest"] = digest.group(1)
    problem = daemon_problem(runner)
    if problem:
        limit = {k: problem[k] for k in ("availability", "available_when") if k in problem}
        return {**result, "reason": problem["summary"], "cause": problem["id"], **limit}
    if platform == "linux/amd64":
        result["default_runtime"] = _default_runtime(runner)
    if pull:
        requested = ("docker", "pull", "--platform", platform, ref)
        fetched = runner(list(requested), timeout)
        if not complete_command_receipt(fetched, requested):
            return {**result, "reason": "Image pull receipt was incomplete or malformed; no container was run."}
        if fetched.returncode or fetched.timed_out:
            return {**result, "reason": "Image pull failed or timed out.", "command": fetched.record()}
    volumes, problem = declared_volumes(ref, runner, platform=platform)
    if volumes is None:
        return {**result, "reason": "Image volume inspection failed: " + problem}
    if platform == "linux/amd64":
        controls = result["isolation_controls"]
        controls["default"]["reason"] = ("Separate --check-default-runtime consent required."
                                         if not check_default_runtime else
                                         "Daemon default runtime could not be established as runc or nvidia.")
        routes = ["runc", "nvidia-void"]
        if check_default_runtime and result["default_runtime"] is not None:
            routes.append("default")
        for route in routes:
            controls[route], malformed = _control(ref, route, volumes, timeout, runner)
            if malformed:
                return {**result, "reason": controls[route]["reason"] + " No further probe was run."}
            if route != "default" and controls[route]["observation"] == "DRIVER_VISIBLE":
                return {**result, "outcome": o.FAIL,
                        "reason": "Unexpected driver visibility in a no-device control; stop before further runs."}
            if controls[route].get("cleanup_succeeded") is False:
                return {**result, "outcome": o.FAIL,
                        "reason": "Isolation diagnostic cleanup failed; stop before further runs.",
                        "cleanup_succeeded": False, "container_name": controls[route]["container_name"]}
    name = "egrit-gpu-probe-" + uuid.uuid4().hex[:12]
    argv = build_probe_argv(ref, name, access, volumes, platform=platform)
    requested = tuple(argv)
    try:
        completed = runner(argv, timeout)
    except BaseException:
        _remove(runner, name)
        raise
    if not complete_command_receipt(completed, requested):
        return {**result, "reason": _unverified_run_reason(runner, name)}
    result["command"] = completed.record()
    result["command_attempted"] = not completed.not_found
    if completed.timed_out:
        removed = _remove(runner, name)
        return {**result, "outcome": o.FAIL, "reason": "Probe timed out.",
                "cleanup_succeeded": removed, "container_name": name}
    if completed.returncode:
        removed = _remove(runner, name)
        return {**result, "outcome": o.FAIL, "reason": _failure_reason(completed),
                "cleanup_succeeded": removed, "container_name": name}
    evidence = _success_evidence(completed)
    if evidence is None:
        return {**result, "outcome": o.FAIL, "reason": "Probe output was malformed or truncated."}
    return {**result, "outcome": o.PASS, "reason": "Driver initialised and reported a compute device.",
            "probe": evidence, "probe_reported": True}
