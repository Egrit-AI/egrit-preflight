"""What this process is allowed to do, read without changing anything (#115).

Every fact here is read from files, the process's own status, the module search path or by opening a device node
read-only and closing it at once. Nothing is installed, started or changed. The only external command is
`sudo -n true`, and only when the caller asks for it explicitly (it can write a line to the host's security log).
"""

import importlib.util
import os
import re
import socket
import stat
import tempfile
from datetime import datetime
from pathlib import Path

from . import safe
from .observe import CONTAINER_MARKERS, container_markers, mount_evidence
from .runner import run

# Linux capability numbers to names (linux/capability.h). Bits beyond this list are reported by number.
CAPABILITIES = (
    "CAP_CHOWN", "CAP_DAC_OVERRIDE", "CAP_DAC_READ_SEARCH", "CAP_FOWNER", "CAP_FSETID", "CAP_KILL", "CAP_SETGID",
    "CAP_SETUID", "CAP_SETPCAP", "CAP_LINUX_IMMUTABLE", "CAP_NET_BIND_SERVICE", "CAP_NET_BROADCAST",
    "CAP_NET_ADMIN", "CAP_NET_RAW", "CAP_IPC_LOCK", "CAP_IPC_OWNER", "CAP_SYS_MODULE", "CAP_SYS_RAWIO",
    "CAP_SYS_CHROOT", "CAP_SYS_PTRACE", "CAP_SYS_PACCT", "CAP_SYS_ADMIN", "CAP_SYS_BOOT", "CAP_SYS_NICE",
    "CAP_SYS_RESOURCE", "CAP_SYS_TIME", "CAP_SYS_TTY_CONFIG", "CAP_MKNOD", "CAP_LEASE", "CAP_AUDIT_WRITE",
    "CAP_AUDIT_CONTROL", "CAP_SETFCAP", "CAP_MAC_OVERRIDE", "CAP_MAC_ADMIN", "CAP_SYSLOG", "CAP_WAKE_ALARM",
    "CAP_BLOCK_SUSPEND", "CAP_AUDIT_READ", "CAP_PERFMON", "CAP_BPF", "CAP_CHECKPOINT_RESTORE",
)
GPU_DEVICE_NODES = ("/dev/nvhost-ctrl-gpu", "/dev/nvidia0", "/dev/nvidiactl", "/dev/nvmap")
RUNTIME_BINARIES = ("docker", "dockerd", "containerd")
RUNTIME_SOCKETS = ("/var/run/docker.sock", "/run/containerd/containerd.sock")
_FILE_TYPES = frozenset((
    stat.S_IFBLK, stat.S_IFCHR, stat.S_IFDIR, stat.S_IFIFO, stat.S_IFLNK, stat.S_IFREG, stat.S_IFSOCK,
    stat.S_IFDOOR, stat.S_IFPORT, stat.S_IFWHT,
)) - {0}
DEFAULT_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
SUDO_TIMEOUT = 5
SMALL_SHM_BYTES = 512 * 1024 * 1024
NOT_CHECKED_SUDO = "not checked (use --check-sudo)"
# One tegrastats sample (#114): a one second interval, stopped (killed and reaped by the runner) after this bound.
TELEMETRY_INTERVAL_MS = 1000
TELEMETRY_SECONDS = 3
TELEMETRY_LOCATIONS = ("/usr/bin/tegrastats",)
# Recognise sample rows with or without the timestamp in the Jetson Linux 36 fixture.
# Require separate RAM and CPU fields, and keep neither sampled value.
_TEGRASTATS_PER_CORE = r"(?:[0-9]+%@[0-9]+|off)"
_TEGRASTATS_SHARED = r"(?:[0-9]+%|off)"
TEGRASTATS_LINE = re.compile(
    r"[ \t]*(?:[0-9]{2}-[0-9]{2}-[0-9]{4} [0-9]{2}:[0-9]{2}:[0-9]{2}[ \t]+)?"
    r"RAM [0-9]+/[0-9]+MB(?=[ \t]).*[ \t]CPU (?:"
    rf"\[[ \t]*{_TEGRASTATS_PER_CORE}(?:[ \t]*,[ \t]*{_TEGRASTATS_PER_CORE})*[ \t]*\]"
    rf"|\[[ \t]*{_TEGRASTATS_SHARED}(?:[ \t]*,[ \t]*{_TEGRASTATS_SHARED})*[ \t]*\]@[0-9]+"
    r")(?=\s|$)"
)
_TEGRASTATS_CPU_FIELD = re.compile(r"(?:^|[ \t])(CPU)(?=[ \t]|$)")
_TEGRASTATS_CPU_RAIL = re.compile(r"CPU[ \t]+[0-9]+/[0-9]+(?=[ \t]|$)")


def _fact(value, source, reason="unavailable or unreadable"):
    return {"value": value, "source": source,
            "status": "observed" if value is not None else "unknown",
            "reason": None if value is not None else reason}


def _under(root, path):
    return Path(root) / path.lstrip("/")


def _binary_candidates(name, path_env):
    for directory in (path_env or DEFAULT_PATH).split(os.pathsep):
        if directory.startswith("/"):
            yield "/" + str(Path(directory.lstrip("/")) / name)


def _binary_lookup(root, candidates):
    complete = True
    for path in candidates:
        try:
            candidate = _rooted_observation_path(root, _under(root, path))
            if stat.S_ISREG(candidate.stat().st_mode) and os.access(candidate, os.X_OK):
                return path, True
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError:
            complete = False
    return None, complete


def _find_binary(root, name, path_env):
    return _binary_lookup(root, _binary_candidates(name, path_env))[0]


def decode_capabilities(text):
    """Names of the effective capabilities in /proc/self/status text, or None when CapEff is missing or malformed."""
    lines = [line for line in text.splitlines() if line.startswith("CapEff:")]
    if len(lines) != 1:
        return None
    raw = lines[0][len("CapEff:"):].strip()
    if not raw or len(raw) > 16 or any(c not in "0123456789abcdefABCDEF" for c in raw):
        return None
    mask = int(raw, 16)
    return [CAPABILITIES[bit] if bit < len(CAPABILITIES) else f"CAP_{bit}"
            for bit in range(64) if mask >> bit & 1]


