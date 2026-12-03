# Serval Nano offline assessment

Run from the checkout with PYTHONPATH=src:
`python -m egrit_preflight assess --target kp-labs-serval-nano --workload tests/fixtures/serval-v2/eurosat-cpu.workload.json`

Use version 2 ([docs/target-assessment.md](../../docs/target-assessment.md)) for new work. The inputs and outputs in
`tests/fixtures/serval-v2/` reproduce the three decisions without a board: `eurosat-cpu` is a CPU bench candidate,
`jetson-only` is rejected for its mandatory NVIDIA runtime, `versal-ai` stays unresolved until a Vitis runtime and
overlay are matched to the unit, and `eurosat-cpu-no-memory-bound` stays unresolved until a memory bound is declared. `eurosat-cpu-index-attestation` carries the root
OCI index digest as provenance beside a runnable `linux/arm64` child and an attestation sibling, which is never selected.
The version 1 fixtures in `tests/fixtures/serval/` are kept unchanged for existing consumers.

These synthetic platform manifests and model digests illustrate declarations. No package was executed. Attach the assessment JSON to a Plan. A zero process exit means a report was produced without a mismatch; read its decision before choosing a bench route. To use your workload, supply the selected platform descriptors from its immutable OCI index and evidence-backed execution requirements for the arm64 child. The CPU path covers the entry point, model and its mandatory dependencies. Unsupported binary features count as incompatible. Unknown facts stay unknown.

The [vendor specification](https://www.kplabs.space/solutions/hardware/serval) (retrieved 2026-12-01) identifies the VE2302, Cortex-A72, 8 GiB ECC DDR4 and custom Yocto Linux. Configuration vendor-reference-2026-12-01 describes the application processor and is kept as a sourced file, `src/egrit_preflight/targets/serval-nano-vendor-reference-2026-12-01.json`. ESA SWAN proposes Podman and K3s for its mission concept; that proposal does not identify the installed runtime on a Serval unit and is recorded there as a proposal, not a vendor fact.
