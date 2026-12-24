# Nemotron 3.5 Decision runtime qualification

**Recommendation for [#205](https://github.com/Egrit-AI/egrit-preflight/issues/205), 16 December 2026.** Hold Jetson adoption until the exact model, runtime and named target have an offline inference receipt. The existing Preflight inventory supplies host facts. The decision-service owner supplies inference evidence under [Egrit #3662](https://github.com/denissutherland52/Egrit/issues/3662) and [M8S #622](https://github.com/denissutherland52/M8S/issues/622).

## Inputs and evidence

The [upstream download manifest](https://github.com/ai-dynamo/dynamo/blob/377260f73ecfaff65f242aac425faeebc2feae98/recipes/nemotron-3.5-decision/model-cache/model-download.yaml) pins the NVFP4 checkpoint to `ef1a265d1bb1cf78685ef48cf249a9e3e0b28535` and BF16 to `23d5cfcfa6df559b92b1d4be81c7d980055f829e`. The [deployment manifests](https://github.com/ai-dynamo/dynamo/tree/377260f73ecfaff65f242aac425faeebc2feae98/recipes/nemotron-3.5-decision/vllm) select `nvcr.io/nvidia/ai-dynamo/vllm-runtime:1.7.1-nemotron-3.5-decision-8b-post.1` by tag. Sources checked on 16 December 2026.

Both pinned releases include `LICENSE` and `NOTICE`. The [NVFP4 release commit](https://huggingface.co/nvidia/NVIDIA-Nemotron-3.5-Decision-8B-NVFP4/commit/ef1a265d1bb1cf78685ef48cf249a9e3e0b28535) and [BF16 release commit](https://huggingface.co/nvidia/NVIDIA-Nemotron-3.5-Decision-8B-BF16/commit/23d5cfcfa6df559b92b1d4be81c7d980055f829e) identify the files for each checkpoint. Both licences identify OpenMDW-1.1. Both notices attribute Nemotron-Labs-Diffusion-8B and Ministral-3-8B-Instruct-2512-BF16, and the NVFP4 notice also identifies the BF16 checkpoint it derives from.

Before execution, retain the selected revision’s `LICENSE` and `NOTICE` alongside the cached model, record their SHA-256 digests and the model file hashes, and record the selected platform manifest digest. The offline bundle and target execution receipt are still outstanding.

| Target | Evidence available | Decision for this model |
|---|---|---|
| GB300 arm64, RTX PRO 6000 Blackwell Server Edition amd64, H100 amd64 | The [Dynamo recipe](https://docs.nvidia.com/dynamo/dev/recipes/nemotron-3-5-decision) declares NVFP4 for the first two and BF16 for H100. | Vendor-declared combinations. Local execution unverified. |
| RTX PRO 4500 x86 proxy | [Run 3](https://github.com/denissutherland52/Egrit/issues/3692#issuecomment-7752377918) observed TensorRT vision inference on this GPU. On 23 December 2026 one hosted run observed the NVFP4 checkpoint serving both wiring cases offline ([below](#hosted-proxy-run-23-december-2026)). | Observed once on a hosted x86_64 proxy, for wiring only. Not a Thor or Orin result, and no accuracy claim. |
| AGX Thor with stock JetPack 7.2 | The [target record](../examples/target-agx-thor-jetpack-7.2.json) declares aarch64, L4T 39.2, CUDA 13.2.1 and TensorRT 10.16.2. | Runtime, available unified memory and offline inference unverified. |
| AGX Thor with Azure Local 2610 | Its [separate target record](../examples/target-azure-local-2610-agx-thor.json) declares JetPack 7.2 and leaves L4T, CUDA and TensorRT unknown. It records a temporary-disconnection limit. | Inventory the installed image separately. An offline workload smoke cannot establish fully disconnected platform support. |
| Orin Nano 8 GB | The [JetPack 6.2.3 declaration](../examples/targets/jetpack-6.2.3.json) gives L4T 36.5.2 and CUDA 12.6.10. | No matching recipe target. Available memory after runtime overhead and BF16 feasibility are unknown. |

## Bounded offline smoke for an approved target

1. Capture the target ID, image identity, Preflight version and `device --inventory` output. Record the exact GPU, driver, available memory and runtime. Stop as blocked if the selected engine, local cache, image digest or licence record is missing.
2. Start the pinned service from local assets in an independently egress-denied environment. Record isolation evidence, startup result and peak memory. A download attempt ends the smoke. Keep cold startup timing separate.
3. Use the shared decision-service protocol and frozen synthetic cases from the evaluation owner. For a minimal wiring check, use a state saying that two files matched and one differed. Ask whether all matched (expected false) and which count differed (choices zero, one, two; expected one). Save the exact encoded requests, expected labels and SHA-256 digests before the first call.
4. Use one local service endpoint, one precision and one mode per run. Allow one warm-up per case and ten timed repetitions per case, with a 30-second timeout per request. Preserve response hashes, selected answers, errors and timeouts. Report successful sample counts, p50 and nearest-rank p95 per case, plus peak memory. Two synthetic cases exercise wiring and repeatability; calibration and accuracy need the held-out evaluation.
5. Return the target identity, pins and receipt hashes to #205. Label a hosted proxy run as hosted and attach physical evidence only to the named board actually observed. Keep inference output advisory. Existing deterministic release checks retain authority.

## Hosted proxy run, 23 December 2026

One run of the smoke above on a hosted x86_64 machine, approved by the operator. It is a hosted proxy result. It is not a Jetson or Thor result, `hardware_verified` stays false, and the Jetson recommendation at the top is unchanged.

| Fact | Observed |
|---|---|
| Machine | AWS `g7.2xlarge` through NVIDIA Brev, x86_64. `nvidia-smi` reported one NVIDIA RTX PRO 4500 Blackwell Server Edition, 32,623 MiB, driver 595.112.13. |
| Preflight | 0.7.0 from source at `7d863d0`; `device --inventory` captured on the host. |
| Image | `vllm/vllm-openai:nemotron-3.5-decision-8b`, pulled as `sha256:5a518e6015c5a32d379bb63d1c6ec8786ff9f540199c9da49ef7660ec0ffc2cc`, the single-container route on the [model card](https://huggingface.co/nvidia/NVIDIA-Nemotron-3.5-Decision-8B-NVFP4) (read 23 December 2026). The engine reports vLLM `0.35.0rc1.dev724+g910d7541d`. This is not the Dynamo runtime image the recipe selects. |
| Checkpoint | NVFP4 at `ef1a265d1bb1cf78685ef48cf249a9e3e0b28535`, downloaded without a token. 16 files hashed. `model.safetensors` `a2da22b9a29275b583ada99ddbf7022c9d8c142c37a917c53ad1d7fb4db2c443`, `LICENSE` `2ab44b68365473c112f5092211a38f231cb23e50de68b75a13369adbd76a74df`, `NOTICE` `26947ba8f9a8b3c1195d8e29b90f5d62e19634c6b7441e9d0fe094257469842d`. |
| Isolation | The service container ran with Docker network mode `none`. From inside it, `lo` was the only interface and an outbound connection was refused. |
| Precision in use | The server log selects `FlashInferCutlassNvFp4LinearKernel` for 84 linear layers and leaves the embedding and head in BF16. |
| Start | Ready 360 seconds after `docker run`, from local files only. The log gives 6.71 GiB and 40 seconds for loading the model; most of the rest is kernel tuning. |
| GPU memory | Peak 25,151 MiB as `nvidia-smi` reports it. vLLM reserves a share of the card when it starts, so this is not what the model needs. |
| Cases | Cases file SHA-256 `f50c76077b6e8e4f2704a24ac8aff0e0d59063319331373a2c505873d3c4c4af`, hashed before the first call. `POST /v1/systemone`, one warm-up and ten timed calls each, 30-second timeout. |
| All matched? (expected false) | 10 of 10 answered, all false. First response: probability of yes 0.0007. p50 16.9 ms, nearest-rank p95 20.0 ms. |
| Which count differed? (expected one) | 10 of 10 answered, all `one`. First response: probability 0.9993. p50 16.9 ms, nearest-rank p95 17.2 ms. |
| Spend | 1,007 seconds from create to delete at USD 3.024 an hour: an estimated USD 0.85 against a USD 6 ceiling. The instance was absent from a successful listing at 18:11:49 UTC. |

What this does not show:

- **Accuracy.** Two synthetic cases show wiring and repeatability. Calibration and accuracy need the held-out evaluation.
- **Anything about a Jetson.** NVFP4 ran on an x86_64 Blackwell card. Thor and Orin remain as the table above says.
- **The Dynamo recipe.** The run used the model card's vLLM image and flags, not the recipe's frontend and worker.
- **Reproducibility of timing.** One run, one short state, one request at a time. The first call of all took 0.82 seconds.
- **A pinned image.** The image was pulled by tag and its digest recorded; a rerun should pull by that digest.

The evidence archive and its hashes are kept in the private lab repository, under run `51395867530`.
