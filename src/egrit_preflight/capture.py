"""capture (#129): one bundle of the read-only results that can leave the machine.

The bundle is a new directory of JSON files: one per step that ran, `manifest.json` (what ran, what did not and why,
and the environment it ran in) and `SHA256SUMS`. Its hash line is the SHA-256 of `SHA256SUMS`, which names the hash of
every other file, so one short line ties any later copy of the bundle to this run.

The paste-safe form carries the same bytes as narrow, numbered, checksummed text lines that survive a console which
wraps lines or drops characters: `restore` rebuilds a byte-identical bundle, or fails and names the damaged line.

No network use, no install, no privileged operation. A step that did not run is recorded as not run, with the reason,
never as a result (#119).
"""

import base64
import hashlib
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path

from . import __version__

FORMAT = "egrit-preflight.capture/1"
SUMS = "SHA256SUMS"
MANIFEST = "manifest.json"
PASTE_HEADER = "egrit-preflight capture paste/1"
PASTE_END = "egrit-preflight capture paste end"
CHUNK = 48  # base64 characters a line; with the number and checksum a line stays under 70 characters
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
# Seven line digits cover the declared decoded-byte bound at the writer's chunk width.
LINE_RE = re.compile(r"^([0-9]{4,7}) ([A-Za-z0-9+/=]{1,%d}) ([0-9a-f]{8})$" % CHUNK)
HEADER_RE = re.compile(r"^%s lines=([0-9]{1,7}) bytes=([0-9]{1,9})$" % re.escape(PASTE_HEADER))
HASH_RE = re.compile(r"^sha256 ([0-9a-f]{64})$")
MAX_RESTORE_BYTES = 64 * 1024 * 1024
MAX_PASTE_TEXT_CHARS = 4 * MAX_RESTORE_BYTES
MAX_PASTE_MEMBERS = 8192
MAX_PASTE_NAME_BYTES = 64
_LINE_BREAK = re.compile(r"\r\n|[\n\r\v\f\x1c-\x1e\x85\u2028\u2029]")
_SUM_ROW = re.compile(rb"([0-9a-f]{64})  ([A-Za-z0-9][A-Za-z0-9._-]{0,63})")
_DEVICE_STEMS = {"CON", "PRN", "AUX", "NUL"} | {f"{prefix}{n}" for prefix in ("COM", "LPT") for n in range(1, 10)}


class Damaged(ValueError):
    """A paste that cannot be rebuilt exactly. The message names the line."""


class RestoreIncomplete(RuntimeError):
    """The destination was created, but writing or verifying it did not succeed."""

    def __init__(self):
        super().__init__("the restored output could not be verified")


def _sha256(data):
    return hashlib.sha256(data).hexdigest()


def not_run(reason):
    return {"ran": False, "reason": reason, "file": None}


def _valid_member_name(name):
    """A portable member name that the paste decoder can reconstruct exactly."""
    return (bool(NAME_RE.fullmatch(name)) and not name.endswith(".")
            and name.split(".", 1)[0].upper() not in _DEVICE_STEMS)