def _open_read_only(path):
    """Open a device node read-only without blocking and close it at once. Never reads, writes or issues an ioctl."""
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOCTTY", 0))
    os.close(fd)


def _connect(path, timeout=1.0):
    """Connect to a Unix socket and close it without sending anything."""
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.settimeout(timeout)
        sock.connect(str(path))
    finally:
        sock.close()


def _pip_wheel_observation(root, directory):
    gap = None
    try:
        directory = _rooted_observation_path(root, directory)
        for path in directory.iterdir():
            if not (path.name.startswith("pip-") and path.suffix == ".whl"):
                continue
            try:
                wheel = _rooted_observation_path(root, path)
                if stat.S_ISREG(wheel.stat().st_mode):
                    return True, None
            except (FileNotFoundError, NotADirectoryError):
                continue
            except OSError as exc:
                gap = gap or _why(exc)
    except (FileNotFoundError, NotADirectoryError):
        pass
    except OSError as exc:
        gap = gap or _why(exc)
    return (None if gap else False), gap


def _python_environments(root, find_spec):
    gaps = []

    def observe_spec(name):
        try:
            spec = find_spec(name)
        except (ImportError, ValueError, OSError):
            gaps.append(f"{name} module lookup unavailable")
            return None, None
        return spec, spec is not None

    _, venv = observe_spec("venv")
    _, pip = observe_spec("pip")
    spec, module_present = observe_spec("ensurepip")
    ensurepip = None if module_present is None else False
    if spec is not None:
        # Debian and Ubuntu ship the module but remove the wheels it installs from, unless python3-venv is present.
        wheel_gaps = []
        origin = getattr(spec, "origin", None)
        if isinstance(origin, str) and "\0" not in origin and Path(origin).is_absolute():
            bundled_root = Path(origin).parent
            ensurepip, gap = _pip_wheel_observation(bundled_root, bundled_root / "_bundled")
            if gap:
                wheel_gaps.append(f"interpreter bundled wheels {gap}")
        else:
            wheel_gaps.append("interpreter bundled wheel origin unavailable")
        if not ensurepip:
            wheel_path = "/usr/share/python-wheels"
            ensurepip, gap = _pip_wheel_observation(root, _under(root, wheel_path))
            if not ensurepip:
                if gap:
                    wheel_gaps.append(f"{wheel_path} {gap}")
                if wheel_gaps:
                    ensurepip = None
                    gaps.extend(wheel_gaps)
    return {"venv": venv, "ensurepip": ensurepip, "pip": pip}, gaps


def _stat_mode_observation(path, stat_path):
    try:
        metadata = stat_path(path)
    except (FileNotFoundError, NotADirectoryError):
        return None, "absent"
    except PermissionError:
        return None, "metadata unreadable: permission denied"
    except OSError as exc:
        return None, "metadata unreadable: " + safe.as_str(exc.strerror or type(exc).__name__)
    mode = getattr(metadata, "st_mode", None)
    if type(mode) is not int or not 0 <= mode <= 0xFFFF or stat.S_IFMT(mode) not in _FILE_TYPES:
        return None, "metadata unreadable: invalid file mode"
    return mode, None


def _container_runtime(root, path_env, connect, stat_path):
    value = {}
    for name in RUNTIME_BINARIES:
        found, complete = _binary_lookup(root, _binary_candidates(name, path_env))
        value[name] = found is not None if complete else None
    sockets = {}
    socket_metadata_complete = True
    for path in RUNTIME_SOCKETS:
        try:
            target = _rooted_observation_path(root, _under(root, path))
        except safe.OutsideRootError:
            sockets[path] = "metadata unreadable: OutsideRootError"
            socket_metadata_complete = False
            continue
        mode, reason = _stat_mode_observation(target, stat_path)
        if reason is not None:
            sockets[path] = reason
            if reason != "absent":
                socket_metadata_complete = False
            continue
        if not stat.S_ISSOCK(mode):
            sockets[path] = "not a socket"
            continue
        try:
            connect(target)
            sockets[path] = "reachable"
        except PermissionError:
            sockets[path] = "permission denied"
        except OSError as exc:
            sockets[path] = "connection failed: " + safe.as_str(exc.strerror or type(exc).__name__)
    value["sockets"] = sockets
    reachable = "reachable" in sockets.values()
    value["daemon_reachable"] = reachable if reachable or socket_metadata_complete else None
    return value


def _gpu_device_nodes(root, opener, stat_path):
    nodes = {}
    for path in GPU_DEVICE_NODES:
        try:
            target = _rooted_observation_path(root, _under(root, path))
        except safe.OutsideRootError:
            nodes[path] = "metadata unreadable: OutsideRootError"
            continue
        mode, reason = _stat_mode_observation(target, stat_path)
        if reason is not None:
            nodes[path] = reason
            continue
        if not stat.S_ISCHR(mode):
            nodes[path] = "not a character device"
            continue
        try:
            opener(target)
            nodes[path] = "openable"
        except PermissionError:
            nodes[path] = "permission denied"
        except OSError as exc:
            nodes[path] = "not openable: " + safe.as_str(exc.strerror or type(exc).__name__)
    return nodes


def _local_now():
    return datetime.now().astimezone()


