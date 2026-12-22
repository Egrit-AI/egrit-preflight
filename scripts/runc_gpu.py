"""Can a rootless container we start ourselves reach a Jetson's GPU, with no Docker? (#49, board kit #122)

    python3 runc_gpu.py --rootfs ROOTFS --bundle DIR --state DIR [--rehearse-device PATH] [--timeout S]
                        [--deadline S] [--keep]

Built for a board where the shell is someone else's container and no Docker daemon answers, as on the hosted Orin of
2026-12-04 (Egrit #3044, session 1). It writes a rootless OCI spec from `runc spec --rootless`, adds to it:

- the GPU's character devices (`nvidia*`, `nvhost-*`, `nvmap`, `nvsciipc` and everything under /dev/nvgpu; never
  `nvme*` or other storage), bound in, since a rootless container cannot create device nodes;
- the driver library folders that exist among those Jetson Linux uses, bound in read only;
- this machine's Python interpreter with the exact libraries it loads, bound in read only and started through its own
  dynamic loader, so the probe does not depend on the C library of the base image,

then starts the base under `runc` and runs the same CUDA driver probe as `egrit-preflight gpu-probe` inside it.

One JSON record goes to standard output. PASS only when `cuInit` returns 0 and at least one device is counted. With no
GPU device found it starts nothing and reports REQUIRES_HARDWARE, unless `--rehearse-device` is given: then that one
character device (for example /dev/null) stands in for the GPU, the container is started all the same, and the record
says it was a rehearsal. A rehearsal can never PASS. `hardware_verified` is always false: a probe is not an acceptance.

Standard library only. It needs no root and never uses sudo. `--bundle` and `--state` must not exist yet: it creates
them, and when it finishes removes them and nothing else, unless `--keep` is given. If a timed-out container cannot be
deleted, both are kept and the record says how to remove it. The record's `cleanup` says what was removed.

Time is bounded as a whole (Egrit #3540 review). `--deadline` (default 110 s) covers everything, and the last 30 s of it are held back
for clean-up: library discovery, `runc spec` and `runc run` each get at most their own limit and never more than is left
before that reserve, and a step that would start with nothing left is not started. If the container was started and
did not finish, `runc delete --force` gets the reserve. A SIGTERM (as the kit's block timeout sends) is handled the same
way: the named container is deleted within the reserve before the tool exits, and the record says it was stopped.

A deletion is confirmed only on evidence bound to this launch, never on runc's words alone: runc gives the same
"container does not exist" for an ID it never saw and for one whose state is incomplete, and `delete --force` can
return 0 without signalling anything. See `confirm_ended`. The board kit's plain runc block asks the same question with

    python3 runc_gpu.py --confirm-ended BUNDLE STATE NAME        (exit 0 confirmed, 4 not confirmed)
"""

import argparse
import json
import os
import re
import shlex
import shutil
import subprocess
import signal
import sys
import sysconfig
import time
from pathlib import Path

SCHEMA = "runc-gpu/1"
PID_FILE = "init.pid"  # in the bundle: the container's init process, written by `runc run --pid-file`
CLEANUP_RESERVE = 30.0  # seconds held back from --deadline for `runc delete --force` and removing the folders


class OutOfTime(Exception):
    """The next step would start with no time left before the clean-up reserve."""


class Stopped(Exception):
    """A SIGTERM, SIGINT or SIGHUP arrived: delete what was started, then exit."""


class Budget:
    """What is left of --deadline before the clean-up reserve."""

    def __init__(self, deadline, clock=time.monotonic):
        self.clock = clock
        self.hard_end = clock() + deadline
        self.end = self.hard_end - CLEANUP_RESERVE

    def limit(self, own, step):
        left = self.end - self.clock()
        if left <= 0:
            raise OutOfTime(f"no time was left for {step} before the {CLEANUP_RESERVE:.0f} s clean-up reserve")
        return min(own, left)
HOST = "/opt/egrit-host"  # where the interpreter and its libraries appear inside the container

# Where Jetson Linux keeps the user-space GPU driver, read from NVIDIA's Jetson Linux layout; only those present are
# used. Declared, not verified on a device: the first board run says which of them a CUDA call needs.
DRIVER_DIRS = ("/usr/lib/aarch64-linux-gnu/nvidia", "/usr/lib/aarch64-linux-gnu/tegra",
               "/usr/lib/aarch64-linux-gnu/tegra-egl", "/usr/local/cuda/lib64", "/usr/local/cuda/compat")

