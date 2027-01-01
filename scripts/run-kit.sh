#!/usr/bin/env bash
# Egrit-Preflight board kit (#122): try every command on a board, in time-boxed blocks, with every result in one file.
#
#   ./run-kit.sh            run the blocks not yet done (it resumes after an interruption)
#   ./run-kit.sh --clean    remove only what this script created, then stop
#
# It never asks for a credential, never logs in to anything, never uses sudo and installs nothing. Each block has its
# own time limit. Results go to kit-results/results.txt, which ends with a SHA-256 line over its own contents.
# Everything it creates is listed in kit-results/created.txt, and --clean removes exactly those paths and nothing else.
#
# Every Preflight command has a block. One that cannot run here is recorded as SKIPPED with the reason, or runs and
# reports UNKNOWN; neither is a failure of the board. `offers` says first what the board has for the later blocks.
#
# Measurements (measure.py): where trtexec is present the kit times the small model and a public ResNet-50 and records
# memory, and power and GPU load where tegrastats answers, each figure with the instrument it came from. Nothing is
# tuned: no power mode, clock or fan is changed. On a board shared with other users the figures are indicative only.
#
# Results leave as one file (kit_transfer.py): after the log is sealed the kit writes kit-results/egrit-kit-results.tar
# and prints its SHA-256. If KIT_UPLOAD_URL is set it sends that one file there with one HTTP PUT; the address is
# never written to a file. Otherwise move the file yourself, or print it as text with `kit_transfer.py text`.
#
# The network: Preflight's own blocks make no connection of their own. Three kit blocks do, and say so in the results:
# `reach` asks whether the hosts the kit names answer, and `fetch-rootfs` and `fetch-model` download one public file
# each from the address in inputs/pinned-references.json, keep it only if its SHA-256 equals the one recorded there,
# and write it under kit-results/ (`fetch-model-resnet50` is a third file, about 103 MB). Set KIT_OFFLINE=1 to skip
# these blocks, the registry image and GPU checks, and the upload.
#
# The container blocks need no Docker: `userns` and `preflight-in-userns` use an unprivileged user namespace, `rootfs`
# starts the pinned Ubuntu base in one, and `runc` starts it as a rootless OCI container where runc is installed.
# `runc-gpu` starts it again with the GPU bound in and asks the CUDA driver for a device (runc_gpu.py).
#
# KIT_ONLY=gpu-container runs only the blocks of the GPU-in-our-own-container check, for a board session that keeps
# the full kit offline: `device`, `fetch-rootfs` (the one network block it allows), `unpack-rootfs`, `rootfs`, `runc`,
# `runc-gpu` and `capture`. Their per-command limits add up to 870 seconds, and their stop-to-kill grace periods to
# 85 more; that bounds the commands, not the runner's own setup and sealing. A stop of the kit itself (an outer
# timeout, Ctrl-C) is passed on to the running block, which deletes any container it started within its grace period;
# the log then ends with INTERRUPTED and no checksum line. No model is fetched, no engine is built, no
# registry is asked and no image is pulled. Use its own KIT_RESULTS directory. Any other KIT_ONLY value is refused
# before anything is recorded.
# KIT_SKIP=name,name leaves the named blocks out; each is recorded as SKIPPED with that reason, and a later block that
# needs what it would have left is skipped in turn. The selection is part of the checkpoint, like KIT_OFFLINE.
# Not yet verified on hardware: it has run only off a Jetson, where Jetson-only blocks are reported as skipped.
set -u

case "${KIT_ONLY:-}" in
  ""|gpu-container) ;;
  *) echo "run-kit.sh: KIT_ONLY=${KIT_ONLY} is not a selection this kit knows (only gpu-container)" >&2; exit 2 ;;
esac

selected() {
  # Whether block NAME runs under KIT_ONLY. With KIT_ONLY unset, every block runs.
  case "${KIT_ONLY:-}" in
    "") return 0 ;;
    gpu-container)
      case "$1" in device|fetch-rootfs|unpack-rootfs|rootfs|runc|runc-gpu|capture) return 0 ;; esac ;;
  esac
  return 1
}

