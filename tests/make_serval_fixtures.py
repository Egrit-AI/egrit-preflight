"""Regenerate tests/fixtures/serval-v2/: python3 -m tests.make_serval_fixtures (with PYTHONPATH=src).

The digests are those of the version 1 fixtures: synthetic declarations, not published images. No package runs.
"""
import json
from pathlib import Path

from egrit_preflight.assessment_v2 import WORKLOAD_FORMAT, assess

OUT = Path(__file__).resolve().parent / "fixtures" / "serval-v2"
AMD64 = {"platform": "linux/amd64", "digest": "sha256:fc45775bdc3249dcb1322a5d1b902a438e246bfd94051575a85aaabcd396a187"}
ARM64 = {"platform": "linux/arm64", "digest": "sha256:e96a2a9c3081a0019a4fbfc4f514f143575888fdbf0381c2d9eecef8c3cbeff0"}
ATTESTATION = {"platform": "unknown/unknown", "digest": "sha256:" + "a7" * 32}
INDEX = "sha256:" + "1d" * 32
MODEL = "sha256:2a479d325ac32e665bda290e46c20c3d60824fc30aca8249779d4a5c11eaeada"
DECLARED = {"kind": "declared"}
EMULATED = {"kind": "executed", "location": "emulated", "host_arch": "x86_64"}


def workload(**changes):
    base = dict(format=WORKLOAD_FORMAT, manifests=[AMD64, ARM64], model_digest=MODEL, accelerators=[],
                cpu_path=dict(isa="armv8.0-a", dependencies="resolved", evidence=EMULATED),
                binary=dict(result="compatible", evidence=EMULATED),
                memory=dict(resident_bytes=1536 * 1024**2, evidence=DECLARED))
    base.update(changes)
    return base


# name: (workload, expected decision)
CASES = {
    "eurosat-cpu": (workload(), "cpu-bench-candidate"),
    "eurosat-cpu-no-memory-bound": (workload(memory=dict(resident_bytes=None, evidence=DECLARED)), "unresolved"),
    "jetson-only": (workload(accelerators=[{"runtime": "nvidia", "mandatory": True}], cpu_path=None,
                             binary=dict(result="unknown", evidence=DECLARED)), "reject"),
    "versal-ai": (workload(accelerators=[{"runtime": "vitis", "mandatory": True}],
                           binary=dict(result="unknown", evidence=DECLARED)), "unresolved"),
    "eurosat-cpu-index-attestation": (workload(manifests=[ARM64, ATTESTATION], index_digest=INDEX),
                                      "cpu-bench-candidate"),
}


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    for old in OUT.glob("*.json"):
        old.unlink()
    for name, (load, decision) in CASES.items():
        result = assess(load)
        if result["decision"] != decision:
            raise SystemExit(f"{name}: expected {decision}, got {result['decision']}")
        for suffix, doc in (("workload", load), ("assessment", result)):
            (OUT / f"{name}.{suffix}.json").write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
