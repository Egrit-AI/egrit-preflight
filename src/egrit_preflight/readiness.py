"""Inspect NVIDIA container prerequisites without running a container."""

from . import outcomes as o, safe
from .runner import run


def inspect_readiness(runner=run):
    checks = []
    toolkit = runner(["nvidia-ctk", "--version"], timeout=5)
    usable = toolkit.returncode == 0 and not toolkit.timed_out and not toolkit.truncated
    checks.append(o.check(
        "nvidia.toolkit", o.PASS if usable else o.UNKNOWN,
        "NVIDIA Container Toolkit CLI responded." if usable else "NVIDIA Container Toolkit CLI unavailable.",
        evidence=o.OBSERVED if usable else o.NONE,
    ))
    result = runner(["docker", "info", "--format", "{{json .Runtimes}}"], timeout=5)
    runtimes = safe.loads(result.stdout) if result.returncode == 0 and not result.timed_out and not result.truncated else None
    configured = isinstance(runtimes, dict) and isinstance(runtimes.get("nvidia"), dict)
    outcome = o.PASS if configured else o.UNKNOWN
    checks.append(o.check(
        "nvidia.runtime", outcome,
        "Selected Docker daemon lists the NVIDIA runtime." if configured else
        "NVIDIA runtime registration was not established; CDI configurations need their own check.",
        evidence=o.DECLARED if configured else o.NONE,
    ))
    checks.append(o.check(
        "nvidia.gpu", o.REQUIRES_HARDWARE,
        "GPU visibility and execution require an explicit probe on the intended device.",
    ))
    return {"schema_version": 1, "checks": checks,
            "scope": "Toolkit is local to this process. Docker uses the selected endpoint; its relationship to this device is unestablished.",
            "hardware_verified": False}