KIT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
OUT="${KIT_RESULTS:-$PWD/kit-results}"
RESULTS="$OUT/results.txt"
CREATED="$OUT/created.txt"
DONE="$OUT/done.txt"
HOLD="$OUT/cleanup-unconfirmed"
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
  local path own_out=0
  # Newest first, so files go before the folders that hold them.
  while IFS= read -r path; do
    [ -n "$path" ] || continue
    # The root directory is ours only if recorded, but it may now contain files left by its operator.
    if [ "$path" = "$OUT" ] || [ "$path" -ef "$OUT" ]; then
      own_out=1
      continue
    fi
    if [ -d "$path" ] && [ ! -L "$path" ]; then
      # An unpacked root filesystem has folders without write permission; they are ours, so make them removable.
      chmod -R u+rwX -- "$path" 2>/dev/null || true
      rm -rf -- "$path"
    else
      rm -f -- "$path"
    fi
    echo "removed $path"
  done < <(tac "$CREATED")
  if [ -d "$OUT" ]; then
    rm -f -- "$RESULTS" "$DONE" "$CREATED"
    if [ "$own_out" -eq 1 ] && rmdir -- "$OUT" 2>/dev/null; then
      echo "removed $OUT"
    fi
  fi
}

if [ -e "$HOLD" ]; then
  echo "REFUSED: unresolved OCI cleanup; preserve $OUT for operator review." >&2
  exit 4
fi
if [ "${1:-}" = "--clean" ]; then
  clean
  exit 0
fi

# Every run block uses this form. Refuse before changing a fresh or resumed results directory.
if ! timeout --kill-after=5 1 true >/dev/null 2>&1; then
  echo "Cannot run the board kit: timeout --kill-after must be available on PATH." >&2
  exit 1
fi

if [ ! -d "$OUT" ]; then
  mkdir -p -- "$OUT"
  printf '%s\n' "$OUT" > "$CREATED"
fi
# The checkpoint is valid only for the mode that produced it: the selection and whether the network was off. A new
# run records both before the first block. Older checkpoints cannot prove which network setting produced them.
MODE="KIT_MODE only=${KIT_ONLY:-} offline=$([ -n "${KIT_OFFLINE:-}" ] && echo 1 || echo 0)${KIT_SKIP:+ skip=$KIT_SKIP}"
if [ -e "$RESULTS" ] || [ -s "$DONE" ]; then
  first=""
  if [ -f "$RESULTS" ]; then IFS= read -r first < "$RESULTS" || true; fi
  if [ "$first" != "$MODE" ]; then
    echo "Cannot verify this checkpoint for $MODE. Use a fresh KIT_RESULTS directory." >&2
    exit 2
  fi
else
  printf '%s\n' "$MODE" > "$RESULTS" || exit 1
fi
touch "$DONE"
trap on_stop TERM INT HUP
# Docker's client keeps state in ~/.docker; note it now so --clean can remove it if this run creates it.
note_created "$HOME/.docker"

on_jetson() { [ -r /etc/nv_tegra_release ]; }

TRTEXEC="$(command -v trtexec 2>/dev/null || true)"
[ -n "$TRTEXEC" ] || { [ -x /usr/src/tensorrt/bin/trtexec ] && TRTEXEC=/usr/src/tensorrt/bin/trtexec; }

missing() {
  # Print why one need is not met, or nothing when it is. A need is one word, or "file:PATH", or "help:COMMAND:WORD".
  case "$1" in
    any) ;;
    jetson) on_jetson || echo "needs a Jetson (no readable /etc/nv_tegra_release)" ;;
    docker) docker info >/dev/null 2>&1 || echo "no reachable Docker daemon" ;;
    docker-cli) command -v docker >/dev/null 2>&1 || echo "the docker command is not installed" ;;
    network) [ -z "${KIT_OFFLINE:-}" ] || echo "KIT_OFFLINE is set, so nothing is fetched" ;;
    unshare) command -v unshare >/dev/null 2>&1 || echo "unshare is not installed" ;;
    runc) command -v runc >/dev/null 2>&1 || echo "runc is not installed" ;;
    trtexec) [ -n "$TRTEXEC" ] || echo "trtexec was not found" ;;
    file:*) [ -e "${1#file:}" ] || echo "an earlier block did not leave ${1#file:}" ;;
    help:*)
      local rest="${1#help:}"
      "${P[@]}" "${rest%%:*}" --help 2>/dev/null | grep -q -- "${rest#*:}" \
        || echo "this Preflight has no '${rest%%:*} ${rest#*:}'" ;;
    *) echo "unknown need $1" ;;
  esac
}

