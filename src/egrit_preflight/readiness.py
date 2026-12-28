"""Inspect NVIDIA container prerequisites without running a container."""

import json
import re

from . import outcomes as o
from .gpu_probe import CDI_DEVICE
from .runner import run


# NVIDIA's CLI prints a named version and optionally a Git commit on the
# next line. Keep the bare numeric form used by older saved observations.
_TOOLKIT_VERSION = r"v?[0-9]{1,5}(?:\.[0-9]{1,5}){1,2}(?:[-+][0-9A-Za-z]+(?:[.+-][0-9A-Za-z]+)*)?"
_TOOLKIT_RECEIPT = re.compile(
    rf"(?:{_TOOLKIT_VERSION}|NVIDIA Container Toolkit CLI version (?:{_TOOLKIT_VERSION}|unknown)"
    r"(?:\r?\ncommit: [0-9a-fA-F]{7,64}(?:-dirty)?)?)(?:\r?\n)?"
)


# A listed device is one complete stdout line, not a token recovered from
# Python's broader Unicode/control-character line separator rules.
_CDI_DEVICE_LINE = re.compile(rf"(?:\A|\n){re.escape(CDI_DEVICE)}(?=\r?\n|\Z)")


def _coherent_receipt(result, requested):
    if (type(getattr(result, "returncode", None)) is not int
            or not all(type(getattr(result, flag, None)) is bool
                       for flag in ("not_found", "timed_out", "truncated"))
            or not isinstance(getattr(result, "stdout", None), str)
            or not isinstance(getattr(result, "stderr", None), str)
            or not isinstance(getattr(result, "argv", None), (list, tuple))
            or not all(isinstance(arg, str) for arg in result.argv)
            or tuple(result.argv) != requested):
        return False
    # The subprocess runner's launch failure has no child stdout or truncation;
    # a timed-out child has its own fixed exit status and may have partial output.
    if result.not_found:
        return (result.returncode == 127 and not result.timed_out
                and not result.truncated and not result.stdout)
    if result.timed_out:
        return result.returncode == 124
    return True


def _complete(result, requested):
    return (_coherent_receipt(result, requested) and result.returncode == 0
            and not result.not_found and not result.timed_out and not result.truncated)


def _runtime_document(text):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate runtime field")
            result[key] = value
        return result

    def invalid_constant(value):
        raise ValueError("invalid runtime constant")

    try:
        return json.loads(text, object_pairs_hook=unique, parse_constant=invalid_constant)
    except (ValueError, TypeError, RecursionError):
        return None


def inspect_readiness(runner=run):
    checks = []
    toolkit_request = ("nvidia-ctk", "--version")
    toolkit = runner(list(toolkit_request), timeout=5)
    complete = _complete(toolkit, toolkit_request)
    usable = complete and _TOOLKIT_RECEIPT.fullmatch(toolkit.stdout) is not None
    toolkit_summary = ("NVIDIA Container Toolkit CLI responded." if usable else
                       "NVIDIA Container Toolkit CLI did not establish a version receipt." if complete else
                       "NVIDIA Container Toolkit CLI unavailable.")
    checks.append(o.check(
        "nvidia.toolkit", o.PASS if usable else o.UNKNOWN,
        toolkit_summary,
        evidence=o.OBSERVED if usable else o.NONE,
        available_when="the NVIDIA Container Toolkit CLI (nvidia-ctk) is on PATH in this environment"
        if _coherent_receipt(toolkit, toolkit_request) and toolkit.not_found else None,
    ))
    runtime_request = ("docker", "info", "--format", "{{json .Runtimes}}")
    result = runner(list(runtime_request), timeout=5)
    runtimes = _runtime_document(result.stdout) if _complete(result, runtime_request) else None
    configured = isinstance(runtimes, dict) and isinstance(runtimes.get("nvidia"), dict)
    outcome = o.PASS if configured else o.UNKNOWN
    if configured:
        summary = "Selected Docker daemon lists the NVIDIA runtime."
    elif not _coherent_receipt(result, runtime_request):
        summary = "Docker returned a malformed command receipt; NVIDIA runtime registration was not read."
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
                          available_when=o.WHEN_DOCKER_CLI if _coherent_receipt(result, runtime_request) and result.not_found and not configured else None))
    if usable and not configured:
        cdi_request = ("nvidia-ctk", "cdi", "list")
        listing = runner(list(cdi_request), timeout=5)
        declared = _complete(listing, cdi_request) and _CDI_DEVICE_LINE.search(listing.stdout) is not None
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
