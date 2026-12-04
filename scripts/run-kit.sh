#!/usr/bin/env bash
# Egrit-Preflight board kit (#122): try every command on a board, in time-boxed blocks, with every result in one file.
#
#   ./run-kit.sh            run the blocks not yet done (it resumes after an interruption)
#   ./run-kit.sh --clean    remove only what this script created, then stop
#
# It never asks for a credential, never logs in to anything, never uses sudo and installs nothing. Each block has its
# own time limit. Results go to kit-results/results.txt, which ends with a SHA-256 line over its own contents.
# Everything it creates is listed in kit-results/created.txt, and --clean removes exactly those paths and nothing else.
# Not yet verified on hardware: it has run only off a Jetson, where Jetson-only blocks are reported as skipped.
set -u

KIT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
OUT="${KIT_RESULTS:-$PWD/kit-results}"
RESULTS="$OUT/results.txt"
CREATED="$OUT/created.txt"
DONE="$OUT/done.txt"
INPUTS="${KIT_INPUTS:-$KIT_DIR/inputs}"

# How to run Preflight: an explicit command, else the wheel shipped in the kit, else an installed egrit-preflight.
if [ -n "${EGRIT_PREFLIGHT:-}" ]; then
  read -r -a PREFLIGHT <<< "$EGRIT_PREFLIGHT"
else
  wheel=""
  for candidate in "$KIT_DIR"/egrit_preflight-*.whl; do
    [ -f "$candidate" ] && wheel="$candidate"
  done
  if [ -n "$wheel" ]; then
    PREFLIGHT=(env "PYTHONPATH=$wheel" python3 -m egrit_preflight)
  else
    PREFLIGHT=(egrit-preflight)
  fi
fi

note_created() {
  # Record a path this script is about to create, once, unless it already existed.
  local path="$1"
  if [ ! -e "$path" ] && ! grep -Fxq -- "$path" "$CREATED" 2>/dev/null; then
    printf '%s\n' "$path" >> "$CREATED"
  fi
}

clean() {
  [ -f "$CREATED" ] || { echo "Nothing to clean: $CREATED is absent."; return 0; }
  # Newest first, so files go before the folders that hold them.
  tac "$CREATED" | while IFS= read -r path; do
    [ -n "$path" ] || continue
    if [ -d "$path" ] && [ ! -L "$path" ]; then
      rm -rf -- "$path"
    else
      rm -f -- "$path"
    fi
    echo "removed $path"
  done
  if [ -d "$OUT" ]; then
    rm -f -- "$RESULTS" "$DONE" "$CREATED"
    rmdir -- "$OUT" 2>/dev/null || true
  fi
}

if [ "${1:-}" = "--clean" ]; then
  clean
  exit 0
fi

if [ ! -d "$OUT" ]; then
  mkdir -p -- "$OUT"
  printf '%s\n' "$OUT" > "$CREATED"
fi
touch "$DONE"
# Docker's client keeps state in ~/.docker; note it now so --clean can remove it if this run creates it.
note_created "$HOME/.docker"

on_jetson() { [ -r /etc/nv_tegra_release ]; }

block() {
  # block NAME SECONDS NEEDS -- COMMAND...   NEEDS is "any", "jetson", "docker" or "jetson-docker".
  local name="$1" limit="$2" needs="$3"
  shift 4
  if grep -Fxq -- "$name" "$DONE"; then
    return 0
  fi
  {
    echo "=== $name (limit ${limit}s) $(date -u +%Y-%m-%dT%H:%M:%SZ)"
    echo "\$ $*"
  } >> "$RESULTS"
  if { [ "$needs" = "jetson" ] || [ "$needs" = "jetson-docker" ]; } && ! on_jetson; then
    echo "SKIPPED: needs a Jetson (no readable /etc/nv_tegra_release)" >> "$RESULTS"
  elif { [ "$needs" = "docker" ] || [ "$needs" = "jetson-docker" ]; } && ! docker info >/dev/null 2>&1; then
    echo "SKIPPED: no reachable Docker daemon" >> "$RESULTS"
  else
    timeout --kill-after=5 "$limit" "$@" >> "$RESULTS" 2>&1
    local code=$?
    if [ "$code" -eq 124 ] || [ "$code" -eq 137 ]; then
      echo "TIMED OUT after ${limit}s" >> "$RESULTS"
    else
      echo "exit $code" >> "$RESULTS"
    fi
  fi
  printf '%s\n' "$name" >> "$DONE"
}

P=("${PREFLIGHT[@]}")
REF="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["images"]["l4t-jetpack"])' \
       "$INPUTS/pinned-references.json" 2>/dev/null || true)"

block doctor 60 any -- "${P[@]}" doctor
block device 30 any -- "${P[@]}" device --json
block inventory 60 any -- "${P[@]}" device --inventory
block observe 30 jetson -- "${P[@]}" device --observe --json
block container-readiness 30 any -- "${P[@]}" device --container-readiness
block target 10 any -- "${P[@]}" target --jetpack 6.2.1
block assess 30 any -- "${P[@]}" assess --target kp-labs-serval-nano --workload "$INPUTS/workload.json"
block pack 10 any -- "${P[@]}" pack "$INPUTS/sample-pack.json"
block verify 10 any -- "${P[@]}" verify pack "$INPUTS/sample-pack.json" --trust-roots "$INPUTS/test-trust-roots.json"
note_created "$OUT/device.json"
block save-device-record 30 any -- sh -c "\"\$@\" device --json > \"$OUT/device.json\"" sh "${P[@]}"
block engine 30 any -- "${P[@]}" engine --engine "$INPUTS/workload.json" \
  --build-record "$INPUTS/build-record.template.json" --target "$OUT/device.json"
if [ -n "$REF" ]; then
  block image 120 docker -- "${P[@]}" image --image "$REF" --target "$OUT/device.json"
  # The probe image is large and needs a Jetson GPU, so it is never pulled off a Jetson.
  block gpu-probe 600 jetson-docker -- "${P[@]}" gpu-probe --image "$REF" --pull --yes
fi

# One hash line over everything above it, so a copied result can be checked.
if ! tail -n 1 "$RESULTS" | grep -q '^sha256 '; then
  digest="$(sha256sum "$RESULTS" | cut -d' ' -f1)"
  echo "sha256 $digest (of every line above this one)" >> "$RESULTS"
fi
echo "Results: $RESULTS"
echo "Remove what this run created with: $0 --clean"