block() {
  # block NAME SECONDS NEEDS -- COMMAND...   NEEDS is a comma-separated list of the needs `missing` knows.
  local name="$1" limit="$2" needs="$3" need why=""
  shift 4
  selected "$name" || return 0
  if grep -Fxq -- "$name" "$DONE"; then
    return 0
  fi
  {
    echo "=== $name (limit ${limit}s) $(date -u +%Y-%m-%dT%H:%M:%SZ)"
    echo "\$ $*"
  } >> "$RESULTS"
  local IFS=,
  for need in $needs; do
    why="$(missing "$need")"
    [ -z "$why" ] || break
  done
  unset IFS
  case ",${KIT_SKIP:-}," in *",$name,"*) why="left out by KIT_SKIP" ;; esac
  if [ -n "$why" ]; then
    echo "SKIPPED: $why" >> "$RESULTS"
  else
    # Record these paths only when the selected block will run. A skipped block owns none of its outputs.
    case "$name" in
      fetch-rootfs) note_created "$OUT/rootfs.tar.gz"; note_created "$OUT/rootfs.tar.gz.part" ;;
      unpack-rootfs) note_created "$OUT/bundle"; note_created "$OUT/bundle/rootfs" ;;
      runc) note_created "$OUT/runc-state" ;;
      fetch-model) note_created "$OUT/model.onnx"; note_created "$OUT/model.onnx.part" ;;
      fetch-model-resnet50) note_created "$OUT/resnet50.onnx"; note_created "$OUT/resnet50.onnx.part" ;;
      build-engine) note_created "$OUT/model.engine" ;;
      engine-record) note_created "$OUT/build-record.json" ;;
      measure-build-resnet50) note_created "$OUT/resnet50.engine" ;;
      capture) note_created "$OUT/capture" ;;
    esac
    # In the background with its pid noted, so that a stop of the kit itself reaches this block (on_stop). A block
    # that starts a container is given KILL_AFTER seconds between its stop signal and SIGKILL, to delete it.
    if [[ "$name" == runc || "$name" == runc-gpu ]]; then
      printf "%s\n" "$name: cleanup pending" > "$HOLD" || exit 4
    fi
    timeout --kill-after="${KILL_AFTER:-5}" "$limit" "$@" >> "$RESULTS" 2>&1 &
    CURRENT=$!
    wait "$CURRENT"
    local code=$?
    CURRENT=""
    if [[ "$name" == runc || "$name" == runc-gpu ]]; then
      # An explicit status from the helper is required; a killed wrapper is not evidence.
      if [[ "$code" == 4 || "$code" == 124 || "$code" == 137 || "$code" == 143 ]]; then
        echo "INTERRUPTED: OCI cleanup not established; preserve state and stop" >> "$RESULTS"
        exit 4
      fi
      # 3 is the GPU helper's "needs hardware": it started nothing, or its container is confirmed gone.
      if [[ "$code" != 0 && "$code" != 5 && ! ( "$name" == runc-gpu && "$code" == 3 ) ]]; then
        echo "INTERRUPTED: unexpected $name exit $code; preserve state and stop" >> "$RESULTS"
        exit 4
      fi
      # Status 5 is an acknowledged workload failure with the container gone. Log the usual workload exit.
      if [[ "$code" == 5 ]]; then code=1; fi
      rm -f -- "$HOLD" || exit 4
    fi
    if [ "$code" -eq 124 ] || [ "$code" -eq 137 ]; then
      echo "TIMED OUT after ${limit}s" >> "$RESULTS"
    else
      echo "exit $code" >> "$RESULTS"
    fi
  fi
  printf '%s\n' "$name" >> "$DONE"
}

