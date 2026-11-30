# Target-record packs

Last updated: 2026-11-30 (first version)

A target record says what a device declares: JetPack, Jetson Linux, CUDA, TensorRT. On its own a record has no date
after which it should stop being believed, so an old record copied to a disconnected machine reads exactly like a
current one. A **pack** carries several records in one dated file, and Preflight stops using it when it expires.

Everything here runs offline. Loading a pack makes no network call.

## Format: `egrit-preflight.target-pack/1`

```json
{
  "format": "egrit-preflight.target-pack/1",
  "pack_id": "example-jetpack-records",
  "issued_at": "2026-12-01T00:00:00Z",
  "expires_at": "2027-03-01T00:00:00Z",
  "records": [
    {"id": "jetpack-6.2", "record": {"name": "JetPack 6.2 (declared)", "status": "declared", "software": {"jetpack": "6.2"}}}
  ],
  "content_sha256": "<64 hexadecimal characters>"
}
```

| Field | Rule |
|---|---|
| `format` | Exactly `egrit-preflight.target-pack/1` |
| `pack_id`, each record's `id` | Lowercase letters and digits in words joined by hyphens or dots, at most 64 characters; record ids unique |
| `issued_at`, `expires_at` | UTC, written `YYYY-MM-DDTHH:MM:SSZ`; `expires_at` after `issued_at` |
| `records` | A non-empty list of `{"id": ..., "record": {...}}`; each `record` is a target record as `image --target` reads it |
| `content_sha256` | SHA-256 of the pack without `content_sha256` and `signature`, written as compact JSON with sorted keys and ASCII escapes |

A record inside a pack is graded exactly as the same record on its own: declared, until a device reports it.

## What a pack is refused for

Each refusal has one fixed reason, printed and returned in `--json` output as `reason`:

| Reason | When |
|---|---|
| `unreadable` | The file cannot be read |
| `malformed` | Not a JSON object of the shape above |
| `format` | Another format, or another version of this one |
| `digest_mismatch` | The content does not match `content_sha256`: the pack was changed after it was written |
| `pin_mismatch` | You gave the file's SHA-256 and the file does not match it |
| `not_yet_valid` | `issued_at` is in the future |
| `expired` | The time now is at or past `expires_at` |
| `duplicate_record` | Two records share an id |
| `unknown_record`, `record_required` | The id you named is not in the pack, or the pack holds several records and you named none |

**What the digest does and does not prove.** `content_sha256` catches a change made by mistake or in transit. Anyone who
rewrites a record can rewrite the digest too. To detect that, pin the file: obtain its SHA-256 separately from the
pack and pass it with `--sha256` (or `--target-pack-sha256`). This version reads no signature; a `signature` field is
ignored and never trusted.

**Expired is not failed.** An expired or not-yet-valid pack makes `target.record` UNKNOWN, and every comparison that
needed the record (`target.jetpack`, `target.l4t`, `runtime.cuda`, `runtime.tensorrt`) UNKNOWN as well. Its facts are
not current; they are not shown to be wrong. Any other refusal makes `target.record` FAIL. Neither ever reads as PASS.

## Commands

Check a pack and list its records:

```sh
egrit-preflight pack my-pack.json
egrit-preflight pack my-pack.json --sha256 0000000000000000000000000000000000000000000000000000000000000000 --json
```

Print one record, for example to read it:

```sh
egrit-preflight pack my-pack.json --record jetpack-6.2
```

Compare an image with a record from a pack. The pack's dates are checked on every run, so the comparison stops when
the pack expires:

```sh
egrit-preflight image --image nvcr.io/nvidia/l4t-jetpack:r36.4.0 --target my-pack.json --target-id jetpack-6.2
egrit-preflight report --image nvcr.io/nvidia/l4t-jetpack:r36.4.0 --target my-pack.json --target-id jetpack-6.2 --json
```

A single record file passed to `--target` loads as it always has; `--target-id` and `--target-pack-sha256` are refused
with it, so that a check you asked for is never silently skipped.

`pack` exits 0 for a usable pack and 1 for a refused one.

In the report, `target.record.pack` names the entry that was checked: `pack_id`, `record_id`, `issued_at`,
`expires_at`, the pack's declared `content_sha256`, and `archive_sha256`, the SHA-256 of the pack file as it was read.
`provenance.inputs.target_record_sha256` comes from that same read, so it equals `archive_sha256`: the file is read
once, and the digest describes the bytes the checks used. Two entries of one pack share the archive digest and differ
in `record_id`. The field is additive (report contract rule 14) and is not in the consumer allowlist.

## Writing a pack

There is no command to write one yet. In Python:

```python
from egrit_preflight import pack
sealed = pack.seal({"format": pack.FORMAT, "pack_id": "my-pack", "issued_at": "2026-12-01T00:00:00Z",
                    "expires_at": "2027-03-01T00:00:00Z", "records": [{"id": "jetpack-6.2", "record": record}]})
```

`seal` sets `content_sha256`. It signs nothing.

## Not yet

- Signatures. A signed pack, and a verifier for it, are later work; until then, pin the file.
- Vendor target profiles inside a pack. A pack holds target records only.
- A clock margin on the command line. `load_pack` and `check_pack` take `clock_margin_seconds`, which can only make a
  pack expire sooner.
