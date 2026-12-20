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
from .observe import mount_evidence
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
CONTAINER_MARKERS = (".dockerenv", "run/.containerenv")
GPU_DEVICE_NODES = ("/dev/nvhost-ctrl-gpu", "/dev/nvidia0", "/dev/nvidiactl", "/dev/nvmap")
RUNTIME_BINARIES = ("docker", "dockerd", "containerd")
RUNTIME_SOCKETS = ("/var/run/docker.sock", "/run/containerd/containerd.sock")
DEFAULT_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
SUDO_TIMEOUT = 5
SMALL_SHM_BYTES = 512 * 1024 * 1024
NOT_CHECKED_SUDO = "not checked (use --check-sudo)"
# One tegrastats sample (#114): a one second interval, stopped (killed and reaped by the runner) after this bound.
TELEMETRY_INTERVAL_MS = 1000
TELEMETRY_SECONDS = 3
TELEMETRY_LOCATIONS = ("/usr/bin/tegrastats",)
# Recognise RAM and a complete CPU field without keeping the values. NVIDIA uses per-core
# frequencies in newer output and a single frequency after the group in older output.
_TEGRASTATS_PER_CORE = r"(?:[0-9]+%@[0-9]+|off)"
_TEGRASTATS_SHARED = r"(?:[0-9]+%|off)"
TEGRASTATS_LINE = re.compile(
    r"\bRAM [0-9]+/[0-9]+MB\b.*\bCPU (?:"
    rf"\[[ \t]*{_TEGRASTATS_PER_CORE}(?:[ \t]*,[ \t]*{_TEGRASTATS_PER_CORE})*[ \t]*\]"
    rf"|\[[ \t]*{_TEGRASTATS_SHARED}(?:[ \t]*,[ \t]*{_TEGRASTATS_SHARED})*[ \t]*\]@[0-9]+"
    r")(?=\s|$)"
)


def _fact(value, source, reason="unavailable or unreadable"):
    return {"value": value, "source": source,
            "status": "observed" if value is not None else "unknown",
            "reason": None if value is not None else reason}


def _under(root, path):
    return Path(root) / path.lstrip("/")


def _find_binary(root, name, path_env):
    for directory in (path_env or DEFAULT_PATH).split(os.pathsep):
        if not directory.startswith("/"):
            continue
        candidate = _under(root, directory) / name
        try:
            if candidate.is_file() and os.access(candidate, os.X_OK):
                return "/" + str(Path(directory.lstrip("/")) / name)
        except OSError:
            continue
    return None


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


def _python_environments(root, find_spec):
    def present(name):
        try:
            return find_spec(name) is not None
        except (ImportError, ValueError):
            return False

    venv, pip = present("venv"), present("pip")
    ensurepip = False
    if present("ensurepip"):
        # Debian and Ubuntu ship the module but remove the wheels it installs from, unless python3-venv is present.
        try:
            spec = find_spec("ensurepip")
            origin = Path(spec.origin).parent if spec and spec.origin else None
        except (ImportError, ValueError):
            origin = None
        wheels = []
        for directory in ([origin / "_bundled"] if origin else []) + [_under(root, "/usr/share/python-wheels")]:
            try:
                wheels += [p for p in directory.iterdir() if p.name.startswith("pip-") and p.suffix == ".whl"]
            except OSError:
                pass
        ensurepip = bool(wheels)
    return {"venv": venv, "ensurepip": ensurepip, "pip": pip}


def _stat_observation(path, stat_path):
    try:
        return stat_path(path), None
    except (FileNotFoundError, NotADirectoryError):
        return None, "absent"
    except PermissionError:
        return None, "metadata unreadable: permission denied"
    except OSError as exc:
        return None, "metadata unreadable: " + safe.as_str(exc.strerror or type(exc).__name__)


def _container_runtime(root, path_env, connect, stat_path):
    value = {name: _find_binary(root, name, path_env) is not None for name in RUNTIME_BINARIES}
    sockets = {}
    for path in RUNTIME_SOCKETS:
        target = _under(root, path)
        meta, reason = _stat_observation(target, stat_path)
        if reason is not None:
            sockets[path] = reason
            continue
        if not stat.S_ISSOCK(meta.st_mode):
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
    value["daemon_reachable"] = "reachable" in sockets.values()
    return value


