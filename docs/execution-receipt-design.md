# Network-denied execution receipt: proposed contract

Last updated: 2026-12-25 (four decisions recorded; first reader built for `update`, #293) · 2026-12-24 (first draft, #293)

Design record for #293. The four open questions at the end were decided by the operator on 2026-12-25; the answers are
recorded there. The reader that follows them is described in [update.md](update.md#execution-receipt), which is the
reference for what the command does. Where the two differ, update.md is right and this document is history.

Not seen while writing this: the lab's own receipt or handoff from the x86 run that #222 mentions. It lives in a
repository this work could not read. Where this draft guesses what a lab can record, it says so, and the first open
question is whether the lab's record can supply these fields at all.

## The problem

Preflight's Nix closure evidence always carries `execution_verified: false`. That is correct: Preflight reads files and
never runs a workload. But a lab can run a workload with the network denied, and today there is no way for Preflight to
carry that fact beside the static evidence it already reports. A reader of an update or inventory result cannot tell
"nobody has run this" from "this was run offline in a lab and the record is over there".

A receipt is a small saved record of one such run. Preflight would read it offline, check that it is well formed and
that it is about the same bytes as the rest of the evidence, and report what it says. Preflight would still run
nothing.

## Principles carried over

These are the rules #268 set for the `update` command, applied to a receipt:

- Offline only. No network call, no workload run, no privileged operation. The input is one bounded local regular file.
- Its own versioned format and schema. Released formats do not change.
- Anything missing, denied, ambiguous or not supplied gives `UNKNOWN`, never `PASS`.
- A malformed, over-limit, duplicated, conflicting or unbound receipt is refused with exit 2 and no assessment.
- No host name, user name, file path or store path from the input appears in the output: digests, counts and fixed
  words only.
- Deterministic JSON for identical inputs.
- The docs say what a receipt does not establish.

## The proposed record

Format name: `egrit-preflight.execution-receipt/1`. One JSON object, at most 1 MiB, with no repeated keys and no
fields beyond those listed.

| Field | Meaning | Rule |
|---|---|---|
| `format` | The format name | Exactly `egrit-preflight.execution-receipt/1` |
| `subject.workload_digest` | SHA-256 of the exact bytes that were run, or of the closure export that describes them | `sha256:` and 64 lowercase hex |
| `subject.subject_kind` | What the digest is of | `closure-export`, `image-manifest` or `artifact` |
| `subject.platform` | Operating system and architecture of the run | For example `linux/arm64` |
| `run.completed` | Whether the workload ran to its end | `true` or `false` |
| `run.exit_status` | The workload's exit status | Integer 0 to 255, or `null` when it did not complete |
| `isolation.method` | How the network was denied | One of a fixed list, below |
| `isolation.non_loopback_interfaces` | Interfaces visible to the workload other than loopback | Integer, 0 or more |
| `isolation.outbound_attempt` | The result of a deliberate attempt to reach outside, made inside the same isolation | `refused`, `unreachable`, `succeeded` or `not-attempted` |
| `place.observed_on` | Where the run took place | `target` or `off-target`; required |
| `place.target_id` | The target the run was on or was for | A name of up to 128 characters, or `null` |
| `producer.tool` | The tool that made the run and wrote the receipt | `name` and `version` |
| `producer.supplier` | Who supplied the receipt | A role: `vendor`, `isv`, `operator`, `tool` or `third-party`; never a person |
| `producer.as_of` | The date the producer states for the run. Declared, not a trusted time, and no measure of freshness | A real calendar date, `YYYY-MM-DD` |
| `producer.log_sha256` | SHA-256 of the raw run log, kept elsewhere | Optional |

`isolation.method` values proposed: `network-namespace-loopback-only`, `network-namespace-no-interfaces`,
`container-network-none`. Any other word is refused. A new method needs a new entry here, with a sentence on what it
does and does not deny.

`isolation.outbound_attempt` is a negative control. A receipt that only says "the network was denied" rests on the
producer's word that the isolation worked. A receipt that also records a deliberate outbound attempt that failed shows
the isolation was tested in the same run. Whether to require it is open question 4.

The field names for place, tool, supplier and date are the ones the pipeline documents already use, so a reader
meets one vocabulary.

## How a receipt is graded

Two things are graded, and they must not be mixed.

**What Preflight knows.** Preflight did not see the run. The receipt is a document someone supplied. Its evidence
kind is therefore `declared`, the same as a path-info export or an image manifest in `update`.

**What the receipt says.** The receipt claims an observation, at a place. Using the grades settled in #282, a receipt
with `place.observed_on: off-target` claims `observed-off-target` and one with `target` claims `observed-on-target`.
`place.observed_on` is required, so a receipt can never be read as `observed-place-unknown`. A claimed place is the
producer's word. It is not physical qualification, and `hardware_verified` stays false.

A receipt from an x86 lab is `off-target` for any Jetson. It is not Jetson evidence, whatever else it says.

## What a valid receipt changes

This is the central decision and it is open question 1. The two options:

**Option A (recommended): `execution_verified` stays false, always. A separate section carries the receipt.**
`execution_verified` means "Preflight verified execution". Preflight never does, so the field never becomes true. A
new `execution_receipt` section reports what was supplied:

```json
"execution_receipt": {
  "state": "valid",
  "sha256": "sha256:...",
  "claims": "observed-off-target",
  "evidence": "declared",
  "checks": [...]
}
```

`state` is `absent` when no receipt was supplied and `valid` when one was read and bound. A receipt that cannot be read
or bound is refused, so there is no "invalid" state in a result.

**Option B: `execution_verified` becomes true when a valid, bound receipt is supplied.** One field, simple to read.
The cost is that a boolean other programs already read as Preflight's own finding would become true on a document's
word, and a receipt from an x86 lab would set it for a Jetson closure. That is the kind of quiet upgrade #282 was
opened to prevent.

## Binding

A receipt is only useful if it is about the same bytes as the evidence beside it. Proposed rules, following the
pipeline command:

- The caller supplies the receipt and, separately, its expected SHA-256 (a pin). A receipt whose bytes disagree with
  the pin is refused: untrustworthy evidence is not assessed.
- `subject.workload_digest` must equal the digest of the closure export, manifest or artifact given in the same
  command. A receipt about other bytes is refused.
- Without a pin, the receipt is read but its binding check is `UNKNOWN`, and nothing downstream can pass.

A pin establishes identity only. It does not show who wrote the receipt or that the run happened.

## Checks

Each check reports `PASS`, `FAIL`, `UNKNOWN` or `REQUIRES_HARDWARE`, with evidence `declared`.

| Check | `PASS` when | `FAIL` when | Otherwise |
|---|---|---|---|
| `receipt.binding` | Pin matches and the subject digest equals the supplied evidence | (refused, not failed) | `UNKNOWN`: no pin was supplied |
| `receipt.completed` | `run.completed` is true and `exit_status` is 0 | The run did not complete, or exited non-zero | Nothing else: the fields are required |
| `receipt.isolation` | Method is a listed one, `non_loopback_interfaces` is 0, and the outbound attempt was `refused` or `unreachable` | An interface other than loopback was visible, or the outbound attempt `succeeded` | `UNKNOWN`: the outbound attempt was `not-attempted` |
| `receipt.place` | Never by itself | Never | `REQUIRES_HARDWARE` when `off-target`. `UNKNOWN` when `target`: the claim is reported, and nothing ties it to a device |

`receipt.place` never passes. That is deliberate: the place is carried so a reader can see it, not so that it can be
counted as a pass.

Synthetic fixtures, one set per check: met, not met, absent, malformed, conflicting. Conflicting cases to cover
include `completed: false` with an exit status, `completed: true` with `null`, and a platform that disagrees with the
evidence beside it.

## Refusals

Exit 2 and no assessment for: not valid JSON; a repeated key; an unknown field; a missing field; a wrong format name;
a size over 1 MiB; a value outside its listed words or range; a date that does not exist; a pin that disagrees with
the bytes; a subject digest that disagrees with the supplied evidence; a symlinked, special or missing file where the
reader can tell.

## What a receipt does not establish

- That the run happened. It is a document.
- That the isolation was complete. A namespace with no interfaces denies the network; it says nothing about other
  channels, and the receipt does not describe them.
- That the workload is correct, fast enough, or safe. The receipt only claims an exit status.
- That the receipt is recent, or who wrote it. `producer.as_of` is the date the producer states for the run: a
  declared, historical date, not a trusted time. This draft defines no expiry, no signature and no root of trust.
- That it would run the same on a Jetson, when the run was off-target.
- That the target is the one named, when the run was on-target.
- That anything about GPU, CUDA or TensorRT works. A network-denied CPU run is not a GPU pass.

## Decisions

Decided by the operator on 2026-12-25, recorded on #293.

1. **`execution_verified` stays false.** Option A: a valid receipt is reported in its own `execution_receipt`
   section, graded `declared`. Reason: the field means Preflight verified execution, which it never does.
2. **Preflight defines the format.** The lab writes or converts its record to it. Reason: a public tool should not
   follow a private layout.
3. **`update` reads it first**, through `--execution-receipt` and `--execution-receipt-pin`. Reading a receipt by
   itself through `validate` is not built.
4. **The negative control is optional.** A receipt whose outbound attempt was not made is read, and
   `receipt.isolation` is `UNKNOWN`.

What the first reader settled that this draft left open:

- A result with a receipt is `egrit-preflight.update-assessment/2`. Without a receipt the result stays version 1,
  byte for byte, so the `absent` state proposed above is not used: the absence of the section is the absent state.
- `overall` counts the receipt's checks. An off-target `receipt.place` is `REQUIRES_HARDWARE`, which is listed apart
  and does not lower `overall`, as for every other check; an on-target one is `UNKNOWN`, which does.
- The subject digest is the SHA-256 of the `--to` file. `artifact` is refused by `update`, which is given none.
- `subject.platform` is checked for shape only. The files `update` reads declare no platform to compare it with.
- No name, version, platform, date or log digest from a receipt is copied into the result.
- Without a pin, `receipt.binding` is `UNKNOWN` and so is `overall` at best, but `receipt.completed` and
  `receipt.isolation` still report what the receipt says. The draft's "nothing downstream can pass" holds for the
  result as a whole, not for each check.
- A check left `UNKNOWN` carries evidence `none`, as everywhere else in Preflight; the draft's "with evidence
  `declared`" holds for a check that reaches an answer.
- An on-target claim gives `UNKNOWN` and an off-target one `REQUIRES_HARDWARE`, so with every other field equal an
  on-target receipt gives the weaker `overall`. Neither is ever better than supplying no receipt.

## Open questions as first put to the operator

Kept as written on 2026-12-24. All four are answered above.


Each is a decision only Denis can make. They are a queue: the first blocks the rest.

1. **What a valid receipt changes.** Option A or option B above. Blocks: the result shape and the schema.
   Recommendation: A.
2. **Whose format this is.** Either Preflight defines the format here and the lab writes or converts to it, or
   Preflight adopts the lab's existing record as it stands. Blocks: every field above. Adopting the lab's format is
   less work for the lab but ties a public tool to a private layout, and could not be done from this draft because the
   lab's record was not seen. Recommendation: Preflight defines it, and the lab confirms it can fill every required
   field.
3. **Where a receipt is read.** A new flag on `update` (`--execution-receipt FILE` with `--execution-receipt-pin`),
   or the existing offline `validate` command, or both. Blocks: the command surface. Recommendation: `update` first,
   because that is where the closure export it must bind to is already supplied.
4. **Whether the negative control is required.** If required, a receipt with `outbound_attempt: not-attempted` is
   refused. If optional, it is read and `receipt.isolation` stays `UNKNOWN`. Blocks: one refusal rule.
   Recommendation: optional, with `UNKNOWN`, so an honest older lab record is not thrown away.

## Not checked

- The lab's actual receipt, its fields and what its tooling can record.
- Whether any isolation method other than the three listed is in use.
- Whether a consumer of Preflight results already reads `execution_verified`, and how.
- When this draft was written nothing had been run. The reader built since is tested with invented receipts only.