CURRENT=""
on_stop() {
  # The kit itself was told to stop (an outer timeout, Ctrl-C, a closed console). A block runs in a process group of
  # its own, so it would not hear that: pass the stop on, wait while it cleans up within its own KILL_AFTER, and leave
  # the block unmarked in done.txt. The log says so and is not sealed; a resumed run continues it.
  trap '' TERM INT HUP
  if [ -n "$CURRENT" ]; then
    kill -TERM "$CURRENT" 2>/dev/null
    wait "$CURRENT" 2>/dev/null
    echo "INTERRUPTED: the kit was stopped during this block; it was told to stop and given its clean-up time" \
      >> "$RESULTS"
  fi
  echo "INTERRUPTED: the kit was stopped; this log is partial and unsealed unless a resumed run seals it below" \
    >> "$RESULTS"
  exit 143
}

fetch() {
  # fetch NAME DESTINATION: download one pinned public file, keep it only if its SHA-256 is the recorded one.
  python3 - "$INPUTS/pinned-references.json" "$1" "$2" <<'PY'
import hashlib, json, os, sys, urllib.request
pins, name, destination = sys.argv[1:4]
pin = json.load(open(pins, encoding="utf-8"))["fetched_files"][name]
print(f"fetching {pin['url']}")
digest, size = hashlib.sha256(), 0
with urllib.request.urlopen(pin["url"], timeout=60) as response, open(destination + ".part", "wb") as out:
    for chunk in iter(lambda: response.read(1 << 20), b""):
        digest.update(chunk)
        size += len(chunk)
        out.write(chunk)
if digest.hexdigest() != pin["sha256"]:
    os.remove(destination + ".part")
    sys.exit(f"REFUSED: {size} bytes with SHA-256 {digest.hexdigest()}, not the recorded {pin['sha256']}; deleted")
os.replace(destination + ".part", destination)
print(f"kept {destination}: {size} bytes, SHA-256 {pin['sha256']} as recorded")
PY
}

reach() {
  # Does each host the kit names answer on HTTPS? Any HTTP status counts as reachable; nothing is downloaded.
  python3 - "$INPUTS/pinned-references.json" <<'PY'
import json, sys, urllib.error, urllib.parse, urllib.request
pins = json.load(open(sys.argv[1], encoding="utf-8"))
hosts = {"pypi.org"}
hosts.update(ref.split("/")[0] for ref in pins.get("images", {}).values())
hosts.update(urllib.parse.urlsplit(f["url"]).hostname for f in pins.get("fetched_files", {}).values())
hosts.discard(None)
for host in sorted(hosts):
    try:
        urllib.request.urlopen(urllib.request.Request(f"https://{host}/", method="HEAD"), timeout=10)
        print(f"{host}: reachable")
    except urllib.error.HTTPError as error:
        print(f"{host}: reachable (HTTP {error.code})")
    except Exception as error:
        print(f"{host}: NOT reachable ({type(error).__name__})")
PY
}

unpack_rootfs() {
  # Unpack the pinned base inside a user namespace, so its files belong to this user and nothing needs root.
  mkdir -p -- "$(dirname -- "$2")" && mkdir -- "$2" \
    && unshare -Ur tar -xzf "$1" -C "$2" --no-same-owner --exclude='./dev/*'
}

start_rootfs() {
  # Start the unpacked base in a user and mount namespace with no Docker, and read its own release file.
  # chroot lives in /usr/sbin, which a console's PATH may leave out.
  PATH="$PATH:/usr/sbin:/sbin" unshare -Urm chroot "$1" /bin/cat /etc/os-release
}

