"""Offline Serval application-processor assessment, version 1. Inputs are declarations."""
import re

FORMAT = "egrit-preflight.target-assessment/1"
TARGET = "kp-labs-serval-nano"
CONFIG = "vendor-reference-2026-12-01"
SOURCE = "https://www.kplabs.space/solutions/hardware/serval"
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")


def digest(value):
    if not isinstance(value, str) or not DIGEST.fullmatch(value):
        raise ValueError("expected a sha256 digest")
    return value


def assess(workload):
    fields = {"manifests", "model_digest", "runtime", "cpu_path", "binary", "resident_bytes"}
    if not isinstance(workload, dict) or set(workload) != fields:
        raise ValueError("expected a manifest list, model_digest, runtime, cpu_path, binary and resident_bytes")
    manifests = workload["manifests"]
    if not isinstance(manifests, list) or not 1 <= len(manifests) <= 64:
        raise ValueError("provide 1 to 64 platform manifests")
    platforms = {}
    for entry in manifests:
        if not isinstance(entry, dict) or set(entry) != {"platform", "digest"}:
            raise ValueError("each manifest needs platform and digest")
        platform = entry["platform"]
        if (not isinstance(platform, str) or not re.fullmatch(r"[a-z0-9_-]+/[a-z0-9_-]+", platform)
                or platform in platforms):
            raise ValueError("expected distinct OS/architecture platform pairs")
        platforms[platform] = digest(entry["digest"])
    model = workload["model_digest"]
    if model is not None:
        digest(model)
    runtime, cpu, binary, memory = (workload[k] for k in ("runtime", "cpu_path", "binary", "resident_bytes"))
    if (runtime not in ("cpu", "nvidia-required", "nvidia-optional", "vitis-required", "unknown")
            or cpu not in ("a72", "unknown") or binary not in ("compatible", "incompatible", "unknown")
            or memory is not None and (type(memory) is not int or memory < 0)):
        raise ValueError("invalid runtime, CPU path, binary or resident memory declaration")
    checks = []

    def record(name, outcome, reason):
        checks.append(dict(id=name, outcome=outcome, reason=reason, evidence="declared"))

    selected = platforms.get("linux/arm64")
    record("platform", "match" if selected else "mismatch",
           "Linux/arm64 child selected" if selected else "No Linux/arm64 child")
    if runtime == "nvidia-required":
        record("runtime", "mismatch", "Mandatory NVIDIA runtime on AMD Versal")
    elif runtime in ("cpu", "nvidia-optional") and cpu == "a72":
        record("runtime", "match", "Workload declares an independent Cortex-A72 CPU path")
    else:
        record("runtime", "unknown", "Require matched Vitis platform and runtime" if runtime == "vitis-required"
               else "CPU entry point and dependencies unresolved")
    record("binary", {"compatible": "match", "incompatible": "mismatch", "unknown": "unknown"}[binary],
           "Application binary compatibility: " + binary)
    if memory is not None and memory > 8 * 1024**3:
        record("memory", "mismatch", "Resident requirement exceeds installed 8 GiB ECC DDR4")
    else:
        record("memory", "unknown", "Payload memory headroom and reservations unresolved")
    record("board", "unknown", "Board revision, Yocto BSP, container runtime and board execution unresolved")
    outcomes = {c["id"]: c["outcome"] for c in checks}
    decision = "unresolved"
    if "mismatch" in outcomes.values():
        decision = "reject"
    elif outcomes["runtime"] == "match" and outcomes["binary"] == "match":
        decision = "cpu-bench-candidate"
    return dict(format=FORMAT, evaluator_version="1", target=TARGET, configuration=CONFIG,
                source=SOURCE, scope="static-declarations", hardware_verified=False,
                workload=workload, image_digest=selected, model_digest=model, checks=checks, decision=decision)


def read_assessment(document):
    if not isinstance(document, dict) or document.get("format") != FORMAT:
        raise ValueError("unsupported target assessment format")
    expected = assess(document.get("workload"))
    if document.get("hardware_verified") is not False or document != expected:
        raise ValueError("assessment disagrees with the bound workload, target or evaluator")
    return expected
