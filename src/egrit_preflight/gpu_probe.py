"""Explicit, bounded driver-initialisation probe in a trusted pinned ARM64 image."""

import math
import uuid

from . import outcomes as o, safe
from .image import DIGEST_RE, valid_reference
from .runner import run
from .smoke import build_run_argv, daemon_problem, declared_volumes, _remove

CDI_DEVICE = "nvidia.com/gpu=0"

PROBE_CODE = """import ctypes,json,sys
try:
    cuda = ctypes.CDLL("libcuda.so.1")
    cuda.cuInit.argtypes = [ctypes.c_uint]
    cuda.cuInit.restype = ctypes.c_int
    cuda.cuDeviceGetCount.argtypes = [ctypes.POINTER(ctypes.c_int)]
    cuda.cuDeviceGetCount.restype = ctypes.c_int
    init = cuda.cuInit(0)
    count = ctypes.c_int(0)
    query = cuda.cuDeviceGetCount(ctypes.byref(count)) if init == 0 else None
    print(json.dumps({"init": init, "query": query, "device_count": count.value}))
    sys.exit(0 if init == 0 and query == 0 and count.value > 0 else 1)
except (OSError, AttributeError) as exc:
    print(json.dumps({"error": str(exc)}))
    sys.exit(2)
"""


def build_probe_argv(ref, name, access, volumes):
    argv = build_run_argv(ref, "python-import", name, module="ctypes", volumes=volumes)
    entry = argv.index("--entrypoint")
    argv = argv[:entry] + ["--entrypoint", "python3", ref, "-I", "-B", "-c", PROBE_CODE]
    # Preserve the smoke sandbox while explicitly selecting the GPU access route.
    runtime = argv.index("--runtime") + 1
    if access == "nvidia":
        argv[runtime] = "nvidia"
        argv[argv.index("NVIDIA_VISIBLE_DEVICES=void")] = "NVIDIA_VISIBLE_DEVICES=0"
    else:
        argv[entry:entry] = ["--device", CDI_DEVICE]
    argv[entry:entry] = ["-e", "NVIDIA_DRIVER_CAPABILITIES=compute,utility"]
    return argv


def probe(ref, *, consent=False, access="nvidia", timeout=30.0, pull=False, runner=run):
    result = {"schema_version": "gpu-probe/1", "reference": ref, "digest": None,
              "platform": "linux/arm64", "access": access, "command_attempted": False, "probe_reported": False,
              "outcome": o.UNKNOWN, "hardware_verified": False,
              "scope": "A successful probe can establish CUDA driver initialisation and device enumeration on the selected Docker endpoint. Model, TensorRT and Jetson identity acceptance remain separate."}
    if not consent:
        return {**result, "outcome": o.FAIL, "reason": "Explicit --yes consent is required."}
    digest = DIGEST_RE.search(ref) if isinstance(ref, str) else None
    if not isinstance(ref, str) or not valid_reference(ref) or not digest:
        return {**result, "outcome": o.FAIL, "reason": "A valid digest-pinned image reference is required."}
    if access not in ("nvidia", "cdi") or not math.isfinite(timeout) or not 1 <= timeout <= 3600:
        return {**result, "outcome": o.FAIL, "reason": "Unsupported access route or timeout."}
    result["digest"] = digest.group(1)
    problem = daemon_problem(runner)
    if problem:
        limit = {k: problem[k] for k in ("availability", "available_when") if k in problem}
        return {**result, "reason": problem["summary"], "cause": problem["id"], **limit}
    if pull:
        fetched = runner(["docker", "pull", "--platform", "linux/arm64", ref], timeout)
        if fetched.returncode or fetched.timed_out:
            return {**result, "reason": "Image pull failed or timed out.", "command": fetched.record()}
    volumes, problem = declared_volumes(ref, runner)
    if volumes is None:
        return {**result, "reason": "Image volume inspection failed: " + problem}
    name = "egrit-gpu-probe-" + uuid.uuid4().hex[:12]
    argv = build_probe_argv(ref, name, access, volumes)
    try:
        completed = runner(argv, timeout)
    except BaseException:
        _remove(runner, name)
        raise
    result["command"] = completed.record()
    result["command_attempted"] = not completed.not_found
    if completed.timed_out:
        removed = _remove(runner, name)
        return {**result, "outcome": o.FAIL, "reason": "Probe timed out.",
                "cleanup_succeeded": removed, "container_name": name}
    if completed.returncode:
        removed = _remove(runner, name)
        return {**result, "outcome": o.FAIL, "reason": "Container or CUDA driver probe failed; see command output.",
                "cleanup_succeeded": removed, "container_name": name}
    evidence = safe.loads(completed.stdout)
    valid = (isinstance(evidence, dict) and set(evidence) == {"init", "query", "device_count"}
             and all(type(v) is int for v in evidence.values())
             and evidence["init"] == 0 and evidence["query"] == 0 and evidence["device_count"] > 0)
    if not valid or completed.truncated:
        return {**result, "outcome": o.FAIL, "reason": "Probe output was malformed or truncated."}
    return {**result, "outcome": o.PASS, "reason": "Driver initialised and reported a compute device.",
            "probe": evidence, "probe_reported": True}
