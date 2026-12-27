"""Target-record packs: several target records in one dated file that stops being usable when it expires.

A pack is a JSON object:

    {
      "format": "egrit-preflight.target-pack/1",
      "pack_id": "example-jetpack-records",
      "issued_at": "2026-11-30T00:00:00Z",
      "expires_at": "2027-02-28T00:00:00Z",
      "records": [{"id": "jetpack-6.2", "record": {...a target record...}}, ...],
      "content_sha256": "<hex of the canonical bytes of every field above>"
    }

`load_pack` reads it with no network call and either returns the pack or refuses it with one fixed reason from
`REASONS`. The rules:

- `content_sha256` is the SHA-256 of the pack without `content_sha256` and `signature`, as compact JSON with sorted
  keys (`canonical`). A pack whose bytes were changed after it was written fails with `digest_mismatch`. The digest
  detects a change made by mistake or in transit; it does not stop someone who rewrites the digest too. A pin given by
  the user (`expected_sha256`, the SHA-256 of the whole file, obtained separately) does, and a signature will. This
  version reads no signature: a `signature` field is ignored, never trusted.
- A pack is usable from `issued_at` until `expires_at`. Past its expiry it is refused as `expired`; a pack issued in
  the future is refused as `not_yet_valid`. `clock_margin_seconds` widens both windows against an untrusted clock: a
  margin can only make a pack unusable sooner, never usable longer.
- Every record id is unique, and every record is a JSON object. A record is still only a declaration: loading it
  from a pack changes nothing about how it is graded.

An expired pack is not a failed check of the image: the caller reports its facts as UNKNOWN, never PASS.
"""

import datetime
import hashlib
import json
import re

from . import safe

FORMAT = "egrit-preflight.target-pack/1"
REASONS = {
    "unreadable": "the pack file cannot be read",
    "malformed": "the pack is not a JSON object of the documented shape",
    "format": "the pack's format is not " + FORMAT,
    "digest_mismatch": "the pack's content does not match its content_sha256",
    "pin_mismatch": "the pack file's SHA-256 is not the one given",
    "not_yet_valid": "the pack's issued_at is in the future",
    "expired": "the pack is past its expires_at",
    "duplicate_record": "two records in the pack share an id",
    "unknown_record": "the pack has no record with that id",
    "record_required": "the pack holds more than one record; name one",
}
ID_RE = re.compile(r"[a-z0-9]+(?:[.-][a-z0-9]+)*")
HEX_RE = re.compile(r"[0-9a-f]{64}")
TIME_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")
UNSIGNED = ("content_sha256", "signature")


class PackRefused(ValueError):
    """A pack that must not be used. `reason` is one key of REASONS."""

    def __init__(self, reason, detail=None):
        self.reason = reason
        self.detail = detail
        text = f"{reason}: {REASONS[reason]}"
        super().__init__(text + (f" ({safe.clean(detail)})" if detail else ""))


def canonical(pack):
    """The bytes `content_sha256` covers: the pack without its digest and signature, compact, keys sorted."""
    body = {k: v for k, v in pack.items() if k not in UNSIGNED}
    return json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode("ascii")


def seal(pack):
    """The pack with `content_sha256` set. For writing packs and fixtures; it signs nothing."""
    out = {k: v for k, v in pack.items() if k not in UNSIGNED}
    out["content_sha256"] = hashlib.sha256(canonical(out)).hexdigest()
    return out


def _time(value):
    if not isinstance(value, str) or not TIME_RE.fullmatch(value):
        raise PackRefused("malformed", "issued_at and expires_at are UTC times such as 2026-11-30T00:00:00Z")
    try:
        return datetime.datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc)
    except ValueError:
        raise PackRefused("malformed", "not a calendar time") from None


def is_pack(value):
    """True when a parsed JSON value says it is a pack (it may still be refused)."""
    return isinstance(value, dict) and "format" in value and "records" in value


