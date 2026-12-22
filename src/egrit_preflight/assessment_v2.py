"""Offline target assessment, version 2. Inputs are declarations; no package is executed.

Version 1 (`assessment.py`) stays as it is for its existing consumers. Version 2 reads the target from a sourced
reference file, takes mandatory and optional accelerator runtimes separately, keeps the execution location of any
host or emulated CPU evidence, and lists every unresolved requirement. A static assessment never sets
`hardware_verified`, and evidence from the board itself is out of its scope.
"""
import hashlib
import json
import re
from importlib.resources import files

FORMAT = "egrit-preflight.target-assessment/2"
WORKLOAD_FORMAT = "egrit-preflight.target-workload/2"
REFERENCE_FORMAT = "egrit-preflight.target-reference/1"
EVALUATOR_VERSION = "2"
TARGETS = files("egrit_preflight").joinpath("targets")
REFERENCES = {
    ("kp-labs-serval-nano", "vendor-reference-2026-12-01"): "serval-nano-vendor-reference-2026-12-01.json",
}
for product in ("edgx-sterna", "edgx-morus"):
    REFERENCES[product, "vendor-reference-2026-12-02"] = f"{product}-vendor-reference-2026-12-02.json"
DEFAULT_CONFIGURATION = {target: config for target, config in REFERENCES}
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
PLATFORM = re.compile(r"[a-z0-9_-]+/[a-z0-9_-]+(/[a-z0-9_-]+)?")
ARM64_CHILDREN = ("linux/arm64", "linux/arm64/v8")
LOCATIONS = ("host", "emulated")
ISAS = ("armv8.0-a", "beyond-armv8.0-a", "unknown")
DEPENDENCIES = ("resolved", "unresolved", "unknown")
BINARY = ("compatible", "incompatible", "unknown")
RUNTIMES = ("nvidia", "vitis", "other")
CHECKS = ("platform", "accelerator", "cpu_path", "binary", "memory", "board")


def _digest(value, what):
    if not isinstance(value, str) or not DIGEST.fullmatch(value):
        raise ValueError(f"{what}: expected a sha256 digest")
    return value


def _exact(value, fields, what):
    if not isinstance(value, dict) or set(value) != set(fields):
        raise ValueError(f"{what}: expected exactly {', '.join(sorted(fields))}")
    return value