# The probe of egrit_preflight.gpu_probe, kept identical (a test compares them), so both routes ask the same question.
PROBE_CODE = """import ctypes,json,sys
try:
    cuda = ctypes.CDLL("libcuda.so.1")
except OSError:
    print(json.dumps({"error": "library-load"}))
    sys.exit(2)
try:
    cuda.cuInit.argtypes = [ctypes.c_uint]
    cuda.cuInit.restype = ctypes.c_int
    cuda.cuDeviceGetCount.argtypes = [ctypes.POINTER(ctypes.c_int)]
    cuda.cuDeviceGetCount.restype = ctypes.c_int
except AttributeError:
    print(json.dumps({"error": "symbol-missing"}))
    sys.exit(2)
init = cuda.cuInit(0)
count = ctypes.c_int(0)
query = cuda.cuDeviceGetCount(ctypes.byref(count)) if init == 0 else None
# The driver does not establish a usable count on a failed query.
devices = count.value if query == 0 else 0
print(json.dumps({"init": init, "query": query, "device_count": devices}))
sys.exit(0 if init == 0 and query == 0 and devices > 0 else 1)
"""

SCOPE = ("A PASS establishes that a rootless container started by this user, with no Docker, initialised the CUDA "
         "driver and counted a device through the nodes and libraries listed here. It says nothing about model, "
         "TensorRT, timing or exclusive access, and the interpreter is this machine's, not the base image's.")


# The names of NVIDIA GPU device nodes, as a list rather than a prefix: `/dev/nv*` would also take `/dev/nvme0` and
# `/dev/nvram`, which are storage and must never be bound into a container. Jetson Linux's integrated GPU uses
# nvhost-*, nvmap, nvsciipc and the /dev/nvgpu tree; the open driver (Thor, discrete GPUs) uses nvidia*.
# Declared from those drivers' layouts, not observed on a device.
GPU_NODE = re.compile(r"^(?:nvidia[a-z0-9-]*|nvhost-[a-z0-9-]+|nvmap|nvsciipc)$")
GPU_TREE = "nvgpu"


def gpu_devices(dev="/dev"):
    """Character devices that carry an NVIDIA GPU: the names GPU_NODE matches, and everything under /dev/nvgpu."""
    found = []
    root = Path(dev)
    if not root.is_dir():
        return found
    for entry in sorted(root.iterdir()):
        if entry.name == GPU_TREE and entry.is_dir() and not entry.is_symlink():
            for sub in sorted(entry.rglob("*")):
                if _is_char(sub):
                    found.append(str(sub))
        elif GPU_NODE.match(entry.name) and _is_char(entry):
            found.append(str(entry))
    return found


def _is_char(path):
    try:
        import stat
        return stat.S_ISCHR(os.stat(path).st_mode)
    except OSError:
        return False


def driver_dirs(candidates=DRIVER_DIRS):
    return [d for d in candidates if os.path.isdir(d)]


LDD_LINE = re.compile(r"^\s*(?:\S+\s+=>\s+)?(/\S+)\s+\(0x[0-9a-f]+\)\s*$")


def shared_libraries(binaries, ldd="ldd", limit=lambda own, step: own):
    """The absolute paths of every library the given binaries load, read from ldd, and which of them is the loader."""
    libraries, loader = [], None
    for binary in binaries:
        out = subprocess.run([ldd, binary], capture_output=True, text=True, timeout=limit(30, "ldd"))
        if out.returncode:
            raise RuntimeError(f"ldd could not read {binary}: {out.stderr.strip() or out.stdout.strip()}")
        for line in out.stdout.splitlines():
            match = LDD_LINE.match(line)
            if not match:
                continue
            path = match.group(1)
            if "=>" not in line:
                loader = path
            if path not in libraries:
                libraries.append(path)
    if loader is None:
        raise RuntimeError("ldd named no dynamic loader for the interpreter")
    return libraries, loader


