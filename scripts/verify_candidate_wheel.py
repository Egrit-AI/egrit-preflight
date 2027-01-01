"""Rebuild and hash-check a previously qualified wheel twice, without publication."""
import argparse
import hashlib
import importlib.metadata
import io
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--commit", required=True, help="exact source commit (40 hexadecimal characters)")
    parser.add_argument("--tree", required=True, help="recorded source tree")
    parser.add_argument("--epoch", required=True, type=int, help="the previously recorded SOURCE_DATE_EPOCH")
    parser.add_argument("--sha256", required=True, help="recorded wheel hash, never a hash derived by this check")
    parser.add_argument("--out", required=True, type=Path, help="new directory for the verified wheel and install report")
    args = parser.parse_args()
    for name, value, length in (("commit", args.commit, 40), ("tree", args.tree, 40), ("sha256", args.sha256, 64)):
        if not re.fullmatch(f"[0-9a-f]{{{length}}}", value):
            parser.error(f"{name} must be {length} lowercase hexadecimal characters")
    if args.epoch <= 0 or args.out.exists():
        parser.error("use a positive epoch and an unused output directory")
    if sys.version_info[:2] != (3, 12) or importlib.metadata.version("build") != "1.2.2":
        parser.error("use Python 3.12 and build==1.2.2, as in the release workflow")

    env = {**os.environ, "SOURCE_DATE_EPOCH": str(args.epoch), "TZ": "UTC", "PIP_NO_INDEX": "1"}
    env.pop("PYTHONPATH", None)
    env.pop("PYTHONHOME", None)
    repo = Path(__file__).resolve().parent.parent
    # Use the recorded objects, independent of the checkout's local replace refs.
    git = ["git", "--no-replace-objects"]
    tree = subprocess.check_output([*git, "rev-parse", args.commit + "^{tree}"], cwd=repo, text=True).strip()
    if tree != args.tree:
        parser.error(f"source tree is {tree}, not the recorded {args.tree}")
    archive = subprocess.check_output([*git, "archive", args.commit], cwd=repo)
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        wheels = []
        for slot in ("a", "b"):
            src = work / slot / "src"
            dist = work / slot / "dist"
            src.mkdir(parents=True)
            with tarfile.open(fileobj=io.BytesIO(archive)) as files:
                files.extractall(src, filter="data")
            constraints = (src / ".github/release-constraints.txt").read_text(encoding="utf-8")
            backend = re.search(r"^setuptools==([^\s#]+)", constraints, re.M)
            if not backend or importlib.metadata.version("setuptools") != backend[1]:
                parser.error("install the source commit's pinned setuptools before running this offline check")
            subprocess.run([sys.executable, "-m", "build", "--no-isolation", "--outdir", str(dist)],
                           cwd=src, env=env, check=True, stdout=subprocess.DEVNULL)
            wheel, = dist.glob("*.whl")
            actual = digest(wheel)
            if actual != args.sha256:
                raise SystemExit(f"build {slot}: wheel SHA-256 {actual} != recorded {args.sha256}")
            wheels.append(wheel)
        if wheels[0].read_bytes() != wheels[1].read_bytes():
            raise SystemExit("wheel bytes differed across the two clean builds")

        venv = work / "install"
        subprocess.run([sys.executable, "-m", "venv", str(venv)], check=True)
        bin_dir = venv / ("Scripts" if os.name == "nt" else "bin")
        python = str(bin_dir / "python")
        requirements = work / "requirements.txt"
        requirements.write_text(f"{wheels[0].as_uri()} --hash=sha256:{args.sha256}\n", encoding="utf-8")
        empty = work / "empty"
        empty.mkdir()
        report = work / "install-report.json"
        subprocess.run([python, "-m", "pip", "install", "--no-index", "--no-deps", "--require-hashes",
                        "--report", str(report), "-r", str(requirements)], cwd=empty, env=env, check=True)
        subprocess.run([python, "-m", "pip", "check"], cwd=empty, env=env, check=True)
        subprocess.run([str(bin_dir / "egrit-preflight"), "--version"], cwd=empty, env=env, check=True)
        args.out.mkdir()
        shutil.copy2(wheels[0], args.out)
        shutil.copy2(report, args.out)
        print(f"Wheel SHA-256 verified twice: {args.sha256}. No sdist or publication claim.")


if __name__ == "__main__":
    main()
