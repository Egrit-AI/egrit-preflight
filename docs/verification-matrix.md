# Verification matrix

Generated from [verification-matrix.json](verification-matrix.json). Historical evidence, not qualification of the latest release. `execution-only` means the command ran, not that every check passed. UNKNOWN is never a pass. Dates and versions belong to the evidence, not the current CLI. See [full verification narrative](verification.md).

| Command | Environment | Hardware | Version | Date | Provenance | Result | Evidence |
|---|---|---|---|---|---|---|---|
| smoke | Linux CI | x86_64/QEMU | 0.1.0 | 2026-10-30 | observed | PASS | [source](https://github.com/Egrit-AI/egrit-preflight/actions/runs/41140016572) |
| smoke | Linux CI | native ARM64 | 0.1.0 | 2026-10-30 | observed | PASS | [source](https://github.com/Egrit-AI/egrit-preflight/actions/runs/41140016572) |
| doctor | Docker Desktop macOS | Apple Silicon | 0.1.0 | 2026-10-31 | contributor-reported | PASS | [source](https://github.com/Egrit-AI/egrit-preflight/issues/5#issuecomment-6546163700) |
| smoke | Docker Desktop macOS | Apple Silicon | 0.1.0 | 2026-10-31 | contributor-reported | PASS | [source](https://github.com/Egrit-AI/egrit-preflight/issues/5#issuecomment-6546163700) |
| doctor/smoke | Docker Desktop macOS | Intel | unknown | — | not-run | UNKNOWN | [source](https://github.com/Egrit-AI/egrit-preflight/issues/5) |
| device --inventory | hosted container | Orin Nano | 0.4.0 | 2026-12-04 | observed | execution-only | [source](verification.md#run-on-a-hosted-jetson-orin-nano-developer-kit-2026-12-04) |
| device --observe | hosted container | Orin Nano | 0.4.0 | 2026-12-04 | observed | refused | [source](verification.md#run-on-a-hosted-jetson-orin-nano-developer-kit-2026-12-04) |
| device --observe | host shell | Jetson | unknown | — | not-run | UNKNOWN | [source](https://github.com/Egrit-AI/egrit-preflight/issues/3) |
| gpu-probe | host shell | Jetson | unknown | — | not-run | UNKNOWN | [source](https://github.com/Egrit-AI/egrit-preflight/issues/49) |
| engine | hosted container | Orin Nano | 0.3.0 | 2026-12-04 | observed | UNKNOWN | [source](verification.md#run-on-a-hosted-jetson-orin-nano-developer-kit-2026-12-04) |
| engine --record | host shell | Jetson | unknown | — | not-run | UNKNOWN | [source](verification.md#not-verified) |
| runc-gpu | Linux rehearsal | x86_64 | unknown | 2026-12-05 | rehearsed | driver absent | [source](verification.md#not-verified) |
| release board kit | host shell | Jetson | unknown | — | not-run | UNKNOWN | [source](verification.md#not-verified) |
| device telemetry | host shell | Jetson | unknown | — | not-run | UNKNOWN | [source](verification.md#not-verified) |
| image | hosted container | Orin Nano | unknown | 2026-12-04 | observed | registry-read-only | [source](verification.md#run-on-a-hosted-jetson-orin-nano-developer-kit-2026-12-04) |