def _gpu_device_nodes(root, opener, stat_path):
    nodes = {}
    for path in GPU_DEVICE_NODES:
        target = _under(root, path)
        meta, reason = _stat_observation(target, stat_path)
        if reason is not None:
            nodes[path] = reason
            continue
        if not stat.S_ISCHR(meta.st_mode):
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
    if _find_binary(root, "sudo", path_env) is None:
        return _fact(False, "sudo -n true (not run: no sudo on PATH)")
    result = runner(["sudo", "-n", "true"], timeout=SUDO_TIMEOUT)
    if result.timed_out:
        return _fact(None, "sudo -n true", f"sudo did not answer within {SUDO_TIMEOUT} seconds")
    if getattr(result, "not_found", False):
        return _fact(False, "sudo -n true (sudo not found)")
    return _fact(result.returncode == 0, "sudo -n true")


def _tegrastats_binary(root, path_env):
    found = _find_binary(root, "tegrastats", path_env)
    if found:
        return found
    for location in TELEMETRY_LOCATIONS:
        candidate = _under(root, location)
        try:
            if candidate.is_file() and os.access(candidate, os.X_OK):
                return location
        except OSError:
            continue
    return None


def _telemetry(runner, root, path_env):
    """Whether one bounded tegrastats sample yields a record. Only readability is kept: the sample is discarded."""
    binary = _tegrastats_binary(root, path_env)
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
        result = runner([binary, "--interval", str(TELEMETRY_INTERVAL_MS), "--logfile", logfile],
                        timeout=TELEMETRY_SECONDS)
        try:
            logged = safe.read_small_file(Path(logfile), limit=65536).decode("utf-8", "replace")
        except OSError:
            logged = None
    if getattr(result, "not_found", False):
        return _fact(None, source, "tegrastats could not be started")
    text = (logged or "") + "\n" + (result.stdout or "")
    if any(TEGRASTATS_LINE.search(line) for line in text.splitlines()):
        return _fact(True, source)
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
        return sorted("/dev/" + p.name for p in _under(root, "/dev").iterdir()
                      if re.fullmatch(r"video[0-9]{1,3}", p.name))
    except OSError:
        return None


def _usb_devices(root):
    """How many USB devices sysfs lists (entries with a vendor id). Counts only; no ids or names are kept."""
    try:
        return sum(1 for p in _under(root, "/sys/bus/usb/devices").iterdir() if (p / "idVendor").exists())
    except OSError:
        return None