def check_pack(pack, data=None, now=None, expected_sha256=None, clock_margin_seconds=0):
    """Check a parsed pack. `data` is the file's bytes, needed only for `expected_sha256`. Returns the pack."""
    if expected_sha256 is not None:
        if not isinstance(expected_sha256, str) or not HEX_RE.fullmatch(expected_sha256.lower()):
            raise PackRefused("pin_mismatch", "the pin is not 64 hexadecimal characters")
        if data is None or hashlib.sha256(data).hexdigest() != expected_sha256.lower():
            raise PackRefused("pin_mismatch")
    if not isinstance(pack, dict):
        raise PackRefused("malformed")
    if pack.get("format") != FORMAT:
        raise PackRefused("format")
    for key in ("pack_id", "issued_at", "expires_at", "records", "content_sha256"):
        if key not in pack:
            raise PackRefused("malformed", f"missing {key}")
    if not isinstance(pack["pack_id"], str) or len(pack["pack_id"]) > 64 or not ID_RE.fullmatch(pack["pack_id"]):
        raise PackRefused("malformed", "pack_id is lowercase words joined by hyphens or dots, at most 64 characters")
    if not isinstance(pack["content_sha256"], str) or not HEX_RE.fullmatch(pack["content_sha256"]):
        raise PackRefused("malformed", "content_sha256 is 64 lower-case hexadecimal characters")
    try:
        digest = hashlib.sha256(canonical(pack)).hexdigest()
    except (TypeError, ValueError):
        raise PackRefused("malformed", "the pack cannot be written canonically") from None
    if digest != pack["content_sha256"]:
        raise PackRefused("digest_mismatch")
    issued, expires = _time(pack["issued_at"]), _time(pack["expires_at"])
    if expires <= issued:
        raise PackRefused("malformed", "expires_at is not after issued_at")
    records = pack["records"]
    if not isinstance(records, list) or not records:
        raise PackRefused("malformed", "records is a non-empty list")
    seen = set()
    for entry in records:
        if not isinstance(entry, dict) or set(entry) != {"id", "record"} or not isinstance(entry["record"], dict):
            raise PackRefused("malformed", "each record is {\"id\": ..., \"record\": {...}}")
        rid = entry["id"]
        if not isinstance(rid, str) or len(rid) > 64 or not ID_RE.fullmatch(rid):
            raise PackRefused("malformed", "a record id is lowercase words joined by hyphens or dots")
        if rid in seen:
            raise PackRefused("duplicate_record", rid)
        seen.add(rid)
    if not isinstance(clock_margin_seconds, int) or clock_margin_seconds < 0:
        raise ValueError("clock_margin_seconds is a whole number of seconds, zero or more")
    now = now or datetime.datetime.now(datetime.timezone.utc)
    margin = datetime.timedelta(seconds=clock_margin_seconds)
    if now + margin >= expires:
        raise PackRefused("expired", pack["expires_at"])
    if now - margin < issued:
        raise PackRefused("not_yet_valid", pack["issued_at"])
    return pack


def load_pack(path, now=None, expected_sha256=None, clock_margin_seconds=0):
    """Read and check a pack file. Returns (pack, file bytes); raises PackRefused."""
    try:
        data = safe.read_small_file(path)
    except OSError as e:
        raise PackRefused("unreadable", str(e)) from None
    try:
        pack = safe.loads_unique(data.decode("utf-8"))
    except UnicodeDecodeError:
        pack = None
    if pack is None:
        raise PackRefused("malformed", "not valid JSON")
    return check_pack(pack, data, now, expected_sha256, clock_margin_seconds), data


def select(pack, record_id=None):
    """One record of a checked pack, with where it came from. A pack of one record needs no id."""
    records = pack["records"]
    if record_id is None:
        if len(records) != 1:
            raise PackRefused("record_required", ", ".join(e["id"] for e in records))
        entry = records[0]
    else:
        entry = next((e for e in records if e["id"] == record_id), None)
        if entry is None:
            raise PackRefused("unknown_record", record_id)
    return entry["record"], {"pack_id": pack["pack_id"], "record_id": entry["id"],
                             "issued_at": pack["issued_at"], "expires_at": pack["expires_at"],
                             "content_sha256": pack["content_sha256"]}