stop_runc() {
  # Delete the container, then establish that it is gone. runc's own "does not exist" is needed but is not enough: it
  # says the same for an ID it never saw and for one with incomplete state. runc_gpu.py --confirm-ended adds evidence
  # tied to this launch: its init process has ended, so the kernel has ended its whole PID namespace, and its state
  # entry is gone. Every command is killed if it ignores TERM (12+3 s, 3+1 s and 4+1 s), so this ends within 24 s,
  # inside the block's KILL_AFTER=25. The result is written to the log either way, and the state folder is left in
  # place for anything not confirmed gone.
  local bundle="$1" state="$2" name="$3" code check check_code ended
  [ -d "$state" ] || return 0
  timeout --kill-after=3 12 runc --root "$state" delete --force "$name" >/dev/null 2>&1
  code=$?
  check="$(timeout --kill-after=1 3 runc --root "$state" state "$name" 2>&1 >/dev/null)"
  check_code=$?
  if [ "$check_code" -eq 0 ]; then
    echo "runc clean-up: delete exit $code; $name is STILL PRESENT under $state (deletion unconfirmed)" >&2
    return 4
  fi
  if [ "$check_code" -ne 1 ] || [[ "$check" != *"does not exist"* ]]; then
    echo "runc clean-up: delete exit $code; runc state did not answer, exit $check_code (deletion unconfirmed): $check" >&2
    return 4
  fi
  if ended="$(timeout --kill-after=1 4 python3 "$KIT_DIR/runc_gpu.py" --confirm-ended "$bundle" "$state" "$name")"; then
    echo "runc clean-up: delete exit $code; $name is gone (confirmed: its processes ended and its state is gone): $ended" >&2
  else
    echo "runc clean-up: delete exit $code; $name has no state, but its end is not established (deletion unconfirmed): $ended" >&2
    return 4
  fi
}
end_runc() {
  local code="$1"
  shift
  stop_runc "$@" || exit 4
  [ "$code" -eq 0 ] && exit 0
  echo "the container's own exit status was $code" >&2
  exit 5
}
start_runc() {
  # The same base as a rootless OCI container: runc writes its default rootless spec, the kit sets the command.
  # On the way out, stopped or not, end_runc deletes the container and logs whether it is confirmed gone.
  local bundle="$1" state="$2" name="kit-$$"
  mkdir -p -- "$bundle" "$state" || return 1
  # Absolute from here on: the block changes folder, and the trap runs from there.
  bundle="$(cd -- "$bundle" && pwd)" && state="$(cd -- "$state" && pwd)" || return 1
  trap 'exit 143' TERM INT HUP
  # The values are bound now: the trap runs after this function returns, when its locals are gone (they were empty in
  # 0.5.1, so that delete never ran; found by CI on #160).
  # Status 5 tells the block that the workload failed and its container is confirmed gone; 4, that it is not confirmed.
  # shellcheck disable=SC2064
  trap "end_runc \$? $(printf '%q %q %q' "$bundle" "$state" "$name")" EXIT
  cd -- "$bundle" || return 1
  rm -f config.json init.pid
  runc spec --rootless || return 1
  python3 -c 'import json, sys
spec = json.load(open(sys.argv[1]))
spec["process"]["terminal"] = False
spec["process"]["args"] = ["/bin/cat", "/etc/os-release"]
json.dump(spec, open(sys.argv[1], "w"))' config.json || return 1
  runc --root "$state" run --pid-file init.pid "$name" &
  wait $!
}
export -f fetch reach unpack_rootfs start_rootfs stop_runc end_runc start_runc
export INPUTS KIT_DIR

case "$(uname -m)" in
  aarch64|arm64) ROOTFS_PIN=rootfs-arm64 ;;
  x86_64) ROOTFS_PIN=rootfs-amd64 ;;
  *) ROOTFS_PIN="" ;;
esac

P=("${PREFLIGHT[@]}")
REF="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["images"]["l4t-jetpack"])' \
       "$INPUTS/pinned-references.json" 2>/dev/null || true)"

block offers 30 any -- python3 "$KIT_DIR/board_offers.py"
block version 10 any -- "${P[@]}" --version
block doctor 60 any -- "${P[@]}" doctor
block device 30 any -- "${P[@]}" device --json
block inventory 60 any -- "${P[@]}" device --inventory
block observe 30 jetson -- "${P[@]}" device --observe --json
block container-readiness 30 any -- "${P[@]}" device --container-readiness
block target 10 any -- "${P[@]}" target --jetpack 6.2.1
block target-list 10 any -- "${P[@]}" target --list
block assess 30 any -- "${P[@]}" assess --target kp-labs-serval-nano --workload "$INPUTS/workload.json"
block pack 10 any -- "${P[@]}" pack "$INPUTS/sample-pack.json"
block verify 10 any -- "${P[@]}" verify pack "$INPUTS/sample-pack.json" --trust-roots "$INPUTS/test-trust-roots.json"
note_created "$OUT/device.json"
block save-device-record 30 any -- sh -c "\"\$@\" device --json > \"$OUT/device.json\"" sh "${P[@]}"
block engine 30 any -- "${P[@]}" engine --engine "$INPUTS/workload.json" \
  --build-record "$INPUTS/build-record.template.json" --target "$OUT/device.json"
