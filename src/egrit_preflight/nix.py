"""Read-only Nix and NixOS capability discovery (#197).

Discovers Nix installation separately from NixOS, host/container scope,
architecture, Nix version, active system generation/store path where observable,
and optional supplied flake.lock digest. Never evaluates untrusted flakes,
never fetches from the network, and never writes or runs privileged commands.
"""

import hashlib
import inspect
import json
import os
import platform
import re
import stat
from pathlib import Path

from . import safe
from .context import container_markers
from .runner import run

NIX_TIMEOUT = 5
CONTAINER_CGROUP_PATH = re.compile(
    r"/(?:(?:docker|containerd|podman|lxc|kubepods)/[^/]+"
    r"|(?:docker|cri-containerd|crio|libpod)-[0-9a-f]+\.scope"
    r"|kubepods\.slice|lxc\.payload\.[^/]+)(?:/|$)"
)
NIX_VERSION_RE = re.compile(r"^nix \(Nix\) ([0-9]+(?:\.[0-9]+)+(?:[a-zA-Z0-9._-]*)?)$")
FLAKE_LOCK_MAX_BYTES = 1024 * 1024  # 1 MiB bounded read

NIX_SEARCH_PATHS = (
    "/run/current-system/sw/bin/nix",
    "/nix/var/nix/profiles/default/bin/nix",
    "/usr/local/bin/nix",
    "/usr/bin/nix",
)


def _under(root, path):
    return Path(root) / path.lstrip("/")


def _read_text(root, path, limit=65536):
    target = _under(root, path)
    try:
        return safe.read_small_file(target, limit=limit).decode("utf-8", errors="replace"), None
    except PermissionError:
        return None, "denied"
    except FileNotFoundError:
        return None, "missing"
    except OSError:
        return None, "error"


def _detect_scope(root):
    """Determine host/container scope without inferring more than observable."""
    found, _ = container_markers(root)
    markers = ["/" + marker for marker in found]
    cgroup_text, _ = _read_text(root, "/proc/1/cgroup")
    cgroup_container = False
    if cgroup_text:
        for line in cgroup_text.splitlines():
            # Only membership paths corroborate the marker. Controller names
            # and host services such as docker.service can also name a runtime.
            fields = line.split(":", 2)
            if (len(fields) == 3 and fields[0].isdecimal() and fields[2].startswith("/")
                    and CONTAINER_CGROUP_PATH.search(fields[2])):
                cgroup_container = True
                break
    if markers and cgroup_container:
        return {"scope": "container", "state": "observed", "markers": markers}
    if markers or cgroup_container:
        return {"scope": "ambiguous", "state": "ambiguous", "markers": markers}
    # An unmarked cgroup namespace can expose the same root line as the host.
    return {"scope": "unestablished", "state": "unknown", "markers": []}


def _find_nix_binary(root, path_env=None):
    """Locate nix binary under root without executing anything."""
    search_dirs = [d for d in (path_env or "").split(os.pathsep) if d.startswith("/")]
    candidates = list(NIX_SEARCH_PATHS) + [str(Path(d) / "nix") for d in search_dirs if ".." not in Path(d).parts]
    seen = set()
    state = "missing"
    for candidate in candidates:
        if candidate in seen:
            continue
        seen.add(candidate)
        target = _under(root, candidate)
        try:
            if stat.S_ISREG(target.stat().st_mode):
                if os.access(target, os.X_OK):
                    return candidate, "observed"
                state = "denied"
        except (FileNotFoundError, NotADirectoryError):
            continue
        except PermissionError:
            state = "denied"
        except OSError:
            if state != "denied":
                state = "error"
    return None, state


