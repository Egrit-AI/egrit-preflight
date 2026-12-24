# Execution receipt

Last updated: 2026-12-24 (first version, #268)

`egrit-preflight receipt` reads a record that somebody made when they ran a workload with networking denied, and says
what that record does and does not support. It is offline. It runs no workload, enters no namespace, opens no
connection and reads no store.

**A receipt is a declaration.** Whoever ran the workload wrote it. It is not signed, and Preflight did not see the
run. A met check is therefore graded `declared`, never `observed`, and `execution_verified` is always false.

This is Preflight's own format, so any lab can write it. Preflight does not make receipts. No receipt from a real run
has been assessed yet; every test uses synthetic files.

```sh
egrit-preflight receipt receipt.json --workload closure.json
```

## Input: `egrit-preflight.execution-receipt/1`

One JSON file of at most 64 KiB, described by [the schema](../schema/execution-receipt.schema.json). Every field must
be present. In `isolation` and `execution`, `null` means "not recorded". An unexpected, missing, repeated or malformed
field is refused.

| Field | Meaning |
|---|---|
| `format` | `egrit-preflight.execution-receipt/1` |
| `recorded_at` | UTC time, as `2026-12-24T09:00:00Z` |
| `architecture` | `aarch64` or `x86_64`, of the machine that ran the workload |
| `workload.kind` | `nix-path-info` (a closure export), `oci-image-archive` or `source-archive` |
| `workload.sha256` | SHA-256 of that file, 64 lower-case hex characters |
| `isolation.separate_network_namespace` | Whether the workload's network namespace differed from the host's |
| `isolation.non_loopback_interfaces` | How many interfaces other than loopback the namespace had |
| `isolation.ipv4_routes`, `isolation.ipv6_routes` | How many routes it had, not counting routes on loopback |
| `isolation.outbound_probe` | What one connection attempt gave: `network-unreachable`, `timed-out`, `refused` or `connected` |
| `execution.started_after_isolation_recorded` | Whether the facts above were recorded before the workload started |
| `execution.exit_code` | The workload's exit code, 0 to 255 |

On a kernel built or started without IPv6 there are no IPv6 routes, so record 0. If you did not check, record `null`.
Interfaces are counted, not named, and there is no field for a host name, address or path.

## Output: `egrit-preflight.execution-receipt-assessment/1`

JSON on standard output, described by [the schema](../schema/execution-receipt-assessment.schema.json). A worked
synthetic example is in [examples/receipt/](../examples/receipt/README.md).

| Check | `PASS` means | `FAIL` | `UNKNOWN` |
|---|---|---|---|
| `receipt.network_denied` | The receipt records a separate namespace, only loopback, no routes and an unreachable network, all before the workload started. | Any recorded fact contradicts that. A refused probe counts: something answered. | A fact is not recorded, the probe timed out, or the order is not recorded or is wrong. |
| `receipt.completed` | The recorded exit code is 0. | It is not 0. | It is not recorded. |
| `receipt.workload` | The file given with `--workload` has the SHA-256 the receipt names. | It has another. | No file was given. |

`--workload` only hashes the file. It must be a regular file of at most 16 GiB, not a link.

Exit codes: 0 when nothing failed, 1 when a check failed, 2 when an input was refused (no assessment is printed) and,
with `--strict`, 3 when nothing failed but something is `UNKNOWN`.

## What it does not establish

- That the receipt is true, or who wrote it.
- That the workload never tried to use the network, or that its output was correct.
- A physical air gap. A network namespace shares the machine's kernel and disk. A separate machine with no network
  connection is not described by this format.
- That the file given is what ran.
- Anything about a Jetson, a GPU, a rollback or a recovery. An `aarch64` run is not a Jetson result.