def interpreter():
    """This Python: its real binary, its standard library folder and the extension modules the probe imports."""
    binary = os.path.realpath(sys.executable)
    stdlib = sysconfig.get_paths()["stdlib"]
    extensions = []
    for name in ("_ctypes", "_json"):
        module = sys.modules.get(name) or __import__(name)
        path = getattr(module, "__file__", None)
        if path:
            extensions.append(os.path.realpath(path))
    return binary, stdlib, extensions


def bind(source, destination, *, read_only=True):
    options = ["rbind", "nosuid"] + (["ro"] if read_only else ["rw"])
    return {"destination": destination, "type": "bind", "source": source, "options": options}


def build_spec(base, *, devices, libraries, loader, binary, stdlib, drivers, version):
    """Add the GPU nodes, the driver folders and the interpreter to a rootless spec. Pure: the base is not changed."""
    spec = json.loads(json.dumps(base))
    mounts = spec.setdefault("mounts", [])
    for node in devices:
        # Read-write and without nodev: the driver opens these nodes for reading and writing.
        mounts.append(bind(node, node, read_only=False))
    for folder in drivers:
        mounts.append(bind(folder, folder))
    lib = f"{HOST}/lib"
    for path in libraries:
        mounts.append(bind(path, f"{lib}/{os.path.basename(path)}"))
    mounts.append(bind(binary, f"{HOST}/bin/python3"))
    mounts.append(bind(stdlib, f"{lib}/python{version}"))
    process = spec["process"]
    process["terminal"] = False
    # The base's own shell first checks that every node arrived as a character device, then hands over to the probe.
    check = ("for d in " + " ".join(shlex.quote(n) for n in devices) + "; do test -c \"$d\" || "
             "{ printf '{\"missing_node\": \"%s\"}\\n' \"$d\"; exit 4; }; done; exec \"$@\"")
    process["args"] = ["/bin/sh", "-c", check, "sh", f"{lib}/{os.path.basename(loader)}",
                       "--library-path", ":".join([lib] + drivers), f"{HOST}/bin/python3", "-B", "-S", "-c", PROBE_CODE]
    env = [e for e in process.get("env", []) if not e.startswith(("PYTHONHOME=", "PYTHONPATH="))]
    process["env"] = env + [f"PYTHONHOME={HOST}", "PYTHONNOUSERSITE=1"]
    return spec


def judge(completed, *, rehearsal):
    """The outcome from the probe's own line and exit status. A rehearsal never passes."""
    lines = [line for line in completed.stdout.splitlines() if line.strip()]
    try:
        reported = json.loads(lines[-1]) if lines else None
    except ValueError:
        reported = None
    if not isinstance(reported, dict):
        return "UNKNOWN", None, "The probe printed no result; the container may not have started."
    if "missing_node" in reported:
        return "FAIL", reported, f"{reported['missing_node']} was not a character device inside the container."
    if rehearsal:
        return "REQUIRES_HARDWARE", reported, ("Rehearsal: the container started, the stand-in device was a character "
                                               "device inside it, and the probe ran. No GPU was asked anything.")
    if completed.returncode == 0 and reported.get("init") == 0 and reported.get("device_count", 0) > 0:
        return "PASS", reported, "CUDA initialised and counted a device inside a rootless container."
    if "error" in reported:
        return "FAIL", reported, "The CUDA driver library could not be loaded inside the container."
    return "FAIL", reported, "The CUDA driver loaded but did not initialise or count a device."


