"""Build the board kit tarball (#122) reproducibly: the same inputs and epoch give the same bytes.

    python3 scripts/build_kit.py --wheel dist/egrit_preflight-X.Y.Z-py3-none-any.whl --epoch 1796001683 -o kit.tar.gz

The kit holds run-kit.sh, the sample inputs from examples/kit and the given wheel. Every entry has the epoch as its
time, owner 0:0 and a fixed mode; entries are sorted; gzip carries no name or time. It prints the tarball's SHA-256.
Not yet in the kit: the arm64 root filesystem and a small ONNX model (both tracked on #122).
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
          "pinned-references.json", "README.md")


def entries(wheel):
    yield "run-kit.sh", (ROOT / "scripts/run-kit.sh").read_bytes(), 0o755
    for name in INPUTS:
        yield "inputs/" + name, (ROOT / "examples/kit" / name).read_bytes(), 0o644
    yield wheel.name, wheel.read_bytes(), 0o644


def build(wheel, epoch, prefix):
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.PAX_FORMAT) as tar:
        for name, data, mode in sorted(entries(wheel)):
            info = tarfile.TarInfo(f"{prefix}/{name}")
            info.size, info.mtime, info.mode = len(data), epoch, mode
            info.uid = info.gid = 0
            info.uname = info.gname = ""
            tar.addfile(info, io.BytesIO(data))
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
    data = build(args.wheel, args.epoch, args.prefix)
    args.output.write_bytes(data)
    print(f"{hashlib.sha256(data).hexdigest()}  {args.output.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
