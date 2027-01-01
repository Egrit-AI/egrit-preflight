# Egrit-Preflight

Egrit-Preflight checks an ARM64 container against an NVIDIA Jetson target, before you have the board. It is a free,
open-source command-line tool for Linux and macOS.

It tells you three things:

- whether this computer can run `linux/arm64` containers;
- what an image declares about its architecture, CUDA, TensorRT and Jetson Linux, and whether that matches your target;
- whether a small CPU-only ARM64 test runs.

On a Jetson, it also reads what the board has installed.

It uses the Docker, Buildx and QEMU you already have. It installs nothing, needs no account and sends
no telemetry. It is not an emulator.

## Quickstart

Install it with pipx or uv. It needs Python 3.9 or later. 0.8.0 is the newest version on PyPI (read on 2027-01-01):

```sh
pipx install "egrit-preflight==0.8.0"
uv tool install "egrit-preflight==0.8.0"
```

Start with the commands that need no image and no network:

```sh
egrit-preflight device --inventory            # what this machine is, and what this environment lets you do
egrit-preflight doctor                        # can this machine run linux/arm64 containers?
```

Then check an image. These need Docker:

```sh
# inspect an image in its registry; nothing is pulled or run
egrit-preflight image --image nvcr.io/nvidia/l4t-jetpack:r36.4.0@sha256:34ccf0f3b63c6da9eee45f2e79de9bf7fdf3beda9abfd72bbf285ae9d40bb673
egrit-preflight smoke --image IMAGE_REF --pull --yes # run one CPU-only ARM64 test (explicit consent)
egrit-preflight report --image IMAGE_REF --smoke --pull --yes -o report.json
```

Replace `IMAGE_REF` with your own image. `smoke` and `report --smoke` run code from it, so use only an image you trust.
Name the image with its digest (`name:tag@sha256:<digest>`). To find the digest of a tag:

```sh
docker buildx imagetools inspect ubuntu:24.04 --format '{{.Manifest.Digest}}'
```

To check the wheel's digest first, or to install with no network, follow [Install](https://github.com/Egrit-AI/egrit-preflight/blob/main/docs/install.md).

## What it cannot verify