def _limits(getrlimit):
    if getrlimit is None:
        return None
    import resource
    out = {}
    for key, name in (("open_files", "RLIMIT_NOFILE"), ("processes", "RLIMIT_NPROC")):
        number = getattr(resource, name, None)
        if number is None:
            out[key] = None
            continue
        soft, _hard = getrlimit(number)
        out[key] = None if soft == resource.RLIM_INFINITY else soft
    return out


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

    Both must be positive whole numbers with the minimum no higher than the maximum; anything else is not an observed
    frequency pair and raises ValueError.
    """
    a, b = read(low), read(high)
    if not (a.isdigit() and b.isdigit()) or int(a) <= 0 or int(b) <= 0 or int(a) > int(b):
        raise ValueError("not a valid frequency pair")
    return int(a) == int(b)


def _clocks_locked(root, read):
    """Per domain: True (locked), False (not locked) or a reason it is not established."""
    out = {}
    try:
        cpus = sorted(p for p in _under(root, CPU_SYSFS).iterdir() if re.fullmatch(r"cpu[0-9]{1,4}", p.name))
    except OSError as exc:
        cpus, out["cpu"] = [], _why(exc)
    states = []
    for cpu in cpus:
        freq = cpu / "cpufreq"
        if not freq.exists():
            continue  # an offline core has no cpufreq directory
        try:
            states.append(_min_equals_max(read, freq / "scaling_min_freq", freq / "scaling_max_freq"))
        except (OSError, ValueError) as exc:
            out["cpu"] = _why(exc) if isinstance(exc, OSError) else "invalid frequency pair"
            break
    if "cpu" not in out:
        out["cpu"] = all(states) if states else "no cpufreq directories"
    try:
        gpus = sorted(p for p in _under(root, DEVFREQ_SYSFS).iterdir() if GPU_DEVFREQ.fullmatch(p.name))
    except OSError as exc:
        gpus, out["gpu"] = [], _why(exc)
    if "gpu" not in out:
        try:
            out["gpu"] = all(_min_equals_max(read, g / "min_freq", g / "max_freq") for g in gpus) if gpus \
                else "no GPU devfreq entry"
        except OSError as exc:
            out["gpu"] = _why(exc)
        except ValueError:
            out["gpu"] = "invalid frequency pair"
    try:
        flag = read(_under(root, EMC_LOCK))
        out["emc"] = {"1": True, "0": False}.get(flag, "unrecognised lock flag")
    except OSError as exc:
        out["emc"] = _why(exc)
    return out


def _clocks_fact(root, read):
    domains = _clocks_locked(root, read)
    known = [v for v in domains.values() if isinstance(v, bool)]
    fact = _fact(domains if known else None,
                 "cpufreq and GPU devfreq minimum against maximum, and the EMC rate lock in debugfs "
                 "(compared only; no frequency kept)",
                 "; ".join(f"{k}: {v}" for k, v in domains.items()))
    return fact


def _zone_trips(zone, read):
    """The zone's passive, hot and critical trip temperatures, or None when any trip point is incomplete or unreadable.

    Every trip point the directory lists must have both a readable type and a readable, positive temperature; a missing
    or denied file makes the zone not comparable rather than cool.
    """
    indices = set()
    for p in zone.iterdir():
        match = re.fullmatch(r"trip_point_([0-9]{1,3})_(type|temp)", p.name)
        if match:
            indices.add(int(match.group(1)))
    trips = []
    for n in sorted(indices):
        kind = read(zone / f"trip_point_{n}_type")
        if kind in THROTTLE_TRIP_TYPES:
            temp = int(read(zone / f"trip_point_{n}_temp"))
            if temp <= 0:
                raise ValueError("not a trip temperature")
            trips.append(temp)
    return trips


def _throttling(root, read):
    """Thermal zones whose temperature is at or above a passive, hot or critical trip point: an observed threshold
    exceedance, not proof of throttling. Zone types and counts only; no temperature is kept."""
    try:
        zones = sorted(p for p in _under(root, THERMAL_SYSFS).iterdir() if re.fullmatch(r"thermal_zone[0-9]{1,3}", p.name))
    except OSError as exc:
        return None, _why(exc)
    compared, at_trip, not_comparable, no_relevant_trip = 0, [], 0, 0
    for zone in zones:
        try:
            kind = safe.as_str(read(zone / "type")) or zone.name
        except OSError:
            kind = zone.name
        try:
            temp = int(read(zone / "temp"))
        except (OSError, ValueError):
            not_comparable += 1
            continue
        # Positive evidence is kept even if another trip point of the zone cannot be read.
        try:
            trips = _zone_trips(zone, read)
        except (OSError, ValueError):
            trips = None
        if trips is None:
            partial = []
            for p in zone.iterdir():
                match = re.fullmatch(r"trip_point_([0-9]{1,3})_type", p.name)
                try:
                    if match and read(p) in THROTTLE_TRIP_TYPES:
                        partial.append(int(read(zone / f"trip_point_{match.group(1)}_temp")))
                except (OSError, ValueError):
                    continue
            if any(0 < t <= temp for t in partial):
                at_trip.append(kind)
            else:
                not_comparable += 1
            continue
        if not trips:
            no_relevant_trip += 1
            continue
        compared += 1
        if any(temp >= t for t in trips):
            at_trip.append(kind)
    if not zones:
        return None, "no thermal zones"
    if not compared and not at_trip:
        return None, (f"no zone could be compared with a passive, hot or critical trip point "
                      f"({not_comparable} not comparable, {no_relevant_trip} without such a trip point)")
    return {"zones_compared": compared, "zones_not_comparable": not_comparable,
            "zones_without_relevant_trip": no_relevant_trip, "zones_at_or_above_trip": at_trip}, None


def _list_fds(pid_dir):
    fd_dir = pid_dir / "fd"
    return [os.readlink(fd_dir / name) for name in os.listdir(fd_dir)]


def _gpu_other_users(root, own_pid, list_fds):
    """Other processes visible to this user that hold a GPU device node open. Counts only; no pid or name kept."""
    try:
        pids = [p for p in _under(root, "/proc").iterdir() if p.name.isdigit()]
    except OSError as exc:
        return None, _why(exc)
    if len(pids) > MAX_PROCESSES:
        return None, f"more than {MAX_PROCESSES} processes"
    holding = not_inspected = 0
    for pid_dir in pids:
        if pid_dir.name == str(own_pid):
            continue
        try:
            targets = list_fds(pid_dir)
        except (FileNotFoundError, ProcessLookupError):
            continue  # the process ended while being read
        except OSError:
            not_inspected += 1
            continue
        if any(GPU_HOLDER_NODES.fullmatch(t) for t in targets):
            holding += 1
    return {"holding_gpu_nodes": holding, "processes_not_inspected": not_inspected}, None


def _default_getrlimit():
    try:
        import resource
    except ImportError:
        return None
    return resource.getrlimit


def container_markers(root):
    """Return positively observed markers and whether every lookup was conclusive."""
    found = []
    complete = True
    for marker in CONTAINER_MARKERS:
        try:
            _under(root, marker).stat()
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError:
            complete = False
        else:
            found.append(marker)
    return found, complete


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
        status = safe.read_small_file(_under(root, "/proc/self/status"), limit=65536).decode("utf-8", "replace")
    except OSError:
        status = ""
    facts["capabilities"] = _fact(decode_capabilities(status), "/proc/self/status CapEff",
                                  "CapEff missing or unrecognised")

    if check_sudo:
        facts["admin_without_password"] = _sudo(runner, root, path_env)
    else:
        facts["admin_without_password"] = _fact(None, "sudo -n true (not run)", NOT_CHECKED_SUDO)

    facts["python_environments"] = _fact(_python_environments(root, find_spec),
                                         "this Python's module search path (venv, ensurepip, pip); nothing run")
    facts["container_runtime"] = _fact(_container_runtime(root, path_env, connect, stat_path),
                                       "PATH lookup; daemon sockets connected to and closed, nothing sent")
    facts["gpu_device_nodes"] = _fact(_gpu_device_nodes(root, opener, stat_path),
                                      "device nodes opened read-only and closed; no GPU work")
    try:
        clock = _clock(now)
    except (OSError, ValueError, OverflowError):
        clock = None
    facts["clock"] = _fact(clock, "system local time zone")
    try:
        vfs = statvfs(_under(root, "/dev/shm"))
        shm = vfs.f_frsize * vfs.f_blocks
    except OSError:
        shm = None
    facts["shm_total_bytes"] = _fact(shm, "/dev/shm statvfs")
    facts["cameras"] = _fact(_cameras(root), "/dev/video* (names only; nothing opened)")
    facts["usb_devices"] = _fact(_usb_devices(root), "/sys/bus/usb/devices (count only)")
    try:
        limits = _limits(getrlimit)
    except (OSError, ValueError):
        limits = None
    facts["limits"] = _fact(limits, "getrlimit RLIMIT_NOFILE, RLIMIT_NPROC (soft; null means unlimited)")
    evidence = mount_evidence(root)
    facts["host_file_mounts"] = _fact(evidence, "/proc/self/mountinfo (counts only; no path but the release file)",
                                      "/proc/self/mountinfo could not be read")
    facts["telemetry"] = _telemetry(runner, root, path_env)
    facts["clocks_locked"] = _clocks_fact(root, read_sys)
    value, reason = _throttling(root, read_sys)
    facts["throttling"] = _fact(value, "thermal zone temperature against passive, hot and critical trip points "
                                       "(compared only; no temperature kept)", reason or "")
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
    if can_venv and py.get("pip"):
        add("ok", "Install Python packages: venv and pip are available in this Python")
    elif can_venv:
        add("ok", "Install Python packages: venv with ensurepip is available (pip only inside a new venv)")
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
