# NIM compatibility is model, profile and target specific

Last updated: 2026-12-08

Issue #165 is a static Preflight boundary for an optional NVIDIA NIM service. It does not run a
container or prove hardware support. The NIM assessor accepts one digest-pinned candidate
declaration and one target declaration. It rejects an explicit mismatch, keeps absent evidence
unknown and returns static-candidate only when every declared check matches. Every result remains
declared evidence with hardware_verified false.

Architecture, profile and GPU identity tokens are exact, printable non-blank strings of at
most 300 characters, without leading or trailing whitespace. Internal spaces in profile
and GPU names remain significant. Malformed declarations are validation errors, not an
identity match or hardware evidence.

For new candidate declarations, prefer an ISO calendar date (`YYYY-MM-DD`) in `retrieved`.
This is a producer convention, not a validation rule. The assessor checks `retrieved` only
as bounded non-blank text; it does not parse the date, check freshness or authenticate the
declared source metadata.

## Current target evidence

| Target | NIM LLM/VLM 2.1.7 evidence | Static result |
|---|---|---|
| Orin Nano 8 GB, JetPack 6.2/6.2.3 | The current NIM profile matrix does not name Orin. The general NIM prerequisites require CUDA 12.9 or later and driver 580 or later. Preflight's declared Orin records carry CUDA 12.6/12.6.10. | No exact profile. Unresolved, and the declared CUDA version is below the general minimum. Continue the direct TensorRT baseline. |
| AGX Thor, JetPack 7.2 | The current profile matrix does not name Thor. The declared target carries CUDA 13.2.1, but an exact model profile, driver and memory requirement must still match. | Unresolved until a model-specific published profile names the target. |
| Azure GPU control | Support is per exact GPU and model profile. Azure or ARM64 alone is not a compatibility statement. | Select an exact GPU SKU, image digest, model and profile before assessment. |

NVIDIA's 2.1.7 prerequisites list AMD64 and ARM64 CPUs, but separately require a supported NVIDIA
GPU. An ARM64 image therefore does not establish Jetson support. The support matrix is the source for
the exact model/profile/GPU combination.

## Disconnected prerequisites

NVIDIA documents a two-phase air-gap flow. Prepare the cache or model store while connected, then
transfer it and start the same image and model without NGC_API_KEY or HF_TOKEN. The cache must
contain its matching runtime manifest and every referenced model asset. A missing cache, manifest or
asset is a mismatch. Unestablished completeness stays unknown. Access to a gated image or model is a
separate prerequisite and does not prove runtime compatibility.

The assessor deliberately takes these facts as declarations. Elevator #425 owns digest-pinned service
launch, health and inference, offline restart, rollback and the direct TensorRT comparison. Physical
Orin evidence stays under Egrit #3044 and Elevator #48.

## Sources

- [NVIDIA NIM for LLM and VLM 2.1.7 prerequisites](https://docs.nvidia.com/nim/large-language-models/2.1.7/get-started/prerequisites), retrieved 2026-12-08.
- [NVIDIA NIM for LLM and VLM 2.1.7 support matrix](https://docs.nvidia.com/nim/large-language-models/2.1.7/reference/support-matrix), retrieved 2026-12-08.
- [NVIDIA NIM for LLM and VLM 2.1.7 air-gap deployment](https://docs.nvidia.com/nim/large-language-models/2.1.7/deployment/air-gap-deployment), retrieved 2026-12-08.
- [Jetson AI Lab TensorRT Edge-LLM](https://www.jetson-ai-lab.com/tutorials/tensorrt-edge-llm/), retrieved 2026-12-08. This supports the direct TensorRT fallback and is not NIM qualification.
