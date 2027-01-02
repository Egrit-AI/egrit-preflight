# Roadmap

Last updated: 2026-12-25 (first receipt reader, #293) · 2026-12-24 (receipt contract proposal linked, #293) · 2026-12-23 (releases to v0.7.0 recorded; M5 added for update assessment, #268) · 2026-11-30 (releases v0.1.0 to v0.2.1 recorded). Five milestones, small issues, each with a measurable acceptance criterion. Status is the
state of the development version, not a promise of dates.

## M1: Packaging and Developer Experience
- [x] Installable with `pip install .`, stdlib only, console script `egrit-preflight`. *AC: clean venv install runs `--version` and `doctor` (done locally; CI job `clean-install`).*
- [x] Consistent commands, `--json`, exit codes 0/1/2/3. *AC: documented in README; covered by `tests/test_cli_report.py`.*
- [x] README, Linux, macOS, troubleshooting, limitations. *AC: each linked from README.*
- [x] Publish to PyPI under a project-owned account. *AC: `pipx install egrit-preflight` works (0.1.0 published 2026-11-22 by trusted publishing from the `Release` workflow; a clean `pipx install egrit-preflight` then ran `--version`, #4).*

## M2: ARM64 Execution
- [x] Docker, Buildx and daemon detection with remediation. *AC: tests for missing CLI, stopped daemon, missing Buildx.*
- [x] QEMU/binfmt detection, never installed automatically. *AC: test asserts `doctor` never runs `docker run`.*
- [x] Locked-down `smoke` with timeout, digest pinning, consent. *AC: tests assert the flag set; real run printed `aarch64`.*
- [x] Run on native ARM64 and Apple Silicon. *AC: CI job `real ARM64 smoke (native arm64)` green (done, run 3); one macOS Docker Desktop manual run recorded in verification.md (done: reported by a contributor on Apple Silicon, 2026-10-31; an Intel Mac is still not verified).*
- [x] Allowlisted `python-import` test that imports a named module inside the image. *AC: allowlist entry plus tests; no network, no GPU.*

## M3: Jetson Compatibility Evidence
- [x] Target record input (JetPack, Jetson Linux, CUDA, TensorRT), with `declared`/`observed` grading. *AC: tests for missing JetPack, L4T mismatch, unsupported CUDA.*
- [x] JSON report with schema and reproducible output. *AC: schema file; identical output under `SOURCE_DATE_EPOCH` with identical inputs.*
- [x] Record an image SBOM/provenance reference if the registry provides one. *AC: report field `image.provenance`, UNKNOWN when absent.*
- [ ] A clearly limited NVIDIA L4T user-space example. *AC: runs only if the reference is reachable and pinned; documents host-library limits; no GPU claim.*
- [x] Design note on targets other than an ARM64 Jetson, keeping report schema version 1 unchanged. *AC: [docs/target-neutral-design.md](target-neutral-design.md); synthetic x86-64 CPU and Jetson descriptions tested offline in `tests/test_target_neutral_design.py`.*
- [x] Versioned vendor target profile as a companion record, keeping report schema version 1 and the CLI unchanged. *AC: [docs/vendor-target-profile.md](vendor-target-profile.md); synthetic profiles for missing, contradictory and non-equivalent configurations tested offline in `tests/test_profile.py`.*
- [ ] Observed target records from a physical Jetson. *AC: `status: observed` record produced on a device; needs hardware.*

## M4: Public v0.1 Release
- [x] CI green on Linux and macOS across Python 3.9 to 3.13. *AC: matrix passes on `main`.*
- [x] At least one real ARM64 container execution in CI. *AC: `arm64-smoke` jobs pass and upload `report.json`.*
- [ ] Security review of command construction and report contents. *AC: second reviewer signs off; findings fixed or recorded.*
- [x] Release artifacts: wheel and sdist built in CI, tag `v0.1.0`, release notes stating the limitations. *AC: artifacts attached; verification.md updated from CI (done: `v0.1.0` tagged 2026-11-13 with its wheel and sdist attached, notes in [releases/v0.1.0.md](releases/v0.1.0.md); later `v0.2.0` and `v0.2.1`).*
- [x] Branch protection on `main`: required CI checks, reviews. *AC: ruleset enabled.*

## M5: Updates on NixOS and Yocto
Tracked in #268. Preflight reports evidence about an update; it never fetches, stages or applies one.
- [x] Offline `update` assessment from two Nix path-info exports and an optional saved inventory. *AC: [docs/update.md](update.md); own format `update-assessment/1` with a schema; synthetic exports tested in `tests/test_update.py` (merged 2026-12-23, #273).*
- [x] Yocto image manifest delta with the same platform-layer check. *AC: space and rollback stay `UNKNOWN`; tested with synthetic manifests.*
- [x] Stack versions on a board without a dpkg database, from a supplied Nix closure's store names or an opkg status file. *AC: each value names its basis; several versions stay unknown; planted files tested in `tests/test_nix_store_name_versions.py` and `tests/test_opkg.py`. An `rpm` database is not read.*
- [x] Read-only update-client evidence on a Yocto board (RAUC, SWUpdate, Mender). *AC: markers and declared RAUC slots only; no client is run; `tests/test_update_client.py`. SWUpdate and Mender slot layouts are not read.*
- [ ] Validate a network-denied execution receipt offline. *AC: `update --execution-receipt` reads Preflight's own receipt format as a declaration ([update.md](update.md#execution-receipt), #293); `execution_verified` stays false. Open until a receipt written by a real lab has been read.*
- [ ] One `update` assessment against exports from a real NixOS Jetson, and one against real Yocto manifests. *AC: recorded in verification.md; needs hardware (#3).*

The three gates in M4 (CI green, real ARM64 execution in CI, clean install in CI) passed before `v0.1.0` was tagged on
2026-11-13. Releases since, each with notes in [releases/](releases/): `v0.2.0` (2026-11-29), `v0.2.1` (2026-11-30),
`v0.3.0` and `v0.4.0` (2026-12-04), `v0.5.0`, `v0.5.1` and `v0.5.2` (2026-12-06), `v0.6.0` (2026-12-17) and `v0.7.0`
(2026-12-19). Dates are the changelog's. The security review item in M4 is still open: neither review so far was a
human's. The physical Jetson item in M3 is still open (#3).
