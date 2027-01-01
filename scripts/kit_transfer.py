"""Get the board kit's results off the board, and check them on arrival (board kit).

    python3 kit_transfer.py bundle RESULTS_DIR            on the board: one tar of the small result files, with hashes
    python3 kit_transfer.py upload BUNDLE URL             on the board: one HTTP PUT to an address you were given
    python3 kit_transfer.py text BUNDLE                   on the board: the bundle as text, where only a screen leaves
    python3 kit_transfer.py restore TEXT_FILE BUNDLE      on your machine: the bundle back from that text
    python3 kit_transfer.py receive BUNDLE INTO --sha256 HEX   on your machine: verify, unpack, summarise

The bundle holds the results log, the device record, the capture bundle and the measurement records. It never holds a
model, an engine or a root filesystem. `upload` sends that one file to the one address given and nothing else; the kit
runs it only when KIT_UPLOAD_URL is set. No credential is read, stored or asked for: an upload address that carries its
own short-lived permission is typed by the operator and is not written to any file.

The hashes show that the bytes arrived unchanged. They do not authenticate the board or whoever operates it.
"""

import argparse
import base64
import hashlib
import io
import os
import re
import sys
import tarfile
import urllib.error
import urllib.parse
import urllib.request

NAME = "egrit-kit-results.tar"
KEEP = ("results.txt", "device.json", "build-record.json", "transfer-note.txt")
KEEP_DIRS = ("capture", "measure")
SKIP_SUFFIXES = (".onnx", ".engine", ".tar.gz", ".part")
MAX_BUNDLE = 64 << 20
BEGIN, END = "-----BEGIN EGRIT KIT RESULTS-----", "-----END EGRIT KIT RESULTS-----"
SEAL = re.compile(rb"sha256 ([0-9a-f]{64}) \(of every line above this one\)\n?")


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def members(results):
    for name in KEEP:
        if os.path.isfile(os.path.join(results, name)):
            yield name
    for folder in KEEP_DIRS:
        for root, dirs, files in os.walk(os.path.join(results, folder)):
            dirs.sort()
            for name in sorted(files):
                path = os.path.join(root, name)
                if not os.path.islink(path) and not name.endswith(SKIP_SUFFIXES):
                    yield os.path.relpath(path, results)


def bundle(results, epoch=0):
    """One uncompressed tar, reproducible for the same files: SHA256SUMS first, then each file it lists."""
    names = sorted(members(results))
    if "results.txt" not in names:
        raise SystemExit("REFUSED: no results.txt in " + results)
    blobs = {}
    for name in names:
        with open(os.path.join(results, name), "rb") as handle:
            blobs[name] = handle.read()
    sums = "".join(f"{sha256(blobs[name])}  {name}\n" for name in names).encode()
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.PAX_FORMAT) as tar:
        for name, data in [("SHA256SUMS", sums)] + [(name, blobs[name]) for name in names]:
            info = tarfile.TarInfo(name)
            info.size, info.mtime, info.mode = len(data), epoch, 0o644
            tar.addfile(info, io.BytesIO(data))
    data = raw.getvalue()
    if len(data) > MAX_BUNDLE:
        raise SystemExit(f"REFUSED: the bundle would be {len(data)} bytes, over the {MAX_BUNDLE} limit")
    path = os.path.join(results, NAME)
    with open(path, "wb") as handle:
        handle.write(data)
    return path, sha256(data), len(data), names


