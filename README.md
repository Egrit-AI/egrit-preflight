# Egrit-Preflight

Free, open-source ARM64 container preflight checks for NVIDIA Jetson and edge AI development.

**Version 0.4.0.** `device --inventory` now opens with a plain summary of what the environment it runs in lets you
do (container, admin rights, capabilities, Python package installs, containers, direct GPU access, clock and shared
memory), read only and with nothing installed. The
[release notes](https://github.com/Egrit-AI/egrit-preflight/blob/main/docs/releases/v0.4.0.md) name the qualified wheel.

The CLI works and is tested, including real linux/arm64 container runs in CI. **It has now run on Jetson hardware**:
on 2026-12-04, the published 0.3.0 and 0.4.0 wheels ran on a hosted Jetson Orin Nano developer kit (Jetson Linux
36.4.7). The unit tests passed there, and `device`, `target`, `pack`, `image`, `engine`, `assess` and `--version` did
their work: `image` read NVIDIA's registry from the board, and `engine` compared two TensorRT engines built on it. That is one board, one session, inside the host's container,
with results copied by hand. It is not yet a verified Jetson: Preflight ran no container on the device, no GPU probe ran,
and no observed device record was written. The full record is in
[what has been verified](https://github.com/Egrit-AI/egrit-preflight/blob/main/docs/verification.md#run-on-a-hosted-jetson-orin-nano-developer-kit-2026-12-04);
see also [what it cannot verify](https://github.com/Egrit-AI/egrit-preflight/blob/b8b38552be16019426ba95b1f831fe1ad73995ea/docs/limitations.md). Its security review was done by an AI reviewer, not a person; a human
review is welcome.

Egrit-Preflight tells you, on an ordinary Linux or macOS computer, whether you can run `linux/arm64` containers,
what an image declares about its architecture and Jetson dependencies, and whether a small CPU-only ARM64 smoke
test runs. It orchestrates Docker, Buildx and QEMU that you already have. It is not an emulator and it does not
install anything.

## What it cannot verify

A pass here is **not** a Jetson pass. ARM64 user-space emulation (or a native ARM64 run) does not provide the Jetson GPU,
the NVIDIA driver, the device nodes or the host-provided CUDA/TensorRT libraries. Those checks always come out as
`REQUIRES_HARDWARE` and need a physical Jetson. See [docs/limitations.md](https://github.com/Egrit-AI/egrit-preflight/blob/b8b38552be16019426ba95b1f831fe1ad73995ea/docs/limitations.md).

## What it does that typing the commands yourself does not

Nothing you could not do by hand. Egrit-Preflight has no special access: every fact it reports comes from a file or a
command you could read or run yourself, and its output can be checked that way. What it adds is around those reads:

1. **It knows which questions to ask.** Whether you are in a container, which Linux capabilities the process has,
   whether a Docker daemon is reachable, how large `/dev/shm` is, whether the GPU device nodes can be opened, what
   time zone the clock is in. Each of these has cost somebody an afternoon. `device --inventory` asks them in seconds.
2. **It says what an answer means.** `CapEff: 0000000000000000` is a fact. "This process has no Linux capabilities;
   that changes only if whoever starts this environment grants some" is something you can act on.
3. **It refuses to overstate.** A terminal will show you a version file without mentioning that you are inside a
   container and the file may not be the device's. Every fact here is marked `observed`, `declared` or unknown, and
   `device --observe` declines to write an observed record when it cannot be sure what it is reading.
4. **It compares with a sourced reference.** Reading a Jetson Linux version is easy. Knowing which JetPack, CUDA and
   TensorRT belong with it needs records; the bundled target records (see Target record, below) carry them, each with its
   source and the date it was retrieved.
5. **It inspects an image without running it.** `image` reads the registry manifest and reports the architecture,
   whether the reference is pinned by digest, any SBOM or provenance listed, and the L4T release the image declares,
   against a target. Nothing is pulled.
6. **It leaves a record, not a screen.** `--json` gives structured, versioned output that another person or tool
   can check later. A terminal session is gone when it closes.
7. **It is the same every time.** Two people on two machines get answers that can be compared.
8. **It packages what it found for the next step.** `device --json` writes a target record that `image --target`
   takes as it is: a handoff from the device to the build machine. `report --json` writes a report that follows the
   published report v1
   [schema](https://github.com/Egrit-AI/egrit-preflight/blob/main/schema/report.schema.json). Not every `--json`
   output is a report: a target record is its own format, and `gpu-probe --json` emits a separate `gpu-probe/1`
   diagnostic outside report v1, so validate each against its own contract. The next layer, a CI job, a deployment
   tool or a reviewer, reads the same file you did, with each fact's source and status still attached, and nobody
   retypes a version number from a screen.
9. **It is safe to run on a machine that is not yours.** It installs nothing, starts nothing, needs no account and
   sends no telemetry, and it makes no network connections of its own (Docker may, when you ask it to pull or
   inspect a registry). On a borrowed board or a hosted one, that is the difference between looking and leaving a
   mark.
10. **It tells you what would change the answer.** Every `[x]` line in the `device --inventory` summary carries its
    condition: a container runtime is unavailable, and "changes only if a running daemon's socket is made available
    to this process". A dead end becomes a request you can make to whoever runs the environment.
11. **It says what it cannot see.** The same summary ends with what is not visible from where it runs: the host's
    identity, whether access is exclusive, and what the provider keeps. A terminal never volunteers its blind spots.
12. **Its evidence ages.** A target record carries its source and retrieval date, and a pack of records past its
    expiry makes every target comparison `UNKNOWN`, not a stale pass. A version number you remembered from last year
    does not expire by itself.

So think of it as a careful colleague's checklist, with the judgement about what each answer does and does not prove
built in. That judgement is the point; the commands are free to anyone.

Where it does not yet meet that standard, the issues say so: `doctor` reports a failure where it should describe an
environment without Docker ([#120](https://github.com/Egrit-AI/egrit-preflight/issues/120)), and `gpu-probe` and
`smoke` print scope text that can read as a result when nothing ran
([#119](https://github.com/Egrit-AI/egrit-preflight/issues/119)).

## Install

Needs Python 3.9 or later and no other Python packages. Install it from PyPI:

```sh
pipx install egrit-preflight          # or: pip install egrit-preflight
egrit-preflight --version
```

The `pack` and `verify` commands are in 0.3.0 and later; 0.2.1 and earlier have neither. `verify` checks
signatures only with the optional extra installed: `pip install "egrit-preflight[verify]"`.

To install from the current source:

```sh
git clone https://github.com/Egrit-AI/egrit-preflight.git
cd egrit-preflight
python3 -m venv .venv && . .venv/bin/activate
pip install .
egrit-preflight --version
```

You also need Docker (Docker Engine on Linux, Docker Desktop on macOS). Setup: [Linux](https://github.com/Egrit-AI/egrit-preflight/blob/b8b38552be16019426ba95b1f831fe1ad73995ea/docs/linux.md),
[macOS](https://github.com/Egrit-AI/egrit-preflight/blob/b8b38552be16019426ba95b1f831fe1ad73995ea/docs/macos.md), [troubleshooting](https://github.com/Egrit-AI/egrit-preflight/blob/b8b38552be16019426ba95b1f831fe1ad73995ea/docs/troubleshooting.md).

## Quickstart

```sh
egrit-preflight doctor                        # can this machine run linux/arm64 containers?
egrit-preflight image --image IMAGE_REF       # inspect an image; nothing is pulled or run
egrit-preflight smoke --image IMAGE_REF --pull --yes # run one CPU-only ARM64 test (explicit consent)
egrit-preflight report --image IMAGE_REF --smoke --pull --yes -o report.json
```

Use an immutable reference, and keep the tag beside the digest (`name:tag@sha256:<digest>`): the digest fixes the
content, and an L4T release stated in the tag can then still be compared with a target record. To find the digest
of a tag:

```sh
docker buildx imagetools inspect ubuntu:24.04     # the top-level "Digest:" line
egrit-preflight smoke --image ubuntu@sha256:<digest> --pull --yes
```

Expected: `[PASS] smoke.arch: linux/arm64 container ran the 'arch' test (prints 'aarch64').`, then
`[REQUIRES_HARDWARE] jetson.gpu` with the reminder that this is not GPU compatibility.

Where this fits in a build-to-device process, what to do with each outcome, and how to use it in CI:
[docs/where-it-fits.md](https://github.com/Egrit-AI/egrit-preflight/blob/b8b38552be16019426ba95b1f831fe1ad73995ea/docs/where-it-fits.md).
The report's fields and the guarantees a program reading it can rely on: [docs/report-contract.md](https://github.com/Egrit-AI/egrit-preflight/blob/b8b38552be16019426ba95b1f831fe1ad73995ea/docs/report-contract.md).
What `image` establishes about an NVIDIA L4T image from its registry, and what it does not, with a real run:
[docs/l4t-example.md](https://github.com/Egrit-AI/egrit-preflight/blob/b8b38552be16019426ba95b1f831fe1ad73995ea/docs/l4t-example.md).
The same kind of run with `--target` set, showing what a target record adds: [docs/target-example.md](https://github.com/Egrit-AI/egrit-preflight/blob/b8b38552be16019426ba95b1f831fe1ad73995ea/docs/target-example.md).
A companion record for a vendor-customised device, one identified hardware and software configuration at a time, which
no command reads yet: [docs/vendor-target-profile.md](https://github.com/Egrit-AI/egrit-preflight/blob/b8b38552be16019426ba95b1f831fe1ad73995ea/docs/vendor-target-profile.md).
Optional and separate, not publicly released yet: Egrit's developer client, which can help an AI assistant choose one
of this repository's target records and keep your reports with a local plan; nothing here needs it. See
[docs/where-it-fits.md](https://github.com/Egrit-AI/egrit-preflight/blob/b8b38552be16019426ba95b1f831fe1ad73995ea/docs/where-it-fits.md#optional-egrit-alongside-preflight).

## Outcomes and exit codes

| Outcome | Meaning |
|---|---|
| `PASS` | Checked and met. The `evidence` field says `observed` (this tool saw it) or `declared` (somebody said so). |
| `FAIL` | Checked and not met, or a refusal such as an unpinned tag. |
| `UNKNOWN` | Could not be established. Never treated as a pass. |
| `REQUIRES_HARDWARE` | Cannot be decided without a physical Jetson. |

Exit codes: `0` no FAIL, `1` at least one FAIL, `2` usage error or consent not given, `3` with `--strict`, no FAIL but
some UNKNOWN, `4` internal error (the tool itself failed: there is no result, and it is not a failed check), `130`
interrupted.

## Commands

- `doctor`: host OS/architecture, Docker CLI, daemon, Buildx and the ARM64 route: Linux x86_64 with QEMU, native Linux
  ARM64, Intel Mac with Docker Desktop emulation, Apple Silicon (ARM64 containers in Docker's VM). Read-only. If QEMU
  is missing it prints the manual recipe and runs nothing.
- `target --jetpack VERSION`: prints a bundled, declared target record to standard output without Docker or network access.
- `pack FILE [--sha256 HEX] [--record ID] [--json]` (0.3.0 and later): checks the format,
  content digest and validity dates offline and lists or prints its records. With `image` or `report`,
  `--target PACK --target-id ID` uses one pack record; an expired pack makes every target comparison `UNKNOWN`. See
  [docs/target-pack.md](https://github.com/Egrit-AI/egrit-preflight/blob/main/docs/target-pack.md).
- `verify pack|receipt FILE --trust-roots FILE [--json]` (0.3.0 and later): checks offline that a pack or a receipt was signed by a
  key your own trust roots list for it, over exactly these bytes. Needs `pip install "egrit-preflight[verify]"`;
  without it the answer is `UNVERIFIABLE`, never a pass. See
  [docs/verifier.md](https://github.com/Egrit-AI/egrit-preflight/blob/main/docs/verifier.md).
- `image --image REF [--target FILE] [--require-digest]`: reads a local image, or the registry manifest and its image config, without
  pulling or running it. Reports digest, architecture and the CUDA/TensorRT/L4T versions the image declares, and
  compares them with an optional target record. It also lists the SBOM and build-provenance attestations the registry
  publishes for the `linux/arm64` image (`image.sbom`, `image.provenance`, and `image.provenance` in the report). Missing
  data is `UNKNOWN`. A listed attestation is the publisher's declaration: its contents and any signature are **not**
  verified. Registry lookups read manifests only, never layers.
  For an image that is present locally, `image` also reads the CUDA and TensorRT runtime versions installed in it, from
  its Debian package database (`/var/lib/dpkg/status` and `status.d`), by streaming `docker image save` and applying the
  layers in order with their whiteouts. Nothing is pulled, written to disk or run. In `runtime.cuda` and
  `runtime.tensorrt`, `detail.image_source` says where the image's version came from: `declared` (an environment
  variable such as `CUDA_VERSION`), `observed_in_image` (an installed `cuda-cudart-<major>-<minor>` or
  `libnvinfer<major>` package, named with its version), `both` (with `agree`; a disagreement is `UNKNOWN`, never
  resolved), or `unknown`, with the reason in `detail.not_established`. A version is never guessed from an image tag or
  name. Package versions describe what was installed in the image, not whether it works on a Jetson.
- `smoke --image REF --yes [--test arch|os-release|python-import] [--module NAME] [--pull] [--timeout S]`: one
  allowlisted command in a locked-down container ([security](https://github.com/Egrit-AI/egrit-preflight/blob/b8b38552be16019426ba95b1f831fe1ad73995ea/docs/security.md)). `python-import --module numpy` checks
  that the image's `python3` imports a module on ARM64 CPU (no network, no GPU). Refuses an unpinned tag unless
  `--allow-mutable`.
- `report [--image REF] [--smoke --yes] [--pull] [--json] [-o FILE]`: the above as one JSON document
  ([schema](https://github.com/Egrit-AI/egrit-preflight/blob/b8b38552be16019426ba95b1f831fe1ad73995ea/schema/report.schema.json), [example](https://github.com/Egrit-AI/egrit-preflight/blob/b8b38552be16019426ba95b1f831fe1ad73995ea/docs/example-report.json)). Set `SOURCE_DATE_EPOCH` for byte-identical
  output. The report is always JSON. With `-o FILE` it goes to the file and the terminal gets a short summary; add
  `--json` to print the whole report to standard output as well.

### What version is my Jetson running?

Run `egrit-preflight device` directly on the Jetson host, including over SSH. It reads Jetson Linux (L4T)
from `/etc/nv_tegra_release` and JetPack from the installed `nvidia-jetpack` package. Each missing version
prints as `UNKNOWN`. A minimal installation can have a known L4T version without the JetPack metapackage.
A laptop or container reads its own filesystem. No Docker, network or sudo is needed.

Save a target record with `egrit-preflight device --json > my-jetson.json`. Copy it to your build machine
and pass it to `image --target my-jetson.json` alongside your usual `--image` argument. Missing versions
are JSON null. Image comparisons treat the saved values as declared. Add `--strict` to the device command
for exit code 3 when either version is unknown.

For a fuller inventory use `egrit-preflight device --inventory`. It includes the device-tree model, OS,
kernel, RAM, workspace free disk, current power mode and installed CUDA runtime/TensorRT library package versions.
`--workspace PATH` selects the filesystem whose free space is reported. Each fact includes its source and an
unknown reason where unavailable. Conflicting installed runtime versions stay unknown. Package versions describe
the visible installation. GPU execution is a separate check.

`device --inventory --json > my-jetson.json` also exports the runtime versions for `image --target`.
The additional `inventory` object has a collection timestamp and collection context. A detected container is
labelled `container`; otherwise the context is `unestablished`. Run directly on the intended host to collect
its installation. The command reads fixed local files and bounded package/power-mode queries. With
`--inventory --strict`, any unavailable inventory fact gives exit 3. Physical acceptance is tracked in #3.

`device --inventory` without `--json` first prints a plain summary headed "What this environment lets you do (read
from this process, not verified about the host)": one line each for container, admin rights, privileged operations,
Python package installs, running containers, direct GPU access, clock and shared memory, marked `[ok]`, `[x]` or `[!]`,
with what would change each `[x]` line. The same facts are in the inventory as `container`, `capabilities`
(`CapEff` decoded to names), `admin_without_password`, `python_environments`, `container_runtime`, `gpu_device_nodes`
(opened read-only and closed; no GPU work), `clock` and `shm_total_bytes`. `admin_without_password` stays unknown
unless you pass `--check-sudo`, which runs `sudo -n true` once with a 5 second limit (it can write a line to the host's
security log); no other `sudo` command is ever run. Preflight installs, starts and changes nothing. In 0.4.0 and later.
Run once on hardware (2026-12-04, a hosted Orin Nano developer kit, inside a container): every line of the summary
agreed with a hand check in the same shell. Not yet run on a Jetson host shell or a second board (#115).

To check a prebuilt TensorRT engine against this inventory, use the
[offline engine comparison](https://github.com/Egrit-AI/egrit-preflight/blob/main/docs/engine-comparison.md). It compares the engine digest and the recorded
module, JetPack, Jetson Linux and TensorRT fields before a device run.

On the Jetson itself, `egrit-preflight device --observe --json > observed.json` writes a target record with
`status: observed`. It is written only when every fact is read: an aarch64 host, a Jetson Linux release in
`/etc/nv_tegra_release`, an installed `nvidia-jetpack` version and a board name in `/proc/device-tree/model`. Each
source is recorded with its SHA-256 and the collection time. A container marker, another architecture or any missing
fact refuses the record with every reason and exit 3; nothing partial is written. Observed means read by this tool
from this filesystem: the host is not authenticated, nothing about the GPU, CUDA or TensorRT is established, and
`image --target` still grades its `target.*` checks `declared`, because they compare stated values. It has been tested
with planted files, and once on a Jetson Orin Nano developer kit from inside a container (2026-12-04), where it
refused the record as designed. No observed record has been written on a physical Jetson host yet (#3, #121).

Use `device --container-readiness` to inspect the local NVIDIA Container Toolkit CLI and the selected Docker
daemon's NVIDIA runtime registration. Combine it with `--inventory --json` to retain those checks with device facts.
This is configuration evidence. GPU execution remains `REQUIRES_HARDWARE`. A remote Docker endpoint can describe a
different machine. A CDI-only configuration is reported as `UNKNOWN` pending a dedicated CDI check.
For an explicit driver probe, run `egrit-preflight gpu-probe --image IMAGE@sha256:DIGEST --yes` on the
intended device. Supply a trusted linux/arm64 image containing Python 3 and the matching NVIDIA user-space
libraries. It must already be local unless `--pull` is given. Use `--access cdi` for a configured CDI route,
or the default `--access nvidia` for NVIDIA runtime registration. Both select device 0.

When the selected Docker daemon is reachable and the trusted image runs, the fixed probe loads `libcuda.so.1`, calls `cuInit(0)` and `cuDeviceGetCount`, and requires a positive
device count. Results describe those operations as reported by the trusted image at the selected Docker endpoint.
Model inference, TensorRT, target identity and performance acceptance remain separate.
`--timeout` bounds execution; owned containers are removed on timeout/interruption. The probe reuses smoke's
read-only filesystem, dropped capabilities, isolated network, non-root user and volume bounds, with explicit GPU
access. Device permissions can prevent a run. `--json` emits a separate `gpu-probe/1` diagnostic, outside report v1.
The command exits 2 without `--yes`, even if `--pull` or `--json` is present. A missing or unreadable local
image is `UNKNOWN` (exit 1); the probe does not then fetch or execute it. With consent, `--pull` explicitly
fetches the pinned ARM64 image first; a failed or timed-out pull stops before the probe. A run that fails or
times out exits 1; use the bounded command output in the diagnostic to distinguish an unavailable runtime,
device permission failure or incompatible image. If cleanup fails, keep the reported container name so the
operator can check it on the selected endpoint. The probe exits 0 only for a valid driver response; even that
result does not set `hardware_verified` or establish model, TensorRT or target identity acceptance.

Physical Jetson evidence remains pending under #49. On the one hardware session so far (2026-12-04) the shell was
itself a container with no Docker daemon, so `--container-readiness` reported that and the probe did not run.

API basis, read 28 November 2026
- [NVIDIA driver initialisation](https://docs.nvidia.com/cuda/archive/12.6.3/cuda-driver-api/group__CUDA__INITIALIZE.html)
- [NVIDIA device enumeration](https://docs.nvidia.com/cuda/cuda-driver-api/cuda_driver_api/group__CUDA__DEVICE.html)

### Target record

`--target` reads a small JSON file. The fields used are `architecture`, `software.jetpack`, `software.jetson_linux`,
`runtimes.cuda`, `runtimes.tensorrt` and `status` (`declared` until read from a device). A version that is absent or
`"not established"` gives `UNKNOWN`. An `architecture` other than `aarch64` or `arm64` gives `target.architecture`
`FAIL`, because the report is about linux/arm64 only; an absent one adds no check. Versions you copy from NVIDIA release notes are declarations; the tool does not
embed a JetPack compatibility table, because one it cannot keep verified would be worse than none.

An optional `module_id` names the Jetson module the record is for, such as `jetson-orin-nano-8gb-devkit`: lowercase
letters and digits joined by hyphens, at most 64 characters. It adds no check. The report carries it in
`target.record.module_id` so that a program comparing a later device result with this report can tell one module from
another; a missing or malformed value is `null`, never read from the record's `name`.

[examples/targets/](https://github.com/Egrit-AI/egrit-preflight/blob/b8b38552be16019426ba95b1f831fe1ad73995ea/examples/targets/README.md) holds declared records for JetPack releases (7.2, 6.2.3, 6.2.1, 6.2,
6.1 and 5.1.8), each citing NVIDIA's release page and the date it was read. These release records are also bundled
with the installed package. For example:

```sh
egrit-preflight target --jetpack 6.2 > jetson-target.json
```

Use the version your device runs, and pass the saved file with `image --target jetson-target.json`.
The export preserves the template bytes and its sources; it is not a reading from a device.

The [Jetson AGX Thor example](https://github.com/Egrit-AI/egrit-preflight/blob/b8b38552be16019426ba95b1f831fe1ad73995ea/examples/target-agx-thor-jetpack-7.2.json) names one module for JetPack 7.2. It is a
declaration from NVIDIA's release page read on 2026-11-26, not evidence of an installed device or Azure Local image.

## Free and open source

Egrit-Preflight is Apache-2.0 and copyright 2026 Neul Space Ltd (see [NOTICE](https://github.com/Egrit-AI/egrit-preflight/blob/b8b38552be16019426ba95b1f831fe1ad73995ea/NOTICE)). The local CLI needs no account, no login, no subscription and no usage credits, and it
sends no telemetry: it makes no network connections of its own (Docker may, when you ask it to pull or inspect a
registry). Functionality released in the free edition will not be withdrawn to create paid tiers.

Egrit may in future offer separate, optional services such as hardware-backed verification, managed testing, evidence
retention and deployment automation. None is part of this tool, and nothing here depends on them.

## Trademarks

NVIDIA, Jetson, JetPack, CUDA and TensorRT are trademarks or registered trademarks of NVIDIA Corporation. Docker is a
trademark of Docker, Inc. Egrit-Preflight is an independent project. It is not affiliated with, endorsed by or
sponsored by NVIDIA or Docker, and nothing it reports is an NVIDIA certification or a statement by NVIDIA. The names are
used only to say which software and hardware a check is about.

## What has been verified

See [docs/verification.md](https://github.com/Egrit-AI/egrit-preflight/blob/b8b38552be16019426ba95b1f831fe1ad73995ea/docs/verification.md) for exactly what has run, where, and what has not.

## Development

```sh
PYTHONPATH=src python3 -m unittest discover -s tests -t . -v
```

Contributing: [CONTRIBUTING.md](https://github.com/Egrit-AI/egrit-preflight/blob/b8b38552be16019426ba95b1f831fe1ad73995ea/CONTRIBUTING.md). Security: [SECURITY.md](https://github.com/Egrit-AI/egrit-preflight/blob/b8b38552be16019426ba95b1f831fe1ad73995ea/SECURITY.md).

[Assess a declared workload for KP Labs Serval Nano offline](https://github.com/Egrit-AI/egrit-preflight/blob/main/examples/serval/README.md) ([the contract](https://github.com/Egrit-AI/egrit-preflight/blob/main/docs/target-assessment.md)).

Assess EDGX Sterna or Morus with `egrit-preflight assess --target edgx-sterna --workload workload.json` or `--target edgx-morus`. Use a version 2 workload declaration. The dated references describe public product configurations. Check `unresolved` for the software versions to request before a bench trial.
