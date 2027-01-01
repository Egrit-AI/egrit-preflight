# Egrit-Preflight contributor guide

Preflight is a standalone Python 3.9+ CLI. It needs no Egrit account, API or
other hosted service. Use the [README](README.md) for a short start, [docs/commands.md](docs/commands.md) for every command and
[CONTRIBUTING.md](CONTRIBUTING.md) for repository and test conventions.

## Find and check a release

- [Public PyPI project](https://pypi.org/project/egrit-preflight/) and
  [source on GitHub](https://github.com/Egrit-AI/egrit-preflight).
- On a connected machine, use `python3 -m pip index versions --index-url https://pypi.org/simple egrit-preflight`
  to check public version availability. Install into a virtual environment with
  `python3 -m pip install --index-url https://pypi.org/simple egrit-preflight`,
  then run `egrit-preflight --version`. Index visibility and the installed
  version are separate checks. A failed lookup in a restricted environment
  does not mean the package uses a private index.
- For offline installation, follow the exact version's
  [release notes and checksums](https://github.com/Egrit-AI/egrit-preflight/releases).
  The wheel is on PyPI; the board-kit archive is attached on GitHub. Do not treat
  a source checkout as a published release.

## Work locally and preserve evidence

Start with `egrit-preflight --help` and `egrit-preflight target --list --json`.
The target list is a catalogue, not observed hardware. Read
[docs/commands.md](docs/commands.md) before using command paths that contact registries, pull images, run containers, or
check privileges; do not run those actions without explicit operator consent.
Do not add hidden network calls, automatic privilege changes, telemetry
upload, or account requirements.

Preserve the distinction between observed, declared and unknown facts. An
offline or CPU-only rehearsal is not a Jetson GPU pass. Use the
[verification record](docs/verification.md) and [limitations](docs/limitations.md)
to support claims. Keep each evidence format on its own versioned contract;
see the [report contract](docs/report-contract.md) before changing a report,
and [pipeline assessment](docs/pipeline.md) before changing the `pipeline`
command or its schemas, and [update assessment](docs/update.md) before changing `update`.

Follow [CONTRIBUTING.md](CONTRIBUTING.md) for the unit suite. Add negative
cases using scripted boundaries rather than reaching live services. Follow
[SECURITY.md](SECURITY.md) for private vulnerability reports.