def upload(path, url, timeout=120):
    """One PUT of one file. Says the host and the status; never prints the address, which may carry a permission."""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https" and parts.hostname not in ("127.0.0.1", "localhost"):
        raise SystemExit("REFUSED: the upload address must be https")
    with open(path, "rb") as handle:
        data = handle.read()
    headers = {"Content-Type": "application/x-tar", "Content-Length": str(len(data))}
    if (parts.hostname or "").endswith(".blob.core.windows.net"):
        headers["x-ms-blob-type"] = "BlockBlob"
    request = urllib.request.Request(url, data=data, method="PUT", headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status = response.status
    except urllib.error.HTTPError as error:
        print(f"upload to {parts.hostname}: REFUSED by the server, HTTP {error.code}")
        return 1
    except (urllib.error.URLError, OSError) as error:
        print(f"upload to {parts.hostname}: NOT SENT ({type(getattr(error, 'reason', error)).__name__})")
        return 1
    print(f"upload to {parts.hostname}: HTTP {status}, {len(data)} bytes, SHA-256 {sha256(data)}")
    return 0 if 200 <= status < 300 else 1


def as_text(path):
    with open(path, "rb") as handle:
        data = handle.read()
    body = base64.b64encode(data).decode()
    lines = [BEGIN, f"bytes {len(data)} sha256 {sha256(data)}"]
    lines += [body[i:i + 76] for i in range(0, len(body), 76)]
    return "\n".join(lines + [END]) + "\n"


def restore(text):
    """The bundle back from pasted text. Anything outside the two marker lines is ignored; anything wrong is refused."""
    lines = [line.strip() for line in text.splitlines()]
    if lines.count(BEGIN) != 1 or lines.count(END) != 1 or lines.index(BEGIN) > lines.index(END):
        raise SystemExit("REFUSED: expected exactly one BEGIN line followed by one END line")
    inner = lines[lines.index(BEGIN) + 1:lines.index(END)]
    match = re.fullmatch(r"bytes (\d+) sha256 ([0-9a-f]{64})", inner[0] if inner else "")
    if not match:
        raise SystemExit("REFUSED: the size and hash line is missing")
    try:
        data = base64.b64decode("".join(inner[1:]), validate=True)
    except ValueError:
        raise SystemExit("REFUSED: the text is not intact base64") from None
    if len(data) != int(match.group(1)) or sha256(data) != match.group(2):
        raise SystemExit("REFUSED: the restored bytes do not match the size and hash the board printed")
    return data


def blocks(log):
    """Each block in a results log and how it ended: (name, outcome)."""
    found, name = [], None
    for line in log.decode("utf-8", "replace").splitlines():
        if line.startswith("=== "):
            if name:
                found.append((name, "NO OUTCOME RECORDED"))
            name = line[4:].split(" ")[0]
        elif name and (line.startswith(("exit ", "SKIPPED: ", "TIMED OUT", "INTERRUPTED"))):
            found.append((name, line))
            name = None
    if name:
        found.append((name, "NO OUTCOME RECORDED"))
    return found


def receive(path, into, expected):
    with open(path, "rb") as handle:
        data = handle.read(MAX_BUNDLE + 1)
    if len(data) > MAX_BUNDLE:
        raise SystemExit("REFUSED: larger than a kit bundle can be")
    if sha256(data) != expected.lower():
        raise SystemExit(f"REFUSED: SHA-256 is {sha256(data)}, not the {expected} you were given")
    if os.path.exists(into):
        raise SystemExit("REFUSED: the destination exists; receive into a new directory")
    files = {}
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as tar:
        for info in tar:
            name = info.name
            if (not info.isfile() or name.startswith("/") or ".." in name.split("/") or name in files
                    or "\\" in name):
                raise SystemExit(f"REFUSED: unsafe or repeated member {name!r}")
            files[name] = tar.extractfile(info).read()
    listed = {}
    for line in files.get("SHA256SUMS", b"").decode("utf-8", "replace").splitlines():
        digest, _, name = line.partition("  ")
        listed[name] = digest
    if set(listed) != set(files) - {"SHA256SUMS"} or not listed:
        raise SystemExit("REFUSED: SHA256SUMS does not list exactly the files in the bundle")
    for name, digest in listed.items():
        if sha256(files[name]) != digest:
            raise SystemExit(f"REFUSED: {name} does not match SHA256SUMS")
    if "results.txt" not in files:
        raise SystemExit("REFUSED: results.txt is missing from the kit bundle")
    log = files["results.txt"]
    lines = log.splitlines(keepends=True)
    seal = SEAL.fullmatch(lines[-1]) if lines else None
    if seal:
        sealed = sha256(b"".join(lines[:-1])) == seal.group(1).decode()
        state = "sealed and intact" if sealed else None
        if not sealed:
            raise SystemExit("REFUSED: results.txt does not match its own seal line")
    else:
        state = "NOT SEALED: the run was interrupted or is partial"
    for name, content in files.items():
        target = os.path.join(into, name)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(target, "wb") as handle:
            handle.write(content)
    return state, blocks(log), sorted(files)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("bundle").add_argument("results")
    up = sub.add_parser("upload")
    up.add_argument("bundle")
    up.add_argument("url")
    sub.add_parser("text").add_argument("bundle")
    back = sub.add_parser("restore")
    back.add_argument("text")
    back.add_argument("bundle")
    got = sub.add_parser("receive")
    got.add_argument("bundle")
    got.add_argument("into")
    got.add_argument("--sha256", required=True)
    args = parser.parse_args(argv)
    if args.action == "bundle":
        path, digest, size, names = bundle(args.results)
        print(f"bundle {path}: {size} bytes, {len(names)} files, SHA-256 {digest}")
        print("Write that SHA-256 down separately from the bundle before moving it.")
    elif args.action == "upload":
        return upload(args.bundle, args.url)
    elif args.action == "text":
        sys.stdout.write(as_text(args.bundle))
    elif args.action == "restore":
        with open(args.text, encoding="utf-8", errors="replace") as handle:
            data = restore(handle.read())
        if os.path.exists(args.bundle):
            raise SystemExit("REFUSED: the destination exists")
        with open(args.bundle, "wb") as handle:
            handle.write(data)
        print(f"restored {args.bundle}: {len(data)} bytes, SHA-256 {sha256(data)}")
    else:
        state, outcomes, names = receive(args.bundle, args.into, args.sha256)
        print(f"received {len(names)} files into {args.into}; results log {state}")
        for name, outcome in outcomes:
            print(f"  {name}: {outcome}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
