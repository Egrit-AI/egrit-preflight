#!/usr/bin/env bash
# Run a hash-verified kit off-board and verify its records in a fresh receiver directory.
set -euo pipefail
kit=$(realpath "$1")
wheel_hash=$2
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
mkdir "$work/source" "$work/receiver"
tar -xf "$kit" -C "$work/source"
cd "$work/source"
wheels=(egrit-preflight-kit/*.whl)
test "${#wheels[@]}" -eq 1
printf '%s  %s\n' "$wheel_hash" "${wheels[0]}" | sha256sum --check --strict
KIT_OFFLINE=1 bash egrit-preflight-kit/run-kit.sh
# Exercise receiver verification with the original kit run on this runner.
receiver="$work/receiver"
(
  cd kit-results
  find results.txt device.json capture -type f -print0 | sort -z | xargs -0 sha256sum > "$work/source.sha256"
  tar -cf "$work/originals.tar" results.txt device.json capture
)
list_hash=$(sha256sum "$work/source.sha256" | cut -d ' ' -f 1)
cp "$work/source.sha256" "$work/originals.tar" "$receiver/"
cd "$receiver"
printf '%s  source.sha256\n' "$list_hash" | sha256sum --check --strict
tar -xf originals.tar
sha256sum --check --strict source.sha256
(cd capture && sha256sum --check --strict SHA256SUMS)
python - <<'PY'
import hashlib
import re
import json
from pathlib import Path
capture = Path("capture")
manifest = json.loads((capture / "manifest.json").read_bytes())
payloads = {p.name: "sha256:" + hashlib.sha256(p.read_bytes()).hexdigest()
            for p in capture.iterdir() if p.name not in ("manifest.json", "SHA256SUMS")}
assert manifest["files"] == payloads and payloads
body, trailer = Path("results.txt").read_bytes().rstrip(b"\n").rsplit(b"\n", 1)
assert trailer.split()[:2] == [b"sha256", hashlib.sha256(body + b"\n").hexdigest().encode()]
for block in (b"doctor", b"capture"):
    match = re.search(rb"^=== " + block + rb" .*?(?=^=== |\Z)", body, re.M | re.S)
    assert match, block
    lines = match.group().rstrip().splitlines()
    failures = [line.strip() for line in lines if b"[FAIL]" in line]
    print(block.decode(), lines[-1].decode(), [line.decode() for line in failures])
    if block == b"doctor" and lines[-1] == b"exit 1":
        # A native x86 host can correctly diagnose its lack of ARM64 emulation.
        assert len(failures) == 1 and failures[0].startswith(
            b"[FAIL] arm64.execution: x86_64 Linux without an enabled QEMU aarch64 handler"), failures
    else:
        assert lines[-1] == b"exit 0", block
PY
# Damage the disposable receiver copy after the positive checks.
printf 'x' >> capture/device-inventory.json
if sha256sum --check --strict --status source.sha256; then
  echo "Modified receiver capture incorrectly passed its source checksums" >&2
  exit 1
fi
echo "Receiver rejected the one-byte change to device-inventory.json."
