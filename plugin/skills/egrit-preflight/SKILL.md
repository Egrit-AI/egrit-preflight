---
name: egrit-preflight
description: Check a machine, container image or NVIDIA Jetson board with the open-source egrit-preflight CLI, and report what it observed without overstating it. Use when someone asks whether a linux/arm64 or Jetson container will run, what a board or image declares (Jetson Linux, JetPack, CUDA, TensorRT), whether a GPU is reachable from a container, or wants a portable evidence bundle from a device. Written for egrit-preflight 0.8.x.
---

# Checking a machine or Jetson board with egrit-preflight

egrit-preflight is a standalone, Apache-2.0 Python CLI (Python 3.9 or later,
standard library only) for ARM64 container and NVIDIA Jetson preflight checks.
It needs no account and sends no telemetry. Its source, README and limits:
<https://github.com/Egrit-AI/egrit-preflight>. This skill is the order to use
it in and how to read what it says; the installed CLI's own `--help` is the
authority for its options.

## Rules that do not bend

- **Ask before anything that pulls, runs or reaches out.** `smoke`, `report
  --smoke`, `gpu-probe` (which runs an image with GPU access), any `--pull`,
  `image` (contacts a registry) and `device --inventory --check-network` need
  the operator's explicit yes in the conversation. Never add `--yes` on the
  operator's behalf.
- **Never escalate.** No `sudo`, no installing Docker, QEMU or drivers, no
  changing the host, unless the operator asks for that specific change.
- **Observed, declared, unknown.** Keep the tool's grading. A catalogue entry
  (`target --list`) is declared, not observed. `UNKNOWN` is never a pass.
  `REQUIRES_HARDWARE` means a physical Jetson is needed and none was checked.
- **A pass off a Jetson is not a Jetson pass.** An emulated or native ARM64
  run, a CPU-only smoke test, or a run on a cloud or desktop GPU does not show
  that something works on a Jetson. Say so in the report.
- **No certification language.** Do not call a board, image or engine
  "certified", "validated" or "qualified" because of a Preflight result. Do
  not claim NVIDIA endorsement; Preflight is independent of NVIDIA.
- **Keep refusals.** When Preflight declines (for example `device --observe`
  on a non-Jetson host, or `gpu-probe` on an x86_64 machine), the refusal and
  its reasons are the result. Report them; do not work around them.

## 1. Install a pinned, checked release

Prefer a published release to a source checkout. Pick the version from
<https://pypi.org/project/egrit-preflight/#history> and read that tag's
release notes on GitHub for its wheel SHA-256. Then, in a new directory:

```sh
VERSION='X.Y.Z'
python3 -m pip download --index-url https://pypi.org/simple --only-binary=:all: --no-deps "egrit-preflight==${VERSION}"
sha256sum "egrit_preflight-${VERSION}-py3-none-any.whl"   # macOS: shasum -a 256
```

Stop if the digest differs from the release notes. Install the checked wheel
into a fresh virtual environment with `pip install --no-index --no-deps`, or,
on a board with no `pip`, unpack it and run `python3 -m egrit_preflight` with
`PYTHONPATH` set (`docs/install.md` shows both). Record the version and digest.

## 2. Start with what needs nothing

These read local facts only: no image, no container, no network.

```sh
egrit-preflight --version
egrit-preflight device --inventory
egrit-preflight target --list --json
egrit-preflight capture --dry-run
```

`device --inventory` says what this environment is and lets you do, and for
each limit what would change it. `capture --dry-run`
shows what a bundle would collect, without running or writing anything.

## 3. Choose the path by where you are

`doctor` queries the configured Docker daemon with `docker info`. A Docker
context or `DOCKER_HOST` can point to another machine. Run this optional check
only after confirming the endpoint is local or obtaining permission to contact
the remote daemon. If the endpoint is unknown, skip it.

```sh
egrit-preflight doctor
```

**On a Jetson board (aarch64, Jetson Linux present):**

```sh
egrit-preflight device --inventory --container-readiness --json
egrit-preflight device --observe --json
egrit-preflight target --nearest
```

`device --observe` writes a target record graded `observed` only when every
fact is read; otherwise it refuses with every reason (exit 3). With the
operator's yes, `gpu-probe --image IMAGE@sha256:DIGEST --yes` runs a fixed
CUDA driver probe in a trusted, digest-pinned linux/arm64 image (`--access
cdi` for a CDI route). Even a pass there is a driver response only: it does
not establish model, TensorRT, target identity or performance.

**On an x86_64 or macOS machine, a CI runner or a cloud GPU:** expect
`REQUIRES_HARDWARE` for the Jetson GPU, a refusal from `device --observe`, and
a `gpu-probe` that cannot stand in for a Jetson (it pins linux/arm64). Keep
those as evidence. Useful here: `image --image REF@sha256:DIGEST --target ...`
to read what an image declares without pulling it (registry access, so ask
first), and, with consent, `smoke` for one CPU-only ARM64 run.

**On a board you do not control** (hosted or shared): read
`docs/a-board-you-do-not-control.md` in the repository first; it covers what
is safe to run and what the host keeps.

## 4. Keep the evidence

```sh
egrit-preflight capture -d preflight-bundle
```

`capture` writes one bundle with `SHA256SUMS` and prints one line,
`capture sha256:<hex> DIR`. Report that hash. For a console with no file
export, `capture --paste` prints a text form and `capture --restore FILE -d
DIR` rebuilds the bundle byte for byte. Use `--json` on any command when the
output is for another tool; a target record, report v1 and `gpu-probe/1` are
separate formats, each checked against its own contract.

## 5. Read the result

| Outcome | Meaning |
|---|---|
| `PASS` | Checked and met; the `evidence` field says `observed` or `declared` |
| `FAIL` | Checked and not met, or a refusal such as an unpinned tag |
| `UNKNOWN` | Could not be established; never a pass |
| `NOT_AVAILABLE_HERE` | Cannot run in this environment; it says what would change that |
| `REQUIRES_HARDWARE` | Needs a physical Jetson, and none is present |

Exit codes: `0` no FAIL; `1` at least one FAIL; `2` usage error or consent not
given; `3` with `--strict`, no FAIL but some UNKNOWN (also a refused
`device --observe`); `4` the tool itself failed, so there is no result.
`pipeline` differs: it exits `3` for an unresolved decision without
`--strict`, and `2`, with no assessment, when a pin or binding does not hold
(`docs/pipeline.md`).

## 6. Report

Give the operator, in plain words:

1. where it ran (host or container, architecture, Jetson or not) and the
   Preflight version and wheel digest;
2. each finding with its grade (observed, declared, unknown) and what would
   change an unknown;
3. every refusal and `REQUIRES_HARDWARE`, stated as such;
4. the capture hash, if a bundle was written;
5. what was not checked. `docs/limitations.md` lists what Preflight cannot
   verify, and `docs/verification.md` what has been run on hardware.
