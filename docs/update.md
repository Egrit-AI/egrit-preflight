# Update assessment

Last updated: 2026-12-24 (JSON format 2 is read; first run against real NixOS closure exports, see [verification.md](verification.md)) · 2026-12-23 (a manifest's rollback check reads RAUC slot evidence from `--inventory`, #268) · 2026-12-23 (first version, #268)

`egrit-preflight update` answers one question before an update is delivered to a board that is already running:
what would change, and what can be settled about it without touching the board? It compares two declarations of
what the board carries, the current one and the candidate. It is offline: it runs no Nix or BitBake command, opens
no connection, reads no store and applies nothing. Delivering the update, and recovering from a bad one, stay with
your own tooling.

No NixOS or Yocto board has been tested with this command. The unit tests use synthetic files. On 2026-12-24 it was
run once against two real NixOS system closure exports from the public cache, on an x86_64 container, and against four image
manifests the Yocto Project publishes for `qemuarm64`. Neither is a Jetson image.

## Inputs

| Flag | File |
|---|---|
| `--from` | What the board carries now. |
| `--to` | The candidate. The same kind of file as `--from`. |
| `--inventory` | Optional. A saved `device --inventory --json` record from the board, taken before the update. With Nix exports its Nix facts are read; with manifests, its `update_clients` section. |
| `--after` | Optional, Nix only. A second inventory record, taken after the update was applied. |

Two kinds of declaration are read. A file that starts with `[` or `{` is a Nix export; anything else is a manifest.

- **Nix.** The output of `nix path-info --json --recursive` for a system or workload closure, in the array form, the
  object form keyed by path, or JSON format 2 (`--json-format 2`, an object with `info`, `storeDir` and `version`), up to 64 MiB, 65,536 paths and 2,097,152 references. An entry
  whose `storeDir`, `version` or `path` contradicts its export is refused. So are an entry
  marked not valid, a malformed `narHash`, two paths with one store hash, paths that reference each other in a circle,
  and two exports that give different references, sizes or `narHash` values for a path they both list; take both from
  one store. A `narSize` of 0 is unknown, as in Nix itself. These bounds are separate from those of the
  inventory's `--nix-closure` reader. Nix 2.34 warns that `--json` without `--json-format` will become an error; there,
  add `--json-format 1` or `--json-format 2`.
- **Yocto.** An image manifest as BitBake writes it beside an image: one `name architecture version` line per
  package, ASCII, up to 4 MiB and 32,768 packages. A control character other than a tab or line
  ending is refused, and so is a file with no line ending after its last line, which may be cut short. A file cut exactly
  at a line ending cannot be told from a whole one.

You make the files on your own machine. For example, for a NixOS configuration you have already built:

```sh
nix path-info --json --recursive ./result > candidate.json
egrit-preflight device --inventory --json > inventory-before.json
egrit-preflight update --from current.json --to candidate.json --inventory inventory-before.json
```

The first command is yours, run where the closure is; Preflight never runs it. The second runs on the board.

## Output: `egrit-preflight.update-assessment/1`

JSON on standard output, described by [the schema](../schema/update-assessment.schema.json). A worked synthetic
example is in [examples/update/](../examples/update/README.md).

`delta` counts what is added, removed and unchanged. For Nix, `added_declared_bytes` is the sum of the added
paths' declared `narSize`, or null if any is missing or the candidate references a path it does not list. For
Yocto, `changed` counts packages whose architecture or version differs; a manifest has no sizes.

For consumers of `/1`, both input `entries` counts are positive integers: empty inputs are refused. Delta and
platform-layer counts are nonnegative integers; `changed` and `added_declared_bytes` may also be null where the
format cannot supply the value. Reject a saved receipt that violates these invariants even if the published `/1`
JSON Schema accepts its shape. The schema alone does not establish valid producer counts or physical evidence.
The archived `/1` schema remains unchanged; stricter schema validation would be a versioned contract change.

`platform_layers` counts added paths (Nix) or added and changed packages (Yocto) whose name looks like a kernel,
bootloader, firmware or NVIDIA stack component.

No store path, package name, key name or host name from the inputs appears in the output: counts, categories and
SHA-256 digests of the input files only.

## Checks

An inventory that shows a sign of a container (a Docker or Podman marker file, or a Docker, Podman, Kubernetes or LXC
control-group path), lacks those fields, or explicitly refused a control-group receipt outside its inspected root, is
not taken to describe the board: every check that reads it is then `UNKNOWN`. That source refusal is recorded as an
ambiguous Nix scope with `cgroup_state: outside_root`, not as proof of container membership. A container that leaves neither sign, such as systemd-nspawn, which NixOS containers use,
or Kubernetes or LXC with a private control-group namespace, is not recognised.
Take the inventory on the board itself.

Each check has the usual outcome and evidence grade. Exports, manifests and a saved inventory are all files
somebody supplied, so a met check is graded `declared`, never `observed`.

| Check | Kind | `PASS` means | Otherwise |
|---|---|---|---|
| `update.candidate_closure` | Nix | Every reference in the candidate export is listed in it. | `UNKNOWN` if it references an unlisted path. |
| `update.staging_space` | both | The added paths' declared unpacked bytes are no more than the available bytes the inventory observed at `/nix/store`. | `FAIL` if they are more. `UNKNOWN` without an inventory, without an observed value, without complete sizes, and always for Yocto. |
| `update.rollback` | both | The inventory observed at least one system generation link, all readable, whole and listed once. | `UNKNOWN` without one. For Yocto, `PASS` means the inventory shows a coherent RAUC configuration, a kernel command line that names one of its bootable slots, and at least one other slot in that slot's own class with its own boot name and device that an update may write. Anything else is `UNKNOWN`, including a command line whose root file system is on a slot outside the booted one's group, a record that shows a sign of a container, and a record of another version or with missing, out-of-range or inconsistent counts. SWUpdate and Mender slot layouts are not read. |
| `update.cache_keys` | Nix | Every added path declares a signature under a key name that the board's `nix.conf` explicitly names, or nothing is added. | `UNKNOWN` if any does not, or if the inventory holds no explicit key names. Never `FAIL`: such a path may still arrive another way. |
| `update.base` | Nix | The inventory's current-system link names the root of the `--from` export, so the delta was worked out against what the board is shown to carry. | `FAIL` if it names another path. `UNKNOWN` if the export has no single root or the link was not read. |
| `update.applied` | Nix, with `--after` | The later inventory's current-system link names the root of the candidate. | `FAIL` if it names another path; `UNKNOWN` as for `update.base`. |
| `update.platform_layers` | both | No added or changed name looks like a kernel, bootloader, firmware or NVIDIA stack component. | `REQUIRES_HARDWARE` if one does: check the kernel, boot chain and NVIDIA stack on the device after the update. |

`overall` follows the usual rule: `FAIL` beats `UNKNOWN` beats `PASS`. `REQUIRES_HARDWARE` is listed apart in
`requires_hardware` and never raises or hides a result. `hardware_verified` is always `false`.

## Exit codes

`0` no `FAIL`; `1` at least one `FAIL`; `3` with `--strict` when nothing failed but something is `UNKNOWN`; `2`
when an input is refused, with the reason on standard error and no assessment. Refused inputs include a missing,
oversized or non-regular file; JSON with a repeated field; an entry that is not a canonical store path; a repeated
path, reference or package; a malformed signature, `narHash` or manifest line; `--from` and `--to` of different kinds; `--after`
supplied with manifests; and an inventory record without the section its kind of input needs.

## What it does not establish

- That the exports or manifests describe the real board or the real candidate. They are declarations. No
  `narHash` is checked against contents, and no signature or store database is checked.
- Download size. Declared bytes are unpacked sizes; a compressed download is smaller and temporary space is not
  counted. Space is one observation at the time of the inventory, not a reservation.
- That a rollback works. A generation link does not show that its closure is complete or that it boots.
- That a cache is trusted or reachable. Key names are compared as text; an omitted `nix.conf` setting means Nix's
  defaults apply, and they are not read.
- That an update without a platform-layer name is safe. Layers are recognised by name; a renamed kernel or driver
  is not. A CUDA or TensorRT change in a workload is flagged on purpose.
- That the update was applied correctly. `update.applied` compares one link with one path digest.
- Anything about a Yocto board's space, or that a second RAUC slot holds a bootable system. The rollback check for
  manifests reads configuration entries and a kernel command line; SWUpdate, Mender and OSTree layouts are not read.
