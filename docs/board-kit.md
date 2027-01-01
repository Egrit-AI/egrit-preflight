# Board kit

`scripts/run-kit.sh` tries every command on a board in one go (#122). It runs time-boxed blocks, one or more for
each of Preflight's commands (a test fails if a command has none), writes every result to `kit-results/results.txt`
and ends that file with a SHA-256 line over its contents. Its first block, `offers`, lists what the board has for the
rest: tools, Python modules and readable paths. It does not assume Docker: a block whose need is not met is written as
`SKIPPED` with the reason, and the blocks below run without it. Run it again after an interruption and it resumes at the first block not
yet done. `run-kit.sh --clean` removes exactly the paths the run created, which it lists in `kit-results/created.txt`,
including `~/.docker` only if the run created it; nothing else is touched. It never asks for a credential, never logs
in to anything, never uses `sudo` and installs nothing. Off a Jetson, Jetson-only blocks are reported as `SKIPPED`;
`gpu-probe` runs only on a Jetson with a reachable daemon, so its large image is never pulled elsewhere. The sample
inputs are in [examples/kit](https://github.com/Egrit-AI/egrit-preflight/blob/main/examples/kit/README.md), including a pack signed with a test key whose private half was
discarded.

Three blocks use the network, and each says so in the results. `reach` asks the registries and download hosts the kit
names for a response, so a blocked host is known before anything depends on it. `fetch-rootfs` fetches Canonical's
Ubuntu Base 22.04.5 for the machine's architecture (about 28 MB) and `fetch-model` fetches a 26 kB public ONNX model.
Both come from the public address recorded in `pinned-references.json`, and a file is kept only if its SHA-256 is the
one recorded there; anything else is deleted and reported as `REFUSED`. Set `KIT_OFFLINE=1` and none of the three
runs. With the root filesystem unpacked the kit uses about 110 MB, all under `kit-results`.

With those files the kit tries what a board allows with no Docker and no root: a user namespace, Preflight inside
one, the Ubuntu base started with `unshare` and `chroot`, and the same base started by rootless `runc` where `runc`
is installed. `runc-gpu` (`runc_gpu.py`, #49) starts that base under rootless `runc` once more with the GPU's
device nodes and driver library folders bound in, and runs the same CUDA driver probe as `gpu-probe` inside it, on
the board's own Python started through its own loader, so a board with no Docker daemon can still say whether a
container we control reaches the GPU. With no GPU device node it starts nothing and reports `REQUIRES_HARDWARE`;
`--rehearse-device /dev/null` rehearses the route off a Jetson, and a rehearsal can never pass. On a Jetson with `trtexec` it builds a TensorRT engine from the model, and where the installed
Preflight has `engine --record` and `capture` it writes the build record, compares it and bundles the results that
can leave the board.

`KIT_SKIP=name,name` leaves the named blocks out; each is recorded as `SKIPPED: left out by KIT_SKIP`.

**Measurements.** Where `trtexec` is present, `measure.py` times the small model and the public ResNet-50
(`fetch-model-resnet50`, about 103 MB, the same pinned-hash rule) and writes one record per run under
`kit-results/measure/`: the process's resident memory, the system's lowest available memory, the throughput and
latency lines `trtexec` itself printed, and power rails and GPU load where `tegrastats` answers. Every figure names
the instrument it came from; one with no instrument on that board is recorded as unknown with the reason. The kit
changes no power mode, clock or fan and needs no root. On a board shared with other users these are indicative
readings, not a benchmark, and the record says that sharing is not established. Not yet run on a board.

**One file out.** After the log is sealed the kit writes `kit-results/egrit-kit-results.tar` (the log, the device
record, the capture bundle and the measurement records; never a model, an engine or a root filesystem) and prints its
SHA-256. Write that hash down separately. If `KIT_UPLOAD_URL` is set the kit sends that one file there with one HTTP
PUT and prints the host and status, never the address, which is not written to any file; use an address that allows
one upload and expires. Otherwise move the file yourself, or print it as text with
`python3 kit_transfer.py text kit-results/egrit-kit-results.tar`. On your own machine,
`python3 kit_transfer.py receive BUNDLE NEW_DIR --sha256 HASH` checks the hash, every member and the log's seal,
unpacks into a new directory and lists how each block ended (`restore` rebuilds the file from the text form first).
The hashes show the bytes arrived unchanged; they do not authenticate the board.

`scripts/build_kit.py` packs the script, its helpers, the inputs and a wheel into a reproducible tarball (fixed epoch, sorted
entries, owner 0:0). A release publishes that tarball beside the wheel as `egrit-preflight-kit-X.Y.Z.tar`: the
release notes carry its SHA-256, and the release workflow rebuilds it from the qualified wheel and publishes nothing
if the hash differs. On a board:

```bash
tar -xf egrit-preflight-kit-X.Y.Z.tar && cd egrit-preflight-kit
python3 -m venv venv && venv/bin/pip install --no-deps --no-index egrit_preflight-X.Y.Z-py3-none-any.whl
EGRIT_PREFLIGHT=venv/bin/egrit-preflight bash run-kit.sh
```

Those three lines install Preflight alone, so the `verify` block reports that it cannot check a signature without the
`cryptography` package; that is a result, not a fault in the kit.

Run off a board (2026-12-04, x86_64 Linux): the kit fetched both files with matching hashes, started the Ubuntu base
under `unshare` and under rootless `runc`, and `--clean` removed everything. CI repeats the fetch and the `unshare`
start on a native arm64 runner, and runs the kit in a container with every capability dropped. The Jetson blocks and
the engine build are not yet verified on hardware. The GPU route was rehearsed with `/dev/null` standing in for the
GPU (2026-12-05, x86_64 Linux): the base started, the stand-in arrived as a character device, and the probe ran
inside and reported that `libcuda.so.1` was absent, as it should be there. Which device nodes and driver folders a
real Jetson needs is declared, not observed, and no release has published a kit yet.

On a hosted board, a lent kit or someone else's bench, read [Testing on a board you do not control](https://github.com/Egrit-AI/egrit-preflight/blob/main/docs/a-board-you-do-not-control.md)
first: what to bring, what to expect, how to get results off the board and how to leave it clean.