# Two sample files stand in for an application and its configuration: with no declaration the answer is "unresolved".
block pipeline 30 help:pipeline:--allow-unresolved -- "${P[@]}" pipeline --workload "$INPUTS/workload.json" \
  --config "$INPUTS/build-record.template.json" --allow-unresolved
# `update` assesses a synthetic Nix update offline from three sample files. It reads no board state and applies nothing.
block update 30 help:update:--from,file:"$INPUTS/update-current.json" -- "${P[@]}" update \
  --from "$INPUTS/update-current.json" --to "$INPUTS/update-candidate.json" \
  --inventory "$INPUTS/update-inventory-before.json"
# `report` runs doctor and writes one report; with no Docker daemon its overall result is UNKNOWN, which is recorded.
note_created "$OUT/report.json"
block report 120 any -- "${P[@]}" report -o "$OUT/report.json"
block validate-report 10 help:validate:FILE,file:"$OUT/report.json" -- "${P[@]}" validate "$OUT/report.json"

# What the environment allows, with no Docker.
# The single quotes below are deliberate: each inner shell expands its own arguments.
# shellcheck disable=SC2016
{
note_created "$OUT/gpu-bundle"
note_created "$OUT/runc-gpu-state"
block reach 90 network -- bash -c reach
block userns 15 unshare -- unshare -Ur id -u
block preflight-in-userns 60 unshare -- unshare -Urm "${P[@]}" device --inventory
if [ -n "$ROOTFS_PIN" ]; then
  block fetch-rootfs 300 network -- bash -c 'fetch "$1" "$2"' bash "$ROOTFS_PIN" "$OUT/rootfs.tar.gz"
  block unpack-rootfs 120 unshare,file:"$OUT/rootfs.tar.gz" -- bash -c 'unpack_rootfs "$1" "$2"' bash \
    "$OUT/rootfs.tar.gz" "$OUT/bundle/rootfs"
  block rootfs 30 unshare,file:"$OUT/bundle/rootfs/etc/os-release" -- bash -c 'start_rootfs "$1"' bash "$OUT/bundle/rootfs"
  KILL_AFTER=25 block runc 60 runc,file:"$OUT/bundle/rootfs/etc/os-release" -- bash -c 'start_runc "$1" "$2"' bash \
    "$OUT/bundle" "$OUT/runc-state"
  # The same base under rootless runc with the GPU's device nodes and driver libraries bound in, and a CUDA driver
  # probe inside (#49). With no GPU node under /dev it starts nothing and says REQUIRES_HARDWARE.
  # Its own --deadline (110 s, the last 30 held back to delete a container that did not finish) ends inside the
  # block's 150 s; on a stop it gets 35 s to delete before SIGKILL. KIT_REHEARSE_DEVICE (a character device such as
  # /dev/null) stands in for the GPU off a Jetson, to rehearse the run and its clean-up; a rehearsal never passes.
  KILL_AFTER=35 block runc-gpu 150 runc,file:"$OUT/bundle/rootfs/etc/os-release" -- python3 "$KIT_DIR/runc_gpu.py" \
    --rootfs "$OUT/bundle/rootfs" --bundle "$OUT/gpu-bundle" --state "$OUT/runc-gpu-state" --kit-exit-status --deadline 110 \
    ${KIT_REHEARSE_DEVICE:+--rehearse-device "$KIT_REHEARSE_DEVICE"}
fi

# An engine built on the board from a small public model, its build record written by Preflight, then compared.
block fetch-model 60 network -- bash -c 'fetch model "$1"' bash "$OUT/model.onnx"
}
block build-engine 900 jetson,trtexec,file:"$OUT/model.onnx" -- "${TRTEXEC:-trtexec}" --onnx="$OUT/model.onnx" \
  --saveEngine="$OUT/model.engine" --fp16
block engine-record 30 help:engine:--record,file:"$OUT/model.engine" -- "${P[@]}" engine --record "$OUT/model.engine" \
  -o "$OUT/build-record.json"
block engine-built 30 file:"$OUT/build-record.json" -- "${P[@]}" engine --engine "$OUT/model.engine" \
  --build-record "$OUT/build-record.json" --target "$OUT/device.json"
