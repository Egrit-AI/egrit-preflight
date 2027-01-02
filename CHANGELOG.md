# Changelog

Issue and pull request numbers in entries up to the public release of 2026-10-30 refer to the private development
repository; entries after it refer to this repository.

## Unreleased

- README: opens with what the tool does and how to start, and is about 140 lines instead of 798. The command reference,
  install steps, board kit and the list of what the tool adds are now `docs/commands.md`, `docs/install.md`,
  `docs/board-kit.md` and `docs/what-it-adds.md`, with their wording kept. The install pin is 0.8.0, the newest version
  on PyPI; the 0.8.1 pin could not be installed.
- `target --board edgx-sterna` and `target --board edgx-morus` print a declared target record for that EDGX board, for
  `image` and `report --target`; before, only `assess` and `capture` knew them. The record repeats the bundled vendor
  reference, names the board in `module_id` and states no installed version, so JetPack, Jetson Linux, CUDA and TensorRT
  stay `UNKNOWN`. `target --list` shows the boards, in JSON under a new `boards` key; `records` is unchanged. Report
  version 1 is unchanged. Synthetic Docker answers only; no board.
- `pipeline --result-format 4`, and `result_format=pipeline.RESULT_4` in `pipeline.assess` (#282): an opt-in
  `pipeline-assessment/4` result with its own schema. Additive: without the flag the output is
  `pipeline-assessment/3`, unchanged. Version 4 grades the facts and the requirements on separate scales
  (`weakest_fact_grade`, `weakest_requirement_grade`, in place of `weakest_match_grade`), tells a requirement
  observed on the target from one observed off it and from one that names no place, and lists in
  `estimate_only_matches` each matched check whose requirement is known only by an estimate. While any is listed the
  decision is `unresolved`, not `static-match`, and the exit status is 3 even with `--allow-unresolved`: the same documents can read `static-match`
  in version 3 and `unresolved` in version 4. A named place is the declaration's word, not physical qualification.
  The input formats and the schemas of versions 1 to 3 are unchanged, and no earlier result is re-read. Synthetic
  inputs only; no board. See `docs/pipeline.md`.
- `update`: `--execution-receipt FILE` reads a network-denied execution receipt for the candidate file, in a new
  format `egrit-preflight.execution-receipt/1`, with `--execution-receipt-pin` for its expected SHA-256 (#293). The
  receipt is a declaration: `execution_verified` stays `false`, an off-target run is `REQUIRES_HARDWARE`, and a
  stated place never passes. With a receipt the result is `egrit-preflight.update-assessment/2`; without one it is
  version 1, unchanged. Invented receipts only; no lab receipt has been read.

## 0.8.1 (2026-12-24)

Corrections to 0.8.0, found after it was tagged. Most are inputs that were damaged, incomplete or contradicted
themselves, from which 0.8.0 could report `PASS`. Synthetic files only; no board.

- `update`: two exports that disagree about a path they both list, in its references, declared size (#288) or
  `narHash` (#292), are refused. The hash is compared as a value, whichever way Nix spelled it.
- `update`: an inventory that shows a sign of a container (a Docker or Podman marker file, or a Docker, Podman,
  Kubernetes or LXC control-group path) leaves every check that reads it `UNKNOWN`. Before, a container's own `/nix`
  could stand for the board's, and for RAUC the control-group path was not looked at. A container that leaves neither
  sign, such as systemd-nspawn,
  or Kubernetes or LXC with a private control-group namespace, is still not recognised (#292).
- `update` and `device --inventory --nix-closure`: a `narSize` or `closureSize` of 0 is unknown, as Nix means it, and no
  longer counts as nothing to store (#292).
- `update`: `update.rollback` is `PASS` only if every listed generation link is whole, readable and listed once (#292).
- `update`: refused where 0.8.0 accepted them: a manifest with no line ending after its last line, which may be cut short;
  and an export with a malformed `narHash`, a signature that is not base64, an entry marked not valid, two paths with
  one store hash, or paths that reference each other in a circle (#292).
- `update`: an inventory whose fields disagree about whether the system link or `/nix` was observed leaves that check
  `UNKNOWN` (#292).
- `update`: an inventory that names the current system both directly and through a generation, that gives a malformed
  generation number, or that lists that generation twice, leaves `update.base` or `update.applied` `UNKNOWN` (#289).
- `update`: a Yocto manifest holding a control character other than a tab or a line ending is refused (#287).
- `device` and `device --inventory`: an opkg status line is read only if its words are ones opkg 0.6.0 writes. Another
  word anywhere in the file makes the whole database unusable, so a runtime version is not taken from it (#286).
- `device` and `device --inventory`: CUDA library names are also looked for in `targets/sbsa-linux/lib`, the layout
  NVIDIA uses for Arm servers (#280, #284). Before, a runtime found only there was not reported.
- `docs/update.md` states the ranges of the counts in an `update` result. The schema is unchanged (#290).
- The release rehearsal returns and checks the results archive the board kit really wrote (#281, #285). Not in the wheel.

## 0.8.0 (2026-12-24)

- `update` and `device --inventory --nix-closure` read Nix's JSON format 2 (`--json-format 2`) as well as the older
  forms (#268). Another store directory or version is refused, on the export or on one entry, in every form; so is an
  entry whose `path` disagrees with its key. `update` was run once against real files on 2026-12-24:
  two NixOS system closure exports and four Yocto image manifests, none for a Jetson, with no board. See
  `docs/verification.md`.
- `device --inventory` looks for RAUC's `system.conf` in `/etc/rauc`, `/run/rauc` and `/usr/lib/rauc`, in that order, and
  reads only the first one found, as RAUC's reference states (#268).
- `device` and `device --inventory` where `dpkg-query` is not present (#268): an opkg status file,
  `/var/lib/opkg/status`, is read before library file names. An installed `cuda-cudart`, `tensorrt`, `cudnn` or
  `libnvvpi<N>` record gives the version, `basis` `opkg-status-file`, `partial` when it is short. No command is run and
  an `rpm` database is not read. A missing or silent database is passed over; a denied, malformed or conflicting one
  leaves the runtime unknown, so a library file name cannot hide it. A contradictory `dpkg-query` "not found" receipt
  no longer counts as its absence, and a library folder that cannot be looked at is reported as unreadable, not passed
  over. Output is unchanged where `dpkg-query`
  exists, and `engine --record` still takes TensorRT from the dpkg record only. Planted files only.
- `device --inventory`: additive `update_clients` section (#268), outside `inventory.facts`: which of RAUC, SWUpdate
  and Mender have their usual files visible, and for RAUC the declared slot counts and whether the kernel command
  line names a declared slot with a bootable alternative in its own class. No client is run and no slot or artifact name is kept. `update --inventory` now accepts
  an inventory with image manifests and uses this for `update.rollback`; before, an inventory with manifests was
  refused. Planted files only; file locations are not checked against a board.
- `device --inventory --nix-closure`: where `dpkg-query` is not present and no other
  source names the CUDA or TensorRT stack layer, the one version
  the supplied closure's store names state is taken as `declared`, `basis` `nix-store-name` (#268). This changes a
  recorded rule, dated 2026-12-23 in the README: before it, no layer came from a Nix store name. Additive
  `store_name_versions` on the closure receipt. Only the runtime outputs' names count. A known layer, or one whose own
  source was denied or conflicting, is never replaced, several versions stay unknown, the
  live store is never searched, and `inventory.facts` and `--strict` are unchanged. Synthetic names only.
- New `update` command and `egrit-preflight.update-assessment/1` format (#268): an offline assessment of a NixOS or
  Yocto update before it is delivered. It compares two `nix path-info --json --recursive` exports, or two image
  manifests, and optionally a saved `device --inventory --json` record: paths or packages added, removed and
  changed; declared bytes against observed staging space; a retained generation link; signature key names against
  the board's declared trusted key names; whether the board is shown to carry the base, and after the update the
  candidate; and whether a kernel, bootloader, firmware or NVIDIA stack name changes (`REQUIRES_HARDWARE`). Nothing
  is fetched, verified or applied, and no input name reaches the output. Additive: report schema version 1, the
  inventory's own limits are unchanged. No NixOS or Yocto board has been tested.
- Breaking for consumers of `pipeline` output (#267): the result is now `egrit-preflight.pipeline-assessment/3`
  ([schema](schema/pipeline-assessment-3.schema.json); the `/2` schema stays for 0.7.0 results). A declaration may say
  how each figure the application needs is known, in an optional `provenance` object for `resources` and
  `runtime_dependencies`: `declared`, `estimated` (a named, versioned tool predicted it; for a resource, a typical or
  a worst-case figure) or `observed` (optionally on or off the target, and the instrument). Those two checks report it
  as `requirement_evidence`, or `ungraded`. `weakest_match_grade` gains `estimated`, between `declared` and
  `observed`, and now counts the requirement side as well, so it reads `ungraded` for a declaration that grades
  nothing. A grade never changes an outcome, the decision or the exit status: documents valid under 0.7.0 decide as
  before. Preflight runs no estimator and does not check what the declaration says. A 0.7.0 reader refuses a
  declaration that carries `provenance`. Synthetic inputs only.
- `examples/public-accuracy/`: five scripts for an accuracy and repeat-build check of one public model on a board you
  do not control, using public material only. An example, not part of the wheel or the board kit; it needs numpy and
  the board's TensorRT bindings. Rehearsed off a Jetson; not run on a board.
- `examples/public-accuracy/session/`: a prepared session for that check (the two policy files and the CPU reference
  outputs), with `session.SHA256SUMS`. Nothing has been run against it.
- Board kit: a block for every command. New blocks `offers` (what the board has: tools, Python modules, readable
  paths), `version`, `target-list`, `pipeline`, `update`, `report`, `validate-report`, `smoke` and `validate-capture`; a test
  fails if a command has none. `rootfs` no longer depends on `/usr/sbin` being on `PATH`.
- Board kit: `KIT_SKIP=name,name` leaves named blocks out and records each as skipped with that reason.
- Board kit: measurements. Where `trtexec` is present, `measure.py` records memory, the throughput and latency lines
  `trtexec` printed, and power rails and GPU load where `tegrastats` answers, for the small model and the public
  ResNet-50, each figure with its instrument and unknown with a reason where there is none. Nothing is tuned and no
  root is used. Indicative on a shared board; not run on a board yet.
- Board kit: `measure.py` says what its readings are. The process memory figure is now
  `process_resident_highest_sample`, marked as a lower bound with the number of samples and how many had a process
  that could not be read; `wall_seconds` is replaced by an `observer` object giving the elapsed time, the sampling
  interval and their limits; tegrastats summaries say `highest_sample`, not `peak`.
- Board kit: results leave as one file. The kit writes `egrit-kit-results.tar` and prints its SHA-256, sends it with
  one HTTP PUT when `KIT_UPLOAD_URL` is set (the address is never printed or stored), and `kit_transfer.py` gives a
  text form and a receiver check that verifies the hash, every member and the log's seal.
- `device` and `device --inventory` where `dpkg-query` is not present, such as on a Yocto image (#265): CUDA, TensorRT,
  cuDNN and VPI versions are read from the library's file name, or for CUDA from `version.json` or `version.txt`. No
  library is loaded and no command is run. Additive fields: `basis` and `partial` on those facts and in
  `runtime_sources`; the stack layer's `basis` says `library-file-name` or `cuda-version-file` in place of
  `package-database`. Several or disagreeing versions stay unknown, JetPack is never inferred, and `engine --record`
  still takes TensorRT from the package record only. A missing `dpkg-query` now has its own reason. Output is unchanged
  where `dpkg-query` exists. Planted files only; no Yocto image or board has been tested.
- Board kit: a container's deletion is confirmed only on evidence tied to that launch: its init process, recorded by
  `runc run --pid-file`, has ended (so the kernel has ended its whole PID namespace) and runc holds no state for its
  ID. runc 1.5.3 says "container does not exist" for an unknown ID and for incomplete state alike, and `delete
  --force` can exit 0 with the processes still running, so its words alone no longer count. An unconfirmed clean-up
  now stops the kit with exit 4 and a `cleanup-unconfirmed` marker that refuses a resume and `--clean`. Hosted and
  synthetic checks only; no Jetson result (#193).
- `device --inventory`: a CPU gap in `clocks_locked` reads `cpu0 absent`, not `cpu cpu0 absent`. The README's device
  section says how to check by hand whether a newly created file survives a reconnect (#115).

- `gpu-probe --platform linux/amd64` (#211): explicit, pinned non-Jetson driver-access
  diagnostic using `gpu-probe/2`, with separate runtime controls and default-runtime
  diagnostic consent. The ARM64 default and its version 1 record remain unchanged.
  Scripted runner tests only; no new hardware evidence.

- Report contract v1 adds two check ids without changing the schema: `board.module` and
  `board.jetson_linux` retain the values doctor already read, compare only unambiguous model ids and numeric release
  prefixes (at most one optional r/R prefix), and otherwise say that no comparison was made. Unreadable values are `REQUIRES_HARDWARE` and do not
  downgrade `overall`; a release file visible inside a container is scoped to that environment, not claimed as the
  underlying device; unknown container status stays unknown. No new file, network, GPU or privilege operation is added. Planted fixtures only; physical Jetson
  acceptance remains open (#213).
- `device --inventory`: three additive facts (#229), read only, each with a summary line. `clocks_locked` (CPU and GPU
  minimum frequency against maximum, and the EMC rate lock; per domain locked, not locked or why not established),
  `throttling` (thermal zones at or above a passive, hot or critical trip point, an observed threshold crossing
  rather than proof of throttling; a zone with an unreadable or incomplete trip point is not comparable, never cool;
  zone types and counts; partial results are kept but marked unknown, so `--strict` exits 3) and
  `gpu_other_users` (other visible processes holding a GPU node open, and how many could not be inspected; never a
  claim of exclusive access). No frequency or temperature is kept. Report schema version 1 is unchanged. Tested with
  planted sysfs and procfs files; not yet verified on hardware.
- Additive Nix inventory: bounded read-only observations of visible system generation
  links, retaining only generation numbers, link states and canonical store-path digests.
  No target traversal, rollback acceptance or physical result; CPU fixtures only (#222).
- Additive Nix inventory: bounded system cache configuration declarations, retaining only explicit
  substituter hosts and public key names. Symlinks, includes and conflicts remain unresolved.
  No effective configuration, cache-trust or physical acceptance; CPU fixtures only (#222).

## 0.7.0 (2026-12-19)

`pipeline` results say where each compared fact came from, in a new `pipeline-assessment/2` format, and
`docs/pipeline.md` is no longer marked draft. Inventory grades the Jetson software stack and reports Nix staging
space, and `--nix-closure` reads a `nix path-info` export. Breaking for consumers of `pipeline` output: the
result format is `/2`. See [the release notes](docs/releases/v0.7.0.md).

- `docs/pipeline.md` states the resource rule as the contract and is no longer marked draft: `memory_bytes` is
  the only resource compared, as a minimum; any other resource stays unknown until a source defines its unit and
  rule. Behaviour is unchanged (#157).
- Nix staging inventory reports available bytes separately for the visible `/nix` and
  `/nix/store` filesystems, with explicit unknown/error states and alternate-root scope.
  No symlink following, capacity reservation, cache or rollback acceptance; strict behaviour
  is unchanged. CPU fixtures only (#222).
- Breaking for consumers of `pipeline` output: the result is now `egrit-preflight.pipeline-assessment/2`
  ([schema](schema/pipeline-assessment-2.schema.json); the `/1` schema stays for 0.6.0 results). A facts document may
  carry an optional `provenance` object saying, per fact, its grade (`observed` or `declared`), its supplier role,
  a reference, an optional source digest and a date. Each check that compares a fact reports that `evidence`, or
  `ungraded`, and `weakest_match_grade` gives the weakest behind a match. The grade never changes an outcome, the
  decision or the exit status. Provenance is not authenticated. A 0.6.0 reader refuses facts carrying it. Facts
  stay `pipeline-facts/1`; declarations are unchanged (#157).
- `--nix-closure` accepts a `nix path-info --json --recursive` export as well as a plain path list. The receipt
  reports whether the declared references stay inside the export, the digests of any unlisted dependencies and
  whether declared closure sizes agree. Additive: plain lists keep their receipt, with a new `format` field and
  `references` null. Nix is never run; `closure_complete` stays null. Synthetic fixtures only (#197).

- The draft pipeline result schema now requires document identity and independent binding prerequisites for its check rows; portable result validation still does not authenticate evidence (#157).

- The static pipeline result schema requires the complete, unique producer check set and a consistent aggregate
  decision; static-match results also require non-null independent bindings. No producer, input or report/v1
  changes; this structural validation is not authentication or device acceptance (#157).

- Pipeline declaration, facts and result schemas require the true end of digest, name and platform tokens,
  matching the existing Python parser (no trailing newline); valid documents and evidence semantics are unchanged (#157).

- Static pipeline artifact reads reject non-regular files before creating a stream and close the descriptor on
  both success and failure; digest pins, size bounds and evidence meaning are unchanged (#157).

- README: a quick install with pipx, `uv tool install` or `uvx`, pinned to a version, before the verified-wheel route.
- `egrit-preflight --help` now lists the `assess` command, which worked but was missing from the list of
  commands. A test checks that the list names every command.
- Device inventory adds a `software_stack` section that grades JetPack, Jetson Linux, kernel, CUDA, TensorRT, GPU
  driver and carrier as `observed`, `declared` or `none`, with the source kind of each, and checks the declared JetPack
  and Jetson Linux pair against the bundled record. Additive; existing inventory facts, `--strict` and the report
  contract are unchanged. CPU-only fixtures; no device was exercised (#197).

## 0.6.0 (2026-12-17)

A static `pipeline` assessment for an application pipeline, an offline `validate` command for saved evidence,
previews of `report` and `capture` that run and write nothing, and read-only Nix and carrier-board discovery.
Breaking: `pipeline` exits 3 when unresolved and refuses a document whose pin or binding does not hold.
See [the release notes](docs/releases/v0.6.0.md).

- `egrit-preflight pipeline` (draft) compares a digest-pinned application pipeline declaration
  (`egrit-preflight.pipeline/1`) with static facts (`egrit-preflight.pipeline-facts/1`) offline and prints a
  `pipeline-assessment/1` result: static-match, unresolved or reject. A static match is not hardware acceptance or
  execution permission. Schemas are in `schema/`; see `docs/pipeline.md` (#157, #168).
- Pipeline declarations and facts may give `manifest_digest: null` when no container image exists yet. Both manifest
  checks then stay unknown with the reason "No container image yet" (never a static match); an independent expected
  manifest against a null document rejects. Additive: documents with a digest are read as before (#157).
- Breaking: `egrit-preflight pipeline` now exits 3 for an unresolved decision by default, because unknown is not
  success. `--allow-unresolved` restores exit 0; `--strict` is still accepted and keeps exit 3 (#157).
- Breaking: a pipeline declaration or facts document whose bytes disagree with its expected digest, or that binds
  other workload or configuration bytes, is now refused (exit 2, no assessment; `ValueError` from the API) instead of
  reported as `reject`, so untrustworthy evidence is never read as an incompatibility (#157).
- A workload record whose only entries for the expected operating system and architecture differ by variant
  (`linux/arm64` against `linux/arm64/v8`) now leaves the workload manifest check unknown, naming the listed
  platforms, instead of rejecting; a different architecture still rejects (#157).
- `assessment_v2.validate_workload` is the public name of the target-workload/2 validator that pipeline manifest
  selection relies on; the private `_workload` stays as an alias. No behaviour change (#157).
- A test runs pipeline documents through both the published schemas and the code, and CI fails if they disagree
  anywhere except the documented case: the code refuses an integer written `1.0`, which JSON Schema accepts (#157).
- `docs/pipeline.md` now states the existing rule: input tensors and stage lists must match exactly, while extra
  runtime dependencies or resources in the facts impose nothing. No behaviour change (#157).
- The README and `llms.txt` say how to install and use the Claude Code plugin.
- `egrit-preflight validate FILE` checks saved Preflight evidence offline: a report, vendor profile, target
  assessment, versioned target-pack envelope, `capture/1` manifest, `gpu-probe/1` record, standalone target record,
  a bounded ZIP or TAR archive, or one native capture paste; `--reference-sha256` compares the file with a pin. It
  verifies no signature, nested claim or hardware result (#170, #177, #181, #182, #185, #188, #195, #196).
- `report --dry-run` and `capture --dry-run` (with `--json` for a machine-readable plan) show the steps they would
  run, from the same step selector, without running anything or writing a bundle (#172, #183, #184).
- `capture --restore` checks a native paste's integrity before writing any file, and describes unverified disk output
  as such (#170, #191).
- `device --inventory --check-network` makes bounded HTTPS checks, only when asked for explicitly (#115, #169).
- Inventory reports carrier-board and peripheral facts without opening devices: an unambiguous device-tree carrier
  identity is declared, and exposed EEPROM paths are reported by presence only (#179, #198).
- Inventory stays available when Jetson telemetry cannot be observed, and truncated tegrastats CPU fields are
  refused rather than read (#115, #162, #167).
- `gpu-probe` and the board kit's runc probe distinguish bounded CUDA probe failure reasons. The report contract is
  unchanged (#173, #178).
- Image package inspection failures carry optional fixed diagnostic codes, and `database_removed_by_whiteout` is
  reported only when layer replay actually removes the retained dpkg database. Outcomes are unchanged (#173, #186,
  #190).
- In the repository, not the wheel: `docs/cli-capabilities.json`, a command reference generated from the parser
  (#174, #187); `scripts/check_public_cli.py`, an offline baseline for an installed CLI (#180); and a structured
  verification matrix of past evidence (#171, #175).
- Inventory and capture optionally record a supplied flake lock digest/header and a static Nix closure path list
  with per-path presence evidence. Raw input paths and lock contents are omitted. This does not establish closure
  completeness, content identity, an offline run or Jetson compatibility (#197).
- The draft pipeline assessor compares minimum memory in bytes. Other requested resource
  names keep the resource check unknown until their units and comparison rules are defined (#157).

- A Claude Code plugin in `plugin/` (a skill and a `/preflight` command, instructions only) and a marketplace
  manifest in `.claude-plugin/`, kept in step with the CLI by `tests/test_plugin.py`. Not yet announced or listed.
- Device inventory and observation now read JetPack package versions with a `+` build suffix.
  A synthetic `6.2+b77` package reports JetPack `6.2` for engine comparison. Inference still requires hardware (#200).
  Runtime inventory reports an unknown version when any matching installed package has an unrecognised version.
- A static NIM candidate assessor keeps absent model/profile, target, access and offline-cache
  evidence unknown; explicit incompatibilities are rejected and no result claims hardware execution (#165).
- CPU smoke reports Docker exit 125 as an unverified launch. The report records the exit code,
  omits the launch diagnostic and sets `smoke_executed` to false (#49).

## 0.5.2 (2026-12-06)

A stopped or overrunning GPU block gets a bounded clean-up, and a deletion counts only when runc confirms it; if
runc cannot confirm the container is gone, the record says so and the evidence is kept.
See [the release notes](docs/releases/v0.5.2.md).

- Board kit: a stopped or overrunning GPU block gets a bounded attempt to delete its container (Egrit #3540 review).
  `runc_gpu.py` takes `--deadline` (default 110 s) for the whole run and holds its last 30 s back for clean-up:
  library discovery, `runc spec` and `runc run` each get no more than is left before that reserve, a `runc spec` that
  times out is cleaned up, and a SIGTERM leads to an attempt to delete the named container within the reserve before the tool exits, with
  `"stopped": true` in the record. In the kit the `runc-gpu` block's limit is 150 s, with 35 s from its stop signal to
  SIGKILL, and the `runc` block attempts to delete its own container on the way out (25 s). When the kit itself is stopped (an outer
  timeout, Ctrl-C, a closed console), it passes the stop to the running block, waits for its clean-up, leaves it
  unmarked in `done.txt`, and ends the log with `INTERRUPTED` and no checksum line. `KIT_REHEARSE_DEVICE` (a character
  device such as `/dev/null`) stands in for the GPU off a Jetson to rehearse the run and its clean-up; a rehearsal
  never passes. CI stops the GPU block both ways with a slow stand-in runtime on native arm64 and requires no process
  to be left, and no runc instance where the deletion is confirmed. `KIT_ONLY=gpu-container`'s per-command limits now add up to 870 s, with 85 s of
  stop-to-kill grace.
- Board kit: a deletion is reported as done only when runc confirms it (review of #160). After `runc delete --force`,
  `runc state` is asked, and only its answer that the container does not exist counts; the exit status of the delete
  does not. Otherwise `runc_gpu.py` reports `"deletion": "unconfirmed"` with the delete's and the check's results,
  and keeps the state folder and the spec as evidence and as the way back to the container. The `runc` block's
  clean-up kills a delete that ignores TERM (15 s, then 3 s to SIGKILL), checks the same way, and logs one
  `runc clean-up:` line saying gone, still present or unconfirmed. (In 0.5.1 that block's exit trap read the function's
  local variables after they were gone, so its delete never ran; the values are now bound when the trap is set.) CI adds a third case, a stand-in runtime whose
  delete ignores TERM and removes nothing, and requires both blocks to report it as unconfirmed, keep the state and
  leave no process; every assertion in that step now fails the step explicitly.

## 0.5.1 (2026-12-06)

The GPU-in-our-own-container check as a step of its own, for a board session that keeps the full kit offline.
See [the release notes](docs/releases/v0.5.1.md).

- Device inventory records the visible OpenCV version and its explicit CUDA build setting (#115).
- Board kit: `KIT_ONLY=gpu-container` runs only the GPU-in-our-own-container blocks (`device`, `fetch-rootfs`,
  `unpack-rootfs`, `rootfs`, `runc`, `runc-gpu`, `capture`), so a session that keeps the full kit offline can still
  run that check as its own step: their per-command limits add up to 840 seconds (not an elapsed-time cap), the pinned
  base is the only file fetched, and no model is fetched, no engine built, no registry asked and no image pulled. Any
  other `KIT_ONLY` value is refused before anything is recorded. A results log now starts with its mode (`KIT_MODE
  only=... offline=...`): resuming a directory with a different selection or a different `KIT_OFFLINE` setting is
  refused before any evidence changes, so blocks skipped offline are never taken as run; use a fresh `KIT_RESULTS`. A
  log from an earlier kit lacks the network setting and also requires a fresh directory. In this selection capture's
  Docker query is pinned to the board's own socket (`unix:///var/run/docker.sock`), whatever `DOCKER_HOST` or a Docker
  context says, so the pinned base is the only network call. CI runs it with the network on, on native arm64. The
  kit's bytes change, so a kit qualified for a release must be rebuilt.

## 0.5.0 (2026-12-06)

What the first run on hardware asked for: commands that describe where they are before they judge, a record that
can leave the machine, and a board kit that assumes no Docker. See [the release notes](docs/releases/v0.5.0.md).

- A reader that stops early (for example `egrit-preflight device --inventory | head -1`) no longer produces
  "internal error (BrokenPipeError)": the command exits quietly with 141, as a shell reports for a broken pipe.
- Board kit: a `runc-gpu` block and `scripts/runc_gpu.py` (#49), shipped in the kit. On a board with no Docker
  daemon, it starts the pinned Ubuntu base under rootless `runc` with the GPU's character devices (`nvidia*`, `nvhost-*`,
  `nvmap`, `nvsciipc` and `/dev/nvgpu/`; never `nvme*` storage) and the Jetson Linux driver folders that exist bound in, checks inside that each node arrived as a
  character device, and runs `gpu-probe`'s CUDA driver probe on the host's interpreter, started through its own
  loader so the base's C library does not matter. One JSON record (`runc-gpu/1`): `PASS` only when `cuInit` succeeds
  and a device is counted; `REQUIRES_HARDWARE` with no GPU node, when nothing is started; `hardware_verified` always
  false. `--rehearse-device` stands a character device in for the GPU off a Jetson; a rehearsal never passes. `--bundle` and
  `--state` must not exist yet: it creates them and removes only those, and keeps both, with the command to finish
  the job, if a timed-out container cannot be deleted. CI rehearses it on native arm64. Not verified on hardware: the device and folder list is declared from the Jetson
  Linux layout, not observed. The kit's bytes change, so a kit already qualified for a release must be rebuilt.
- `device --container-readiness` reads the local CDI configuration when the NVIDIA Container Toolkit answers and
  Docker's runtime registration is unknown: a bounded `nvidia-ctk cdi list`, graded declared, keeping no raw device
  list (#144). GPU execution still needs hardware.
- The package and report producer version is 0.5.0; synthetic report fixtures are regenerated with it. Their check
  values are unchanged.

- The board kit checks that `timeout` can run the form it needs before writing any result, and refuses to start or
  resume otherwise (#146). A host whose `timeout` could not execute had produced a checksummed run log of blocks that
  never ran. The ordinary kit regression also checks `doctor`'s output and exit status before accepting the checksum.
  Cleanup still works without `timeout`. This changes the kit's bytes, not the wheel's: the release notes carry the
  requalified kit hash.

- `docs/azure-local-thor.md`: how to run Preflight on a Jetson AGX Thor with Microsoft's Azure Local small form
  factor image (2610, preview), from Microsoft's pages read on 2026-12-04, linked from the README. It covers the
  target record's three unstated versions, the `render`, `video` and `docker` groups that just-in-time SSH does not
  set, and how the inventory tells a permission limit from a missing GPU. No change to the tool. Not run on such a
  device.

- One vocabulary for "cannot tell" (#135). `docs/report-contract.md` defines `PASS`, `FAIL`, `UNKNOWN`,
  `NOT_AVAILABLE_HERE` and `REQUIRES_HARDWARE`, the exit status of each, and which command can say which. A check
  that cannot run in this environment (no Docker CLI, no daemon socket, no `nvidia-ctk`, a container around
  `device --observe`) is shown as `[NOT_AVAILABLE_HERE]` with an `available when:` line. Where a Jetson Linux release
  file is readable, no message says "use a physical Jetson". `device --observe` labels each reason of a refusal
  (`missing` in its JSON). **Behaviour change:** `smoke --pull` with no Docker CLI reported `image.pull` as `FAIL`
  (exit 1); it is now `UNKNOWN`, not available here (exit 0, or 3 with `--strict`), like the same limit met without
  `--pull`. `image` with no Docker CLI says that nothing was inspected and no longer advises `docker pull`. No other
  exit status changes. Not verified on hardware: tested against planted environments only.

  Report contract: additive. Optional `availability` and `available_when` on a check, rule 15, one valid fixture
  (`not-available-here`) and three invalid ones. `outcome` keeps its four values; making `NOT_AVAILABLE_HERE` an
  outcome value would need schema version 2 and is left to the maintainer.

- First-run documents (#136). The README's quick start now begins with `device --inventory`, which needs no Docker,
  image or network, then `doctor`, then the image commands; `image` is shown with a real pinned reference, and the
  remaining `IMAGE_REF` placeholders are explained where they appear. Two placeholders that failed with an unrelated
  shell error when pasted (`<digest>`, `<ref>`) are gone. The install section gains "Verify the wheel": two commands
  to compare a downloaded wheel with the `- Wheel SHA-256:` line of its release notes, and the route for a machine
  with no `pip`, where the wheel runs unpacked; that route was run once on hardware (2026-12-04). Release notes
  after 0.4.0 must carry the same section: the Release workflow runs `scripts/check_release_notes.py` and fails
  without it. No change to the tool.

- `docs/a-board-you-do-not-control.md` (#132): a guide for a session on a hosted board, a lent kit or someone
  else's bench, written from the first hardware session and linked from the README. It names no supplier.

- Scope and environment identity (#131), optional fields on report version 1. Each inventory fact that was read
  carries `scope` (`device`, `environment`, `image`, `declared-target` or `unknown`) and a `scope_reason` where it is
  not obvious; a fact not read carries none. The inventory, `device --json`, `device --observe`, JSON reports from a
  live run and `capture` carry an `environment` block whose `id` is a SHA-256 of the host name, boot id and start
  time, naming its inputs and including none of them. Report checks from a live run carry `scope`. The schema accepts
  both; committed fixtures and examples are unchanged. Not yet verified on hardware.

- `capture` (#129) runs the read-only commands once and writes one bundle that can leave the machine: a file per
  step, a manifest recording each step that did not run with its reason, the environment it ran in, and `SHA256SUMS`.
  It prints a single hash line for the bundle and a footprint of every path it wrote. `--paste` prints the bundle as
  narrow, numbered, checksummed lines, and `capture --restore` rebuilds it byte for byte or names the damaged line. No
  network use, no install, no privileged operation; `image` reads the local Docker only.

- `target --from-profile PROFILE` reads a vendor target profile (#128), the one vendor-side format of record. A
  profile with any problem is refused whole with every reason; otherwise the command prints the declared target record
  it supports for `image --target`, naming the profile and every source, and never promotes a fact to observed. The
  bundled `target-reference/1` files `assess` reads are documented as maintainer-curated package data, not a vendor
  input format.

- `engine --record ENGINE [-o FILE]` writes the build record on the building machine (#127): it hashes the engine
  file (never loads or runs it) and fills `module`, `jetpack`, `l4t` and `tensorrt` from the readers `device
  --inventory` uses, each with its source; a fact it cannot read is `null` with the reason and compares `UNKNOWN`.
  The record states that it says where and when the facts were read, not where the engine was built. Hand-written
  records still work.

- `target --list` lists every bundled record with its source and retrieval date, and `target --nearest` (from this
  device, or `--l4t X.Y.Z`) names the bundled records either side of an unlisted Jetson Linux with their differences
  field by field (#130). Neighbours only: the device's JetPack stays `UNKNOWN` and exit statuses are unchanged.

- Board kit, first part (#122): `scripts/run-kit.sh` runs every command in time-boxed blocks with one hashed results
  file, resumes after an interruption and with `--clean` removes only what it created; `examples/kit/` holds a v2
  workload, a pack signed with a discarded test key and its trust roots, an engine build-record template and pinned
  image references, each read by a test; `scripts/build_kit.py` builds a reproducible kit tarball. A new CI job runs
  the kit and ShellCheck on a native arm64 runner.
- Board kit, the rest (#122): the kit no longer assumes Docker. It checks which hosts answer, fetches Ubuntu Base
  22.04.5 and a small public ONNX model from pinned public addresses and keeps each only if its SHA-256 matches,
  starts that base in a user namespace and under rootless `runc`, builds a TensorRT engine where `trtexec` exists, and
  uses `engine --record` and `capture` where the installed Preflight has them. `KIT_OFFLINE=1` stops every fetch.
  `scripts/build_kit.py` writes an uncompressed `.tar`, and the release workflow now needs a `- Kit SHA-256:` line in
  the release notes, rebuilds the kit from the qualified wheel and publishes it beside the wheel only if the hash
  matches. CI also rehearses the kit in a container with every capability dropped.

- `device --container-readiness`: when no Docker daemon answers, `nvidia.runtime` says so (no daemon reachable,
  permission denied, timed out, or no Docker CLI) instead of describing a daemon that is not there, and points to
  `device --inventory` for GPU device nodes passed in directly (#49). Still `UNKNOWN`; check ids unchanged.

- First-run fixes (#120). **Behaviour change:** `report` prints a text summary unless given `--json`; before, it
  printed the JSON report to standard output by default. `-o FILE` still writes the JSON report. The quick-start
  placeholder `IMAGE_REF` is named and nothing runs; `image`, `target` and `pack` with no arguments print a short usage
  (`target` lists its releases); a missing input file in `assess`, `engine` and `verify` is one plain sentence instead
  of `[Errno 2]`. The README says that `image` and `report` leave Docker's `~/.docker` state behind.

- `doctor` gives a useful answer in every environment (#120). It opens with the environment it can always read (board,
  Jetson Linux, container marker, openable GPU device nodes, container runtimes on `PATH`, unprivileged user
  namespaces) and ends with the commands usable here. **Behaviour change:** a missing Docker CLI, or no daemon socket at
  all, is now `UNKNOWN` (an environment limit), not `FAIL`, so `doctor` exits 0 there without `--strict` and 3 with
  it; a daemon that refuses (permission denied) or fails stays `FAIL`. Advice no longer mentions `sudo` where it cannot
  work. A native arm64 Linux host with no daemon reports `linux-arm64-native` instead of `unsupported-host`, and on a
  Jetson `jetson.gpu` points to `gpu-probe` instead of "use a physical Jetson". Check ids and report schema version 1
  are unchanged; the environment and the usable-commands list are in the text output only.

- `device --inventory`: more read-only facts from the list on #115, additive under the inventory: `swap_total_bytes`,
  `cudnn` and `vpi` package versions, `cameras` (`/dev/video*` names, nothing opened, with a summary line),
  `usb_devices` (a count only) and `limits` (soft `RLIMIT_NOFILE` and `RLIMIT_NPROC`). Tested with planted files; not
  yet verified on hardware (#115).

- `device --json` carries the installed CUDA runtime and TensorRT library package versions under `runtimes`, with each
  query's source and status under `runtime_sources`, so `image --target` compares them (report schema version 1
  unchanged). The README states that the comparison is at major version, why a release page's CUDA `12.6.10` and a
  board's `12.6.68` agree, and that no public NVIDIA page lists Jetson Linux 36.4.7 (#123).

- `device --observe` inside a container: when `/etc/nv_tegra_release` is a read-only bind mount from a block device, a
  partial observed record carries Jetson Linux alone (`observation.partial: true`, JetPack and board not recorded).
  Without that evidence the refusal is unchanged. `device --inventory` gains a `host_file_mounts` fact with the same
  evidence as counts. Tested with fixture mountinfo files; not yet verified on hardware (#121).

- `device --inventory`: a `telemetry` fact, additive under the inventory (report schema version 1 unchanged). It says
  only whether `tegrastats` yields a record from this process, in one sample bounded at 3 seconds; the sampled values
  are discarded and never recorded. The plain summary gains a "Read board telemetry" line. Tested with a scripted
  runner and a stand-in process that is killed and reaped; not yet verified on hardware (#114).
- README: a section on what the tool adds over typing the commands yourself: twelve points, each checked against the
  tool as released. Its note of two known gaps (#119, #120) is gone now that both are fixed.
- README and `docs/verification.md`: the first run on Jetson hardware (2026-12-04, a hosted Orin Nano developer kit),
  with what ran, what did not, and what it does not establish.

## 0.4.0 (2026-12-04)

The execution-context summary for `device --inventory` (#115, first slice). See
[the release notes](docs/releases/v0.4.0.md).

- `device --inventory`: execution-context facts, additive under the inventory (report schema version 1 unchanged):
  `container`, `capabilities`, `admin_without_password` (only with the new `--check-sudo`, which runs `sudo -n true`
  and nothing else), `python_environments`, `container_runtime`, `gpu_device_nodes`, `clock` and `shm_total_bytes`.
  Without `--json` a plain summary of what this environment lets you do is printed first. All read only; nothing is
  installed, started or changed. Tested with planted files and a scripted runner, including the hosted container case
  of 2026-12-04; not yet verified on hardware (#115). With `--strict`, `admin_without_password` left unchecked counts as
  unknown, like every other unknown fact.
- `device --inventory`: a path that cannot be read stays uncertain rather than absent, and a GPU device path that is
  not a character device is reported as such and never opened (#117).
- The package and report producer version is 0.4.0; synthetic report fixtures are regenerated with it. Their check
  values are unchanged.

## 0.3.0 (2026-12-04)

Target-record packs, an open offline verifier for signed packs and receipts, a report that names the pack entry it
checked, and `device --observe`. Prepared on 2026-12-01 and requalified on 2026-12-04 at a later commit before any tag;
the entries that were `Unreleased` are part of this version. See [the release notes](docs/releases/v0.3.0.md).

- Examples: `examples/target-agx-orin-64gb-jetpack-6.2.3.json`, JetPack 6.2.3 (Jetson Linux 36.5.2, CUDA 12.6.10,
  TensorRT 10.3.0) named for the Jetson AGX Orin 64GB module, `module_id` `jetson-agx-orin-64gb`. Declared from
  NVIDIA's pages read on 2026-12-03, not read from a device. No code, schema or report change.
- Report contract: the reader requires the existing v1 image field and checks the types of its reference and platform list before making a consumer view. Valid documents, generated fixtures and the schema are unchanged.
- Report contract: the reader checks the existing v1 host, Docker and target block types before projecting evidence. Unavailable Docker versions still use null. Writers and the schema are unchanged.

- Add a separate offline assessment for Serval Nano payload candidates.
- Offline target assessment version 2 (`egrit-preflight.target-assessment/2`, workload
  `egrit-preflight.target-workload/2`), additive beside version 1 (#71): the target is read from a sourced reference
  file whose unknowns (board and BSP revision, payload memory, accelerator and container runtime) are listed in every
  result's `unresolved`; mandatory and optional accelerator runtimes are declared separately; host or emulated CPU
  evidence keeps its execution location and board evidence is refused; a missing memory bound is `unresolved`, not a
  bench candidate; an unknown `--configuration` exits 2. Version 1 and its fixtures are unchanged
  ([docs/target-assessment.md](docs/target-assessment.md)).
- Target assessment version 2 keeps the root OCI index as provenance, additively: an optional workload key
  `index_digest` is validated, echoed in `workload` and returned as a top-level `index_digest` only when the workload
  has the key, so documents without it are unchanged. It is never the image digest, which stays the selected runnable
  `linux/arm64` child; an attestation sibling (`unknown/unknown`) is never selected, and an index digest equal to a
  child's digest is refused (#71).
- `egrit-preflight device --observe [--json]` writes a target record graded `observed`, read from the device's own
  files, with each source's SHA-256 and the collection time. A container marker, a non-aarch64 host or any missing
  fact refuses it with every reason and exit 3. `image --target` reads it and still grades `target.*` checks
  `declared`; report schema version 1 is unchanged. Tested with planted files only, not on a physical Jetson (#3).
- Device reading refuses what it cannot read cleanly: a malformed observed board name (#86), a JetPack package
  record whose status calls for reinstallation or whose output is incomplete (#108, and in `device --observe`, #109),
  conflicting or malformed `nvpmodel -q` output (#110) and invalid `/proc/meminfo` records (#112) all stay unknown or
  refuse, never a guessed value.
- `report --local-only` (#85): Linux and a digest-pinned image only, the system Docker socket, no Buildx, registry
  lookup or image save. Its Linux metadata must be explicit (#88), and an ambiguous local image inspection stays
  unconfirmed (#106). Default reports are unchanged.
- `egrit-preflight engine` compares recorded engine build facts with a device inventory, offline, with a streamed
  SHA-256 binding (#94; [docs/engine-comparison.md](docs/engine-comparison.md)).
- Declared EDGX Sterna and Morus references, assessed offline (#90). Saved version 2 assessments must name their
  target and configuration (#111).
- A built report keeps a detached copy of its evidence, so later changes to its inputs cannot rewrite it (#107).
- Smaller hardening: ARM64 Docker readiness stays unknown for a non-Linux daemon (#78); a malformed
  `SOURCE_DATE_EPOCH` is refused before any report is made (#79); the report reader refuses non-array attestations
  and matches the existing schema for provenance status (#81, #96); every applicable vendor equivalence statement is
  checked (#87); `device --strict` help says a zero exit is not hardware verification (#104).

- An open, offline verifier: `egrit-preflight verify pack|receipt FILE --trust-roots FILE`. A pack is ES256
  (DER, unpadded base64url) over its canonical body; a receipt is Ed25519 (standard base64) over its body without
  `signature`. Keys are bound to one role each; a revoked key fails everything it signed. The signature library is
  the optional extra `egrit-preflight[verify]`; without it the answer is `UNVERIFIABLE`, never a pass
  ([docs/verifier.md](docs/verifier.md)). A new CI job runs the verifier tests with test keys.
- Target-record packs (`egrit-preflight.target-pack/1`): several target records in one dated file with a content
  digest. `egrit-preflight pack FILE` checks a pack offline and lists or prints its records; `image` and `report`
  take `--target PACK --target-id ID` and `--target-pack-sha256`. An expired or not-yet-valid pack makes
  `target.record` and every target comparison `UNKNOWN`; an altered, malformed or wrongly pinned pack makes
  `target.record` `FAIL`. Each refusal has a fixed reason ([docs/target-pack.md](docs/target-pack.md)). A single
  record loads as before. `image` and `report` read a pack's digest and dates, not its signature; `verify pack`
  checks the signature. Report schema version 1 is unchanged.
- Report: `target.record.pack` names the pack entry checked (`pack_id`, `record_id`, dates, the declared
  `content_sha256` and the read file's `archive_sha256`), and `provenance.inputs.target_record_sha256` now comes from
  the same read of the `--target` file as the checks, not a second read. Additive (report contract rule 14).
- An unusable `--target` file no longer reads as "No target record supplied" in the target comparisons.

## 0.2.1 (2026-11-30)

CUDA and TensorRT read from the image's own package database. The published wheel is the qualified one: the Release
workflow builds at the epoch the [release notes](docs/releases/v0.2.1.md) record and refuses any other wheel hash.

- Release: the Release workflow reads the build epoch and the qualified wheel SHA-256 from `docs/releases/<tag>.md`,
  builds at that epoch and publishes nothing if the wheel differs. `CONTRIBUTING.md` describes the two lines.

- Report contract: synthetic report fixtures are regenerated for producer version 0.2.1, as the contract policy
  requires for a version bump. Only `tool.version` and `provenance.generated_by` change; schema v1, its reader,
  check meanings and evidence grades are unchanged (compatible producer metadata, no breaking contract change).

- `image` and `report`: for a local image, the CUDA and TensorRT runtime versions are also read from the image's Debian package database (`/var/lib/dpkg/status` and `status.d`), by streaming `docker image save` and applying the layers in order with their whiteouts, without pulling, extracting or running anything. Recognised packages are `cuda-cudart-<major>-<minor>` and `libnvinfer<major>`. NVIDIA's JetPack base image installs both but sets no `CUDA_VERSION` or `TENSORRT_VERSION`, so `runtime.cuda` and `runtime.tensorrt` were UNKNOWN for images built on it. Each check's `detail` now names the image's source (`declared`, `observed_in_image`, `both` with `agree`, or `unknown` with the reason); a disagreement between the environment and the package is UNKNOWN, never resolved. Report contract: additive (new `detail` content only). The schema file, the reference reader, schema version 1 and check evidence grades are unchanged; `runtime.*` stays `declared`. The report fixtures are regenerated. Registry-only inspection still reads no layers.
  The reader honours root and parent opaque whiteouts and POSIX paths, matches package architecture to the inspected image, and refuses malformed or ambiguous indexes. File-count limits stop before reading excess database files, and one 64 MiB/8,192-entry budget bounds retained metadata across the entire export; exceeded limits remain UNKNOWN. No image is executed. The reader change did not change the version or create a release tag.

- Bundle the sourced JetPack release records and export one with `target --jetpack VERSION`. The missing-target advice works from an installed package without a source checkout. Report v1 and check verdicts are unchanged.

- `docs/verification.md` records the 0.2.0 upload to PyPI and a clean pip and pipx install of it. No code change.

## 0.2.0 (2026-11-29)

Adds commands that run on the Jetson itself. None of them has run on a physical Jetson yet (#3, #49). Published on PyPI on 2026-11-29.

- Use absolute, revision-pinned project documentation links in the package description so they resolve on PyPI.

- Add consent-gated `gpu-probe` with pinned ARM64 image, NVIDIA-runtime/CDI access, bounded execution and cleanup (#49). Its separate diagnostic covers driver initialisation and enumeration. Physical validation remains pending.

- Add opt-in `device --container-readiness` for bounded NVIDIA Toolkit and Docker runtime inspection (#49).

- Add opt-in `device --inventory` with sourced installation/resource facts and runtime target export (#48).

- Added `device` to read installed JetPack and Jetson Linux versions and export an image target record with `--json`.

- Declared JetPack 7.2 and Jetson AGX Thor developer-kit target examples, sourced from NVIDIA's release page on 2026-11-26. The existing reader and report schema are unchanged; no installed device, Azure Local image or GPU compatibility is established.
- Vendor target profile reader: reject omitted provenance keys, including an observed statement or equivalence without `source_url`, before assessment or export can raise `KeyError` (#33). Explicit `null` remains valid where the existing profile schema allows it. Report v1 is unchanged.
- Vendor target profile, `profile_version` 1: a separate companion record for one identified hardware and software configuration, with a schema (`schema/vendor-target-profile.schema.json`), a reference reader (`egrit_preflight.profile`) and synthetic fixtures (#33). Additive: no CLI command reads it, and report schema v1, the consumer allowlist and the example target records are unchanged. A missing, contradicted or wrong-revision value gives UNKNOWN, an export to a `--target` record is always `declared`, and no hardware compatibility is established. See `docs/vendor-target-profile.md`.
- Conflicting L4T declarations in an image tag and its `L4T_VERSION` environment now give `target.l4t` UNKNOWN instead of silently preferring the tag (#33). Report schema v1 is unchanged; matching declarations and single-source comparisons keep their existing results. No hardware compatibility is established.

## 0.1.0 (2026-11-13)

First release. Standard library only, Python 3.9 or later, Apache-2.0. Published on PyPI on 2026-11-22 (#4).

- Release workflow: a `pypi` job can upload the same wheel and sdist to PyPI by trusted publishing, in the `pypi`
  environment, running no build code and storing no token. Trusted publishing was configured for the 0.1.0
  upload on 2026-11-22 (#4).
- `report -o FILE`: the help now says what the command does. The report is written to the file and a short summary is
  printed; with `--json` the whole report is printed to standard output as well. No behaviour changes: the file, the
  output and the exit codes are as before. The README quickstart and `docs/where-it-fits.md` drop `--json` from their
  `-o` commands, so a first run no longer fills the terminal with JSON; the file they write is unchanged (#30).
- Report: a target record may name its Jetson module with an optional `module_id` (for example
  `jetson-orin-nano-8gb-devkit`), carried as `target.record.module_id` and added to the consumer allowlist. Additive:
  schema version 1 is unchanged, reports without the key stay valid, and no check is added or changed. A malformed
  value is `null` and contract rule 13 refuses a report that carries anything else. `examples/target-orin-nano-jetpack-6.2.json`
  now states its module, so its hash changes; the report fixtures are regenerated. A consumer comparing a device
  result with a report can now tell one Jetson module from another.
- `doctor`: the `jetson.gpu` detail now says "ARM64 user-space emulation or a native ARM64 run does not provide a
  Jetson GPU". It used to mention only emulation, which is wrong on Apple Silicon and native ARM64 Linux, where nothing
  is emulated. Text only; no outcome changes. The report fixtures are regenerated (#5).
- Docs: the README quickstart `smoke` example now includes `--pull`. On a machine without the image, `smoke` without it
  reports `smoke.arch: UNKNOWN` (#5).
- Docs: `docs/where-it-fits.md` no longer links Egrit's Preflight journey guide, which is not public yet and did not open; the page says it will be linked when the guide is public. Nothing else in the section changes.
- Docs: `docs/where-it-fits.md` replaces "Optional: keeping a report with a plan" with "Optional: Egrit alongside
  Preflight": what Egrit's separate, optional client can do around this tool (return one of these target records
  unchanged, list what sharing a report would send, keep reviewed reports in a local plan) and a link to Egrit's own
  guide, labelled not available yet until that client is public. The README and `examples/targets/README.md` point
  to it, and `tests/test_docs_commands.py` follows the new heading. The standalone CLI path is unchanged; no command
  of Egrit's is documented here.
- Docs: `docs/target-example.md` records one real `image` run with `--target examples/target-orin-nano-jetpack-6.2.json`
  against `dustynv/l4t-pytorch:r36.4.0`, pinned as `name:tag@sha256:<digest>`, on 2026-10-31: `target.architecture`,
  `target.jetpack` and `target.l4t` PASS (declared), `runtime.cuda` and `runtime.tensorrt` UNKNOWN because the image
  declares no versions. It explains why keeping the tag beside the digest is what lets `target.l4t` be compared. The
  report is `docs/example-target-report.json`, and `tests/test_contract.py` now checks it against the contract (#22).
- `image` and `smoke`: the `reference.pinned` remediation now says `name:tag@sha256:<digest>` instead of
  `name@sha256:<digest>`, and `--image` help and the README say the same. The L4T release is read from the tag when the
  image does not set `L4T_VERSION`, so advice that dropped the tag also dropped the `target.l4t` comparison. Text only;
  no outcome changes. The `mutable-tag.json` fixture is regenerated (#22).
- Examples: a declared target record for JetPack 6.2.3 (Jetson Linux 36.5.2, CUDA 12.6.10, TensorRT 10.3.0), relayed from NVIDIA's release pages as read on 2026-10-29 and flagged for a maintainer re-read; no code change.

- Security review of 2026-10-30 (the code changed since the review of 2026-10-26), all findings fixed:
  - Report contract (additive, `schema_version` stays 1): new rule 12. `image.architecture`, `image.platforms` and
    attestation `predicate_types` come from a registry and are exported by the allowlist, so the reference reader now
    requires them to be short tokens; before, an escape sequence or a 3000-character architecture in a registry config
    was accepted and exported. One new invalid fixture, `architecture-control-chars.json` (6 valid, 30 invalid).
  - `image`: an architecture, platform part or label key that is not a short token is not copied (it reads as not
    established); at most 32 labels are kept. Digest-named tags are probed only when the image itself was found, so a
    missing image no longer gets `image.sbom` PASS from a `.sbom` tag, and an unreachable registry costs no extra
    timeouts.
  - Reports are written as ASCII JSON, so C1 controls and bidi overrides are escaped, as `docs/security.md` said.
  - Release workflow: the job that can write runs no build code; the build backend is pinned
    (`.github/release-constraints.txt`); a tag that is not on `main` is refused.
  - `docs/security.md` now describes the image config read and the tag probes.
- Examples: `examples/targets/` holds a declared target record for JetPack 6.2.1, 6.2, 6.1 and 5.1.8, each with the
  Jetson Linux, CUDA and TensorRT versions from NVIDIA's release page and the date it was read (2026-10-30). The
  folder README indexes them and says how to add a release. `examples/target-orin-nano-jetpack-6.2.json` keeps its
  values and now cites the 6.2 page instead of "not re-checked". The no-target `remediation` points at the library
  (text only; no outcome changes). `tests/test_examples.py` checks every record loads, cites an NVIDIA page with a
  date, compares cleanly against an arm64 image and is indexed (#10).
- Docs: `docs/l4t-example.md` records one real `image` run against `nvcr.io/nvidia/l4t-jetpack` pinned by digest,
  from the `L4T inspect` workflow on 2026-10-30: architecture PASS from the config, SBOM PASS from the digest-named
  tag, nothing pulled, `jetson.gpu` REQUIRES_HARDWARE. It states what a registry read does not establish. The report
  is `docs/example-l4t-report.json`; `docs/verification.md` records the run (#2, public repository).
- CI: a manually triggered `L4T inspect` job (`workflow_dispatch`) inspects one digest-pinned NVIDIA L4T image from
  its registry on an Ubuntu runner, which has the Docker and network the development sandbox lacked. It pulls and
  runs nothing, asserts only what must hold off-device (`jetson.gpu` REQUIRES_HARDWARE, `hardware_verified` false,
  the digest read equals the one given) and uploads the `image` output and the JSON report as the evidence for the
  documented example (#2, public repository).
- Report contract (additive, `schema_version` stays 1): `image` UNKNOWNs say what to supply. The four checks that run
  without a target record carry a `remediation` naming `--target` and the example record. When the image was read
  only from its registry manifest, `runtime.cuda`, `runtime.tensorrt` and `target.l4t` say the version was not read
  there (declared dependencies come from a local image only) and give the `docker pull --platform linux/arm64`
  command, instead of "Image declares no CUDA version" from a path that never read the image. Text and
  `remediation` only: no new check id, no outcome changes. Fixtures regenerated (#9, public repository).
- `image`: for a single-platform registry manifest (NVIDIA's L4T images), the image config is now read with
  `docker buildx imagetools inspect --format '{{json .Image}}'`, a small JSON document and not a layer, so
  `image.architecture` is PASS or FAIL (observed) and the declared CUDA, TensorRT and L4T versions are reported as
  the local path reports them. When the config cannot be read, `image.architecture` stays UNKNOWN with its
  remediation. Nothing is pulled; `jetson.gpu` stays REQUIRES_HARDWARE. Not yet run against a real registry
  (`docs/verification.md`) (#7, public repository).
- `image`: SBOM, attestation, signature and VEX artefacts published as digest-named tags (`REPO:sha256-<hex>.sbom`
  and so on, the sigstore convention NVIDIA's l4t images use) are now found when no BuildKit attestation manifest is
  listed. Their manifests are read, never their contents. A `.sbom` tag makes `image.sbom` PASS (`declared`); a
  `.att` tag is named in `image.provenance`, which stays UNKNOWN because its predicate type is not read; a `.sig` tag
  is recorded with `signature_verified` still `false`. `image.provenance.status` keeps its existing values; the found
  tags are recorded under a new, additive `image.provenance.tag_artifacts`. Images with neither style are unchanged
  (#8, public repository).
- Report contract (additive, `schema_version` stays 1): new rule 11. The reference reader rejects a report whose
  `checks` is empty, one with no `jetson.gpu` check, and one whose `requires_hardware` leaves out `jetson.gpu`. Before,
  `checks: []` with `overall: PASS` was accepted: a report that checked nothing read as a clean pass. A
  `requires_hardware` without `jetson.gpu` was already rejected by rule 3 whenever the check is present; the new rule
  gives it a clearer message. Three new
  invalid fixtures, `checks-empty.json`, `gpu-check-missing.json` and `requires-hardware-without-gpu.json` (6 valid,
  29 invalid); the schema alone accepts all three. Every report the tool writes is still accepted (#45, from #33
  rule 2).
- Report contract (additive, `schema_version` stays 1): rule 2 now also requires every `jetson.gpu` check to carry
  `evidence: "none"`, the only value the writer emits. Before, a `jetson.gpu` check marked `observed` or `declared`
  was accepted and could read as GPU evidence. One new invalid fixture, `gpu-check-observed.json` (6 valid, 26
  invalid); the schema alone accepts it. Every report the tool writes is still accepted (#44, from #33 rule 1).
- Report contract (additive, `schema_version` stays 1): `load_report` no longer raises `UnicodeEncodeError` on text
  holding a lone surrogate; it returns `(None, ["report is not valid UTF-8 text"])`, as for any other unreadable
  input. Bytes input was already unaffected, and no valid report is affected. The PF-2 generator now includes such
  text (#39, found by the independent review of #37).
- Report contract (additive, `schema_version` stays 1): new rule 10. Additive in the sense the earlier rules 2 to 6
  are: the reference reader is tightened beyond the schema and nothing the writer emits changes. The reference reader `check_report` now validates each
  `uncertainties` entry (an object with a valid `id`, a `section`, a `summary`, and an `outcome` of `UNKNOWN` or
  `REQUIRES_HARDWARE`) and requires the entries to list each `UNKNOWN` and `REQUIRES_HARDWARE` check once per id and
  outcome. Before, any entry was accepted and `allowlisted_view` exported its `outcome`, so a word such as `VERIFIED`
  reached a consumer. Two new invalid fixtures, `uncertainty-outcome-verified.json` and `uncertainties-emptied.json`
  (6 valid, 25 invalid); both pass the schema alone, which requires only the four keys. Every report the tool writes
  is still accepted; a hand-made report whose `uncertainties` disagree with its checks is now rejected (#32, found by
  the PF-4 property check).
- Report contract (additive, `schema_version` stays 1): the reference reader `check_report`, and so `load_report`, no
  longer raises `TypeError` on a check whose `outcome` is a list or object, or on a `requires_hardware` holding a
  non-string; both now return a rejection (`outcome must be one of ...`, `requires_hardware must be an array of
  strings`), as rules 1 to 5 of "Reading a report" promise. Two new invalid fixtures, `outcome-not-a-string.json` and
  `requires-hardware-not-strings.json` (6 valid, 23 invalid). The schema already rejected both shapes, so no report
  the schema accepts is rejected (#31, found by the PF-2 property check).
- Docs: [design note](docs/target-neutral-design.md) on targets other than an ARM64 Jetson. Report `schema_version` 1
  is unchanged and an ARM64 `PASS` is never read as an x86-64 or Jetson GPU result. Synthetic x86-64 CPU and Jetson
  target descriptions in `tests/fixtures/targets/`, tested offline. No change to the tool or the report.
- `image` and `report`: a `--target` record's `architecture` is now compared. Anything but `aarch64` or `arm64` gives a
  new check `target.architecture`, `FAIL` graded `declared`, because the report is about linux/arm64 only; `aarch64`
  or `arm64` gives `PASS` graded `declared`; an absent architecture adds no check.
- Report contract (additive, `schema_version` stays 1): new check id `target.architecture`. The reference reader
  `check_report` now rejects a `target.architecture` other than `linux/arm64`, which the schema already required (rule
  9), with a new invalid fixture `target-architecture-not-arm64.json` (6 valid, 21 invalid). No report the schema
  accepts is rejected.
- Release workflow: pushing a `v*` tag builds the wheel and sdist, checks the tag against `__version__` and
  that `docs/releases/<tag>.md` exists, and publishes a GitHub release carrying both and those notes.
  `docs/releases/v0.1.0.md` states what the release cannot verify. `CONTRIBUTING.md` gains the release
  procedure (#6, public repository).

Prepared on 2026-10-26 in the private development repository and not tagged then; everything above was added before
the first tag.

- `doctor`: host, Docker, Buildx and the ARM64 route (Linux x86_64 with QEMU, native Linux ARM64, Intel Mac emulation,
  Apple Silicon). Read-only; never registers QEMU for you.
- `image`: architecture, digest, declared CUDA/TensorRT/L4T versions and SBOM/provenance attestations the registry lists,
  compared with an optional target record. Reads manifests only; missing data is `UNKNOWN`.
- `smoke`: one allowlisted CPU-only linux/arm64 test (`arch`, `os-release`, `python-import`) in a locked-down container,
  only with `--yes`, only for a digest-pinned image unless told otherwise.
- `report`: one JSON document with a schema; reproducible under `SOURCE_DATE_EPOCH`.
- Outcomes are `PASS`, `FAIL`, `UNKNOWN` and `REQUIRES_HARDWARE`. A passing ARM64 test is never reported as CUDA,
  TensorRT or Jetson GPU compatibility.
- No account, no telemetry, no network connections of its own.
- Report contract (`schema_version` 1): documented in [docs/report-contract.md](docs/report-contract.md), with a stricter
  schema, a reference reader (`egrit_preflight.contract`), a consumer allowlist, 6 valid and 20 invalid fixtures, and a
  compatibility policy. The report gains `hardware_verified`, always `false`, so a `PASS` in `overall` cannot be read as a
  device result.

Security: an independent AI review found twelve issues (raw `docker info` in reports, writable image volumes, unbounded
output capture, terminal escape sequences, crashes on malformed input, among others). All are fixed and tested; see
[docs/security.md](docs/security.md).

Not verified: any real Jetson; Docker Desktop on macOS; rootless Docker; a daemon whose default runtime is `nvidia`;
any NVIDIA image. Not on PyPI yet: install from source.
