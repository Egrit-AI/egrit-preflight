# Offline evidence validation

The CLI and Python library can check selected saved Preflight JSON records,
bounded archives and native capture pastes without an Egrit account, network
access, or starting a process. This is a format and
consistency check. A valid record can contain failed or unknown checks; a valid
assessment, pack or manifest is not proof of compatibility, authorship, or hardware execution.

## Command line

```sh
egrit-preflight validate report.json
egrit-preflight validate capture-paste.txt --json
egrit-preflight validate evidence.tar.gz --json
egrit-preflight validate assessment.json --json --reference-sha256 'sha256:<64 lowercase hex>'
```

Supply a local filesystem path to a regular file of up to 1 MiB. It may contain
a supported JSON record, one native capture paste, or a ZIP, TAR or TAR.GZ
archive. The command refuses standard input (`-`), URI and UNC-style operands,
directories, special files and oversized input. It validates archives in
memory and does not unpack them or restore paste text. As with other Preflight file readers, a filesystem
symlink can resolve to a regular file; supply files on trusted local
storage. No network client is called, but this does not verify how the OS
mounts a path. The input contents, the path and any underlying file error
are not echoed in results.

- `0`: evidence passes the supported format and consistency checks.
- `1`: the file was read, but the evidence or supplied reference pin failed
  validation (including malformed JSON, unsupported format, or missing pin).
- `2`: command-line misuse, or input could not be read as a bounded local
  regular file. With `--json`, a refused file returns the four result keys
  with `valid: false`, null `kind` and `version`, and `code: "unreadable_input"`.
  Parser-level usage errors remain ordinary CLI usage errors.

`--json` prints the same four result keys as the library, including on an
invalid record or file refusal. The optional reference pin is only for
version 2 target assessments, and must come from an independent trusted
source, not from the file being checked.

## Python library

```python
from egrit_preflight.evidence_validation import validate_evidence

result = validate_evidence(saved_report_bytes)
if not result["valid"]:
    print(result["code"])
```

The function accepts bytes or text, capped at 1 MiB of UTF-8. It rejects duplicate
members, non-finite numbers and unsupported or ambiguous formats. It returns
exactly `valid`, `kind`, `version` and `code`. Unrecognised kinds or
versions are returned as null, and no supplied field values are echoed.

| Kind | Version | Validation |
| --- | --- | --- |
| `report` | `1` | Uses the existing report contract validator. |
| `vendor-profile` | `1` | Uses the existing vendor-profile validator. |
| `target-assessment` | `1` | Replays the existing Serval evaluator. |
| `target-assessment` | `2` | Requires an independently trusted `expected_reference_sha256` argument (`sha256:<64 lowercase hex>`) and replays with the installed evaluator's allowlisted reference. It does not follow any locator from the record. Do not copy the pin from the object being checked. |
| `target-pack` | `1` | Uses the existing JSON pack validator's outer checks: structure, unique IDs, canonical content digest and validity window at the current UTC clock. Does not read any file named inside the pack. |
| `gpu-probe` | `1`, `2` | Checks the saved Docker GPU probe record, with `hardware_verified` exactly false. Version 1 remains ARM64; version 2 is the scoped AMD64 diagnostic and also checks control-record consistency. No command is run. |
| `capture-manifest` | `1` | Checks the capture writer's `manifest.json` metadata: UTC creation time to the second, run and skipped rows, their file map, and the form of digest tokens. Environment details are opaque. It does not open any listed file. |
| `capture-paste` | `1` | Checks one native paste frame, its checksum table and every included member in memory. |
| `target-record` | `1` | Checks the standalone declared-target record's required fields and source rows. It does not observe a device. |
| `archive` | `1` | Checks ZIP, TAR or TAR.GZ structure in memory with path, link, entry-count and uncompressed-size bounds. It does not validate member semantics or extract files. |

The pack result checks only that the supplied envelope is internally consistent
and current. It does not check the meaning or provenance of its record objects,
independently pin the entire input file or verify a signature. An embedded
signature is ignored. A matching embedded digest is not authentication; the
author can change the content and recalculate it.