def load_reference(target, configuration=None):
    """Return the reference for a target and configuration, with the SHA-256 of its canonical JSON."""
    if not isinstance(target, str) or target not in DEFAULT_CONFIGURATION:
        raise ValueError(f"unknown target {target!r}")
    if configuration is None:
        configuration = DEFAULT_CONFIGURATION[target]
    elif not isinstance(configuration, str) or not configuration:
        raise ValueError("target configuration must be non-empty text")
    name = REFERENCES.get((target, configuration))
    if name is None:
        raise ValueError(f"unknown configuration {configuration!r} for target {target!r}; "
                         f"known: {', '.join(c for t, c in REFERENCES if t == target)}")
    raw = TARGETS.joinpath(name).read_bytes()
    reference = json.loads(raw)
    if (reference.get("format") != REFERENCE_FORMAT or reference.get("target") != target
            or reference.get("configuration") != configuration or reference.get("grade") != "declared"):
        raise ValueError("target reference does not match its target, configuration or format")
    canonical = json.dumps(reference, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return reference, "sha256:" + hashlib.sha256(canonical).hexdigest()


def _evidence(value, what):
    """`{"kind": "declared"}` or `{"kind": "executed", "location": "host"|"emulated", "host_arch": str}`."""
    if not isinstance(value, dict) or value.get("kind") not in ("declared", "executed"):
        raise ValueError(f"{what}.evidence: kind must be declared or executed")
    if value["kind"] == "declared":
        _exact(value, {"kind"}, f"{what}.evidence")
        return {"kind": "declared"}
    _exact(value, {"kind", "location", "host_arch"}, f"{what}.evidence")
    if value["location"] == "board":
        raise ValueError(f"{what}.evidence: board execution is out of scope for a static assessment")
    if value["location"] not in LOCATIONS:
        raise ValueError(f"{what}.evidence: location must be host or emulated")
    if not isinstance(value["host_arch"], str) or not re.fullmatch(r"[a-z0-9_]{1,32}", value["host_arch"]):
        raise ValueError(f"{what}.evidence: host_arch must name the machine that ran it")
    return dict(value)


def validate_workload(workload):
    """Raise ValueError unless `workload` is a valid target-workload/2 record. Public: pipeline relies on it (#157)."""
    fields = {"format", "manifests", "model_digest", "accelerators", "cpu_path", "binary", "memory"}
    if isinstance(workload, dict) and "index_digest" in workload:
        fields.add("index_digest")
    _exact(workload, fields, "workload")
    if workload["format"] != WORKLOAD_FORMAT:
        raise ValueError(f"workload: format must be {WORKLOAD_FORMAT}")
    manifests = workload["manifests"]
    if not isinstance(manifests, list) or not 1 <= len(manifests) <= 64:
        raise ValueError("workload.manifests: provide 1 to 64 platform manifests from one OCI index")
    seen = set()
    for entry in manifests:
        _exact(entry, {"platform", "digest"}, "workload.manifests[]")
        if not isinstance(entry["platform"], str) or not PLATFORM.fullmatch(entry["platform"]):
            raise ValueError("workload.manifests[]: platform must be os/architecture[/variant]")
        if entry["platform"] in seen:
            raise ValueError("workload.manifests[]: platforms must be distinct")
        seen.add(entry["platform"])
        _digest(entry["digest"], "workload.manifests[].digest")
    index = workload.get("index_digest")
    if index is not None:
        _digest(index, "workload.index_digest")
        if any(entry["digest"] == index for entry in manifests):
            raise ValueError("workload.index_digest: equals a child manifest digest; give the digest of the OCI "
                             "index itself, not of a platform child")
    if workload["model_digest"] is not None:
        _digest(workload["model_digest"], "workload.model_digest")
    accelerators = workload["accelerators"]
    if not isinstance(accelerators, list) or len(accelerators) > 16:
        raise ValueError("workload.accelerators: a list of at most 16 runtimes")
    for entry in accelerators:
        _exact(entry, {"runtime", "mandatory"}, "workload.accelerators[]")
        if entry["runtime"] not in RUNTIMES or type(entry["mandatory"]) is not bool:
            raise ValueError("workload.accelerators[]: runtime nvidia, vitis or other; mandatory true or false")
    cpu = workload["cpu_path"]
    if cpu is not None:
        _exact(cpu, {"isa", "dependencies", "evidence"}, "workload.cpu_path")
        if cpu["isa"] not in ISAS or cpu["dependencies"] not in DEPENDENCIES:
            raise ValueError("workload.cpu_path: invalid isa or dependencies")
        _evidence(cpu["evidence"], "workload.cpu_path")
    binary = _exact(workload["binary"], {"result", "evidence"}, "workload.binary")
    if binary["result"] not in BINARY:
        raise ValueError("workload.binary.result: compatible, incompatible or unknown")
    _evidence(binary["evidence"], "workload.binary")
    memory = _exact(workload["memory"], {"resident_bytes", "evidence"}, "workload.memory")
    value = memory["resident_bytes"]
    if value is not None and (type(value) is not int or value < 0):
        raise ValueError("workload.memory.resident_bytes: a non-negative integer or null")
    _evidence(memory["evidence"], "workload.memory")



# The former private name, kept for compatibility.
_workload = validate_workload

def _select(manifests):
    # Only a runnable linux/arm64 child is ever selected; an attestation sibling (unknown/unknown) never is.
    children = [m for m in manifests if m["platform"] in ARM64_CHILDREN]
    if len(children) > 1:
        raise ValueError("workload.manifests: more than one linux/arm64 child; supply the one the target pulls")
    return children[0] if children else None


def assess(workload, target="kp-labs-serval-nano", configuration=None):
    validate_workload(workload)
    reference, reference_sha256 = load_reference(target, configuration)
    facts = reference["vendor_facts"]
    declared = {"kind": "declared"}
    checks = []

    def record(name, outcome, reason, evidence=declared):
        checks.append(dict(id=name, outcome=outcome, reason=reason, evidence=dict(evidence)))

    child = _select(workload["manifests"])
    if child:
        record("platform", "match", f"{child['platform']} child selected from the index")
    else:
        found = ", ".join(m["platform"] for m in workload["manifests"])
        record("platform", "mismatch", f"No linux/arm64 child in the index ({found})")

    mandatory = [a["runtime"] for a in workload["accelerators"] if a["mandatory"]]
    optional = [a["runtime"] for a in workload["accelerators"] if not a["mandatory"]]
    if mandatory and target.startswith("edgx-"):
        record("accelerator", "unknown", f"{facts['soc']}: confirm the installed runtime for "
               + ", ".join(mandatory) + " and its container integration")
    elif "nvidia" in mandatory:
        record("accelerator", "mismatch", f"Mandatory NVIDIA runtime; {facts['soc']} has no NVIDIA GPU")
    elif "vitis" in mandatory:
        record("accelerator", "unknown", "Mandatory Vitis runtime and overlay not matched to the unit")
    elif mandatory:
        record("accelerator", "unknown", "Mandatory accelerator runtime not identified on the unit")
    else:
        reason = "No mandatory accelerator runtime"
        if optional:
            reason += f"; optional {', '.join(sorted(set(optional)))} assessed through the CPU path"
        record("accelerator", "match", reason)

    cpu = workload["cpu_path"]
    if cpu is None:
        record("cpu_path", "unknown", "No CPU fallback declared")
    elif target.startswith("edgx-"):
        record("cpu_path", "unknown", "Confirm workload instruction set and dependencies on the vendor BSP",
               cpu["evidence"])
    elif cpu["isa"] == "beyond-armv8.0-a":
        record("cpu_path", "mismatch", f"CPU path needs instructions beyond {facts['application_processor']} "
               f"({facts['isa']})", cpu["evidence"])
    elif cpu["isa"] == "unknown" or cpu["dependencies"] != "resolved":
        record("cpu_path", "unknown", f"CPU path ISA {cpu['isa']}, dependencies {cpu['dependencies']}",
               cpu["evidence"])
    else:
        record("cpu_path", "match", f"CPU path targets {facts['isa']} with resolved dependencies", cpu["evidence"])

    binary = workload["binary"]
    record("binary", {"compatible": "match", "incompatible": "mismatch", "unknown": "unknown"}[binary["result"]],
           "Application binary compatibility: " + binary["result"], binary["evidence"])

    memory = workload["memory"]
    resident, installed = memory["resident_bytes"], facts.get("installed_memory_bytes")
    if resident is None:
        record("memory", "unknown", "No resident memory bound declared", memory["evidence"])
    elif installed is None:
        record("memory", "unknown", f"Confirm usable payload memory for {resident} resident bytes", memory["evidence"])
    elif resident > installed:
        record("memory", "mismatch", f"Resident {resident} bytes exceeds installed {installed} bytes "
               f"{facts['installed_memory_type']}", memory["evidence"])
    else:
        record("memory", "match", f"Resident {resident} bytes within installed {installed} bytes; "
               "payload headroom still unresolved", memory["evidence"])

    if target.startswith("edgx-"):
        record("board", "unknown", f"{facts['soc']}. Confirm board revision, installed BSP and container runtime.")
    else:
        record("board", "unknown", "Board revision, Yocto BSP, container runtime and execution on the unit unresolved")

    outcomes = {c["id"]: c["outcome"] for c in checks}
    if "mismatch" in outcomes.values():
        decision = "reject"
    elif all(outcomes[k] == "match" for k in CHECKS if k != "board"):
        decision = "cpu-bench-candidate"
    else:
        decision = "unresolved"
    unresolved = [dict(id="check." + c["id"], reason=c["reason"]) for c in checks if c["outcome"] == "unknown"]
    unresolved += [dict(id="target." + k, reason=v) for k, v in sorted(reference["unknown"].items())]
    document = dict(
        format=FORMAT, evaluator_version=EVALUATOR_VERSION, scope="static-declarations", hardware_verified=False,
        target=dict(id=target, configuration=reference["configuration"], source=reference["source"]["url"],
                    retrieved=reference["source"]["retrieved"], reference_sha256=reference_sha256),
        workload=workload)
    if "index_digest" in workload:
        # Provenance only: the root OCI index the children came from. The image is always the selected child.
        document["index_digest"] = workload["index_digest"]
    document.update(image_digest=child["digest"] if child else None, model_digest=workload["model_digest"],
                    checks=checks, unresolved=unresolved, decision=decision)
    return document


def read_assessment(document):
    """Accept a version 2 assessment only if re-running the evaluator on its workload reproduces it exactly."""
    if not isinstance(document, dict) or document.get("format") != FORMAT:
        raise ValueError("unsupported target assessment format")
    target = document.get("target")
    if not isinstance(target, dict):
        raise ValueError("assessment has no target binding")
    identity, configuration = target.get("id"), target.get("configuration")
    if not isinstance(identity, str) or not identity or not isinstance(configuration, str) or not configuration:
        raise ValueError("assessment target binding must name a target and configuration")
    expected = assess(document.get("workload"), identity, configuration)
    if document.get("hardware_verified") is not False or document != expected:
        raise ValueError("assessment disagrees with the bound workload, target, reference or evaluator")
    return expected