A pass here is **not** a Jetson pass. Your computer does not have the Jetson GPU, its NVIDIA driver or its CUDA and
TensorRT libraries. Those checks always come out as `REQUIRES_HARDWARE` and need a physical Jetson. See
[docs/limitations.md](https://github.com/Egrit-AI/egrit-preflight/blob/main/docs/limitations.md).

Preflight has run on one hosted Jetson Orin Nano, for one session, on 2026-12-04. It ran no container and no GPU test
there. Its security review was done by an AI reviewer, not a person; a human review is welcome. The full record is in
[what has been verified](https://github.com/Egrit-AI/egrit-preflight/blob/main/docs/verification.md).

## What it adds

You could run every check by hand. Preflight adds four things:

- **It knows what to ask.** It reads the facts that often stop a container from running on a board.
- **It does not overstate.** Each fact is marked observed, declared or unknown, with its source.
- **It says what would change an answer.** A check it cannot do names what it needs.
- **It leaves a record.** `--json` gives a file another person or tool can check later.

[The full list](https://github.com/Egrit-AI/egrit-preflight/blob/main/docs/what-it-adds.md) has examples.

## Outcomes and exit codes

| Outcome | Meaning |
|---|---|
| `PASS` | Checked and met. The `evidence` field says `observed` (this tool saw it) or `declared` (somebody said so). |
| `FAIL` | Checked and not met, or a refusal such as an unpinned tag. |
| `UNKNOWN` | Could not be established. Never treated as a pass. |
| `NOT_AVAILABLE_HERE` | Cannot run in this environment; says what would change that. In JSON it is `UNKNOWN` with `availability` (see "The outcome vocabulary" in the report contract, linked below). |
| `REQUIRES_HARDWARE` | Cannot be decided without a physical Jetson, and none is present. |

Exit codes: `0` no FAIL, `1` at least one FAIL, `2` usage error or consent not given, `3` with `--strict`, no FAIL but
some UNKNOWN, `4` internal error (the tool itself failed: there is no result, and it is not a failed check), `130`
interrupted, `141` the output was closed early (for example piped into `head`), as a shell reports for a broken pipe.

## Read more

| For | Read |
|---|---|
| Every command and option, target records, and the version your Jetson runs | [Commands](https://github.com/Egrit-AI/egrit-preflight/blob/main/docs/commands.md) |
| Installing, checking the wheel and working offline | [Install](https://github.com/Egrit-AI/egrit-preflight/blob/main/docs/install.md) |
| Setting up Docker | [Linux](https://github.com/Egrit-AI/egrit-preflight/blob/main/docs/linux.md), [macOS](https://github.com/Egrit-AI/egrit-preflight/blob/main/docs/macos.md), [troubleshooting](https://github.com/Egrit-AI/egrit-preflight/blob/main/docs/troubleshooting.md) |
| Where this fits in a build, and in CI | [Where it fits](https://github.com/Egrit-AI/egrit-preflight/blob/main/docs/where-it-fits.md) |
| Reading the JSON report from a program | [Report contract](https://github.com/Egrit-AI/egrit-preflight/blob/main/docs/report-contract.md) |
| Running every check on a board in one go | [Board kit](https://github.com/Egrit-AI/egrit-preflight/blob/main/docs/board-kit.md) |
| Using a hosted or borrowed board | [Testing on a board you do not control](https://github.com/Egrit-AI/egrit-preflight/blob/main/docs/a-board-you-do-not-control.md) |
| Thor on Azure Local | [Jetson AGX Thor on Azure Local](https://github.com/Egrit-AI/egrit-preflight/blob/main/docs/azure-local-thor.md) |
| What changed in each version | [Changelog](https://github.com/Egrit-AI/egrit-preflight/blob/main/CHANGELOG.md) |

## Use it from Claude Code

The repository is also a Claude Code plugin marketplace. The plugin gives an agent a skill and a `/preflight` command
for using this CLI safely. It contains instructions only: no hooks, no servers and no code, and it does not install the
CLI itself.

```text
/plugin marketplace add Egrit-AI/egrit-preflight
/plugin install egrit-preflight@egrit-preflight
```

`/preflight` runs the four offline checks (`--version`, `device --inventory`, `target --list --json` and
`capture --dry-run`) and summarises what the machine is, what Preflight can do there and what would need consent or a
physical Jetson. It pulls nothing, runs no container and makes no network connection. If the CLI is missing it stops
and offers to install a pinned release whose SHA-256 it checks first. Asked in plain words ("will this container run
on our Jetson?"), the skill asks before network access, container runs or installs. The GPU probe requires explicit
operator consent for `--yes`. The skill keeps observed, declared and unknown results apart. More in [`plugin/README.md`](https://github.com/Egrit-AI/egrit-preflight/blob/main/plugin/README.md).

## Free and open source

Egrit-Preflight is Apache-2.0 and copyright 2026 Neul Space Ltd (see [NOTICE](https://github.com/Egrit-AI/egrit-preflight/blob/b8b38552be16019426ba95b1f831fe1ad73995ea/NOTICE)). The local CLI needs no account, no login, no subscription and no usage credits, and it
sends no telemetry: it makes no network connections of its own unless `device --inventory --check-network` is explicitly requested (Docker may, when you ask it to pull or inspect a
registry). Functionality released in the free edition will not be withdrawn to create paid tiers.

Egrit may in future offer separate, optional services such as hardware-backed verification, managed testing, evidence
retention and deployment automation. None is part of this tool, and nothing here depends on them.

## Trademarks

NVIDIA, Jetson, JetPack, CUDA and TensorRT are trademarks or registered trademarks of NVIDIA Corporation. Docker is a
trademark of Docker, Inc. Egrit-Preflight is an independent project. It is not affiliated with, endorsed by or
sponsored by NVIDIA or Docker, and nothing it reports is an NVIDIA certification or a statement by NVIDIA. The names are
used only to say which software and hardware a check is about.

## Development

```sh
PYTHONPATH=src python3 -m unittest discover -s tests -t . -v
```

Contributing: [CONTRIBUTING.md](https://github.com/Egrit-AI/egrit-preflight/blob/b8b38552be16019426ba95b1f831fe1ad73995ea/CONTRIBUTING.md). Security: [SECURITY.md](https://github.com/Egrit-AI/egrit-preflight/blob/b8b38552be16019426ba95b1f831fe1ad73995ea/SECURITY.md).