def _query_nix_version(runner, nix_bin):
    """Run bounded `nix --offline --version` and parse version."""
    argv = [nix_bin, "--offline", "--version"]
    env = {"PATH": "/usr/bin:/bin", "LC_ALL": "C", "HOME": "/var/empty",
           "NIX_USER_CONF_FILES": "/dev/null", "NIX_CONF_DIR": "/var/empty"}
    # Older injected runners only accept argv and timeout. Keep their discovery passive.
    try:
        inspect.signature(runner).bind(argv, timeout=NIX_TIMEOUT, env=env)
    except (TypeError, ValueError):
        return None, "unknown", "runner cannot isolate the version query environment"
    try:
        result = runner(argv, timeout=NIX_TIMEOUT, env=env)
    except PermissionError:
        return None, "denied", "permission denied running nix"
    except FileNotFoundError:
        return None, "missing", "nix binary not found"
    except OSError:
        return None, "error", "could not run nix version query"

    if result.timed_out:
        return None, "timeout", "nix --version timed out"
    if result.returncode != 0:
        stderr = (result.stderr or "").strip()
        if "permission denied" in stderr.lower():
            return None, "denied", "permission denied running nix"
        return None, "error", f"exit code {result.returncode}"
    if result.truncated:
        return None, "error", "nix --version output truncated"

    match = NIX_VERSION_RE.fullmatch((result.stdout or "").strip())
    if not match:
        return None, "error", "malformed nix --version output"
    return match.group(1), "observed", None


def read_os_release(root):
    """Read the local release file, falling back to the vendor file only when missing."""
    release_path = "/etc/os-release"
    os_release, os_err = _read_text(root, release_path)
    if os_err == "missing":
        release_path = "/usr/lib/os-release"
        os_release, os_err = _read_text(root, release_path)
    return os_release, os_err, release_path


def _detect_nixos(root):
    """Detect NixOS separately from Nix installation."""
    os_release, os_err, release_path = read_os_release(root)
    identifiers = [line[3:].strip() for line in (os_release or "").splitlines() if line.startswith("ID=")]
    nixos_id = None
    if len(identifiers) == 1:
        identifier = identifiers[0]
        if len(identifier) >= 2 and identifier[0] in ("'", '"') and identifier[-1] == identifier[0]:
            identifier = identifier[1:-1]
        if re.fullmatch(r"[a-z0-9._-]+", identifier):
            nixos_id = identifier == "nixos"

    etc_nixos_exists = None
    etc_nixos_err = None
    try:
        _under(root, "/etc/NIXOS").stat()
        etc_nixos_exists = True
    except (FileNotFoundError, NotADirectoryError):
        etc_nixos_exists = False
    except PermissionError:
        etc_nixos_err = "denied"
    except OSError:
        etc_nixos_err = "error"

    current_system_path = None
    referenced_generation = None
    current_system_state = "missing"
    current_sys_path = _under(root, "/run/current-system")
    try:
        mode = current_sys_path.lstat().st_mode
        if stat.S_ISLNK(mode):
            # The target may contain a hostname or a private mount path.
            target = os.readlink(current_sys_path)
            generation = re.fullmatch(r"/nix/var/nix/profiles/system-([1-9][0-9]{0,9})-link", target)
            if generation:
                referenced_generation = int(generation.group(1))
        if stat.S_ISLNK(mode) or stat.S_ISDIR(mode):
            current_system_path = "/run/current-system"
            current_system_state = "observed"
        else:
            current_system_state = "ambiguous"
    except FileNotFoundError:
        pass
    except PermissionError:
        current_system_state = "denied"
    except OSError:
        current_system_state = "error"

    is_nixos = None
    if os_err == "denied" or etc_nixos_err == "denied" or current_system_state == "denied":
        state = "denied"
    elif etc_nixos_err == "error":
        state = "error"
    elif len(identifiers) > 1 or (nixos_id is False and etc_nixos_exists):
        state = "ambiguous"
    elif nixos_id is not None:
        is_nixos = nixos_id
        state = "observed" if is_nixos else "missing"
    else:
        state = "unknown"

    return {
        "detected": is_nixos,
        "state": state,
        "os_release_nixos": nixos_id,
        "etc_nixos_marker": etc_nixos_exists,
        "active_system_path": current_system_path,
        "referenced_system_generation": referenced_generation,
        "active_system_state": current_system_state,
    }, release_path


def _unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("duplicate JSON field")
    return fields


def _reject_constant(_):
    raise ValueError("non-standard JSON constant")