note_created "$OUT/measure"
# What a run uses, each figure with its instrument. The command's own output is kept beside the record.
block measure-run 120 jetson,trtexec,file:"$OUT/model.engine" -- python3 "$KIT_DIR/measure.py" --out "$OUT/measure" \
  --label small-model-fp16-run -- "${TRTEXEC:-trtexec}" --loadEngine="$OUT/model.engine" --duration=10
# shellcheck disable=SC2016
block fetch-model-resnet50 600 network,jetson,trtexec -- bash -c 'fetch model-resnet50 "$1"' bash "$OUT/resnet50.onnx"
block measure-build-resnet50 1200 jetson,trtexec,file:"$OUT/resnet50.onnx" -- python3 "$KIT_DIR/measure.py" \
  --out "$OUT/measure" --label resnet50-fp16-build -- "${TRTEXEC:-trtexec}" --onnx="$OUT/resnet50.onnx" \
  --saveEngine="$OUT/resnet50.engine" --fp16
block measure-run-resnet50 180 jetson,trtexec,file:"$OUT/resnet50.engine" -- python3 "$KIT_DIR/measure.py" \
  --out "$OUT/measure" --label resnet50-fp16-run -- "${TRTEXEC:-trtexec}" --loadEngine="$OUT/resnet50.engine" \
  --duration=30
if [ -n "$REF" ]; then
  # `smoke` runs one CPU-only test in the pinned image if Docker already has it; nothing is pulled here.
  block smoke 60 help:smoke:--image -- "${P[@]}" smoke --image "$REF" --yes
  # `image` reads registry manifests through the docker command; it needs no daemon and pulls nothing.
  block image 120 network,docker-cli -- "${P[@]}" image --image "$REF" --target "$OUT/device.json"
  # The probe image is large and needs a Jetson GPU, so it is never pulled off a Jetson.
  block gpu-probe 600 network,jetson,docker -- "${P[@]}" gpu-probe --image "$REF" --pull --yes
fi

# One bundle of the read-only results that can leave the board, where this Preflight has `capture`.
if [ "${KIT_ONLY:-}" = gpu-container ]; then
  # Capture's readiness step asks Docker which runtimes it has. Pin that to this board's own socket, whatever
  # DOCKER_HOST or a Docker context says, so the selection reaches no network beyond the pinned base.
  block capture 180 help:capture:--paste -- \
    env -u DOCKER_CONTEXT DOCKER_HOST=unix:///var/run/docker.sock "${P[@]}" capture -d "$OUT/capture"
else
  block capture 180 help:capture:--paste -- "${P[@]}" capture -d "$OUT/capture"
fi
block validate-capture 10 help:validate:FILE,file:"$OUT/capture/manifest.json" -- "${P[@]}" validate \
  "$OUT/capture/manifest.json"

# One hash line over everything above it, so a copied result can be checked.
if ! tail -n 1 "$RESULTS" | grep -q '^sha256 '; then
  digest="$(sha256sum "$RESULTS" | cut -d' ' -f1)"
  echo "sha256 $digest (of every line above this one)" >> "$RESULTS"
fi
echo "Results: $RESULTS"

# One file that can leave the board. The log above is sealed first, so the bundle holds the sealed log.
if [ -z "${KIT_ONLY:-}" ]; then
  note_created "$OUT/egrit-kit-results.tar"
  note_created "$OUT/transfer.txt"
  if python3 "$KIT_DIR/kit_transfer.py" bundle "$OUT" > "$OUT/transfer.txt" 2>&1; then
    cat "$OUT/transfer.txt"
    if [ -n "${KIT_UPLOAD_URL:-}" ] && [ -z "${KIT_OFFLINE:-}" ]; then
      timeout --kill-after=5 180 python3 "$KIT_DIR/kit_transfer.py" upload "$OUT/egrit-kit-results.tar" \
        "$KIT_UPLOAD_URL" 2>&1 | tee -a "$OUT/transfer.txt"
    else
      echo "Not uploaded (KIT_UPLOAD_URL is not set, or KIT_OFFLINE is). To print the bundle as text:" \
        "python3 $KIT_DIR/kit_transfer.py text $OUT/egrit-kit-results.tar"
    fi
  else
    cat "$OUT/transfer.txt"
    echo "The results bundle was not written; the files under $OUT are still the originals."
  fi
fi
echo "Remove what this run created with: $0 --clean"