For `capture-manifest`, supply the manifest JSON alone. A step cannot list the
manifest itself as a result. This check does not
read or rehash any result or `SHA256SUMS`, verify a bundle hash, or restore a
paste. A valid manifest does not establish that its listed files exist, that
its digest declarations are correct, or that the listed steps actually ran.

For `gpu-probe/1`, a valid record can describe a refusal or failure. A valid
`PASS` is only the saved writer's claim that CUDA initialised and enumerated
a positive number of devices on its selected Docker endpoint. The validator
does not replay or trust the command, child stdout, paths or explanatory text.
If the writer
sets an image digest, it must match the pinned reference in the record; that
consistency does not authenticate the image or its execution. It does not
verify a Jetson's identity, model or TensorRT compatibility, or device readiness.

For `gpu-probe/2`, the saved diagnostic is restricted to `linux/amd64`; the ARM64
writer still emits version 1. Version 2 includes separate default-runtime consent, known
default runtime or null, and the three control observations. The validator checks the
saved control output against its recorded status and refuses a reported positive
probe after a stopped control, or claimed unconsented default-runtime execution.
It never authenticates these records or verifies a device or isolation.

Newer versions are not assumed compatible. Workload declarations by
themselves, `runc-gpu/1` records, archive member semantics and signature
verification are not covered by either entry point.

On success `code` is null. Refusal codes are:

- `invalid_input_type`, `input_too_large`, `invalid_json`: the input could not
  be read as bounded JSON bytes or text.
- `unsupported_format`, `ambiguous_format`, `unsupported_version`: the
  input did not identify one supported contract and version.
- `invalid_evidence`: the selected record, manifest, native paste or archive
  checks refused the input.
- `reference_required`, `invalid_reference_pin`, `reference_mismatch`,
  `reference_unavailable`: v2 requires a valid independent pin, a matching
  record binding, and the installed reference for replay.
- `pack_digest_mismatch`, `pack_not_yet_valid`, `pack_expired`: the pack's
  content digest or date window failed the existing pack checks. Its lower-level
  error details are suppressed.
- `unexpected_reference_pin`: a reference pin was supplied for an otherwise
  supported record that does not accept one.

## Native console paste validation

The native console paste is separate from `capture/1` manifest JSON. The
library's `egrit_preflight.capture.decode_paste(text)` checks the
`egrit-preflight capture paste/1` framing, numbered chunks, declared lengths,
portable member names (unique even on case-insensitive filesystems) and exact
membership of the `SHA256SUMS` table. It checks
both the table's digest and the digest of each named member in memory; it
does not follow a name as a path or write a file. On success it returns the
`sha256:` digest and a mapping from member names to bytes. On refusal it raises
`capture.Damaged`. Input is bounded to 64 MiB of decoded bytes, at most
8,192 members, and 268,435,456 transcript characters. Surrounding console text
is not part of the bundle.

A caller should bound acquisition of the console text before handing it to
the library. The existing `capture --restore` checks the same transport
before creating its destination and keeps its separate disk read-back check.
If writing or verifying that destination fails after creation, the output
may remain and is not verified. Restore does not automatically remove it.
For `validate FILE` and `validate_evidence`, save one native frame from its
versioned header through its end line. Blank space around it is allowed. A
trailing prompt or second frame fails validation. These entry points retain
their smaller 1 MiB input limit and return kind `capture-paste`; they do not
write the included files. Internal checksums do not authenticate the sender,
validate the manifest or result contents, or establish that a probe executed.

ZIP, TAR and TAR.GZ inputs share the 1 MiB input limit. Each archive may contain
up to 1,024 members totalling at most 16 MiB in declared uncompressed size.
Each name must be non-empty and must contain neither a backslash nor a `..`
path component. A leading `/` is also refused.

For ZIP, the validator rejects entries marked as Unix symbolic links and checks
member CRCs. For TAR and TAR.GZ, it accepts only members that the TAR reader
identifies as files or directories. A successful result covers these container
checks only. Sender identity, member contents and hardware qualification require
separate evidence.
