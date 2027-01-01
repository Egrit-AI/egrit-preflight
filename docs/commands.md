# Commands

Every command, its options and what its answer does and does not establish. The outcomes and exit codes are in the
[README](../README.md#outcomes-and-exit-codes).

## Each command

- `doctor`: host OS/architecture, Docker CLI, daemon, Buildx and the ARM64 route: Linux x86_64 with QEMU, native Linux
  ARM64, Intel Mac with Docker Desktop emulation, Apple Silicon (ARM64 containers in Docker's VM). Read-only. If QEMU
  is missing it prints the manual recipe and runs nothing. It first prints what it can always read: the board and
  Jetson Linux release, whether a container marker is present, which GPU device nodes open (read-only, closed at
  once), which container runtimes are on `PATH` (`docker`, `podman`, `nerdctl`, `ctr`, `runc`, `crun`, `apptainer`;
  present, not tested) and whether unprivileged user namespaces are allowed (read from
  `/proc/sys/user/max_user_namespaces` and `/proc/sys/kernel/unprivileged_userns_clone`; none is created). No Docker
  CLI, or no daemon socket at all, is an environment limit reported as `NOT_AVAILABLE_HERE` (`UNKNOWN` in JSON), not `FAIL`; a daemon that is there
  but refuses or fails stays `FAIL`. Advice never mentions `sudo` where it could not work (inside a container, without
  `sudo` on `PATH`, or with `NoNewPrivs` set). On a Jetson it never sends you to a physical Jetson. It ends with "You
  can use here" and "Not available here", naming the commands that can work in this context. It never installs,
  starts or changes anything.
- `target --jetpack VERSION`: prints a bundled, declared target record to standard output without Docker or network access.
- `target --board edgx-sterna` or `target --board edgx-morus` (not yet in a release): the same for one EDGX board, from
  EDGX's published page as read on 2026-12-02. The page does not give the installed JetPack, Jetson Linux, CUDA or
  TensorRT, so each comparison with them stays `UNKNOWN` until you write the installed versions into the saved file;
  the record lists what to confirm. Naming a board is not a compatibility result, and nothing here ran on one:

  ```bash
  egrit-preflight target --board edgx-sterna > edgx-sterna.json
  egrit-preflight report --target edgx-sterna.json --image REPO/NAME:TAG@sha256:DIGEST -o report.json
  ```
- `target --from-profile PROFILE`: reads a vendor target profile, refuses it whole with every reason if anything is
  wrong, and otherwise prints the target record it supports for `image --target`, graded `declared`, naming the profile
  and every source used. What the profile does and does not establish goes to standard error.
- `target --list [--json]`: every bundled record, with JetPack, Jetson Linux, CUDA, TensorRT and the source and
  retrieval date of each, then the boards `--board` takes. `target --nearest [--l4t X.Y.Z] [--json]`: the bundled records either side of this device's
  Jetson Linux (or the version given), with each field set against the device's. A neighbour is never this device's
  release: JetPack stays `UNKNOWN`, and no command uses a neighbour unless you export it with `--jetpack`, as a
  declared record. For a board on Jetson Linux 36.4.7, which no bundled record covers:

  ```bash
  egrit-preflight target --nearest --l4t 36.4.7
  ```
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
- `report [--image REF] [--smoke --yes] [--pull] [--json] [-o FILE]`: the above as one JSON document (printed with `--json`, written with `-o`; otherwise a text summary)
  ([schema](https://github.com/Egrit-AI/egrit-preflight/blob/b8b38552be16019426ba95b1f831fe1ad73995ea/schema/report.schema.json), [example](https://github.com/Egrit-AI/egrit-preflight/blob/b8b38552be16019426ba95b1f831fe1ad73995ea/docs/example-report.json)). Set `SOURCE_DATE_EPOCH` for byte-identical
  output. The report itself is always JSON. With `-o FILE` it goes to the file and the terminal gets a short summary;
  `--json` prints the whole report to standard output, with or without `-o`. With neither, a text summary is printed.
- `capture [-d DIR] [--image REF@sha256:DIGEST] [--engine FILE --build-record FILE --engine-target FILE]
  [--workload FILE --assess-target TARGET] [--paste]`: runs `device --inventory` and `device --container-readiness`,
  and the other steps where their inputs are given, once, and writes one new directory: a JSON file per step that ran,
  `manifest.json` (what ran, what did not and why, and the environment: container or not, the container marker's
  time, hashed host name and boot id) and `SHA256SUMS`. It prints one hash line, `capture sha256:<hex> DIR`, the
  SHA-256 of `SHA256SUMS`, so a person who can copy only one line can still tie a later copy of the bundle to the run.
  It ends with a footprint: every path it wrote, and that it installed nothing and used no network. `image` here reads
  only the local Docker, never a registry. `--paste` also prints the bundle as numbered, checksummed lines under 80
  characters, for consoles with no file export; `capture --restore FILE -d DIR` rebuilds a byte-identical bundle from
  them, or fails, writes nothing and names the damaged line:

  ```bash
  egrit-preflight capture --paste
  egrit-preflight capture --restore pasted.txt -d bundle
  ```

## What version is my Jetson running?

Run `egrit-preflight device` directly on the Jetson host, including over SSH. It reads Jetson Linux (L4T)
from `/etc/nv_tegra_release` and JetPack from the installed `nvidia-jetpack` package. Each missing version
prints as `UNKNOWN`. A minimal installation can have a known L4T version without the JetPack metapackage.
A laptop or container reads its own filesystem. No Docker, network or sudo is needed.

Save a target record with `egrit-preflight device --json > my-jetson.json`. It also carries the installed CUDA runtime
and TensorRT library package versions under `runtimes`, with each query's source in `runtime_sources`. Copy it to your
build machine and pass it to `image --target my-jetson.json` alongside your usual `--image` argument. Missing versions
are JSON null. Image comparisons treat the saved values as declared. Add `--strict` to the device command
for exit code 3 when either version is unknown.

For a fuller inventory use `egrit-preflight device --inventory`. It includes the device-tree model, OS,
kernel, RAM, workspace free disk, current power mode and installed CUDA runtime/TensorRT library package versions.
`--workspace PATH` selects the filesystem whose free space is reported. Each fact includes its source and an
unknown reason where unavailable. Conflicting installed runtime versions stay unknown. Package versions describe
the visible installation. GPU execution is a separate check.

`device --inventory --json > my-jetson.json` also exports the runtime versions for `image --target`.

**Without dpkg (#265, #268).** Some Jetson images, such as Yocto builds, have no `dpkg-query`. Only there, `device`
and `device --inventory` first read an opkg status file, `/var/lib/opkg/status`, if the image kept one: an installed
`cuda-cudart`, `tensorrt`, `cudnn` or `libnvvpi<N>` record (the names OE4T meta-tegra's recipes use, read 2026-12-23)
gives the version with `basis` `opkg-status-file`, and `partial: true` when it has fewer parts than NVIDIA's package
version. No command is run and an `rpm` database is not read. Only a database that is missing, or that names no
installed package for a runtime, is passed over. One that is denied, cut off or malformed, or that lists a runtime package twice,
half installed, in several versions or with a version its own name contradicts, leaves that runtime unknown with the
reason. Then, still only there, `device` and
`device --inventory` read the CUDA, TensorRT, cuDNN and VPI versions from the installed library's file name, or for CUDA
from its `version.json` or `version.txt`. No library is loaded. Such a value names its source and carries a `basis` of
`library-file-name` or `cuda-version-file`, and `partial: true` when the name has fewer parts than NVIDIA's package
version (TensorRT and cuDNN). Several versions, or sources that disagree, stay unknown. JetPack stays unknown. Fixed
folders are searched, not the Nix store, so NixOS usually still reads unknown unless you supply `--nix-closure` (see
the stack layers below). Tested with planted files only; no Yocto
image or board has been tested.

A local `opencv_version --verbose` query reports `opencv_version` and `opencv_cuda_build`
for the library used by that executable. The runner waits up to five seconds for the child to exit.
Draining stdout and stderr can take additional time. Missing or ambiguous CUDA settings stay unknown. The
query runs no GPU workload and retains only the parsed version and build setting.

**Optional Nix evidence (#197).** Inventory separates visible Nix installation from NixOS identity;
it does not qualify a NixOS Jetson target. Supply a local lock and an operator-exported list of workload store
paths to include their static evidence in the existing inventory format. If the current-system link directly
references a canonical store path, its path digest is recorded as a reference only, not as proof of the running
system or its contents:

```sh
egrit-preflight device --inventory --flake-lock flake.lock --nix-closure closure.txt --json
egrit-preflight capture --flake-lock flake.lock --nix-closure closure.txt --paste
```

The lock receipt hashes the exact input bytes and checks only its JSON header (not the dependency graph).
The closure list is UTF-8/ASCII text containing one absolute canonical `/nix/store/<hash>-<name>` path per
line, with no duplicate paths, at most 1 MiB and 1,024 entries. Preflight does not generate or resolve the
list. It hashes the list and each listed path, without printing their names or reading store contents.
It distinguishes present regular files/directories, missing, denied, error and ambiguous (including symlinks).
Even if every listed path is present, closure completeness, store database validity, content identity, signature
trust and offline execution remain unverified. The records describe only the filesystem visible to the process.
`--nix-closure` also accepts the JSON written by `nix path-info --json --recursive` on the operator's own machine,
in the array form, the object form keyed by path or JSON format 2 (bare store names are accepted), up to 4 MiB, 1,024 paths
and 65,536 references. The receipt's `format` is then `nix-path-info-json` and its `references` object says whether
every reference stays inside the export (`self-contained`) or names unlisted paths (`missing`, with their path
digests), and whether any declared `closureSize` agrees with the listed `narSize` values. A missing reference makes
the result `incomplete`; disagreeing sizes leave it unknown. The export is a declaration: Preflight never runs Nix,
and does not check `narHash`, signatures or the store database, so `closure_complete` stays null even when the
declared graph is self-contained and every path is present.
Explicitly supplied missing, malformed or incomplete inputs trigger exit 3 with `device --inventory --strict`.
Capture records these uncertainties rather than omitting the inventory. No flake evaluation, download, installation,
privileged command or deployment is requested. This is static inspection, not a network-denied execution test.

For cache preparation (#222), the additive `facts.nix.value.cache_configuration` reports only the
explicit HTTP(S) substituter host names and trusted public key names from a bounded, visible regular
`/etc/nix/nix.conf`. It combines the named base and extra declarations, not effective values or defaults. The chosen root itself and the directories beneath it are opened without following symlinks. If the opened file or a named root/directory entry changes during the bounded read, the declaration remains ambiguous; this is not a guarantee about later configuration changes.
An omitted setting stays null; an explicit empty setting is an empty list. URL paths, ports, credentials,
queries, raw keys, unrelated settings and file contents are never included. The reader does not follow
configuration symlinks (including a generated NixOS configuration link), includes or continuations.
Repeated assignments, unsupported aliases, malformed declarations and conflicts stay unresolved with null
values. No user configuration or environment override is read. The scope identifies an alternate root;
no connection, signature check, cache trust, effective Nix configuration, offline execution or physical result
is established. Strict inventory acceptance is unchanged.

For staging-space planning (#222), the additive `facts.nix.value.staging_space` observations report
unprivileged available bytes (`f_bavail * f_frsize`) separately for the filesystem visible at
`/nix` and at `/nix/store`, which might be different mounts. Zero is an observed value; missing,
denied, ambiguous, malformed or unsupported observations have null bytes. Directory symlinks
are not followed. An alternate-root fixture is explicitly labelled `alternate-root-filesystem`;
neither scope is evidence of target hardware capacity. The values are point-in-time observations,
not reservations or estimates of a closure's staging requirements. They do not change strict
inventory acceptance, establish cache trust, prove rollback, or execute a workload.

The additive `facts.nix.value.retained_system_generations` observation reports canonical
`system-N-link` entries visible at `/nix/var/nix/profiles`, sorted by generation number.
Only the link's generation number, state and SHA-256 of a canonical Nix store path are
retained, not the raw target (which can contain a private hostname). The profile path's
directory symlinks and the generation links' targets are never followed. A missing, denied,
malformed or over-limit listing has null generations; ambiguous link targets have null
digests. An observed empty listing means no matching links were visible at that path.
Alternate-root observations are explicitly labelled. Visible links do not prove that the
referenced store objects exist, that their closure is complete, that a generation can boot,
or that rollback works. No command, network or physical validation is added; strict
inventory acceptance is unchanged.

**Update-client markers (#268).** The inventory output also has an `update_clients` section, for boards updated by
RAUC, SWUpdate or Mender rather than Nix. It reports whether each client's usual files are visible (`observed`,
`missing`, `denied`, `malformed` or `error`), and for RAUC how many slots its `system.conf` declares (the first one found in
`/etc/rauc`, `/run/rauc` and `/usr/lib/rauc`), how many
have a boot name, the most in one slot class, whether the kernel command line's `rauc.slot=` names one of them, and how
many other slots in that slot's own class have their own boot name and device, may be written and do not hold a
bootloader. A configuration that repeats a key, gives two system slots one device, names a bootloader RAUC does not
support or has a malformed slot section or unknown slot key is `ambiguous` and gives no counts; other sections are not checked.
A command line whose root file system or verity device is that of a slot outside the booted one's group is `ambiguous`
too. Device mapper tables (`dm-mod.create=`) are not read. No
client is run, and no slot, artifact or product name is kept. A marker shows that a client was installed or
configured, not that it works; a declared slot is a configuration entry, not a bootable system. The section sits
outside `inventory.facts`, so `--strict` is unchanged. `update --inventory` uses it for a manifest's rollback check,
unless the record shows a sign of a
container or lacks the fields that would show one.
The RAUC slot rules were read from its reference and source on 2026-12-23; the file locations are the clients' usual
ones and were not checked against a board. Two device paths that are links to one partition are not recognised as the
same device. Planted files only.

**Declared versus observed stack layers (#197).** The inventory output also has a `software_stack` section. It grades
JetPack, Jetson Linux, kernel, CUDA, TensorRT, GPU driver and carrier by what produced each value. `evidence` is
`observed` when the running system reported it (the running kernel, or a loaded NVIDIA RM driver's
`/proc/driver/nvidia/version`), `declared` when a package database entry, a release file or a device-tree compatible
states it, and `none` when it is unknown. `basis` names the source kind. A declared layer does not show what is loaded
or in use. No layer is inferred from another or from the module identity. One rule changed on 2026-12-23 (#268): where
`dpkg-query` is not present, the opkg and library sources above were read and name no CUDA or TensorRT, and you supply `--nix-closure`, the one version its store names state
(`cuda_cudart-<version>` or `tensorrt-<version>`, with nixpkgs' `cuda<release>-` prefix or `-lib` output or without) is
taken as `declared`, with `basis` `nix-store-name`. Before that date no
layer came from a Nix store name. The reason is that a NixOS board has no package database, so these layers always
read unknown. The limits: a store name is what the closure's builder called a path, weaker than a package record; it
describes the closure you supplied, not a system-wide installation or what is loaded; several different versions
stay unknown, as does a CUDA version that its own `cuda<release>-` prefix contradicts; a pre-release, another output,
language bindings or a path the export only references can contradict a version but never supply one; a
layer that already has a value, or whose own source was denied, malformed or conflicting, is never replaced; and the live Nix store is never searched. The
closure receipt's additive `store_name_versions` field holds the same result. Synthetic names only; not checked
against a real NixOS closure. With an alternate root,
a library folder that is a link out of it is not followed and counts as nothing found, and
the running kernel is left unknown and a driver version file is only declared. The integrated Orin GPU driver exposes no
version interface, so its driver layer stays unknown. One check compares the declared JetPack and Jetson Linux values
with the bundled target record for that exact JetPack version: `consistent`, `conflicting`, or `unknown` when there is no
such record. The section runs no command and sits outside `inventory.facts`, so it does not change `--strict`.

The additional `inventory` object has a collection timestamp and collection context. A detected container is
labelled `container`; otherwise the context is `unestablished`. Run directly on the intended host to collect
its installation. The command reads fixed local files and bounded package/power-mode queries. With
`--inventory --strict`, any unavailable inventory fact gives exit 3. Physical acceptance is tracked in #3.

`device --inventory` without `--json` first prints a plain summary headed "What this environment lets you do (read
from this process, not verified about the host)": one line each for container, admin rights, privileged operations,
Python package installs, running containers, direct GPU access, clock, shared memory, cameras, board telemetry, clock
lock, thermal throttling and other GPU users, marked `[ok]`, `[x]` or `[!]`,
with what would change each `[x]` line. The same facts are in the inventory as `container`, `capabilities`
(`CapEff` decoded to names), `admin_without_password`, `python_environments`, `container_runtime`, `gpu_device_nodes`
(opened read-only and closed; no GPU work), `clock`, `shm_total_bytes`, `cameras` (`/dev/video*` names, nothing
opened), `usb_devices` (a count from sysfs; no ids or names), `limits` (soft open-file and process limits),
`host_file_mounts` and `telemetry`. The inventory also reads `swap_total_bytes` from `/proc/meminfo` and the installed
`cudnn` and `vpi` package versions, as it reads CUDA and TensorRT. `telemetry` says only whether
Jetson telemetry is readable from this process. It looks for one sample from `tegrastats --interval 1000` in stdout
and in a temporary log. The child wait is set to three seconds; output handling and cleanup are separate.
The fact is `true` when a sample matches, `false` on a direct permission denial or when the log is readable but neither
channel has a matching sample, and unknown when the binary cannot be run, scratch setup fails, or the log is unavailable
without a matching stdout sample. Sampled numbers are discarded: no load, temperature or power figure enters the
inventory, a target record or a report. Not yet verified on hardware (#114). `admin_without_password` stays unknown
unless you pass `--check-sudo`, which runs `sudo -n true` once with a 5 second limit (it can write a line to the host's
security log); no other `sudo` command is ever run. Preflight installs, starts and changes nothing. In 0.4.0 and later.
Run once on hardware (2026-12-04, a hosted Orin Nano developer kit, inside a container): every line of the summary
agreed with a hand check in the same shell. Not yet run on a Jetson host shell or a second board (#115).

**Clock lock, thermal throttling and other GPU users (#229).** `clocks_locked` compares each online core's cpufreq
minimum with its maximum, and the GPU devfreq minimum with its maximum, as `jetson_clocks` sets them, and reads the
EMC rate-lock flag in debugfs: per domain `true`, `false` or the reason it is not established (debugfs is often
`permission denied` in a container); a frequency pair counts only when both are positive and the minimum is no higher
than the maximum. `throttling` names the thermal zones whose temperature is at or above a passive, hot or critical trip
point: an observed threshold crossing, not proof of throttling. A zone whose temperature or trip point is unreadable or
incomplete, or whose trip type is not recognised, is counted as not comparable, never as cool, and the summary marks
it `[!]`. Both facts keep partial results but are `observed` only when nothing relevant was missing (every online
core, every GPU entry, the EMC flag, every listed trip point); otherwise they are unknown with the gaps as the reason,
so `--strict` exits 3. `gpu_other_users` counts other processes visible to this user that
hold a GPU node open (`/dev/nvhost-*-gpu`, `/dev/nvgpu/`, `/dev/nvidia*`; not `/dev/nvmap`, which cameras and
displays hold too), and how many could not be inspected; "none visible" never means exclusive access. Only comparisons
and counts are kept: no frequency or temperature enters the inventory, a target record or a report. Nothing is run and
nothing is written. The summary marks each `[ok]` or `[!]`. Declared from the Jetson sysfs layout; not yet verified on
hardware.

**Optional connectivity check (#115).** `device --inventory --check-network` makes one direct, TLS-verified HTTPS HEAD request each to `pypi.org`, `github.com`, `nvcr.io` and `registry-1.docker.io`. The runner waits up to five seconds per child before terminating it; process startup and output draining are additional overhead, not an end-to-end deadline. The probe does not discover proxies, send credentials or follow redirects, and retains neither response bodies nor raw errors. DNS resolvers and remote endpoints can still observe ordinary request metadata, including source addresses; use only with operator authorisation. An HTTP response (including 401 or 403) establishes only that an endpoint responded, not that a pull or install is authorised. A failed request does not prove a network is air-gapped. Without the flag, no such requests are made. The additive inventory fact is environment-scoped; hardware validation remains outstanding.

**Scope and environment identity** (#131, optional fields). Each inventory fact that was read carries `scope`: what it
describes, one of `device`, `environment` (this process's own container or host), `image`, `declared-target`, or
`unknown` when that cannot be decided, with `scope_reason` where it is not obvious. Jetson Linux read through a
read-only host mount from inside a container is `device`; the same file in the container's own filesystem is
`environment`. Package versions are `environment`; the board name, kernel and memory, which the kernel gives every
process alike, are `device`. A fact that was not read has no scope. The inventory, `device --json`, `device --observe`,
JSON reports and `capture` also carry an `environment` block: `kind` (container or host), `started_at` (when process 1
started, where readable) and `id`, a SHA-256 of the host name, boot id and start time. Two outputs from one
environment share the id; a reconnect that lands in another container gives another. The id includes none of its
inputs and does not authenticate a host. Report checks carry `scope` too, and text output shows the environment once.
Not yet verified on hardware.

**Does a file survive a reconnect?** One run cannot tell, so Preflight does not report it. To check by hand, create a
new file with a unique name and note its exact path and text before you disconnect:

```sh
M=$(mktemp ~/.preflight-persist-XXXXXX) && date -u > "$M" && echo "$M" && cat "$M"   # note both lines
```

After reconnecting, run `cat PATH` with the path you noted. The same text means that path was still accessible; it is
not a test of the whole home folder, of other paths, or of how long the provider keeps anything. Then remove only that
file with `rm -- PATH`.

To compare environments, keep `device --inventory --json` from before and after the reconnect and compare each
non-null `environment` `id` together with its `id_inputs`; the inputs available can differ between captures. A
different id means the recorded inputs differed. A matching id corroborates those inputs; it does not show that the
reconnect reached the same container, and it does not authenticate a host (#115).

To check a prebuilt TensorRT engine against this inventory, use the
[offline engine comparison](https://github.com/Egrit-AI/egrit-preflight/blob/main/docs/engine-comparison.md). It compares the engine digest and the recorded
module, JetPack, Jetson Linux and TensorRT fields before a device run. Write the build record on the machine that
built the engine with `egrit-preflight engine --record ENGINE -o build.json`, rather than typing it: it hashes the
engine without loading it and reads the same facts as `device --inventory`.

On the Jetson itself, `egrit-preflight device --observe --json > observed.json` writes a target record with
`status: observed`. It is written only when every fact is read: an aarch64 host, a Jetson Linux release in
`/etc/nv_tegra_release`, an installed `nvidia-jetpack` version and a board name in `/proc/device-tree/model`. Each
source is recorded with its SHA-256 and the collection time. A container marker, another architecture or any missing
fact refuses the record with every reason and exit 3. There is one narrow exception, for the hosted containers
where the NVIDIA Container Toolkit passes host files in one by one: if `/proc/self/mountinfo` shows
`/etc/nv_tegra_release` as a read-only bind mount from a block device (ext4 and similar, never overlay or tmpfs, never
writable), that file is the host's and cannot be changed from inside, so a partial record is written. It carries Jetson
Linux alone, with the source "host file, read-only bind mount from /dev/<device>, seen from inside a container",
`observation.partial: true` and the count of such tegra or nvidia mounts. It never fills JetPack or the board, because
those come from the container's package database and are not covered by the same evidence. Without that mount the
refusal is unchanged. Tested with fixture mountinfo files only; not yet rerun on a board (#121). `device --inventory`
reports the same evidence as the `host_file_mounts` fact (counts only; no path but the release file). Observed means read by this tool
from this filesystem: the host is not authenticated, nothing about the GPU, CUDA or TensorRT is established, and
`image --target` still grades its `target.*` checks `declared`, because they compare stated values. It has been tested
with planted files, and once on a Jetson Orin Nano developer kit from inside a container (2026-12-04), where it
refused the record as designed. No observed record has been written on a physical Jetson host yet (#3, #121).

Use `device --container-readiness` to inspect the local NVIDIA Container Toolkit CLI and the selected Docker
daemon's NVIDIA runtime registration. Combine it with `--inventory --json` to retain those checks with device facts.
This is configuration evidence. GPU execution remains `REQUIRES_HARDWARE`. A remote Docker endpoint can describe a
different machine. If the toolkit responds and Docker runtime registration is unknown, Preflight also runs
`nvidia-ctk cdi list` locally. The `nvidia.cdi` check reports whether the list declares the exact device used by
`--access cdi` (`nvidia.com/gpu=0`). Docker endpoint access and GPU execution still need their own evidence.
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
fetches the pinned image for the selected platform first; a failed or timed-out pull stops before the probe. A run that fails or
times out exits 1; use the bounded command output in the diagnostic to distinguish an unavailable runtime,
device permission failure or incompatible image. If cleanup fails, keep the reported container name so the
operator can check it on the selected endpoint. The probe exits 0 only for a valid driver response; even that
result does not set `hardware_verified` or establish model, TensorRT or target identity acceptance.

For an explicitly selected x86-64 driver diagnostic, add `--platform linux/amd64` (#211).
Use a trusted digest-pinned amd64 image; the default remains `linux/arm64`. This route records
`gpu-probe/2` with `hardware_verified: false`, not a Jetson record. It checks the selected image's
OS, architecture and volume declarations, and reports the daemon's default runtime when it can
establish `runc` or `nvidia`. Two no-device controls use explicit `runc` and explicit `nvidia`
with `NVIDIA_VISIBLE_DEVICES=void`, respectively. They run with the same bounded, isolated
container settings as the positive probe. `NO_DRIVER_RESPONSE` means a recognised negative
CUDA response; a runner error or unrun control remains `UNKNOWN`, not proof of isolation.

The additional `--check-default-runtime` flag explicitly consents to a run without an explicit
runtime override, but with `NVIDIA_VISIBLE_DEVICES=0` (never inherited all-device visibility).
It runs only if the default is reported as `runc` or `nvidia`; absence of `--gpus` alone does not
prove isolation. Report actual driver visibility for that control, not a pass/fail isolation claim.
Every execution has its own `--timeout` and owned-container cleanup. Unexpected driver visibility
in either no-device control or failed cleanup stops further runs. Otherwise the command's outcome
and exit code still describe the selected positive probe, not overall isolation. The amd64 route
has scripted tests only; no new GPU or Jetson run is claimed.

Physical Jetson evidence remains pending under #49. On the one hardware session so far (2026-12-04) the shell was
itself a container with no Docker daemon, so `--container-readiness` reported that and the probe did not run.

API basis, read 28 November 2026
- [NVIDIA driver initialisation](https://docs.nvidia.com/cuda/archive/12.6.3/cuda-driver-api/group__CUDA__INITIALIZE.html)
- [NVIDIA device enumeration](https://docs.nvidia.com/cuda/cuda-driver-api/cuda_driver_api/group__CUDA__DEVICE.html)

## Target record

`--target` reads a small JSON file. The fields used are `architecture`, `software.jetpack`, `software.jetson_linux`,
`runtimes.cuda`, `runtimes.tensorrt` and `status` (`declared` until read from a device). A version that is absent or
`"not established"` gives `UNKNOWN`. An `architecture` other than `aarch64` or `arm64` gives `target.architecture`
`FAIL`, because the report is about linux/arm64 only; an absent one adds no check. Versions you copy from NVIDIA release notes are declarations; the tool does not
embed a JetPack compatibility table, because one it cannot keep verified would be worse than none.

CUDA and TensorRT are compared at major version only. That matters because the two sides number CUDA differently: a
release page names the toolkit release (JetPack 6.2.1 gives CUDA `12.6.10`) while a device's `cuda-cudart` package
names its own build (`12.6.68` on a JetPack 6.2.x board). Both read as CUDA 12, so they agree; a finer comparison
would need a mapping between the two schemes that this tool does not hold.

Jetson Linux 36.4.7 has no bundled record. NVIDIA's Jetson Linux and JetPack archive pages, read on 2026-12-04, list
36.4.4 (JetPack 6.2.1), 36.5.0 (JetPack 6.2.2) and 36.5.2 (JetPack 6.2.3), and not 36.4.7, so which JetPack ships it
is not established here. A board on 36.4.7 can still use its own `device --json` record, whose `jetpack` is whatever
its `nvidia-jetpack` package says, or null.

An optional `module_id` names the Jetson module or board the record is for, such as `jetson-orin-nano-8gb-devkit`: lowercase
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

For a Thor running Microsoft's Azure Local small form factor image, read [Jetson AGX Thor on Azure Local](https://github.com/Egrit-AI/egrit-preflight/blob/main/docs/azure-local-thor.md):
its target record, the group memberships just-in-time SSH leaves out, and how to tell a permission limit from a
missing GPU.

## Using the image commands

The `image` line in the README's quickstart is a real reference you can paste: a public NVIDIA L4T image, with the digest this repository
records for its tag (retrieved 2026-12-04). It needs Docker's client with Buildx and a route to `nvcr.io`; without
them it answers `UNKNOWN`, not an error. `smoke` and `report --smoke` pull an image and run code from it, so they
are shown with the placeholder `IMAGE_REF`: replace it with your own image reference. Left as it is, every command
names the placeholder, says to replace it, and runs nothing. `report`
prints a text summary unless given `--json`; `-o FILE` writes the JSON report to a file. Run with no arguments,
`image`, `target` and `pack` print a short usage with an example, and `target` lists its bundled releases.

`image` and `report` use Docker's command-line client, which keeps its state (Buildx builders and the client
configuration) in `~/.docker` in your home folder. Preflight writes nothing else there, but on a shared machine that
folder is a trace of your use; remove it afterwards if that matters.

Use an immutable reference, and keep the tag beside the digest (`name:tag@sha256:<digest>`): the digest fixes the
content, and an L4T release stated in the tag can then still be compared with a target record. To find the digest
of a tag:

```sh
DIGEST="$(docker buildx imagetools inspect ubuntu:24.04 --format '{{.Manifest.Digest}}')"   # sha256:...
egrit-preflight smoke --image "ubuntu:24.04@$DIGEST" --pull --yes
```

Expected: `[PASS] smoke.arch: linux/arm64 container ran the 'arch' test (prints 'aarch64').`, then
`[REQUIRES_HARDWARE] jetson.gpu` with the reminder that this is not GPU compatibility.

## More on each subject

Where this fits in a build-to-device process, what to do with each outcome, and how to use it in CI:
[docs/where-it-fits.md](https://github.com/Egrit-AI/egrit-preflight/blob/b8b38552be16019426ba95b1f831fe1ad73995ea/docs/where-it-fits.md).
The report's fields and the guarantees a program reading it can rely on: [docs/report-contract.md](https://github.com/Egrit-AI/egrit-preflight/blob/b8b38552be16019426ba95b1f831fe1ad73995ea/docs/report-contract.md).
How `pipeline` compares a digest-pinned application declaration with independently supplied facts, offline, and
what each outcome and exit code means (0.8.0 produces `pipeline-assessment/3`; 0.7.0 produces `/2` and the 0.6.0 wheel `/1`):
[docs/pipeline.md](https://github.com/Egrit-AI/egrit-preflight/blob/main/docs/pipeline.md).
How `update` assesses a NixOS or Yocto update offline before it is delivered, from two Nix path-info exports or two
image manifests and an optional saved inventory, and what each check does not establish (from 0.8.0; not
in the 0.7.0 wheel): [docs/update.md](https://github.com/Egrit-AI/egrit-preflight/blob/main/docs/update.md).
What `image` establishes about an NVIDIA L4T image from its registry, and what it does not, with a real run:
[docs/l4t-example.md](https://github.com/Egrit-AI/egrit-preflight/blob/b8b38552be16019426ba95b1f831fe1ad73995ea/docs/l4t-example.md).
The same kind of run with `--target` set, showing what a target record adds: [docs/target-example.md](https://github.com/Egrit-AI/egrit-preflight/blob/b8b38552be16019426ba95b1f831fe1ad73995ea/docs/target-example.md).
A companion record for a vendor-customised device, one identified hardware and software configuration at a time,
which `target --from-profile PROFILE` reads and turns into a declared target record: [docs/vendor-target-profile.md](https://github.com/Egrit-AI/egrit-preflight/blob/main/docs/vendor-target-profile.md).
Optional and separate, not publicly released yet: Egrit's developer client, which can help an AI assistant choose one
of this repository's target records and keep your reports with a local plan; nothing here needs it. See
[docs/where-it-fits.md](https://github.com/Egrit-AI/egrit-preflight/blob/b8b38552be16019426ba95b1f831fe1ad73995ea/docs/where-it-fits.md#optional-egrit-alongside-preflight).

[Assess a declared workload for KP Labs Serval Nano offline](https://github.com/Egrit-AI/egrit-preflight/blob/main/examples/serval/README.md) ([the contract](https://github.com/Egrit-AI/egrit-preflight/blob/main/docs/target-assessment.md)).

Assess EDGX Sterna or Morus with `egrit-preflight assess --target edgx-sterna --workload workload.json` or `--target edgx-morus`. Use a version 2 workload declaration. The dated references describe public product configurations. Check `unresolved` for the software versions to request before a bench trial.