def write_bundle(directory, results, steps, env, now=None):
    """Write the bundle to a new directory. `results` maps a step name to a JSON-serialisable result.

    Returns (hash line value, list of paths written). Refuses an existing path.
    """
    # Check every output filename before creating the destination or changing
    # steps. The manifest is reserved; paste restore rejects case-folded collisions.
    seen = {MANIFEST.lower(), SUMS.lower()}
    for name in results:
        if not isinstance(name, str):
            raise ValueError(f"bad step name {name!r}")
        filename = f"{name}.json"
        if not _valid_member_name(filename) or filename.lower() in seen:
            raise ValueError(f"bad or repeated step name {name!r}")
        seen.add(filename.lower())
    directory = Path(directory)
    directory.mkdir(parents=False, exist_ok=False)
    written = [directory]
    files = {}
    for name, result in sorted(results.items()):
        data = (json.dumps(result, indent=2, sort_keys=True) + "\n").encode("utf-8")
        files[f"{name}.json"] = data
        steps[name] = {"ran": True, "reason": None, "file": f"{name}.json"}
    manifest = {"format": FORMAT, "tool_version": __version__,
                "created_at": (now or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "environment": env, "steps": dict(sorted(steps.items())),
                "files": {name: "sha256:" + _sha256(data) for name, data in sorted(files.items())},
                "scope": "Read-only results from this machine. A step that did not run is recorded as not run, "
                         "with its reason, never as a result. Nothing was installed, and nothing outside this "
                         "directory was written by capture."}
    files[MANIFEST] = (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode("utf-8")
    sums = "".join(f"{_sha256(data)}  {name}\n" for name, data in sorted(files.items())).encode("ascii")
    files[SUMS] = sums
    for name, data in sorted(files.items()):
        path = directory / name
        with open(path, "xb") as stream:
            stream.write(data)
        written.append(path)
    return "sha256:" + _sha256(sums), written


def bundle_hash(directory):
    """Recompute the hash line from a bundle on disk, checking every file SHA256SUMS names. Raises ValueError."""
    directory = Path(directory)
    sums = (directory / SUMS).read_bytes()
    names = set()
    # Use the same raw checksum-row framing as in-memory paste verification.
    # Text splitlines would silently treat other control bytes as separators.
    for line in sums.splitlines():
        row = _SUM_ROW.fullmatch(line)
        if row is None:
            raise ValueError(f"{SUMS}: unreadable line {line[:80]!r}")
        name = row.group(2).decode("ascii")
        if name == SUMS or name in names:
            raise ValueError(f"{SUMS}: repeated or reserved name {name!r}")
        if _sha256((directory / name).read_bytes()).encode("ascii") != row.group(1):
            raise ValueError(f"{name} does not agree with {SUMS}")
        names.add(name)
    extra = sorted(p.name for p in directory.iterdir() if p.name not in names | {SUMS})
    if extra:
        raise ValueError(f"files not in {SUMS}: {', '.join(extra)}")
    return "sha256:" + _sha256(sums)


def _payload(directory):
    """The bundle as one byte string: for each file in name order, its name, its length and its bytes."""
    parts = []
    for path in sorted(Path(directory).iterdir(), key=lambda p: p.name):
        data = path.read_bytes()
        parts.append(path.name.encode("ascii") + b"\n" + str(len(data)).encode("ascii") + b"\n" + data)
    return b"".join(parts)


def paste_lines(directory):
    """The paste-safe form, every line under 80 characters: a header with the line and byte counts, the bundle hash on
    its own line, numbered lines of base64 each with the first 8 hex digits of its SHA-256, and an end line."""
    digest = bundle_hash(directory)[len("sha256:"):]
    payload = _payload(directory)
    text = base64.b64encode(payload).decode("ascii")
    chunks = [text[i:i + CHUNK] for i in range(0, len(text), CHUNK)] or [""]
    lines = [f"{PASTE_HEADER} lines={len(chunks)} bytes={len(payload)}", f"sha256 {digest}"]
    lines += [f"{n:04d} {chunk} {_sha256(chunk.encode('ascii'))[:8]}" for n, chunk in enumerate(chunks, 1)]
    lines.append(PASTE_END)
    return lines


def _paste_lines(text):
    """Yield numbered splitlines without allocating an index of the entire console transcript."""
    start, number = 0, 0
    for number, separator in enumerate(_LINE_BREAK.finditer(text), 1):
        yield number, text[start:separator.start()].strip()
        start = separator.end()
    if start < len(text):
        yield number + 1, text[start:].strip()


def _paste_files(payload):
    files, folded, at = {}, set(), 0
    view = memoryview(payload)
    decimal_width = len(str(MAX_RESTORE_BYTES))
    while at < len(payload):
        if len(files) >= MAX_PASTE_MEMBERS:
            raise Damaged("the paste names more files than restore accepts")
        name_end = payload.find(b"\n", at, at + MAX_PASTE_NAME_BYTES + 1)
        if name_end < 0 or not payload[at:name_end].isascii():
            raise Damaged("a paste member has a damaged name")
        name = payload[at:name_end].decode("ascii")
        key = name.lower()
        if not _valid_member_name(name) or key in folded:
            raise Damaged("the paste names a bad or repeated file")
        at = name_end + 1
        length_end = payload.find(b"\n", at, at + decimal_width + 1)
        if length_end < 0 or not payload[at:length_end].isdigit():
            raise Damaged("a paste member has a damaged byte count")
        length = int(payload[at:length_end])
        at = length_end + 1
        if length > len(payload) - at:
            raise Damaged("a paste member ends before its declared byte count")
        files[name] = bytes(view[at:at + length])
        folded.add(key)
        at += length
    return files


def _check_paste_sums(files, digest):
    sums = files.get(SUMS)
    if sums is None or _sha256(sums) != digest:
        raise Damaged("the rebuilt bundle's hash does not agree with the header")
    pending = set(files) - {SUMS}
    # 64 hex, two spaces, basename, optional CR and LF.
    max_sum_bytes = len(pending) * (64 + 2 + MAX_PASTE_NAME_BYTES + 2)
    if len(sums) > max_sum_bytes:
        raise Damaged("the rebuilt bundle does not agree with its own SHA256SUMS")
    for line in sums.splitlines():
        row = _SUM_ROW.fullmatch(line)
        if row is None:
            raise Damaged("the rebuilt bundle does not agree with its own SHA256SUMS")
        name = row.group(2).decode("ascii")
        if name not in pending or _sha256(files[name]).encode("ascii") != row.group(1):
            raise Damaged("the rebuilt bundle does not agree with its own SHA256SUMS")
        pending.remove(name)
    if pending:
        raise Damaged("the rebuilt bundle does not agree with its own SHA256SUMS")


def decode_paste(text, *, standalone=False):
    """Check one bounded native console paste in memory and return (sha256, member_bytes).

    With standalone=True, refuse any nonblank text outside the frame.
    Raises Damaged for inconsistent input. This verifies framing and included
    checksums, not authorship, manifest semantics or hardware.
    """
    if not isinstance(text, str) or len(text) > MAX_PASTE_TEXT_CHARS:
        raise Damaged("the paste is not bounded text")

    lines = _paste_lines(text)
    for start, line in lines:
        if line.startswith(PASTE_HEADER):
            break
        if standalone and line:
            raise Damaged("unexpected text before the paste header")
    else:
        raise Damaged("no paste header found; copy from the line that starts with "
                      f"'{PASTE_HEADER}'")
    header = HEADER_RE.fullmatch(line)
    if not header:
        raise Damaged(f"text line {start}: the header is damaged")
    count, size = int(header.group(1)), int(header.group(2))
    if size > MAX_RESTORE_BYTES:
        raise Damaged(f"text line {start}: the header names {size} bytes, more than restore accepts")
    encoded_size = 4 * ((size + 2) // 3)
    if size == 0 or count != (encoded_size + CHUNK - 1) // CHUNK:
        raise Damaged(f"text line {start}: the header's line and byte counts do not agree")
    _, hash_line = next(lines, (None, ""))
    hashed = HASH_RE.fullmatch(hash_line)
    if not hashed:
        raise Damaged(f"text line {start + 1}: the sha256 line after the header is missing or damaged")
    digest = hashed.group(1)
    payload, expected = bytearray(), 1
    for index, line in lines:
        if not line:
            continue
        if line == PASTE_END:
            break
        where = f"text line {index}"
        match = LINE_RE.fullmatch(line)
        if not match:
            raise Damaged(f"{where} (expected paste line {expected:04d}): not a paste line; it may have been wrapped "
                          "or cut")
        number, chunk, check = int(match.group(1)), match.group(2).encode("ascii"), match.group(3)
        if number != expected:
            raise Damaged(f"{where}: paste line {number:04d} found where {expected:04d} was expected; a line is "
                          "missing, repeated or wrapped")
        if _sha256(chunk)[:8] != check:
            raise Damaged(f"{where} (paste line {number:04d}): its checksum does not agree; a character was changed "
                          "or dropped")
        if number > count or len(chunk) != min(CHUNK, encoded_size - (number - 1) * CHUNK):
            raise Damaged(f"{where}: paste line {number:04d} does not fit the declared byte count")
        try:
            if number < count and b"=" in chunk:
                raise ValueError("padding before the final paste line")
            payload.extend(base64.b64decode(chunk, validate=True))
        except ValueError:
            raise Damaged(f"{where}: paste line {number:04d} is not valid base64") from None
        if len(payload) > size:
            raise Damaged("the decoded paste exceeds its declared byte count")
        expected += 1
    else:
        raise Damaged(f"no end line found after paste line {expected - 1:04d}; copy through '{PASTE_END}'")
    if standalone and any(line for _, line in lines):
        raise Damaged("unexpected text after the paste end")
    if expected != count + 1:
        raise Damaged(f"the header names {count} paste lines and {expected - 1} were found")
    if len(payload) != size:
        raise Damaged(f"the header names {size} bytes and the paste decodes to {len(payload)}")

    files = _paste_files(payload)
    _check_paste_sums(files, digest)
    return "sha256:" + digest, files


def restore(text, directory):
    """Rebuild a verified paste into a new directory; reject damage before creating it."""
    digest, files = decode_paste(text)
    directory = Path(directory)
    directory.mkdir(parents=False, exist_ok=False)
    try:
        for name, data in sorted(files.items()):
            with open(directory / name, "xb") as stream:
                stream.write(data)
        rebuilt = bundle_hash(directory)
    except (OSError, ValueError):
        raise RestoreIncomplete() from None
    if rebuilt != digest:
        raise RestoreIncomplete()
    return rebuilt


def default_directory(now=None):
    return Path("preflight-capture-" + (now or datetime.now(timezone.utc)).strftime("%Y%m%dT%H%M%SZ"))


def footprint(written, extra=()):
    lines = ["Footprint: capture wrote these paths and nothing else:"]
    lines += [f"  {os.fspath(p)}" for p in written]
    for path, why in extra:
        lines.append(f"  {os.fspath(path)} ({why})")
    lines.append("It installed nothing, changed no setting and used no network. Remove the bundle with: rm -r "
                 + os.fspath(written[0]))
    return lines
