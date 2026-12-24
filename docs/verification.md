# What has been verified

See the [generated verification matrix](verification-matrix.md) and its [JSON source](verification-matrix.json) for a structured historical summary and selected gaps. Regenerate with `python3 scripts/render_verification_matrix.py`; use `--check` to detect drift. The narrative below remains the evidence source.

Historical baseline: 2026-12-05. The 0.4.0 reference below is historical: it was the release under test when that hardware session was recorded. Otherwise the record below was made for 0.1.0 unless an entry says otherwise. The CI record below is for `f1887df` (2026-10-30). 0.1.0 also includes the
changes merged after it; CI passed on `main` at `b45684b` after them (run 62, 2026-11-12,
https://github.com/Egrit-AI/egrit-preflight/actions/runs/43321482953), and the Release workflow runs the unit tests
and a clean install again on the tagged commit.

## Reading the matrix

The canonical JSON is a `schema_version: "1"` object with a `scope` and an
`entries` array. Each entry has a unique `id`, the command, environment,
hardware as recorded, version or source revision, date, result,
`observation_scope`, `provenance` and a source link in `evidence`. A version
or result can be unknown. Rows with `not-run` provenance have
`not-observed` scope, a null date and an `UNKNOWN` result; other rows can
report an unknown result from an actual execution. `observed`,
`contributor-reported`, `rehearsed` and `unit-tested` say where evidence
came from, not what hardware was qualified.

`diagnostic` is not `measured-gpu`. In particular, `unit-tested` here means
a software suite result, not a physical device run. The outstanding physical
checks remain separately tracked in [#3](https://github.com/Egrit-AI/egrit-preflight/issues/3),
[#5](https://github.com/Egrit-AI/egrit-preflight/issues/5),
[#49](https://github.com/Egrit-AI/egrit-preflight/issues/49) and
[#115](https://github.com/Egrit-AI/egrit-preflight/issues/115). They are not
acceptance gates for the software matrix.

## Verified by running it

On one x86_64 Linux machine (a cloud sandbox, Python 3.13, Docker Engine 29.9.2 with Buildx 0.38.1, QEMU 8.2.2
registered by hand through `/proc/sys/fs/binfmt_misc` with the `F` flag):

- 156 unit tests pass (`PYTHONPATH=src python3 -m unittest discover -s tests -t . -v`). They use scripted Docker output
  for the deterministic negative cases; they are not hardware or container verification. That count is 0.1.0's: on
  2026-11-30, at `8b7e0a9` (0.2.1 plus its release workflow change), the same command ran 300 tests, all passing, in a
  cloud sandbox on Python 3.13.18. That run was the unit tests only.
- Clean installation: `pip install .` into a new virtual environment, then `egrit-preflight --version`, `doctor` and
  `image` run from outside the source tree. A wheel builds with `pip wheel`.
- Install from PyPI (2026-11-22): 0.1.0 was uploaded by the `Release` workflow's `pypi` job through trusted publishing.
  In a clean environment, `pipx install egrit-preflight` and `pip install egrit-preflight` each installed 0.1.0 and
  `egrit-preflight --version` printed `egrit-preflight 0.1.0`. `doctor` was not run from that install.
- Install from PyPI (2026-11-29): 0.2.0 was uploaded by the `Release` workflow's `pypi` job through trusted publishing
  (run 46312517904, tag `v0.2.0` on `6d4eeb5`, https://github.com/Egrit-AI/egrit-preflight/actions/runs/46312517904),
  after the `pypi` environment was approved by the maintainer. PyPI lists the wheel and the sdist. In a clean
  environment on x86_64 Linux (Python 3.13), `pip install egrit-preflight==0.2.0` in a new venv and
  `pipx install egrit-preflight==0.2.0` each printed `egrit-preflight 0.2.0` for `--version`, and `device` from the
  pipx install printed both versions as `UNKNOWN`, as expected off a Jetson. `doctor`, `image`, `smoke`, `gpu-probe` and
  the other `device` options were not run from that install, and nothing was run on a Jetson.
- `doctor` without QEMU reported `arm64.execution` FAIL with the manual recipe and changed nothing; with the handler
  registered it reported PASS.
- `smoke` without QEMU against a pinned, pulled `ubuntu` image reported FAIL (`exec format error`), as intended.
- **A real linux/arm64 container ran** under QEMU with the restricted flags in [security.md](security.md):
  `ubuntu@sha256:68ee22004a9109b44973313b02ff7b1de250f1de0f5ecb628d73f579aaff33ac` (the digest the `ubuntu:24.04` tag
  resolved to on 2026-10-26), `uname -m` printed `aarch64`, and the `os-release` test passed. The report is
  [example-report.json](example-report.json). `image` against the registry reported `linux/arm64` present.
- `smoke --test python-import` ran for real on `python@sha256:d98cc29d3266e535dd9da1099688d9cb3ca4753813571e071763d17725460962`
  (`python:3.13-slim`, 2026-10-26, QEMU): `os.path` and `sqlite3` PASS, a missing module FAIL with the import error, an
  image without Python FAIL (`ubuntu`), an invalid module name rejected before any Docker call.
- `image` attestation listing, against the live registry on 2026-10-26: `python@sha256:d98cc29d…0962` lists an SPDX SBOM
  and SLSA v0.2 provenance for `linux/arm64` (both PASS, declared); `ubuntu@sha256:68ee2200…ff33ac` lists an SPDX SBOM only
  (provenance UNKNOWN). Attestation contents and signatures were not read or verified.
- Container isolation, against real Docker (2026-10-26, QEMU): an image declaring `VOLUME /data` let a container with the
  old flags write 300 MiB into that volume on the host disk (root filesystem read-only, as documented); with a 16 MiB
  tmpfs over the volume the same write stopped with "No space left on device". A flooding process made the old runner
  capture 382 MiB and peak at 1160 MiB resident in 4 seconds; the new runner keeps 1 MiB and peaked at 16 MiB. A
  1-second timeout removed the container; a real SIGINT exited 130 with no container left. `--runtime runc` was
  accepted. **Not tested:** a daemon with `nvidia` as its default runtime (none available), so the GPU-hiding flags are
  reasoned, not observed.
- The report contract (`docs/report-contract.md`), checked three ways: the unit tests run the schema, the reference reader
  and all 26 fixtures; the real `jsonschema` 4.26.0 package (Draft 2020-12, run by hand once, not in CI) confirmed the
  schema is well formed, accepts every valid fixture and the example report, and rejects every invalid fixture the schema
  can express; the five that need the extra rules are accepted by the schema alone, as the contract says. The documented
  commands are parsed against the real CLI by a test. No importer for any other product has been run against the fixtures.
- The real run exposed one defect (an index digest inspected locally names no architecture under Docker's containerd
  image store); it is fixed and has a regression test.

## Verified against a live NVIDIA registry (GitHub Actions, `L4T inspect`, 2026-10-30)

Run https://github.com/Egrit-AI/egrit-preflight/actions/runs/41063039600 on `ubuntu-latest` (x86_64, Docker 29.4.2,
Buildx 0.38.1), against `nvcr.io/nvidia/l4t-jetpack@sha256:34ccf0f3b63c6da9eee45f2e79de9bf7fdf3beda9abfd72bbf285ae9d40bb673`,
anonymously, nothing pulled or run:

- The single-platform manifest's image config was read with `imagetools inspect --format '{{json .Image}}'`:
  `image.manifest` PASS, `image.architecture` PASS (observed, `arm64`). The scripted shape the unit tests assume
  matched the real one.
- The digest-named `.sbom` tag was found: `image.sbom` PASS (declared); a `.sig` tag was recorded, `signature_verified`
  false; `image.provenance` UNKNOWN (no attestation bundle). Contents were not read.
- `jetson.gpu` REQUIRES_HARDWARE, `hardware_verified` false, `smoke_executed` false, digest read equal to the one given.
- The config's environment declares no CUDA, TensorRT or L4T version, so the version comparisons stay UNKNOWN without a
  target record. The written example is [l4t-example.md](l4t-example.md); the report is
  [example-l4t-report.json](example-l4t-report.json).

## Verified with a target record against Docker Hub (cloud container, 2026-10-31)

`image --target examples/target-orin-nano-jetpack-6.2.json` against
`dustynv/l4t-pytorch:r36.4.0@sha256:a05c85def9139c21014546451d3baab44052d7cabe854d937f163390bfd5201b`, a community
image, read from its registry with no Docker daemon running and nothing pulled:

- `target.architecture`, `target.jetpack` and `target.l4t` PASS (declared); `target.l4t` agrees at major.minor
  (image r36.4.0 from the tag, target 36.4.3).
- `runtime.cuda` and `runtime.tensorrt` UNKNOWN: the image's environment declares no CUDA or TensorRT version.
- The same image pinned by digest alone gives `target.l4t` UNKNOWN, because the L4T release is read from the tag.
- Not checked: an NVIDIA `nvcr.io` image with a target record (the container's proxy refused `nvcr.io`), and any
  CUDA or TensorRT comparison. The written example is [target-example.md](target-example.md); the report is
  [example-target-report.json](example-target-report.json).

## Reported from an Apple Silicon Mac with Docker Desktop (contributor, 2026-10-31)

A contributor ([sa3301](https://github.com/sa3301)) ran the README quickstart on an Apple Silicon Mac and posted the
outputs on [issue #5](https://github.com/Egrit-AI/egrit-preflight/issues/5#issuecomment-6546163700). The maintainers did
not run this and have not reproduced it; the files are the contributor's, not ours.

Host: macOS 26.5.2, Docker Desktop 4.97.0 (Docker 29.9.2, Buildx 0.38.1), Python 3.14.6, `egrit-preflight` 0.1.0.

- `doctor`: `arm64.execution` PASS with mode `macos-apple-silicon-vm` (linux/arm64 containers run in Docker's Linux
  VM, without x86 emulation); `jetson.gpu` REQUIRES_HARDWARE; overall PASS.
- `smoke` against `ubuntu:24.04@sha256:fe81560990fae86dc4743202b2cb4d3df98d0bcf949173cecef15ce1127ef852`, pulled with
  `--pull`: `smoke.arch` PASS (the container printed `aarch64`); `jetson.gpu` REQUIRES_HARDWARE.
- `report` with that pinned image, `--smoke --pull --yes`: smoke ran (`smoke_executed` true); overall UNKNOWN, from the
  expected `jetson.gpu`, target and provenance items. The same command with the unpinned `ubuntu:24.04` refused to run
  the smoke test and gave overall FAIL (`reference.pinned`), which is how the README example's missing `--pull` and
  pinning were found.
- Not checked: an Intel Mac (none was available to the contributor), and anything on a Jetson. Docker Desktop on
  Windows or Linux is also not verified.

## Run on a hosted Jetson Orin Nano developer kit (2026-12-04)

The first run on Jetson hardware. One board, one booked session, by the maintainers. The shell the host gave was
itself a container on the device (no capabilities, no Docker daemon, 64 MiB of shared memory), so this is a record of
what Preflight does from a tenant's view of a real Jetson, not from a Jetson host shell. Results were copied by hand
from the console; no report file left the board. Only public material was used.

- The device, as `device` read it: Jetson Orin Nano Engineering Reference Developer Kit Super, Jetson Linux 36.4.7,
  aarch64. CUDA 12.6.68 and TensorRT 10.3.0.30 were read by hand from the package database, not by Preflight (#123).
- Install: the board's first shell had no `venv` and no `pip`, so the published 0.3.0 wheel was fetched from its
  GitHub release, unpacked and run as `python3 -m egrit_preflight` (Preflight has no dependencies). A later shell had
  `pip`, and 0.4.0 (released at 14:04 UTC that day) was installed from PyPI with `pip install`, run and uninstalled.
  Each wheel's SHA-256 was checked on the board and equalled the qualified hash in its release notes.
- Unit tests on the board (Python 3.10, aarch64): 407 passed from the 0.3.0 source, and 419 from the commit that became
  0.4.0, one skipped each time. Docker-dependent paths used their stand-ins.
- `device`, in every form (`--inventory`, `--json`, `--strict`, `--container-readiness`, `--check-sudo`, `--observe`):
  ran. The 0.4.0 execution-context summary agreed line for line with a hand check in the same shell (#115).
  `--observe` refused the record because of the container marker, as designed (#121 asks whether that is too broad
  when the release file is a read-only mount from the device). Jetson Linux 36.4.7 matched no bundled JetPack record
  (#123).
- `target` and `pack`: ran with no Docker. `pack`, given a target record in place of a pack, refused it with the
  format reason.
- `engine` (0.3.0): compared two TensorRT engines built on the board that day from a public model (FP16 and FP32)
  with the inventory. Digest, module, L4T and TensorRT passed; JetPack was `UNKNOWN`, so overall `UNKNOWN`. The build
  records were written by hand.
- `assess` (0.3.0): gave the same decision for a bundled sample workload as it does off the board.
- `image`: read registry manifests from the board with no Docker daemon, including
  `nvcr.io/nvidia/l4t-jetpack:r36.4.0`, resolved to `sha256:34ccf0f3b63c6da9eee45f2e79de9bf7fdf3beda9abfd72bbf285ae9d40bb673`
  at 14:43 UTC. No layer was pulled and nothing from the image ran.
- `--version`: printed the installed version each time.
- `doctor`: ran and reported failure, because it looks for Docker and QEMU and the shell had neither. It gave no
  useful answer there (#120).
- `smoke`, `gpu-probe` and `report`: did not run anything; they need a container runtime they know. `gpu-probe`
  printed a sentence shaped like a result although nothing ran (#119).
- `verify`: not exercised; the session had no input prepared for it (#122).

What this does not establish: any container running on the device, any GPU result from Preflight itself (the engines were built with NVIDIA's own tool, and `engine` compares records,
it does not run anything), an observed device record, behaviour on a Jetson host shell, a second board or module, or performance.
`jetson.gpu` is still `REQUIRES_HARDWARE` everywhere.

## Verified by CI (GitHub Actions, run 27 on `main` at `f1887df`, 2026-10-30)

All 15 jobs passed: https://github.com/Egrit-AI/egrit-preflight/actions/runs/41140016572. `f1887df` is the last code
change before v0.1.0; the commit the tag points at adds only this record. The first full run, run 3 at `fb579c7` on
2026-10-26 (10 jobs), was in the private development repository and is not public.

- Unit tests on Ubuntu 24.04 and macOS (`macos-latest`), Python 3.9, 3.10, 3.11, 3.12 and 3.13.
- Clean install (build, install the wheel in a fresh venv, run the CLI) on Ubuntu and macOS.
- **Real linux/arm64 container execution**, twice: x86_64 Linux with QEMU, and a native arm64 runner
  (`ubuntu-24.04-arm`). Each pins `ubuntu:24.04` to its digest at run time, runs `smoke`, and asserts `smoke.arch` is
  PASS, stdout is `aarch64` and `jetson.gpu` is `REQUIRES_HARDWARE`. The reports are uploaded as artifacts.
- The optional `assurance` job (PF-1 to PF-4: property-based, exhaustive and mutation checks of the report reader).
- The first run found one CI configuration fault, not a code fault: `ubuntu-latest` moved to a release without a
  Python 3.9 build. The unit matrix is pinned to `ubuntu-24.04`.

## Board-kit GPU route rehearsed on native ARM64 CI, off a Jetson (2026-12-08)

The [native ARM64 board-kit job](https://github.com/Egrit-AI/egrit-preflight/actions/runs/48064070759/job/147469375015)
ran the rootless `runc-gpu` rehearsal from tested source
`0daeea1c911881fb94991fd911c49dcbf6d6b45a`. With `/dev/null` standing in for
the GPU, the container started, saw the stand-in as a character device, and
ran the probe. Its `runc-gpu/1` record reported `REQUIRES_HARDWARE`,
`rehearsal: true`, `hardware_verified: false`, and `library-load` in
`probe_reported.error`. That same record reported `cleanup.removed: true` for this
rehearsal. No GPU was queried. This is a historical diagnostic result only;
it does not qualify a release or establish that the route works on a Jetson.

## Published 0.7.0 kit and wheel fetched and checked (2026-12-20)

The tag `v0.7.0` is on `37f656bbe3d345fd88c8b2565898c2628a1defc2`. Its
[Release run](https://github.com/Egrit-AI/egrit-preflight/actions/runs/50677575164)
rebuilt the wheel and the kit at the recorded epoch, matched both hashes in
`docs/releases/v0.7.0.md`, and published to GitHub and PyPI.

- **Kit, hosted Linux.** Both jobs of
  [run 50677746957](https://github.com/Egrit-AI/egrit-preflight/actions/runs/50677746957)
  ("Rehearse the published board kit", version 0.7.0, x86_64 and native
  arm64) downloaded `egrit-preflight-kit-0.7.0.tar` from the GitHub release,
  matched the kit hash and the hash of the wheel inside it, ran `run-kit.sh`
  with `KIT_OFFLINE=1`, and verified the results in a fresh receiver
  directory. The workflow and `scripts/rehearse_kit.sh` came from `main` at
  `926465068765db0d4cb58f9376d77159d1515b03`; the kit came from the release.
- **Wheel, from PyPI.** On one arm64 macOS machine with Python 3.12,
  `pip download --no-deps egrit-preflight==0.7.0` fetched a wheel whose
  SHA-256 is the `- Wheel SHA-256:` line of the release notes. Installed with
  `--no-index --no-deps` into a new virtual environment, and separately run
  unpacked with `PYTHONPATH`, it printed `egrit-preflight 0.7.0`. PyPI's own
  record of the file gives the same hash.

This is a rehearsal on hosted runners and a download check. No Jetson, GPU
or Docker run is part of it. The README's `pipx`, `uv tool install` and
`uvx` commands were not run with the 0.7.0 pin.

## Unit-only CI on Linux and macOS (2026-12-08)

Both jobs in [run 48065249283](https://github.com/Egrit-AI/egrit-preflight/actions/runs/48065249283)
checked out `45600a094350bc8d470a3ef38fec58f727780306` and ran
`PYTHONPATH=src python -m unittest discover -s tests -t . -v`.

- [Ubuntu 24.04, hosted x86_64](https://github.com/Egrit-AI/egrit-preflight/actions/runs/48065249283/job/147473495648):
  CPython 3.12.16, 705 tests collected, 10 skipped, no failures.
- [macOS 26, hosted ARM64](https://github.com/Egrit-AI/egrit-preflight/actions/runs/48065249283/job/147473495556):
  CPython 3.12.10, 705 tests collected, 26 skipped, no failures.

These are historical unit-suite results, not a Docker Desktop run on an Intel
Mac or physical Jetson evidence, and not a release qualification.

## `update` and the inventory readers run against real files (2026-12-24)

Run on an x86_64 Linux container with Nix 2.34.6, at `main` `646970a` plus the fixes this run led to (#268). Not a
board, not NixOS and not aarch64.

- **Real NixOS system closures.** `nix path-info --json --recursive --store https://cache.nixos.org` exported two
  system closures listed in the public channels' `store-paths.xz`: `nixos-system-nixos-26.05.16219.d2459b10f99a`
  (1,235 paths) and `nixos-system-nixos-27.05pre1143916.23bf3288d87f` (1,237 paths). `update --from` the first `--to`
  the second parsed both and reported 1,225 paths added, 1,223 removed, 12 unchanged and 3,991,890,496 declared
  bytes to add; every reference was listed, every path carried a `cache.nixos.org-1` signature, and each export had
  one root. With this container's own `device --inventory --json`, `update.staging_space` passed against 63.7 GB
  observed at `/nix/store`; rollback, cache keys and base stayed `UNKNOWN`, as they should on a machine with no
  system generation and no explicit trusted keys.
- **What the real exports showed.** Three defects, fixed in the same change: JSON format 2 was refused; `libnvme`
  counted as an NVIDIA name (only that library is now excluded); one summary was badly worded. One limit, not changed: a minimal NixOS system closure has
  more paths than the 1,024 that `device --inventory --nix-closure` accepts, so that reader takes workload closures
  only, and a store-name version cannot come from a whole system export.
- **RAUC.** Its reference (read from the project's repository) confirms `/etc/rauc/system.conf`, the search order
  `/etc/rauc`, `/run/rauc`, `/usr/lib/rauc`, and `rauc.slot=<bootname or slot name>`. The reader parsed the A/B example
  from its documentation, and its own test configuration (six slots, three boot names) once the test file's relative
  device paths were made absolute. A slot name on the command line (`rauc.slot=rootfs.1`) reads `ambiguous`, so the
  rollback check stays `UNKNOWN` there; only a boot name is matched.
- **Real Yocto image manifests.** Four manifests published by the Yocto Project for `qemuarm64`, releases 6.1 and
  6.1.1 (`core-image-full-cmdline`, 445 packages, and `core-image-sato-sdk`, 1,570 packages), each matching its
  published SHA-256. `update` parsed all four with no refusal. From 6.1 to 6.1.1 it reported 9 added, 9 removed and
  29 changed packages for the first image, and 56, 56 and 54 for the second, and flagged the kernel point release
  (`kernel-*` and `kernel-module-*` packages) as `REQUIRES_HARDWARE`; the C library, Python and Go changes were not
  flagged. Space and rollback stayed `UNKNOWN`, as designed. These are generic QEMU images, not a Jetson image.
- **opkg.** Yocto's reference manual (read 2026-12-24) says of the `package-management` image feature that it
  "Installs package management tools and preserves the package manager database", which is why the opkg reader finds
  nothing on an image built without it. The manual pages read do not state the path `/var/lib/opkg/status`; that
  remains OpenEmbedded's convention as this project understands it, unchecked against an image.
- **Not done.** No Jetson Yocto image, opkg status file from an image, SWUpdate or Mender file, CUDA or TensorRT
  store name, or `update.applied` after a real update.

## Not verified

- Docker Desktop on an Intel Mac, Windows or Linux, and any Docker Desktop run by the maintainers (the macOS runners
  run the unit and install jobs only, without Docker; one Apple Silicon run is reported above, by a contributor),
  rootless Docker, remote Docker contexts (the QEMU check reads the local machine).
- Scope and environment identity (#131): tested with planted files only. Whether `started_at` and the environment id
  stay stable across commands in one container, and change on a reconnect, has not been checked on a board.
- On a Jetson, beyond the one hosted session recorded above: a container run on the device, CUDA, TensorRT, GPU,
  device nodes, performance, an observed device record, and anything from a Jetson host shell. These are
  `REQUIRES_HARDWARE`. The registry read of one L4T image is verified (above); nothing from that image has run anywhere.
- The kit's `runc-gpu` route (#49) on a Jetson: whether the GPU's device nodes and driver folders it binds in are
  the ones the CUDA driver needs, and whether a rootless container reaches the GPU. Rehearsed off a Jetson on
  2026-12-05 (x86_64 Linux, runc 1.5.3, Python 3.13) with `/dev/null` standing in: the Ubuntu 22.04.5 base started,
  the stand-in arrived as a character device, and the probe ran inside and reported `libcuda.so.1` absent.