def inspect_flake_lock(flake_lock_path):
    """API-only inspection of supplied bytes and header metadata; never resolve the dependency graph."""
    if flake_lock_path is None:
        return None
    path = Path(flake_lock_path)
    try:
        raw = safe.read_small_file(path, limit=FLAKE_LOCK_MAX_BYTES)
    except FileNotFoundError:
        return {"state": "missing", "sha256": None, "reason": "flake.lock not found"}
    except PermissionError:
        return {"state": "denied", "sha256": None, "reason": "permission denied"}
    except OSError:
        return {"state": "error", "sha256": None, "reason": "cannot read bounded regular file"}

    digest = hashlib.sha256(raw).hexdigest()
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_fields, parse_constant=_reject_constant)
    except (ValueError, RecursionError):
        return {"state": "error", "scope": "digest-only", "sha256": digest, "reason": "malformed flake.lock JSON"}

    nodes = data.get("nodes") if isinstance(data, dict) else None
    if (not isinstance(nodes, dict) or not isinstance(data.get("root"), str)
            or data["root"] not in nodes or type(data.get("version")) is not int or data["version"] < 1
            or not all(name and isinstance(node, dict) for name, node in nodes.items())):
        return {"state": "error", "scope": "digest-only", "sha256": digest, "reason": "malformed flake.lock header"}

    return {
        "state": "observed",
        "scope": "digest-and-header",
        "sha256": digest,
        "version": data.get("version"),
        "node_count": len(data["nodes"]),
        "reason": None,
    }


def collect_nix_capability(runner=run, root=Path("/"), path_env=None, flake_lock_path=None):
    """Collect bounded, read-only Nix and NixOS capability evidence."""
    root = Path(root)
    nix_bin, bin_state = _find_nix_binary(root, path_env=path_env)

    store_state = "missing"
    try:
        if stat.S_ISDIR(_under(root, "/nix/store").stat().st_mode):
            store_state = "observed"
    except (FileNotFoundError, NotADirectoryError):
        pass
    except PermissionError:
        store_state = "denied"
    except OSError:
        store_state = "error"

    version = None
    version_state = bin_state
    version_reason = None
    live_root = root == Path("/")
    nixos, release_path = _detect_nixos(root)
    sources = [release_path, "/run/current-system"]
    if nix_bin and bin_state == "observed":
        if live_root and nix_bin in NIX_SEARCH_PATHS:
            version, version_state, version_reason = _query_nix_version(runner, nix_bin)
            if version_state != "unknown":
                sources.insert(0, "nix --offline --version")
        else:
            version_state = "unknown"
            version_reason = ("version query skipped for alternate root" if not live_root
                              else "version query skipped for a non-system binary")
    elif bin_state == "missing":
        version_reason = "nix binary not found"
    elif bin_state == "denied":
        version_reason = "permission denied accessing nix binary"
    elif bin_state == "error":
        version_reason = "could not inspect nix binary locations"

    scope = _detect_scope(root)
    flake_lock = inspect_flake_lock(flake_lock_path)

    nix_installed = None
    if bin_state == "observed":
        nix_installed = True
    elif bin_state == "missing" and store_state == "missing":
        nix_installed = False
    if bin_state == "denied" or store_state == "denied" or version_state == "denied":
        overall_status = "unknown"
        overall_state = "denied"
    elif version_state == "timeout":
        overall_status = "unknown"
        overall_state = "timeout"
    elif bin_state == "error" or store_state == "error":
        overall_status = "unknown"
        overall_state = "error"
    elif nix_installed or nixos["detected"]:
        overall_status = "observed"
        overall_state = "observed"
    elif nix_installed is None or nixos["detected"] is None:
        overall_status = "unknown"
        overall_state = nixos["state"] if nixos["detected"] is None else "unknown"
    else:
        overall_status = "observed"
        overall_state = "missing"

    reason = version_reason if overall_status != "observed" else None
    if store_state == overall_state and store_state in ("denied", "error"):
        reason = "permission denied inspecting Nix store" if store_state == "denied" else "cannot inspect Nix store"

    value = {
        "nix_installed": nix_installed,
        "nix_binary": nix_bin if nix_bin in NIX_SEARCH_PATHS else None,
        "nix_store_state": store_state,
        "nix_version": version,
        "nix_version_state": version_state,
        "nix_version_reason": version_reason,
        "nixos": nixos,
        "architecture": (platform.machine() or None) if live_root else None,
        "scope": scope,
        "flake_lock": flake_lock,
        "state": overall_state,
    }
    return {
        "value": value,
        "source": "; ".join(sources),
        "status": overall_status,
        "reason": reason,
    }
