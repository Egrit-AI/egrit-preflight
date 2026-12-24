# Public accuracy and repeat-build check for a Jetson you do not control

Last updated: 2026-12-23

Five scripts that run one public model on a board's GPU with TensorRT and keep every output, so that the numbers can
be checked on another machine afterwards. They are written for a rented or shared board where you must assume the
operator can see everything you place on it: they use public material only, need no account, key or login, and send
nothing anywhere.

**Status: a procedure rehearsed off a Jetson. It has not run on a board.** A successful run means the commands
completed and the evidence is intact. It is not a hardware acceptance result, and no time printed on a shared board is
a performance figure.

These files are examples. They are not part of the `egrit-preflight` wheel or the board kit, and unlike the wheel they
need numpy.

## What it does

| Check | What runs on the board |
|---|---|
| Accuracy on 100 images | One FP16 engine of the public ResNet-50 (`resnet50-v1-12.onnx` from the ONNX model zoo) on 100 public images, every logit kept in its native form |
| Repeat builds | Five FP16 builds of the same model from identical commands; the first 20 inputs through each, once, again in the same context, and again after a reload in a fresh process |

Inside the scripts these two checks are labelled A6 and A7.

## The files

| File | Role |
|---|---|
| [`board-block.sh`](board-block.sh) | Pasted into the board's shell. Fetches a standalone CPython, the model and the 100 images from their public addresses, checks each against a pinned SHA-256, and rebuilds the input tensors. It carries `acc.py` inside it and checks that copy's hash before use. It expects the three shell helpers below to be defined first |
| [`acc.py`](acc.py) | Input preparation: the 100 image addresses on Wikimedia Commons with their hashes, and the standard ImageNet preprocessing |
| [`native.py`](native.py) | Runs an engine through the system TensorRT Python bindings and keeps every output in its native dtype. Each batch has a time limit |
| [`full_run.py`](full_run.py) | The unattended run: five bounded builds, then all sixteen captures. An unsuccessful run is sealed too |
| [`evidence.py`](evidence.py) | Prepares the policy files beforehand on your own machine; seals, exports, restores and verifies the evidence afterwards |
| [`SHA256SUMS`](SHA256SUMS) | The SHA-256 of each of the five files as published here |

## The shell helpers

Paste these into the board's shell first. They make one working directory under your home directory, record each
command with its exit status, put a time limit on a command, and seal the results with a hash.

```sh
S=$(mktemp -d "$HOME/egrit-public.XXXXXXXX") || exit 1
export S
export R="$S/run"
mkdir "$R" && cd "$R" || exit 1
printf 'Keep this session path for reconnect and export: %s\n' "$S"
log() { local n="$1"; shift; { echo "\$ $*"; "$@"; echo "exit $?"; } > "$R/$n.txt" 2>&1; tail -n 1 "$R/$n.txt" | sed "s/^/$n: /"; }
box() { local s="$1" c; shift; timeout --kill-after=10 "$s" "$@"; c=$?; case $c in 124|137) echo "TIMED OUT (limit $s s)" >&2 ;; esac; return $c; }
seal() { tar --exclude='*.onnx' --exclude='*.engine' -czf "$S/block-$1.tar.gz" -C "$S" run && (cd "$S" && sha256sum block-$1.tar.gz | tee block-$1.sha256); date -u; }
```

## What you need, and what is not here

- On the board: `bash`, `curl`, `sha256sum`, a system Python with numpy, the TensorRT Python bindings, the CUDA
  runtime and `trtexec`. If any is missing, record the check as blocked.
- A prepared session: the policy files and the CPU reference that a result is judged against, fixed before any
  engine exists. **One is in [`session/`](session/)**, prepared on 2026-12-23 with `evidence.py prepare` from the
  model, the 100 input tensors and a CPU run of the model on them (ONNX Runtime 1.31.0, CPU provider, x86_64, run on
  2026-11-29). Its thresholds: every output within 0.05 of the CPU run, top-1 agreement at least 0.995 and top-5 at
  least 0.99 on the 100 images; for five repeat builds on the first 20 images, within 0.05 and top-1 agreement 1.0.
  [`session.SHA256SUMS`](session.SHA256SUMS) lists its five files. Use it as it is, or prepare your own; **never
  edit a policy once a candidate engine exists**. Nothing has been run against it.
- **The comparison of the received outputs against the reference is not in this folder.** `evidence.py receive`
  verifies that what came back is complete and unchanged. Judging the numbers is a separate step on your machine.

## Order of use

1. Take the prepared session in `session/` and check it against `session.SHA256SUMS`. Or make your own on your
   machine: `python3 evidence.py prepare <new-session-dir> --inputs <inputs.npz> --model <resnet50-v1-12.onnx>
   --reference <cpu-reference-dir>`. It refuses the wrong bytes, a populated session and a changed threshold.
2. On the board: define the helpers, paste `board-block.sh` with `ACCURACY_PREP_ONLY=1`, then run `full_run.py` with a
   start time, a total number of seconds and a reserve. `native.py`, `evidence.py` and `full_run.py` take `--help`; `acc.py` says its usage in its opening
   comment.
3. On the board: note the archive's SHA-256 separately, then move the archive. Where only screen text can leave the
   board, `python3 evidence.py export <archive>` prints a lossless text form.
4. On your machine: `evidence.py restore` (for the text form), then `evidence.py receive <archive> <new-dir> --sha256
   <the hash you noted>`. Truncation, changed members, duplicate or unsafe paths and links are refused.

## Limits
- **The image host limits requests.** `acc.py prep` fetches the 100 images one every two seconds. On 2026-12-23,
  from one cloud address, the host answered HTTP 429 for 20 of them on the first pass, and all 100 took five passes
  over about fifteen minutes. A rerun fetches only what is missing and substitutes nothing. Allow time for it.

- One model and one image set. Nothing here is a statement about Jetson, TensorRT or any supplier.
- The hashes check that bytes arrived unchanged. They do not authenticate the board or its operator.
- The images are fetched from Wikimedia Commons by address and hash; they are not redistributed here. Each keeps the
  licence its Commons page states.
- The pinned addresses and hashes will age. A changed file is refused, not worked around.
- The scripts' behavioural tests are not in this repository yet. The test here checks that the five files are the
  bytes listed in `SHA256SUMS`, that `board-block.sh` carries the same `acc.py`, and that the Python files compile.
