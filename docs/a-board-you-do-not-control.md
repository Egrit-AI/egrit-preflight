# Testing on a board you do not control

Last updated: 2026-12-23 (one results file from the board kit) · 2026-12-04.

Most of Preflight's pages assume you run it on a machine you control. A first session on real hardware is often not
like that: a hosted board rented by the hour, a developer kit on loan, a bench at someone else's site. This page is
for those sessions. It is written from one such session, on a hosted Orin Nano developer kit on 2026-12-04 (recorded
in [verification.md](verification.md)); anything seen only there says so. It names no supplier.

## Assume the host keeps everything

Bring only public material: the published wheel or the board kit, public images, public models. Bring no credentials,
no private code and no registry pull tokens. A container is not a boundary against the machine it runs on, and a
hosted board's operator can read whatever you put on it. Preflight needs no account and sends nothing anywhere, so
nothing is lost by bringing nothing.

Check the wheel before you run it: compare its SHA-256 on the board with the hash in its release notes. On the
2026-12-04 session each wheel's hash was checked on the board this way.

## Expect a container, not the device

The shell you are given may itself be a container on the board. On the 2026-12-04 session it was: no capabilities,
no Docker daemon and 64 MiB of shared memory. The summary `egrit-preflight device --inventory` prints first has a
Container line, and its `environment` block names the kind (#131).

What that means for the record:

- `device --observe` refuses to write an observed record when it sees a container marker, because the files it reads
  may be the container's, not the device's. When `/etc/nv_tegra_release` is a read-only bind mount from one of the
  board's block devices, it writes a **partial** record instead: Jetson Linux only, with JetPack and the board marked
  not recorded (#121).
- In the inventory, each fact carries `scope` (#131). Jetson Linux read through such a mount is `device`; package
  versions describe the container's own filesystem and are `environment`; the board name, kernel and memory come from
  the kernel the container shares and are `device`.
- A Jetson Linux release that matches no bundled record leaves JetPack `UNKNOWN`. `target --nearest` names the bundled
  records either side, as neighbours, never as this device's release (#130).

## Expect no Docker daemon

These need no container runtime: `device` (every form), `target`, `pack`, `verify`, `image` (it reads registry
manifests without a daemon; nothing is pulled), `engine`, `assess` and `capture`. On the 2026-12-04 session `device`,
`target`, `pack`, `image`, `engine` and `assess` ran with no Docker; `verify` and `capture` were not exercised there. `doctor` reports a missing Docker
CLI or daemon socket as `UNKNOWN`, an environment limit, and ends with the commands usable there (#120).

`smoke`, `gpu-probe` and `report --smoke` need a container runtime they know. Without one they run nothing and say
why they stopped (#119). Nothing they print in that case is a result.

## Expect to lose the session

A reconnect can land you in a different environment. On the 2026-12-04 session a reconnect landed in a different
container, created later, with different tools (`pip` was absent in the first and present in the second). Your home
directory may carry over; the rest may not.

In releases after 0.4.0, each Preflight output carries an `environment` block with an `id` (#131): two outputs with the same id
came from one environment, and outputs from different environments have different ids. Compare ids before you put two
results side by side. The id is a hash and contains none of the host name, boot id or start time it is made from.

## Get the results off the board

A hosted console may have no file export, wrap long lines and drop characters on paste. On the 2026-12-04 session
results left the board only as text copied by hand, several were lost, and what was kept could not be checked against
what the tool printed.

`capture` (#129) is for this. It runs the read-only commands once and writes one new directory with a manifest and
`SHA256SUMS`, and prints one line, `capture sha256:<hex> DIR`. Copy that line first: it ties any later copy of the
bundle to this run. Then:

```bash
egrit-preflight capture --paste
```

prints the bundle as numbered lines under 80 characters, each with its own checksum. Copy the block from the
`egrit-preflight capture paste/1` line through the `egrit-preflight capture paste end` line, save it on your own
machine, and rebuild it:

```bash
egrit-preflight capture --restore pasted.txt -d bundle
```

The rebuilt bundle is byte for byte the one on the board, or the command fails, writes nothing and names the damaged
line, so you know which part to copy again. Say in your notes how the results were captured. `capture` has not yet
been run on a board.

The board kit goes one step further: it ends by writing one file, `egrit-kit-results.tar`, with the sealed log, the
device record, the capture bundle and its measurement records, and prints its SHA-256. Write the hash down
separately, move the file by whatever route the host allows (an upload address you supply in `KIT_UPLOAD_URL`, the
host's own storage, or the text form from `kit_transfer.py text`), and check it on your own machine with
`kit_transfer.py receive`. See the README's board kit section. Not yet run on a board.

## Leave it clean

`capture` ends with a footprint: every path it wrote, and that it installed nothing and used no network. If the
Docker client created `~/.docker` during the run, the footprint names it as the client's, not capture's. Remove the
bundle with the `rm -r` line it prints. Preflight itself writes nothing else: `device`, `target`, `pack`, `verify`,
`engine` and `assess` only read, `report -o` writes only the file you name, and `engine --record -o` writes only the
new file you name. `image` and `report` can leave Docker's own `~/.docker` state behind, as the README says. If you
installed the wheel with `pip`, uninstall it; if you unpacked it, remove the folder.

The board kit (#122) runs every command in time-boxed blocks, resumes after an interruption, and with `--clean`
removes only what it created. Use it to run a session once it ships with a release; until then, run it from a clone
of this repository (`scripts/run-kit.sh`).

## What such a session can and cannot establish

In the tool's own grades:

- **Can:** what this process sees (the inventory, `observed` facts with their `scope`), what images and registries
  declare (`declared`), a partial observed record of Jetson Linux through a read-only host mount, and comparisons of
  stated records (`engine`, `assess`, `target --nearest`).
- **Cannot:** anything `REQUIRES_HARDWARE` (a GPU result, CUDA or TensorRT at run time, device nodes in use,
  performance), a full observed device record from inside a container, anything about a Jetson host shell you were
  not given, or a second board. `hardware_verified` stays `false` in every report.

One hosted session is one board, one environment at a time, inside the operator's container. Write it up as that.
