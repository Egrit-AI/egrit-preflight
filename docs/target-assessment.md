# Offline target assessment

Last updated: 2026-12-03

`egrit-preflight assess` decides, from declarations alone, whether a workload should be rejected for a target, offered
for a CPU bench run, or held until missing evidence arrives. Nothing is pulled or executed, and `hardware_verified` is
`false` in every result. The first target is the KP Labs Serval Nano application processor (#71).

Two versions exist side by side. The CLI picks one from the workload file.

| | Version 1 | Version 2 |
|---|---|---|
| Workload | no `format` key | `"format": "egrit-preflight.target-workload/2"` ([schema](../schema/target-workload-2.schema.json)) |
| Result | `egrit-preflight.target-assessment/1` ([schema](../schema/target-assessment.schema.json)) | `egrit-preflight.target-assessment/2` ([schema](../schema/target-assessment-2.schema.json)) |
| Status | frozen for existing consumers | use for new work |

Version 1 stays exactly as it shipped in #73: its fixtures, outputs and reader are unchanged. Version 1 offers a
`cpu-bench-candidate` even when no memory bound is declared; version 2 does not.

## Running it

```bash
egrit-preflight assess --target kp-labs-serval-nano --workload tests/fixtures/serval-v2/eurosat-cpu.workload.json
egrit-preflight assess --target kp-labs-serval-nano --configuration vendor-reference-2026-12-01 --workload tests/fixtures/serval-v2/versal-ai.workload.json
```

Exit 1 means `reject`. Exit 0 means a result was produced without a mismatch: read `decision` before choosing a
route, because `unresolved` also exits 0. Exit 2 means the input or the configuration was refused, with the reason
on standard error.

## The target reference

The target is read from a sourced reference file,
[`serval-nano-vendor-reference-2026-12-01.json`](../src/egrit_preflight/targets/serval-nano-vendor-reference-2026-12-01.json),
graded `declared`. It keeps three things apart:

- `vendor_facts`: what KP Labs' page states (VE2302, Cortex-A72 at Armv8.0-A, Linux/arm64, 8 GiB installed ECC
  DDR4, custom Yocto Linux), with the page and the date it was read.
- `unknown`: board revision, BSP revision, memory available to a payload, accelerator runtime and overlay, container
  runtime. Each one appears in every result's `unresolved` list until a source states it.
- `proposals`: ESA SWAN's proposed Podman and K3s configuration, marked `is_vendor_fact: false`. It never feeds a
  check.

A configuration other than a known one is refused, not assessed against the nearest match. A new board or BSP
revision is a new reference file with its own configuration identifier.

## The version 2 workload

| Field | Meaning |
|---|---|
| `manifests` | The platform descriptors from the image's immutable OCI index: `platform` (`os/arch[/variant]`) and `digest`. The `linux/arm64` (or `linux/arm64/v8`) child is selected; two such children are refused as ambiguous. An attestation sibling (platform `unknown/unknown`) is never selected. |
| `index_digest` | Optional. The digest of the root OCI index the `manifests` came from, or `null`. Provenance only: it is never used as the image digest, and an index digest equal to any child's digest is refused, since a child is not its own index. |
| `model_digest` | The model's digest, or `null` when there is none to bind. |
| `accelerators` | Each runtime the package can use, with `mandatory` true or false. A mandatory `nvidia` runtime is a mismatch; a mandatory `vitis` or `other` runtime stays unresolved; optional runtimes are set aside and the CPU path is assessed on its own. |
| `cpu_path` | `null` if there is no CPU fallback, or its `isa` (`armv8.0-a`, `beyond-armv8.0-a`, `unknown`), whether its `dependencies` are `resolved`, and the evidence. |
| `binary` | Application binary compatibility: `compatible`, `incompatible` or `unknown`, and the evidence. An arm64 platform label alone does not make a binary compatible. |
| `memory` | `resident_bytes` (or `null`) and the evidence. |

Evidence is `{"kind": "declared"}`, or `{"kind": "executed", "location": "host" | "emulated", "host_arch": "..."}`
for a run on a developer machine or under emulation. The location is carried into the check unchanged, so a reader can
see that an emulated run on `x86_64` is not a run on the target. QEMU's default CPU model can execute instructions a
Cortex-A72 cannot, so emulated evidence supports a bench candidate and does not replace the bench. Board evidence is
refused: this is a static assessment.

## Decisions

| Decision | When |
|---|---|
| `reject` | Any check is a mismatch: no arm64 child, a mandatory NVIDIA runtime, a CPU path that needs more than Armv8.0-A, an incompatible binary, or a resident bound above installed memory. |
| `cpu-bench-candidate` | Platform, accelerator, CPU path, binary and memory all match. The board check is always unknown; the bench run is what resolves it. |
| `unresolved` | Anything else, including a missing memory bound, unresolved CPU dependencies, a mandatory Vitis runtime not matched to the unit, or an optional accelerator with no CPU path. |

Every result binds the target (`id`, `configuration`, `source`, `retrieved`, `reference_sha256`, the SHA-256 of the reference as canonical JSON with sorted keys), the selected image
digest (always the selected runnable child), the model digest and `evaluator_version`, and lists `unresolved`
requirements. When the workload carries `index_digest`, the result also carries it as a top-level `index_digest`, so the
root index stays beside the child that was assessed; a workload without the key produces exactly the document it did
before. A bench candidate still lists
the board and reference unknowns. A reader can check a result offline with
`egrit_preflight.assessment_v2.read_assessment`, which re-runs the evaluator on the bound workload and refuses any
difference.

## Reproducing the three decisions without a board

The fixtures in [`tests/fixtures/serval-v2/`](../tests/fixtures/serval-v2) are synthetic, digest-bound inputs and
their outputs; `python3 -m tests.make_serval_fixtures` (with `PYTHONPATH=src`) regenerates them.

| Workload | Decision | Exit |
|---|---|---|
| `eurosat-cpu` | `cpu-bench-candidate` | 0 |
| `eurosat-cpu-no-memory-bound` | `unresolved` | 0 |
| `jetson-only` | `reject` | 1 |
| `versal-ai` | `unresolved` | 0 |
| `eurosat-cpu-index-attestation` | `cpu-bench-candidate` | 0 |