def _clock(now):
    local = now()
    offset = local.utcoffset()
    if offset is None:
        return None
    minutes = int(offset.total_seconds() // 60)
    sign = "-" if minutes < 0 else "+"
    text = f"UTC{sign}{abs(minutes) // 60:02d}:{abs(minutes) % 60:02d}"
    return {"utc_offset": text, "time_zone": safe.as_str(local.tzname() or "") or None}


def _sudo(runner, root, path_env):
    sudo, complete = _binary_lookup(root, _binary_candidates("sudo", path_env))
    if not complete:
        return _fact(None, "sudo -n true (not run)", "sudo PATH lookup incomplete")
    if sudo is None:
        return _fact(False, "sudo -n true (not run: no sudo on PATH)")
    requested = ("sudo", "-n", "true")
    result = runner(list(requested), timeout=SUDO_TIMEOUT)
    source = "sudo -n true"
    code = getattr(result, "returncode", None)
    timeout, missing = getattr(result, "timed_out", None), getattr(result, "not_found", None)
    if (type(code) is not int or type(timeout) is not bool or type(missing) is not bool
            or getattr(result, "truncated", None) is not False
            or not isinstance(getattr(result, "stdout", None), str)
            or not isinstance(getattr(result, "stderr", None), str)
            or not isinstance(getattr(result, "argv", None), (list, tuple))
            or not all(isinstance(arg, str) for arg in result.argv)
            or tuple(result.argv) != requested
            or (timeout and (missing or code != 124))
            or (missing and (code != 127 or result.stdout != ""))):
        return _fact(None, source, "sudo command receipt was incomplete or inconsistent")
    if timeout:
        return _fact(None, source, f"sudo did not answer within {SUDO_TIMEOUT} seconds")
    if missing:
        return _fact(False, "sudo -n true (sudo not found)")
    # A failed launch, signal or unexpected command status does not establish
    # whether the non-interactive privilege check itself was accepted.
    if code not in (0, 1):
        return _fact(None, source, "sudo did not establish a privilege check outcome")
    return _fact(code == 0, source)


def _tegrastats_binary(root, path_env):
    candidates = dict.fromkeys((*_binary_candidates("tegrastats", path_env), *TELEMETRY_LOCATIONS))
    return _binary_lookup(root, candidates)


def _tegrastats_sample_row(line):
    if "\ufffd" in line or not line.replace("\t", "").isprintable() or line.split().count("RAM") != 1:
        return False
    cpu_fields = list(_TEGRASTATS_CPU_FIELD.finditer(line))
    if len(cpu_fields) == 1:
        return TEGRASTATS_LINE.match(line) is not None
    if len(cpu_fields) != 2:
        return False
    # Older Jetson output can put a numeric CPU power rail after CPU utilization.
    rail = cpu_fields[1].start(1)
    return TEGRASTATS_LINE.match(line[:rail]) is not None and _TEGRASTATS_CPU_RAIL.match(line, rail) is not None


def _telemetry(runner, root, path_env):
    """Whether one bounded tegrastats sample yields a record. Only readability is kept: the sample is discarded."""
    binary, complete = _tegrastats_binary(root, path_env)
    if not complete:
        return _fact(None, "tegrastats (not run)", "tegrastats lookup incomplete")
    source = f"tegrastats --interval {TELEMETRY_INTERVAL_MS}, one sample, stopped after {TELEMETRY_SECONDS} seconds"
    if binary is None:
        return _fact(None, "tegrastats (not run)", "tegrastats not found: not a Jetson, or not installed here")
    try:
        scratch_dir = tempfile.TemporaryDirectory(prefix="egrit-telemetry-")
    except OSError:
        return _fact(None, "tegrastats (not run)", "could not create a temporary directory for tegrastats")
    with scratch_dir as scratch:
        # tegrastats buffers a pipe; the log file is read too, so buffering cannot hide a sample.
        logfile = os.path.join(scratch, "sample.log")
        requested = (binary, "--interval", str(TELEMETRY_INTERVAL_MS), "--logfile", logfile)
        result = runner(list(requested), timeout=TELEMETRY_SECONDS)
        code = getattr(result, "returncode", None)
        timeout, missing = getattr(result, "timed_out", None), getattr(result, "not_found", None)
        if (type(code) is not int or type(timeout) is not bool or type(missing) is not bool
                or getattr(result, "truncated", None) is not False
                or not isinstance(getattr(result, "stdout", None), str)
                or not isinstance(getattr(result, "stderr", None), str)
                or not isinstance(getattr(result, "argv", None), (list, tuple))
                or not all(isinstance(arg, str) for arg in result.argv)
                or tuple(result.argv) != requested
                or (timeout and (missing or code != 124))
                or (missing and (code != 127 or result.stdout != ""))):
            return _fact(None, source, "tegrastats command receipt was incomplete or inconsistent")
        if missing or (not timeout and code in (126, 127)):
            return _fact(None, source, "tegrastats could not be started")
        try:
            logged = safe.read_small_file(Path(logfile), limit=65536).decode("utf-8", "replace")
        except OSError:
            logged = None
    # Only LF or CRLF can separate samples.
    for stream in (logged or "", result.stdout):
        for line in stream.replace("\r\n", "\n").split("\n"):
            if _tegrastats_sample_row(line):
                return _fact(True, source)
    text = (logged or "") + "\n" + result.stdout
    if "permission denied" in (result.stderr or "").lower():
        reason = "permission denied"
    elif logged is None:
        return _fact(None, source, "tegrastats log was unavailable and stdout had no recognisable record")
    elif text.strip():
        reason = "output did not parse as a tegrastats record"
    elif result.timed_out:
        reason = f"no output within {TELEMETRY_SECONDS} seconds"
    else:
        reason = f"exited with code {result.returncode} and no output"
    fact = _fact(False, source)
    fact["reason"] = reason
    return fact


def _cameras(root):
    try:
        return sorted("/dev/" + p.name for p in _sys_entries(root, _under(root, "/dev"))
                      if re.fullmatch(r"video[0-9]{1,3}", p.name))
    except OSError:
        return None


def _usb_devices(root):
    """Count distinct regular vendor-id attributes in sysfs from metadata alone."""
    try:
        observed = set()
        for entry in _sys_entries(root, _under(root, "/sys/bus/usb/devices")):
            attribute = _rooted_observation_path(root, entry / "idVendor")
            try:
                metadata = attribute.stat()
            except (FileNotFoundError, NotADirectoryError):
                continue
            if stat.S_ISREG(metadata.st_mode):
                observed.add((metadata.st_dev, metadata.st_ino))
        return len(observed)
    except OSError:
        return None


def _limits(getrlimit):
    if getrlimit is None:
        return None, []
    import resource
    out, gaps = {}, []
    for key, name in (("open_files", "RLIMIT_NOFILE"), ("processes", "RLIMIT_NPROC")):
        number = getattr(resource, name, None)
        if number is None:
            gaps.append(f"{key} limit unsupported")
            continue
        try:
            soft, _hard = getrlimit(number)
        except (OSError, TypeError, ValueError):
            gaps.append(f"{key} limit unavailable")
            continue
        if type(soft) is not int or (soft < 0 and soft != resource.RLIM_INFINITY):
            gaps.append(f"{key} limit invalid")
            continue
        out[key] = None if soft == resource.RLIM_INFINITY else soft
    return out or None, gaps


# Clock lock and thermal state (#229). Only comparisons and counts are kept; no frequency or temperature is.
CPU_SYSFS = "/sys/devices/system/cpu"
DEVFREQ_SYSFS = "/sys/class/devfreq"
GPU_DEVFREQ = re.compile(r".*(gpu|ga10b|gv11b|gp10b|gb10b).*")
EMC_LOCK = "/sys/kernel/debug/bpmp/debug/clk/emc/mrq_rate_locked"
THERMAL_SYSFS = "/sys/class/thermal"
THROTTLE_TRIP_TYPES = ("passive", "hot", "critical")
# Device nodes that only GPU work holds open. /dev/nvmap is left out: cameras and displays hold it too.
GPU_HOLDER_NODES = re.compile(r"/dev/(nvhost-ctrl-gpu|nvhost-gpu|nvhost-as-gpu|nvhost-prof-gpu|nvgpu/.+|nvidia[0-9]+"
                              r"|nvidiactl|nvidia-uvm)")
MAX_PROCESSES = 10000
MAX_LINUX_PID = (1 << 22) - 1  # the highest PID below Linux's pid_max ceiling
PROC_PID_NAME = re.compile(r"[1-9][0-9]{0,6}")
MAX_FD = (1 << 31) - 1  # descriptors are nonnegative signed ints
MAX_FD_ENTRIES = 4096
PROC_FD_NAME = re.compile(r"0|[1-9][0-9]{0,9}")


def _read_sys(path):
    return safe.read_small_file(path, limit=4096).decode("ascii", "replace").strip()


def _why(exc):
    if isinstance(exc, PermissionError):
        return "permission denied"
    if isinstance(exc, (FileNotFoundError, NotADirectoryError)):
        return "absent"
    return "unreadable: " + safe.as_str(getattr(exc, "strerror", None) or type(exc).__name__)


def _min_equals_max(read, low, high):
    """True when the minimum frequency equals the maximum, as jetson_clocks sets them. The values are discarded.

    Both must be bounded positive decimal values with the minimum no higher than the maximum; anything else is not an
    observed frequency pair and raises ValueError.
    """
    readings = (read(low), read(high))
    if not all(re.fullmatch(r"[0-9]{1,20}", value) for value in readings):
        raise ValueError("not a valid frequency pair")
    minimum, maximum = map(int, readings)
    if not 0 < minimum <= maximum < (1 << 64):
        raise ValueError("not a valid frequency pair")
    return minimum == maximum


def _pairs_state(pairs, read):
    """Combine min/max pairs: (state, gaps). state is False when any pair is not locked (established whatever else is
    unknown), True when every pair is locked, else None; gaps lists why any pair is not established."""
    states, gaps = [], []
    for label, low, high in pairs:
        try:
            states.append(_min_equals_max(read, low, high))
        except ValueError:
            gaps.append(f"{label} invalid frequency pair")
        except OSError as exc:
            gaps.append(f"{label} {_why(exc)}")
    if False in states:
        return False, gaps
    if states and not gaps:
        return True, gaps
    return None, gaps


def _rooted_observation_path(root, path):
    """Validate resolved paths before reads, metadata or enumeration; keep normal live sysfs links."""
    if Path(root) == Path("/"):
        return path
    return Path(safe.resolve_inside(root, str(Path(path).relative_to(root))))


def _sys_entries(root, directory):
    # Enumerate only after validating the directory's resolved target; retain lexical entry paths
    # (relative to the inspected root) for validation of each subsequent receipt.
    _rooted_observation_path(root, directory)
    return directory.iterdir()


def _cpu_pairs(root, read):
    """One pair per online core. A core is offline only when its `online` file says 0; a missing cpufreq directory on
    an online core is a gap, not an offline core."""
    pairs, gaps = [], []
    cores, bad_index = [], False
    for entry in _sys_entries(root, _under(root, CPU_SYSFS)):
        match = re.fullmatch(r"cpu([+-]?\d+)", entry.name)
        if match is None:  # cpufreq, cpuidle and other ordinary siblings are not core entries
            continue
        index = match.group(1)
        if re.fullmatch(r"0|[1-9][0-9]{0,3}", index) is None:
            bad_index = True
            continue
        cores.append((int(index), entry))
    if bad_index:
        gaps.append("unrecognised core index")
    for _, core in sorted(cores):
        try:
            online = read(core / "online")
        except (FileNotFoundError, NotADirectoryError):
            online = "1"  # the boot core usually has no online file and cannot go offline
        except OSError as exc:
            gaps.append(f"{core.name} online state {_why(exc)}")
            continue
        if online == "0":
            continue
        if online != "1":
            gaps.append(f"{core.name} online state unrecognised")
            continue
        pairs.append((core.name, core / "cpufreq/scaling_min_freq", core / "cpufreq/scaling_max_freq"))
    if not cores:
        gaps.append("no cores listed")
    return pairs, gaps


def _clocks_locked(root, read):
    """Per domain: True (locked), False (not locked) or a reason it is not established; and every gap found."""
    out, gaps = {}, []
    original_read = read

    def read(path):
        return original_read(_rooted_observation_path(root, path))

    try:
        pairs, core_gaps = _cpu_pairs(root, read)
    except OSError as exc:
        pairs, core_gaps = [], [f"cores {_why(exc)}"]
    state, pair_gaps = _pairs_state(pairs, read)
    cpu_gaps = core_gaps + pair_gaps
    out["cpu"] = False if state is False else (True if state and not cpu_gaps else
                                               "; ".join(cpu_gaps) or "no online core")
    gaps += [g if g.startswith("cpu") else f"cpu {g}" for g in cpu_gaps]  # core gaps already name their core
    try:
        gpus = sorted(p for p in _sys_entries(root, _under(root, DEVFREQ_SYSFS)) if GPU_DEVFREQ.fullmatch(p.name))
    except OSError as exc:
        gpus, out["gpu"] = None, _why(exc)
        gaps.append(f"gpu {out['gpu']}")
    if gpus is not None:
        state, gpu_gaps = _pairs_state([(g.name, g / "min_freq", g / "max_freq") for g in gpus], read)
        out["gpu"] = False if state is False else (True if state else
                                                   "; ".join(gpu_gaps) or "no GPU devfreq entry")
        gaps += [f"gpu {g}" for g in gpu_gaps] or ([] if gpus else ["gpu no GPU devfreq entry"])
    try:
        flag = read(_under(root, EMC_LOCK))
        out["emc"] = {"1": True, "0": False}.get(flag, "unrecognised lock flag")
    except OSError as exc:
        out["emc"] = _why(exc)
    if not isinstance(out["emc"], bool):
        gaps.append(f"emc {out['emc']}")
    return out, gaps


def _partial_fact(value, gaps, source, reason_when_empty):
    """A fact that keeps partial values but is only `observed` when nothing relevant was missing."""
    if value is None:
        return _fact(None, source, "; ".join(gaps) or reason_when_empty)
    fact = _fact(value, source)
    if gaps:
        fact["status"], fact["reason"] = "unknown", "incomplete: " + "; ".join(gaps)
    return fact


def _clocks_fact(root, read):
    domains, gaps = _clocks_locked(root, read)
    known = [v for v in domains.values() if isinstance(v, bool)]
    return _partial_fact(domains if known else None, gaps,
                         "cpufreq of every online core and GPU devfreq, minimum against maximum, and the EMC rate lock "
                         "in debugfs (compared only; no frequency kept)", "not read")


KNOWN_TRIP_TYPES = ("active",) + THROTTLE_TRIP_TYPES
THERMAL_INDEX = re.compile(r"0|[1-9][0-9]{0,2}")


def _thermal_integer(value):
    """A bounded signed decimal sysfs reading."""
    if not re.fullmatch(r"-?[0-9]{1,19}", value):
        raise ValueError("not a thermal integer")
    reading = int(value)
    if not -(1 << 63) <= reading < (1 << 63):
        raise ValueError("thermal integer outside signed 64-bit range")
    return reading


def _zone(root, zone, read):
    """One zone: (kind, state, complete). state is "crossed", "below", "no relevant trip" or None (not comparable);
    complete is False when a present label, a listed trip point or the temperature could not be read or recognised."""
    type_refused = False
    try:
        kind = read(zone / "type")
        if not isinstance(kind, str) or re.fullmatch(r"[ -~]{1,200}", kind) is None:
            kind = zone.name
            type_refused = True
    except (FileNotFoundError, NotADirectoryError):
        kind = zone.name  # older captures can omit the optional label
    except OSError:
        kind = zone.name
        type_refused = True
    try:
        names = [p.name for p in _sys_entries(root, zone)]
    except OSError:
        return kind, None, False
    complete, indices = not type_refused, set()
    for name in names:
        match = re.fullmatch(r"trip_point_(.*)_(?:type|temp)", name, flags=re.DOTALL)
        if match is None:
            continue
        index = match.group(1)
        if THERMAL_INDEX.fullmatch(index) is None:
            complete = False
            continue
        indices.add(int(index))
    try:
        temp = _thermal_integer(read(zone / "temp"))
    except (OSError, ValueError):
        return kind, None, False
    relevant = []
    for n in sorted(indices):
        try:
            trip_kind = read(zone / f"trip_point_{n}_type")
        except OSError:
            complete = False
            continue
        if trip_kind not in KNOWN_TRIP_TYPES:
            complete = False  # an unrecognised type might be a throttling trip
            continue
        if trip_kind not in THROTTLE_TRIP_TYPES:
            continue
        try:
            trip = _thermal_integer(read(zone / f"trip_point_{n}_temp"))
        except (OSError, ValueError):
            complete = False
            continue
        if trip <= 0:
            complete = False
            continue
        relevant.append(trip)
    if any(temp >= t for t in relevant):
        return kind, "crossed", complete  # positive evidence stands even if another trip point is missing
    if not complete:
        return kind, None, False
    return kind, ("below" if relevant else "no relevant trip"), True


def _throttling(root, read):
    """Thermal zones whose temperature is at or above a passive, hot or critical trip point: an observed threshold
    crossing, not proof of throttling. Zone types and counts only; no temperature is kept. Returns (value, gaps)."""
    original_read = read

    def read(path):
        return original_read(_rooted_observation_path(root, path))

    try:
        zones = sorted(p for p in _sys_entries(root, _under(root, THERMAL_SYSFS))
                       if p.name.startswith("thermal_zone"))
    except OSError as exc:
        return None, [_why(exc)]
    if not zones:
        return None, ["no thermal zones"]
    value = {"zones_compared": 0, "zones_not_comparable": 0, "zones_without_relevant_trip": 0,
             "zones_at_or_above_trip": []}
    for zone in zones:
        if THERMAL_INDEX.fullmatch(zone.name.removeprefix("thermal_zone")) is None:
            value["zones_not_comparable"] += 1
            continue
        kind, state, complete = _zone(root, zone, read)
        if state == "crossed":
            value["zones_at_or_above_trip"].append(kind)
            value["zones_compared"] += 1
        elif state == "below":
            value["zones_compared"] += 1
        elif state == "no relevant trip":
            value["zones_without_relevant_trip"] += 1
        if not complete:
            value["zones_not_comparable"] += 1
    gaps = []
    if value["zones_not_comparable"]:
        gaps.append(f"{value['zones_not_comparable']} zone(s) with an unreadable, incomplete or unrecognised "
                    "zone name, temperature or trip point")
    if not value["zones_compared"]:
        gaps.append("no zone could be compared with a passive, hot or critical trip point")
        if not value["zones_at_or_above_trip"]:
            return None, gaps
    return value, gaps


def _list_fds(pid_dir):
    fd_dir = pid_dir / "fd"
    targets = []
    with os.scandir(fd_dir) as entries:
        for index, entry in enumerate(entries):
            if index == MAX_FD_ENTRIES:
                # A partial scan cannot establish that this process has no GPU descriptor.
                targets.append(None)
                break
            name = entry.name
            if not PROC_FD_NAME.fullmatch(name) or int(name) > MAX_FD:
                continue
            try:
                target = os.readlink(fd_dir / name)
            except OSError:
                # Losing one descriptor's observation does not discard valid peers.
                target = None
            targets.append(target)
            if _gpu_holder_target(target) is True:
                # Later descriptors cannot change this process's holder classification.
                break
    return targets


def _gpu_holder_target(target):
    """Classify a raw procfs target, returning None for an unresolved observation."""
    if target is None:
        return None
    path = target.removesuffix(" (deleted)")
    if GPU_HOLDER_NODES.fullmatch(path) is None:
        return False
    if any(part in ("", ".", "..") for part in path.split("/")[1:]):
        return False
    return True if path == target else None


def _gpu_other_users(root, own_pid, list_fds):
    """Other processes visible to this user that hold a GPU device node open. Counts only; no pid or name kept."""
    proc = _under(root, "/proc")
    pids = []
    try:
        _rooted_observation_path(root, proc)
        with os.scandir(proc) as entries:
            for entry in entries:
                name = entry.name
                if not PROC_PID_NAME.fullmatch(name) or int(name) > MAX_LINUX_PID:
                    continue
                if len(pids) == MAX_PROCESSES:
                    return None, f"more than {MAX_PROCESSES} processes"
                pids.append(proc / name)
    except OSError as exc:
        return None, _why(exc)
    holding = not_inspected = 0
    fd_directories = set()
    own_pid_name = str(own_pid)
    if Path(root) != Path("/"):
        # An alternate PID path can alias the collector even though its numeric name is different.
        try:
            fd_directories.add(_rooted_observation_path(root, proc / own_pid_name / "fd"))
        except OSError:
            pass  # no contained collector descriptor path was established
    for pid_dir in pids:
        if pid_dir.name == own_pid_name:
            continue
        try:
            # Validate the directory, not the fd link targets: their raw spelling is
            # the observation, and must never be dereferenced as an input file.
            fd_directory = _rooted_observation_path(root, pid_dir / "fd")
            if fd_directory in fd_directories:
                # One resolved descriptor directory can substantiate at most one holder.
                not_inspected += 1
                continue
            targets = list_fds(pid_dir)
        except ProcessLookupError:
            continue  # the process ended while being read
        except FileNotFoundError:
            # A missing fd directory alone does not establish that the PID went away.
            try:
                _rooted_observation_path(root, pid_dir).stat()
            except (FileNotFoundError, ProcessLookupError):
                continue
            except OSError:
                pass  # the PID observation is incomplete
            not_inspected += 1
            continue
        except OSError:
            not_inspected += 1
            continue
        holders = [_gpu_holder_target(target) for target in targets]
        if any(holders):
            holding += 1
        elif None in holders:
            not_inspected += 1
            continue  # an incomplete scan without a holder leaves a later alias eligible
        fd_directories.add(fd_directory)
    return {"holding_gpu_nodes": holding, "processes_not_inspected": not_inspected}, None


def _default_getrlimit():
    try:
        import resource
    except ImportError:
        return None
    return resource.getrlimit


def read_process_status(root):
    """Read this root's process status; an escaping alternate-root link is a refusal."""
    if Path(root) == Path("/"):
        return safe.read_small_file(_under(root, "/proc/self/status"), limit=65536)
    return safe.read_inside(root, "/proc/self/status", limit=65536)


def collect_context(runner=run, root=Path("/"), check_sudo=False, path_env=None, find_spec=importlib.util.find_spec,
                    opener=_open_read_only, connect=_connect, statvfs=os.statvfs, now=_local_now,
                    stat_path=os.stat, getrlimit=_default_getrlimit(), read_sys=_read_sys, list_fds=_list_fds,
                    own_pid=None):
    """The execution-context facts, in the inventory's fact shape."""
    root = Path(root)
    path_env = os.environ.get("PATH", DEFAULT_PATH) if path_env is None else path_env
    facts = {}
    markers, complete = container_markers(root)
    facts["container"] = _fact(bool(markers) if markers or complete else None,
                               "container markers /.dockerenv, /run/.containerenv")
    if markers:
        facts["container"]["source"] += " (present: " + ", ".join("/" + m for m in markers) + ")"

    try:
        status = read_process_status(root).decode("utf-8", "replace")
    except OSError:
        status = ""
    facts["capabilities"] = _fact(decode_capabilities(status), "/proc/self/status CapEff",
                                  "CapEff missing or unrecognised")

    if check_sudo:
        facts["admin_without_password"] = _sudo(runner, root, path_env)
    else:
        facts["admin_without_password"] = _fact(None, "sudo -n true (not run)", NOT_CHECKED_SUDO)

    python_environments, python_gaps = _python_environments(root, find_spec)
    facts["python_environments"] = _partial_fact(
        python_environments, python_gaps,
        "this Python's module search path (venv, ensurepip, pip) and the target's distribution wheels; nothing run",
        "Python environment availability not established")
    runtime = _container_runtime(root, path_env, connect, stat_path)
    gaps = [f"{name} PATH lookup incomplete" for name in RUNTIME_BINARIES if runtime[name] is None]
    if runtime["daemon_reachable"] is None:
        gaps.append("daemon reachability not established: socket metadata incomplete")
    facts["container_runtime"] = _partial_fact(runtime, gaps,
                                               "PATH lookup; daemon sockets connected to and closed, nothing sent",
                                               "runtime presence not established")
    facts["gpu_device_nodes"] = _fact(_gpu_device_nodes(root, opener, stat_path),
                                      "device nodes opened read-only and closed; no GPU work")
    try:
        clock = _clock(now)
    except (OSError, ValueError, OverflowError):
        clock = None
    facts["clock"] = _fact(clock, "system local time zone")
    shm = None
    try:
        vfs = statvfs(_rooted_observation_path(root, _under(root, "/dev/shm")))
        fragment = getattr(vfs, "f_frsize", None)
        blocks = getattr(vfs, "f_blocks", None)
        if type(fragment) is int and fragment > 0 and type(blocks) is int and blocks >= 0:
            shm = fragment * blocks
    except OSError:
        pass
    facts["shm_total_bytes"] = _fact(shm, "/dev/shm statvfs")
    facts["cameras"] = _fact(_cameras(root), "/dev/video* (names only; nothing opened)")
    facts["usb_devices"] = _fact(_usb_devices(root), "/sys/bus/usb/devices (count only)")
    limits, limit_gaps = _limits(getrlimit)
    facts["limits"] = _partial_fact(limits, limit_gaps,
                                    "getrlimit RLIMIT_NOFILE, RLIMIT_NPROC (soft; null means unlimited)",
                                    "resource limits unavailable")
    evidence = mount_evidence(root)
    facts["host_file_mounts"] = _fact(evidence, "/proc/self/mountinfo (counts only; no path but the release file)",
                                      "/proc/self/mountinfo could not be read")
    facts["telemetry"] = _telemetry(runner, root, path_env)
    facts["clocks_locked"] = _clocks_fact(root, read_sys)
    value, gaps = _throttling(root, read_sys)
    facts["throttling"] = _partial_fact(value, gaps, "thermal zone temperature against passive, hot and critical trip "
                                                     "points (compared only; no temperature kept)", "not read")
    value, reason = _gpu_other_users(root, os.getpid() if own_pid is None else own_pid, list_fds)
    facts["gpu_other_users"] = _fact(value, "open file descriptors under /proc visible to this user "
                                            "(GPU nodes only, not /dev/nvmap; counts only)", reason or "")
    return facts


def _size(n):
    for unit in ("bytes", "KiB", "MiB", "GiB", "TiB"):
        if n < 1024 or unit == "TiB":
            return f"{n:.0f} {unit}" if unit == "bytes" else f"{n:.1f} {unit}".replace(".0 ", " ")
        n /= 1024


def summary(facts):
    """Plain lines, each a mark ([ok], [x] or [!]) and everyday words. Says what would change an [x]; never does it."""
    lines = ["What this environment lets you do (read from this process, not verified about the host)"]

    def add(mark, text):
        lines.append(f"  [{mark}] {text}")

    container = facts.get("container", {}).get("value")
    if container:
        add("!", "This is a container: these facts describe it, not necessarily the device")
    elif container is None:
        add("!", "Container markers could not be fully checked")
    else:
        add("!", "No container marker found: that alone does not prove this is the host")

    sudo = facts.get("admin_without_password", {})
    if sudo.get("value") is True:
        add("ok", "Admin rights: sudo works without a password")
    elif sudo.get("value") is False:
        add("x", "Admin rights: sudo is not available without a password "
                 "(changes only if the machine's owner grants this account sudo)")
    else:
        reason = sudo.get("reason") or "not checked"
        if reason == NOT_CHECKED_SUDO:
            reason = "not checked (run with --check-sudo to check)"
        add("x", "Admin rights: " + reason)

    caps = facts.get("capabilities", {}).get("value")
    if caps is None:
        add("!", "Privileged operations: could not read this process's capabilities")
    elif not caps:
        add("x", "Privileged operations: this process has no Linux capabilities "
                 "(changes only if whoever starts this environment grants some)")
    elif set(CAPABILITIES).issubset(caps):
        add("ok", "Privileged operations: all capabilities recognised by this inventory are effective")
    else:
        shown = ", ".join(caps[:4]) + (f" and {len(caps) - 4} more" if len(caps) > 4 else "")
        add("ok", "Privileged operations: limited to " + shown)

    py = facts.get("python_environments", {}).get("value") or {}
    can_venv = py.get("venv") and py.get("ensurepip")
    if py and (py.get("pip") is None or py.get("venv") is None):
        pip_status = ("pip availability is unknown" if py.get("pip") is None else
                      "pip is available" if py.get("pip") else "pip is unavailable")
        if py.get("venv") is None:
            venv_status = "venv availability is unknown"
        elif can_venv:
            venv_status = "venv with ensurepip is available"
        elif py.get("venv") and py.get("ensurepip") is None:
            venv_status = "venv with ensurepip availability is unknown"
        else:
            venv_status = "venv with ensurepip is unavailable"
        add("ok" if can_venv or py.get("pip") else "!", f"Install Python packages: {pip_status}, {venv_status}")
    elif can_venv and py.get("pip"):
        add("ok", "Install Python packages: venv and pip are available in this Python")
    elif can_venv:
        add("ok", "Install Python packages: venv with ensurepip is available (pip only inside a new venv)")
    elif py.get("venv") and py.get("ensurepip") is None:
        pip_status = "pip is available" if py.get("pip") else "pip is unavailable"
        add("ok" if py.get("pip") else "!", f"Install Python packages: {pip_status}, "
                                            "venv with ensurepip availability is unknown")
    elif py.get("pip"):
        add("ok", "Install Python packages: pip is available, venv with ensurepip is not")
    else:
        missing = "venv without ensurepip and no pip" if py.get("venv") else "no venv or pip"
        add("x", f"Install Python packages: {missing} in this Python "
                 "(changes if this Python is given venv with ensurepip, or pip)")

    rt = facts.get("container_runtime", {}).get("value") or {}
    installed = [name for name, label in (("docker", "Docker"), ("containerd", "containerd")) if rt.get(name)]
    sockets = rt.get("sockets") or {}
    unreadable = [f"{path}: {result}" for path, result in sockets.items()
                  if result.startswith("metadata unreadable:")]
    if rt.get("daemon_reachable"):
        add("ok", "Run containers: a container daemon is reachable from this process")
    elif unreadable:
        add("!", "Run containers: daemon reachability not established (" + "; ".join(unreadable) + ")")
    elif any(name in rt and rt[name] is None for name in RUNTIME_BINARIES):
        add("!", "Run containers: runtime presence not established (PATH lookup incomplete)")
    elif installed:
        why = "no daemon socket" if all(v == "absent" for v in sockets.values()) else \
            "; ".join(f"{k}: {v}" for k, v in sockets.items() if v != "absent")
        names = " and ".join("Docker" if n == "docker" else n for n in installed)
        verb = "are" if len(installed) > 1 else "is"
        add("x", f"Run containers: {names} {verb} installed but no daemon is reachable ({why}; "
                 "changes only if a running daemon's socket is made available to this process)")
    else:
        add("x", "Run containers: no Docker or containerd found "
                 "(changes only if whoever runs this environment provides a container runtime)")

    nodes = facts.get("gpu_device_nodes", {}).get("value") or {}
    openable = [p for p, v in nodes.items() if v == "openable"]
    present = [p for p, v in nodes.items() if v != "absent"]
    if openable and len(openable) == len(present) and "/dev/nvhost-ctrl-gpu" in openable:
        add("ok", "GPU device node access: reported character devices are openable; GPU execution not checked")
    elif present:
        blocked = [f"{p} {v}" for p, v in nodes.items() if v not in ("absent", "openable")]
        detail = "; ".join(blocked) if blocked else "the Jetson GPU node /dev/nvhost-ctrl-gpu is absent"
        add("!", f"GPU device node access: not established for all expected nodes ({detail})")
    else:
        add("x", "GPU device node access: no GPU device nodes visible "
                 "(changes only if the device nodes are passed into this environment)")

    if facts.get("opencv_cuda_build", {}).get("value") is False:
        add("!", "This OpenCV build lacks CUDA support. OpenCV CUDA operations require a CUDA-enabled OpenCV build.")
    clock = facts.get("clock", {}).get("value")
    if clock is None:
        add("!", "Clock: time zone could not be read")
    elif clock["utc_offset"] == "UTC+00:00":
        add("ok", "Clock: local time is UTC")
    else:
        zone = f" ({clock['time_zone']})" if clock.get("time_zone") else ""
        add("!", f"Clock: local time is {clock['utc_offset']}{zone}, not UTC; compare timestamps with care")

    shm = facts.get("shm_total_bytes", {}).get("value")
    if shm is None:
        add("!", "Shared memory: /dev/shm could not be read")
    elif shm < SMALL_SHM_BYTES:
        add("!", f"Shared memory: /dev/shm is {_size(shm)}, small enough to break some data loaders "
                 "(changes only if the environment is started with more shared memory)")
    else:
        add("ok", f"Shared memory: /dev/shm is {_size(shm)}")

    cameras = facts.get("cameras", {}).get("value")
    if cameras is None:
        add("!", "Cameras: /dev could not be listed")
    elif cameras:
        add("ok", f"Cameras: {len(cameras)} video device{'s' if len(cameras) > 1 else ''} visible "
                  f"({', '.join(cameras[:4])}); not opened")
    else:
        add("x", "Cameras: no /dev/video devices visible (changes only if cameras are passed into this environment)")

    telemetry = facts.get("telemetry", {})
    if telemetry.get("value") is True:
        add("ok", "Read board telemetry: tegrastats readable (no values kept)")
    elif telemetry.get("value") is False:
        add("x", f"Read board telemetry: tegrastats is present but not readable here ({telemetry.get('reason')}; "
                 "changes only if this environment is given access to the board's sensors)")
    else:
        add("!", "Read board telemetry: " + (telemetry.get("reason") or "not established"))

    clocks = facts.get("clocks_locked", {})
    domains = clocks.get("value") or {}
    unlocked = [k.upper() for k, v in domains.items() if v is False]
    unsure = [f"{k.upper()} {v}" for k, v in domains.items() if not isinstance(v, bool)]
    if clocks.get("value") is None:
        add("!", "Clocks: lock state not established (" + (clocks.get("reason") or "not read") + ")")
    elif unlocked:
        add("!", f"Clocks: {' and '.join(unlocked)} not locked, so timings taken now vary with frequency scaling "
                 "(changes if someone with admin rights runs jetson_clocks)")
    elif unsure:
        add("!", "Clocks: " + " and ".join(k.upper() for k, v in domains.items() if v is True)
                 + " locked; not established for " + "; ".join(unsure))
    else:
        add("ok", "Clocks: " + " and ".join(k.upper() for k in domains) + " locked at their maximum")

    thermal = facts.get("throttling", {})
    zones = thermal.get("value")
    if zones is None:
        add("!", "Thermal trip points: not established (" + (thermal.get("reason") or "not read") + ")")
    elif zones["zones_at_or_above_trip"]:
        add("!", "Thermal trip points: " + ", ".join(zones["zones_at_or_above_trip"][:4])
                 + " at or above a passive, hot or critical trip point; the board may be throttling, so timings "
                   "taken now are not representative")
    elif zones["zones_not_comparable"]:
        add("!", f"Thermal trip points: none crossed in {zones['zones_compared']} zone"
                 f"{'s' if zones['zones_compared'] != 1 else ''} compared, but {zones['zones_not_comparable']} could "
                 "not be compared (a temperature or trip point unreadable or incomplete)")
    else:
        add("ok", f"Thermal trip points: none crossed ({zones['zones_compared']} zone"
                  f"{'s' if zones['zones_compared'] != 1 else ''} compared); other throttling causes not checked")

    users = facts.get("gpu_other_users", {})
    seen = users.get("value")
    if seen is None:
        add("!", "Other GPU users: not established (" + (users.get("reason") or "not read") + ")")
    else:
        m = seen["processes_not_inspected"]
        hidden = f"; {m} process{'es' if m > 1 else ''} could not be inspected" if m else ""
        if seen["holding_gpu_nodes"]:
            n = seen["holding_gpu_nodes"]
            add("!", f"Other GPU users: {n} other visible process{'es' if n > 1 else ''} "
                     f"hold{'' if n > 1 else 's'} the GPU open{hidden}")
        else:
            add("ok" if not hidden else "!", f"Other GPU users: none visible to this process{hidden}; "
                                             "this does not establish exclusive access")

    if "network" in facts:
        for host, outcome in facts["network"]["value"].items():
            code = outcome.get("http_status")
            add("ok" if code is not None else "!",
                f"HTTPS HEAD {host}: " + (f"HTTP {code} (response only)" if code is not None else outcome["reason"]))
    lines.append("  Not visible from here: the host's identity, whether access is exclusive, "
                 "and what the provider keeps.")
    return lines