def init_ended(pid):
    """Whether the container's init process, by the pid runc recorded at launch, has ended. None: cannot tell."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        pass  # it exists, under another user
    # Something has that pid. A container's init is process 1 of a nested PID namespace for its whole life, so a
    # process that is not has only been given the number since.
    try:
        status = Path(f"/proc/{pid}/status").read_text()
    except OSError:
        return None  # ended this moment, or hidden from us
    found = re.search(r"^NSpid:((?:[ \t]+[0-9]+)+)[ \t]*$", status, re.M)
    if not found:
        return None
    ids = found.group(1).split()
    return not (len(ids) > 1 and ids[-1] == "1")


def confirm_ended(bundle, state, name, *, attempts=10, pause=0.2):
    """Independent evidence that the container launched as `name` is gone. Returns {"confirmed": bool, ...}.

    Three facts, none of them runc's diagnostics:
    - the spec gave the container a PID namespace of its own, so when its init ends the kernel has already killed
      every other process in it, including any that left the process group or session;
    - the init process runc recorded in this launch's own pid file has ended;
    - runc holds nothing for this ID under this state root.
    A missing or unreadable input is not evidence: it leaves the answer unconfirmed.
    """
    bundle, state = Path(bundle), Path(state)
    evidence = {"confirmed": False, "own_pid_namespace": False, "init_pid": None, "init_ended": None,
                "state_entry_absent": None}
    try:
        namespaces = json.loads((bundle / "config.json").read_text())["linux"]["namespaces"]
        evidence["own_pid_namespace"] = any(n.get("type") == "pid" and not n.get("path") for n in namespaces)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    try:
        text = (bundle / PID_FILE).read_text().strip()
        if re.fullmatch(r"[1-9][0-9]{0,9}", text):
            evidence["init_pid"] = int(text)
    except (OSError, ValueError):
        pass
    try:
        evidence["state_entry_absent"] = name not in os.listdir(state)
    except OSError:
        pass
    if evidence["init_pid"] is not None:
        for attempt in range(attempts):
            evidence["init_ended"] = init_ended(evidence["init_pid"])
            if evidence["init_ended"]:
                break
            if attempt + 1 < attempts:
                time.sleep(pause)
    evidence["confirmed"] = all(evidence[k] is True for k in ("own_pid_namespace", "init_ended", "state_entry_absent"))
    return evidence


def _cleanup(bundle, state, spec_path, *, keep):
    """Remove the spec and the two folders this run created. A failure is reported, never ignored."""
    if keep:
        return {"removed": False, "kept": [str(bundle), str(state)], "problem": None}
    problems = []
    try:
        spec_path.unlink(missing_ok=True)
        (bundle / PID_FILE).unlink(missing_ok=True)
        bundle.rmdir()
    except OSError as exc:
        problems.append(f"{bundle}: {exc}")
    try:
        shutil.rmtree(state)
    except OSError as exc:
        problems.append(f"{state}: {exc}")
    return {"removed": not problems, "kept": [], "problem": "; ".join(problems) or None}


def run(args, *, runner=subprocess.run, clock=time.monotonic):
    budget = Budget(args.deadline, clock)
    record = {"schema_version": SCHEMA, "outcome": "UNKNOWN", "hardware_verified": False, "rehearsal": False,
              "scope": SCOPE, "rootfs": str(args.rootfs), "devices": [], "driver_dirs": [], "interpreter": None,
              "deadline_s": args.deadline, "cleanup_reserve_s": CLEANUP_RESERVE,
              "launch_attempted": False}
    devices = gpu_devices(args.dev)
    if not devices and not args.rehearse_device:
        return {**record, "outcome": "REQUIRES_HARDWARE", "available_when": "a GPU device node exists under /dev",
                "reason": "No NVIDIA GPU device node was found, so no container was started."}
    if args.rehearse_device:
        if not _is_char(args.rehearse_device):
            return {**record, "outcome": "FAIL", "reason": f"{args.rehearse_device} is not a character device."}
        devices, record["rehearsal"] = [args.rehearse_device], True
    record["devices"] = devices
    if not (Path(args.rootfs) / "etc/os-release").is_file():
        return {**record, "reason": f"No unpacked base at {args.rootfs}; run the kit's unpack-rootfs block first."}
    if shutil.which("runc") is None:
        return {**record, "reason": "runc is not installed.", "available_when": "runc is on PATH"}
    drivers = driver_dirs() if not record["rehearsal"] else []
    record["driver_dirs"] = drivers
    binary, stdlib, extensions = interpreter()
    try:
        libraries, loader = shared_libraries([binary] + extensions, limit=budget.limit)
    except (RuntimeError, OSError, subprocess.TimeoutExpired, OutOfTime) as exc:
        return {**record, "reason": f"Could not list the interpreter's libraries: {exc}"}
    except Stopped:
        return {**record, "reason": "Stopped by a signal before any folder or container was made."}
    version = f"{sys.version_info.major}.{sys.version_info.minor}"
    record["interpreter"] = {"binary": binary, "version": version, "loader": loader, "libraries": libraries}
    bundle, state = Path(args.bundle), Path(args.state)
    # Both folders must be new, so that everything this removes afterwards is something it made.
    for label, path in (("--bundle", bundle), ("--state", state)):
        if path.exists() or path.is_symlink():
            return {**record, "reason": f"{label} {path} already exists. Give a path that does not exist yet: this "
                                        "tool creates it and removes only what it created."}
    made_dirs = []
    try:
        for path in (bundle, state):
            path.mkdir(parents=True)
            made_dirs.append(path)
    except OSError as exc:
        for path in made_dirs:
            path.rmdir()
        return {**record, "reason": f"Could not create {path}: {exc}"}
    spec_path = bundle / "config.json"
    name = f"egrit-runc-gpu-{os.getpid()}"
    started = False
    try:
        made = runner(["runc", "spec", "--rootless", "--bundle", str(bundle)], capture_output=True, text=True,
                      timeout=budget.limit(30, "runc spec"))
        if made.returncode:
            return {**record, "reason": f"runc spec failed: {made.stderr.strip()}",
                    "cleanup": _cleanup(bundle, state, spec_path, keep=args.keep)}
        base = json.loads(spec_path.read_text())
        base["root"] = {"path": os.path.abspath(args.rootfs), "readonly": True}
        spec = build_spec(base, devices=devices, libraries=libraries, loader=loader, binary=binary, stdlib=stdlib,
                          drivers=drivers, version=version)
        spec_path.write_text(json.dumps(spec, indent=1))
        run_limit = budget.limit(args.timeout, "runc run")
        started = True
        record["launch_attempted"] = True
        completed = runner(["runc", "--root", str(state), "run", "--bundle", str(bundle), "--pid-file",
                            str(bundle / PID_FILE), name],
                           capture_output=True, text=True, timeout=run_limit)
    except (subprocess.TimeoutExpired, OutOfTime, Stopped, OSError) as exc:
        if isinstance(exc, Stopped):
            failed = {**record, "outcome": "UNKNOWN", "stopped": True,
                      "reason": "Stopped by a signal; the container was deleted within the clean-up reserve "
                                "if cleanup.deletion says confirmed."}
        elif isinstance(exc, OutOfTime):
            failed = {**record, "reason": f"Out of time: {exc}."}
        elif isinstance(exc, OSError):
            failed = {**record, "reason": f"Runtime operation failed: {exc}"}
        elif started:
            failed = {**record, "outcome": "FAIL", "reason": f"The container did not finish within {exc.timeout:g} s."}
        else:
            failed = {**record, "reason": f"runc spec did not finish within {exc.timeout:g} s."}
        if not started:
            return {**failed, "cleanup": _cleanup(bundle, state, spec_path, keep=args.keep)}
        return {**failed, "cleanup": _delete_then_clean(runner, bundle, state, spec_path, name, keep=args.keep, budget=budget)}
    # A returned runtime command is not proof of OCI absence. Verify before removing state.
    try:
        outcome, reported, summary = judge(completed, rehearsal=record["rehearsal"])
        result = {**record, "outcome": outcome, "probe_reported": reported, "summary": summary,
                  "exit_status": completed.returncode, "stderr": completed.stderr.strip()[-2000:]}
    except (Stopped, TypeError, ValueError, AttributeError) as exc:
        result = {**record, "reason": f"Could not interpret runtime result: {type(exc).__name__}"}
    cleanup = _delete_then_clean(runner, bundle, state, spec_path, name, keep=args.keep, budget=budget)
    if cleanup["deletion"] != "confirmed":
        result = {**result, "probe_outcome": result["outcome"], "outcome": "UNKNOWN",
                  "reason": "OCI deletion unconfirmed; stop and preserve state."}
    return {**result, "cleanup": cleanup}


def _delete_then_clean(runner, bundle, state, spec_path, name, *, keep, budget):
    """A container was started and did not finish: delete it, confirm it is gone, and only then remove the folders.

    The exit status of `runc delete` is not taken as proof. `runc state` must then say the container does not exist,
    and `confirm_ended` must find that its processes have ended and its state is gone. Anything else leaves the
    deletion unconfirmed, and the state folder (which is how the container is found again), the spec and the pid file
    are kept as evidence. All steps fit in the reserve.
    """
    evidence = {"delete": None, "state_check": None, "ended": None}
    end = min(budget.hard_end, budget.clock() + CLEANUP_RESERVE)

    def remaining(cap, reserve):
        left = min(cap, end - budget.clock() - reserve)
        if left <= 0:
            raise OutOfTime("cleanup deadline exhausted")
        return left
    try:
        deleted = runner(["runc", "--root", str(state), "delete", "--force", name], capture_output=True,
                         text=True, timeout=remaining(CLEANUP_RESERVE - 12, 12))
        evidence["delete"] = {"exit": deleted.returncode, "stderr": deleted.stderr.strip()[-500:]}
    except (subprocess.TimeoutExpired, OSError, Stopped, OutOfTime) as exc:
        evidence["delete"] = {"error": str(exc) or type(exc).__name__}
    try:
        checked = runner(["runc", "--root", str(state), "state", name], capture_output=True, text=True, timeout=remaining(5, 7))
        evidence["state_check"] = {"exit": checked.returncode, "stderr": checked.stderr.strip()[-500:]}
        # Necessary, not sufficient: real runc does not name the container here.
        gone = checked.returncode == 1 and re.search(
            r'\bcontainer (?:\\?"?' + re.escape(name) + r'\\?"? )?does not exist', checked.stderr) is not None
        if gone:
            remaining(1, 3)
            evidence["ended"] = confirm_ended(bundle, state, name)
            gone = evidence["ended"]["confirmed"]
    except (subprocess.TimeoutExpired, OSError, Stopped, OutOfTime) as exc:
        evidence["state_check"] = {"error": str(exc) or type(exc).__name__}
        gone = False
    if not gone:
        # The container may still exist: keep its state and spec so that it can be found and removed by hand.
        return {"removed": False, "deletion": "unconfirmed", "evidence": evidence, "kept": [str(bundle), str(state)],
                "problem": f"it was not confirmed that {name} is gone after delete --force",
                "next": f"runc --root {state} delete --force {name}; then runc --root {state} state {name}"}
    return {**_cleanup(bundle, state, spec_path, keep=keep), "deletion": "confirmed", "evidence": evidence}


def _on_signal(signum, frame):
    # Only the first signal interrupts; during clean-up further ones are ignored, so the delete can finish.
    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, signal.SIG_IGN)
    raise Stopped()


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["--confirm-ended"]:
        if len(argv) != 4:
            print("usage: runc_gpu.py --confirm-ended BUNDLE STATE NAME", file=sys.stderr)
            return 2
        evidence = confirm_ended(*argv[1:])
        print(json.dumps(evidence))
        return 0 if evidence["confirmed"] else 4
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--rootfs", required=True, help="an unpacked base image, as the kit's unpack-rootfs leaves it")
    parser.add_argument("--bundle", required=True, help="a new folder for the OCI spec; refused if it exists")
    parser.add_argument("--state", required=True, help="a new folder for runc's state; refused if it exists")
    parser.add_argument("--dev", default="/dev", help=argparse.SUPPRESS)
    parser.add_argument("--rehearse-device", help="a character device to stand in for the GPU, off a Jetson")
    parser.add_argument("--timeout", type=float, default=60.0, help="the most `runc run` may take")
    parser.add_argument("--deadline", type=float, default=110.0,
                        help="the most the whole run may take, its last 30 s held back for clean-up")
    parser.add_argument("--keep", action="store_true", help="leave the spec and state for inspection")
    parser.add_argument("--kit-exit-status", action="store_true",
                        help="use status 5 for a workload failure after confirmed cleanup or no launch")
    args = parser.parse_args(argv)
    if args.deadline <= CLEANUP_RESERVE:
        parser.error(f"--deadline must be more than the {CLEANUP_RESERVE:.0f} s clean-up reserve")
    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, _on_signal)
    try:
        record = run(args)
    except Stopped:
        # Before anything was made, or during the removal of the folders: say so rather than end with a traceback.
        record = {"schema_version": SCHEMA, "outcome": "UNKNOWN", "hardware_verified": False, "stopped": True,
                  "reason": "Stopped by a signal outside the container's run; see the folders named in the kit log."}
    print(json.dumps(record, indent=1))
    if not (record.get("cleanup", {}).get("deletion") == "confirmed"
            or record.get("launch_attempted") is False):
        return 4
    if record["outcome"] == "PASS":
        return 0
    if record["outcome"] == "REQUIRES_HARDWARE":
        return 3
    return 5 if args.kit_exit_status else 1


if __name__ == "__main__":
    sys.exit(main())
