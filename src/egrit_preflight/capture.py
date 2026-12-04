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
import socket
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
LINE_RE = re.compile(r"^(\d{4,6}) ([A-Za-z0-9+/=]{1,%d}) ([0-9a-f]{8})$" % CHUNK)
HEADER_RE = re.compile(r"^%s lines=(\d{1,6}) bytes=(\d{1,9})$" % re.escape(PASTE_HEADER))
HASH_RE = re.compile(r"^sha256 ([0-9a-f]{64})$")
MAX_RESTORE_BYTES = 64 * 1024 * 1024


class Damaged(ValueError):
    """A paste that cannot be rebuilt exactly. The message names the line."""


def _sha256(data):
    return hashlib.sha256(data).hexdigest()


def _sha256_text(text):
    return "sha256:" + _sha256(text.encode("utf-8"))


def environment(root=Path("/")):
    """Which environment this ran in, so a reconnect that lands in another container can be told apart.

    Identifying values (host name, boot id) are kept only as SHA-256 hashes: enough to compare two bundles, not to
    name the machine.
    """
    markers = [m for m in (".dockerenv", "run/.containerenv") if (root / m).exists()]
    created = None
    for m in markers:
        try:
            created = datetime.fromtimestamp((root / m).stat().st_mtime, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            break
        except OSError:
            pass
    try:
        boot_id = (root / "proc/sys/kernel/random/boot_id").read_text(encoding="ascii", errors="replace").strip()
    except OSError:
        boot_id = ""
    host = socket.gethostname() if root == Path("/") else ""
    return {"context": "container" if markers else "no container marker found",
            "container_markers": ["/" + m for m in markers],
            "container_marker_mtime": created,
            "container_marker_mtime_note": None if created is None else
            "modification time of the container marker, which container engines write at creation; not authenticated",
            "hostname_sha256": _sha256_text(host) if host else None,
            "boot_id_sha256": _sha256_text(boot_id) if boot_id else None}


def not_run(reason):
    return {"ran": False, "reason": reason, "file": None}


def write_bundle(directory, results, steps, env, now=None):
    """Write the bundle to a new directory. `results` maps a step name to a JSON-serialisable result.

    Returns (hash line value, list of paths written). Refuses an existing path.
    """
    directory = Path(directory)
    directory.mkdir(parents=False, exist_ok=False)
    written = [directory]
    files = {}
    for name, result in sorted(results.items()):
        if not NAME_RE.match(name):
            raise ValueError(f"bad step name {name!r}")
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
    for line in sums.decode("ascii").splitlines():
        match = re.fullmatch(r"([0-9a-f]{64})  (\S+)", line)
        if not match or not NAME_RE.match(match.group(2)):
            raise ValueError(f"{SUMS}: unreadable line {line[:80]!r}")
        if _sha256((directory / match.group(2)).read_bytes()) != match.group(1):
            raise ValueError(f"{match.group(2)} does not agree with {SUMS}")
        names.add(match.group(2))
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


def restore(text, directory):
    """Rebuild a bundle from pasted text into a new directory. Text around the block is ignored.

    Raises Damaged naming the line (its number in the paste and in the text given) when anything does not agree.
    Returns the hash line value of the rebuilt bundle.
    """
    raw = text.splitlines()
    start = next((i for i, line in enumerate(raw) if line.strip().startswith(PASTE_HEADER)), None)
    if start is None:
        raise Damaged("no paste header found; copy from the line that starts with "
                      f"'{PASTE_HEADER}'")
    header = HEADER_RE.match(raw[start].strip())
    if not header:
        raise Damaged(f"text line {start + 1}: the header is damaged")
    count, size = int(header.group(1)), int(header.group(2))
    if size > MAX_RESTORE_BYTES:
        raise Damaged(f"text line {start + 1}: the header names {size} bytes, more than restore accepts")
    hashed = HASH_RE.match(raw[start + 1].strip()) if start + 1 < len(raw) else None
    if not hashed:
        raise Damaged(f"text line {start + 2}: the sha256 line after the header is missing or damaged")
    digest = hashed.group(1)
    chunks, expected = [], 1
    for index in range(start + 2, len(raw)):
        line = raw[index].strip()
        if not line:
            continue
        if line == PASTE_END:
            break
        where = f"text line {index + 1}"
        match = LINE_RE.match(line)
        if not match:
            raise Damaged(f"{where} (expected paste line {expected:04d}): not a paste line; it may have been wrapped "
                          "or cut")
        number, chunk, check = int(match.group(1)), match.group(2), match.group(3)
        if number != expected:
            raise Damaged(f"{where}: paste line {number:04d} found where {expected:04d} was expected; a line is "
                          "missing, repeated or wrapped")
        if _sha256(chunk.encode("ascii"))[:8] != check:
            raise Damaged(f"{where} (paste line {number:04d}): its checksum does not agree; a character was changed "
                          "or dropped")
        chunks.append(chunk)
        expected += 1
    else:
        raise Damaged(f"no end line found after paste line {expected - 1:04d}; copy through '{PASTE_END}'")
    if len(chunks) != count:
        raise Damaged(f"the header names {count} paste lines and {len(chunks)} were found")
    try:
        payload = base64.b64decode("".join(chunks), validate=True)
    except ValueError as exc:
        raise Damaged(f"the paste lines do not decode ({exc})") from None
    if len(payload) != size:
        raise Damaged(f"the header names {size} bytes and the paste decodes to {len(payload)}")
    files, at = {}, 0
    while at < len(payload):
        name_end = payload.index(b"\n", at)
        name = payload[at:name_end].decode("ascii")
        length_end = payload.index(b"\n", name_end + 1)
        length = int(payload[name_end + 1:length_end])
        if not NAME_RE.match(name) or name in files:
            raise Damaged(f"the paste names a bad or repeated file {name[:64]!r}")
        files[name] = payload[length_end + 1:length_end + 1 + length]
        at = length_end + 1 + length
    if SUMS not in files or "sha256:" + _sha256(files[SUMS]) != "sha256:" + digest:
        raise Damaged("the rebuilt bundle's hash does not agree with the header")
    directory = Path(directory)
    directory.mkdir(parents=False, exist_ok=False)
    for name, data in sorted(files.items()):
        with open(directory / name, "xb") as stream:
            stream.write(data)
    rebuilt = bundle_hash(directory)
    if rebuilt != "sha256:" + digest:
        raise Damaged("the rebuilt bundle does not agree with its own SHA256SUMS")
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
