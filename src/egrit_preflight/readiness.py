"""Inspect NVIDIA container prerequisites without running a container."""

from . import outcomes as o, safe
from .gpu_probe import CDI_DEVICE
from .runner import run


def _complete(result):
    return (type(result.returncode) is int and result.returncode == 0
            and result.not_found is False and result.timed_out is False and result.truncated is False)


def inspect_readiness(runner=run):
    checks = []
    toolkit = runner(["nvidia-ctk", "--version"], timeout=5)
    usable = _complete(toolkit)
    checks.append(o.check(
        "nvidia.toolkit", o.PASS if usable else o.UNKNOWN,
        "NVIDIA Container Toolkit CLI responded." if usable else "NVIDIA Container Toolkit CLI unavailable.",
        evidence=o.OBSERVED if usable else o.NONE,
        available_when="the NVIDIA Container Toolkit CLI (nvidia-ctk) is on PATH in this environment"
        if toolkit.not_found else None,
    ))
    result = runner(["docker", "info", "--format", "{{json .Runtimes}}"], timeout=5)
    runtimes = safe.loads(result.stdout) if _complete(result) else None
    configured = isinstance(runtimes, dict) and isinstance(runtimes.get("nvidia"), dict)
    outcome = o.PASS if configured else o.UNKNOWN
    if configured:
        summary = "Selected Docker daemon lists the NVIDIA runtime."
    elif result.not_found:
        summary = "No Docker CLI here, so no daemon's NVIDIA runtime registration can be read."
    elif result.returncode or result.timed_out:
        # #49: say that nothing answered, rather than describe a daemon that is not there.
        why = "permission denied" if "permission denied" in (result.stderr or "").lower() else \
            "timed out" if result.timed_out else "no daemon reachable"
        summary = (f"No Docker daemon answered ({why}), so NVIDIA runtime registration was not read. "
                   "GPU device nodes passed into this environment are a separate fact: see device --inventory.")
    else:
        summary = "Selected Docker daemon did not establish NVIDIA runtime registration."
    checks.append(o.check("nvidia.runtime", outcome, summary, evidence=o.DECLARED if configured else o.NONE,
                          available_when=o.WHEN_DOCKER_CLI if result.not_found and not configured else None))
    if usable and not configured:
        listing = runner(["nvidia-ctk", "cdi", "list"], timeout=5)
        declared = (_complete(listing) and isinstance(listing.stdout, str)
                    and CDI_DEVICE in listing.stdout.splitlines())
        checks.append(o.check(
            "nvidia.cdi", o.PASS if declared else o.UNKNOWN,
            f"Local CDI configuration lists {CDI_DEVICE}." if declared else
            f"Local CDI configuration did not establish {CDI_DEVICE}.",
            evidence=o.DECLARED if declared else o.NONE,
        ))
    checks.append(o.check(
        "nvidia.gpu", o.REQUIRES_HARDWARE,
        "GPU visibility and execution require an explicit probe on the intended device.",
    ))
    return {"schema_version": 1, "checks": checks,
            "scope": "Toolkit is local to this process. Docker uses the selected endpoint; its relationship to this device is unestablished.",
            "hardware_verified": False}
