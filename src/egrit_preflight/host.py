"""Host and Docker environment detection. Read-only: nothing here changes the machine."""

import json
import os
import platform
import re
from pathlib import Path

from . import safe

BINFMT_AARCH64 = Path("/proc/sys/fs/binfmt_misc/qemu-aarch64")
MAX_BINFMT_BYTES = 16 * 1024

QEMU_MANUAL_SETUP = (
    "Register QEMU for arm64 yourself, once, as an administrator (Egrit-Preflight never does this for you):\n"
    "  docker run --privileged --rm tonistiigi/binfmt --install arm64\n"
    "or install your distribution's qemu-user-static and binfmt packages. "
    "Review https://github.com/tonistiigi/binfmt before running a privileged container."
)


def normalise_arch(machine):
    m = (machine or "").lower()
    if m in ("x86_64", "amd64"):
        return "x86_64"
    if m in ("aarch64", "arm64"):
        return "arm64"
    return m or "unknown"


JETSON_RELEASE = Path("/etc/nv_tegra_release")


def jetson_release_readable(path=None):
    """True when a Jetson Linux release file can be read here: then no message may send the user to "a physical
    Jetson" (#135). A readable file says a Jetson's files are visible to this process, not that this is its host."""
    try:
        with open(path or JETSON_RELEASE, "rb") as stream:
            return bool(stream.read(1))
    except OSError:
        return False


DOCKER_SOCKET = Path("/var/run/docker.sock")


def no_daemon_socket(environ=None):
    """True when no Docker daemon could be reached at all: no default socket and no DOCKER_HOST. An environment
    limit, as distinct from a daemon that is configured and does not answer."""
    environ = os.environ if environ is None else environ
    return not environ.get("DOCKER_HOST") and not DOCKER_SOCKET.exists()


def detect_host(system=None, machine=None):
    return {
        "os": (system or platform.system()).lower(),
        "architecture": normalise_arch(machine or platform.machine()),
        "python": platform.python_version(),
    }


def binfmt_status(path=BINFMT_AARCH64):
    """The handler's state, or None when it could not be established."""
    try:
        text = safe.read_small_file(path, limit=MAX_BINFMT_BYTES).decode("utf-8")
    except (FileNotFoundError, NotADirectoryError):
        return "absent"
    except (OSError, UnicodeError):
        return None
    # A kernel handler receipt is complete LF-delimited text. Do not treat
    # control characters as line breaks, or accept a second state as metadata.
    if not text.endswith("\n") or re.search(r"[\x00-\x09\x0b-\x1f\x7f-\x9f]", text):
        return None
    states = ("enabled", "disabled")
    lines = text.split("\n")
    first = lines[0]
    if first not in states or any(line in states for line in lines[1:]):
        return None
    return first


def execution_mode(host, daemon_arch, binfmt):
    """How linux/arm64 containers would run here. daemon_arch is Docker's own report, or None if unknown."""
    os_, arch = host["os"], host["architecture"]
    if daemon_arch == "arm64" and os_ == "linux":
        return "linux-arm64-native"
    if os_ == "darwin":
        if arch == "arm64" or daemon_arch == "arm64":
            return "macos-apple-silicon-vm"
        return "macos-intel-docker-desktop-emulation"
    if os_ == "linux" and arch == "x86_64":
        return "linux-x86_64-qemu"
    if os_ == "linux" and arch == "arm64" and daemon_arch is None:
        # No daemon answered, but the host itself is arm64 Linux, such as a Jetson (#120).
        return "linux-arm64-native"
    return "unsupported-host"


def parse_docker_info(text):
    def unique_fields(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate Docker metadata field")
            result[key] = value
        return result

    try:
        # Docker's JSON metadata has unique object keys. Do not turn contradictory
        # observations into a valid identity by accepting the last duplicate.
        info = json.loads(text, object_pairs_hook=unique_fields)
    except (ValueError, TypeError, RecursionError):
        return None
    if not isinstance(info, dict):
        return None
    for key in ("ServerVersion", "Architecture"):
        value = info.get(key)
        if not isinstance(value, str) or not value.strip() or not value.isprintable():
            return None
    # Older responses may omit OS fields. A present field is still a typed observation.
    for key in ("OSType", "OperatingSystem"):
        if key in info and (not isinstance(info[key], str) or not info[key].strip() or not info[key].isprintable()):
            return None
    return info


def first_line(text):
    for line in (text or "").splitlines():
        if line.strip():
            return line.strip()
    return ""
