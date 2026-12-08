# Offline evidence validation

The Python library can check selected saved Preflight JSON records without an
Egrit account, network access, or starting a process. This is a format and
consistency check. A valid record can contain failed or unknown checks; a valid
assessment, pack or manifest is not proof of compatibility, authorship, or hardware execution.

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
| `capture-manifest` | `1` | Checks the capture writer's `manifest.json` metadata: UTC creation time to the second, run and skipped rows, their file map, and the form of digest tokens. Environment details are opaque. It does not open any listed file. |

The pack result checks only that the supplied envelope is internally consistent
and current. It does not check the meaning or provenance of its record objects,
independently pin the entire input file or verify a signature. An embedded
signature is ignored. A matching embedded digest is not authentication; the
author can change the content and recalculate it.

For capture, the input must be the manifest JSON alone; a step cannot list the
manifest itself as a result. This check does not
read or rehash any result or `SHA256SUMS`, verify a bundle hash, or restore a
paste. A valid manifest does not establish that its listed files exist, that
its digest declarations are correct, or that the listed steps actually ran.

Newer versions are not assumed compatible. Ordinary target records, workload
declarations by themselves, GPU-probe records, capture archives and signature
verification are not covered by this entry point. There is no new CLI flag.

On success `code` is null. Refusal codes are:

- `invalid_input_type`, `input_too_large`, `invalid_json`: the input could not
  be read as bounded JSON bytes or text.
- `unsupported_format`, `ambiguous_format`, `unsupported_version`: the
  input did not identify one supported contract and version.
- `invalid_evidence`: the selected record or manifest checks refused the input.
- `reference_required`, `invalid_reference_pin`, `reference_mismatch`,
  `reference_unavailable`: v2 requires a valid independent pin, a matching
  record binding, and the installed reference for replay.
- `pack_digest_mismatch`, `pack_not_yet_valid`, `pack_expired`: the pack's
  content digest or date window failed the existing pack checks. Its lower-level
  error details are suppressed.
- `unexpected_reference_pin`: a reference pin was supplied for an otherwise
  supported record that does not accept one.
