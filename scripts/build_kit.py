"""Build the board kit tarball (#122) reproducibly: the same inputs and epoch give the same bytes.

    python3 scripts/build_kit.py --wheel dist/egrit_preflight-X.Y.Z-py3-none-any.whl --epoch 1796001683 \
        -o egrit-preflight-kit-X.Y.Z.tar

The kit holds run-kit.sh, its helper scripts, the sample inputs from examples/kit and the given wheel. Every entry has the epoch as its
time, owner 0:0 and a fixed mode; entries are sorted. It prints the tarball's SHA-256.

An output named `.tar` is written uncompressed, and that is the form a release publishes: its bytes depend only on
the inputs, not on which compression library the building machine has, so the hash in the release notes holds on any
machine. Any other name is gzipped, with no name or time in the gzip header.

The root filesystem and the small ONNX model are not inside the kit. run-kit.sh fetches each from the public address
in inputs/pinned-references.json and keeps it only if its SHA-256 is the one recorded there.
"""

import argparse
import gzip
import hashlib
import io
import sys
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INPUTS = ("workload.json", "sample-pack.json", "test-trust-roots.json", "build-record.template.json",
          "pinned-references.json", "update-current.json", "update-candidate.json", "update-inventory-before.json",
          "README.md")


def entries(wheel):
    yield "run-kit.sh", (ROOT / "scripts/run-kit.sh").read_bytes(), 0o755
    yield "runc_gpu.py", (ROOT / "scripts/runc_gpu.py").read_bytes(), 0o644
    for helper in ("board_offers.py", "measure.py", "kit_transfer.py"):
        yield helper, (ROOT / "scripts" / helper).read_bytes(), 0o644
    for name in INPUTS:
        yield "inputs/" + name, (ROOT / "examples/kit" / name).read_bytes(), 0o644
    yield wheel.name, wheel.read_bytes(), 0o644


def build(wheel, epoch, prefix, compress=True):
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.PAX_FORMAT) as tar:
        for name, data, mode in sorted(entries(wheel)):
            info = tarfile.TarInfo(f"{prefix}/{name}")
            info.size, info.mtime, info.mode = len(data), epoch, mode
            info.uid = info.gid = 0
            info.uname = info.gname = ""
            tar.addfile(info, io.BytesIO(data))
    if not compress:
        return raw.getvalue()
    packed = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=packed, mtime=0, compresslevel=9) as stream:
        stream.write(raw.getvalue())
    return packed.getvalue()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--wheel", required=True, type=Path)
    parser.add_argument("--epoch", required=True, type=int)
    parser.add_argument("--prefix", default="egrit-preflight-kit")
    parser.add_argument("-o", "--output", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        aliases_wheel = args.output.samefile(args.wheel)
    except FileNotFoundError:
        aliases_wheel = False
    if aliases_wheel:
        parser.error("--output must not refer to the input wheel")
    data = build(args.wheel, args.epoch, args.prefix, compress=args.output.suffix != ".tar")
    args.output.write_bytes(data)
    print(f"{hashlib.sha256(data).hexdigest()}  {args.output.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
