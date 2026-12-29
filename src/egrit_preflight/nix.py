"""Read-only Nix and NixOS capability discovery (#197).

Discovers Nix installation separately from NixOS, host/container scope,
architecture, Nix version, active system generation/store path where observable,
and optional supplied flake.lock digest and closure path list. Never evaluates untrusted flakes,
never fetches from the network, and never writes or runs privileged commands.
"""

import errno
import hashlib
import inspect
import json
import os
import platform
import re
import stat
from pathlib import Path

from . import safe
from .context import _rooted_observation_path, container_markers
from .nix_cache import inspect_cache_configuration
from .runner import run

NIX_TIMEOUT = 5
CONTAINER_CGROUP_PATH = re.compile(
    r"/(?:(?:docker|containerd|podman|lxc|kubepods)/[^/]+"
    r"|(?:docker|cri-containerd|crio|libpod)-[0-9a-f]+\.scope"
    r"|kubepods\.slice|lxc\.payload\.[^/]+)(?:/|$)"
)
NIX_VERSION_RE = re.compile(r"^nix \(Nix\) ([0-9]+(?:\.[0-9]+)+(?:[a-zA-Z0-9._-]*)?)$")
FLAKE_LOCK_MAX_BYTES = 1024 * 1024  # 1 MiB bounded read
CLOSURE_MAX_BYTES = 1024 * 1024
CLOSURE_MAX_PATHS = 1024  # Bound filesystem lookups and receipt size.
EXPORT_MAX_BYTES = 4 * 1024 * 1024  # A path-info export carries hashes and signatures per path.
EXPORT_MAX_REFERENCES = 65536
GENERATION_SCAN_MAX_ENTRIES = 4096  # Bound directory enumeration, even for unrelated names.
GENERATION_MAX_LINKS = 1024
SYSTEM_GENERATION_RE = re.compile(r"system-([1-9][0-9]{0,9})-link")
STORE_NAME_RE = re.compile(r"[0-9abcdfghijklmnpqrsvwxyz]{32}-[A-Za-z0-9+._?=-]{1,211}")
STORE_PATH_RE = re.compile(r"/nix/store/[0-9abcdfghijklmnpqrsvwxyz]{32}-[A-Za-z0-9+._?=-]{1,211}")

# Runtime versions a supplied closure declares through its store names (#268). A name is a declaration by
# whoever built the closure: nothing is opened, loaded or asked. nixpkgs names these packages
# cuda<release>-<pname>-<version>, then -<output> for any output but the first (its buildRedist, read 2026-12-23).
# Only the outputs that can hold the runtime library give a version: the first, and -lib.
_STORE_VERSION = r"([0-9]{1,4}(?:\.[0-9]{1,6}){1,4})"
_STORE_PACKAGES = {"cuda": "cuda_cudart", "tensorrt": "tensorrt"}
STORE_RUNTIME_NAMES = {
    key: re.compile(r"(?:cuda[0-9]{1,3}\.[0-9]{1,3}-)?" + pname + "-" + _STORE_VERSION + r"(?:-lib)?")
    for key, pname in _STORE_PACKAGES.items()}
CUDART_PREFIX = re.compile(r"cuda([0-9]{1,3}\.[0-9]{1,3})-cuda_cudart-")
# Anything else that ends in the package's name and a number never gives a version, but can contradict one:
# another output, bindings under another prefix, or a pre-release.
_OTHER_OUTPUTS = r"(?:-(?:lib|bin|dev|include|static|stubs|samples|python|doc))?"
STORE_RELATED_NAMES = {
    key: re.compile(r"(?:[A-Za-z0-9+._]+-)*" + pname.replace("_", "[_-]") + r"-(?=[0-9])(?:" + _STORE_VERSION
                    + _OTHER_OUTPUTS + r"|.*)")
    for key, pname in _STORE_PACKAGES.items()}

NIX_SEARCH_PATHS = (
    "/run/current-system/sw/bin/nix",
    "/nix/var/nix/profiles/default/bin/nix",
    "/usr/local/bin/nix",
    "/usr/bin/nix",
)


def _under(root, path):
    return Path(root) / path.lstrip("/")


def _read_text(root, path, limit=65536, *, strict=False, contained=False):
    try:
        if contained and Path(root) != Path("/"):
            data = safe.read_inside(root, path, limit=limit)
        else:
            data = safe.read_small_file(_under(root, path), limit=limit)
        return data.decode("utf-8", errors="strict" if strict else "replace"), None
    except safe.OutsideRootError:
        return None, "outside_root"
    except PermissionError:
        return None, "denied"
    except FileNotFoundError:
        return None, "missing"
    except (OSError, UnicodeDecodeError):
        return None, "error"


def _detect_scope(root):
    """Determine host/container scope without inferring more than observable."""
    found, _ = container_markers(root)
    markers = ["/" + marker for marker in found]
    # Corroboration must describe the inspected filesystem. An escaping
    # alternate-root cgroup receipt is unreadable, not container evidence.
    cgroup_text, cgroup_state = _read_text(root, "/proc/1/cgroup", contained=True)
    if cgroup_state == "outside_root":
        # This is uncertainty about the source, not positive membership.
        # Do not emit the ordinary no-sign scope accepted by saved-inventory
        # update readers (including older readers).
        return {"scope": "ambiguous", "state": "ambiguous", "markers": markers,
                "cgroup_state": "outside_root"}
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
        try:
            target = _rooted_observation_path(root, _under(root, candidate))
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
    requested = (nix_bin, "--offline", "--version")
    argv = list(requested)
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

    if (type(getattr(result, "returncode", None)) is not int
            or getattr(result, "not_found", None) is not False
            or type(getattr(result, "timed_out", None)) is not bool
            or type(getattr(result, "truncated", None)) is not bool
            or not isinstance(getattr(result, "stdout", None), str)
            or not isinstance(getattr(result, "stderr", None), str)
            or not isinstance(getattr(result, "argv", None), (list, tuple))
            or not all(isinstance(arg, str) for arg in result.argv)
            or tuple(result.argv) != requested):
        return None, "error", "malformed nix version query receipt"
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
    """Read a release file within its inspected root; vendor fallback only if missing.

    Escaping links are unreadable rather than missing. This uses the existing
    resolved-path containment check, not a guarantee against concurrent link
    or filesystem changes.
    """
    release_path = "/etc/os-release"
    os_release, os_err = _read_text(root, release_path, strict=True, contained=True)
    if os_err == "missing":
        release_path = "/usr/lib/os-release"
        os_release, os_err = _read_text(root, release_path, strict=True, contained=True)
    # Keep the release reader's existing unreadable/error contract. Only
    # cgroup scope has a separate outside-root provenance state.
    return os_release, "error" if os_err == "outside_root" else os_err, release_path


def _detect_nixos(root):
    """Detect NixOS separately from Nix installation."""
    os_release, os_err, release_path = read_os_release(root)
    identifier, attempts = safe.os_release_id(os_release)
    nixos_id = identifier == "nixos" if identifier is not None else None

    etc_nixos_exists = None
    etc_nixos_err = None
    try:
        _rooted_observation_path(root, _under(root, "/etc/NIXOS")).stat()
        etc_nixos_exists = True
    except (FileNotFoundError, NotADirectoryError):
        etc_nixos_exists = False
    except PermissionError:
        etc_nixos_err = "denied"
    except OSError:
        etc_nixos_err = "error"

    current_system_path = None
    referenced_generation = None
    referenced_store_path_sha256 = None
    current_system_state = "missing"
    current_sys_path = _under(root, "/run/current-system")
    try:
        # Read the local link text without following its leaf target. The
        # parent directory itself must belong to the inspected root.
        current_sys_path = _rooted_observation_path(root, current_sys_path.parent) / current_sys_path.name
        mode = current_sys_path.lstat().st_mode
        if stat.S_ISLNK(mode):
            # The target may contain a hostname or a private mount path.
            target = os.readlink(current_sys_path)
            generation = re.fullmatch(r"/nix/var/nix/profiles/system-([1-9][0-9]{0,9})-link", target)
            if generation:
                referenced_generation = int(generation.group(1))
            elif STORE_PATH_RE.fullmatch(target):
                # Match the path identity used by a supplied closure list; this
                # does not establish that the target exists or what it contains.
                referenced_store_path_sha256 = hashlib.sha256(target.encode("ascii")).hexdigest()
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
    elif attempts > 1 or (nixos_id is False and etc_nixos_exists):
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
        "referenced_system_store_path_sha256": referenced_store_path_sha256,
        "active_system_state": current_system_state,
    }, release_path


def _unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("duplicate JSON field")
    return fields


def _reject_constant(_):
    raise ValueError("non-standard JSON constant")


def _local_input(path):
    """Refuse URI, network-share and stdin syntax; the operator supplies a local named file."""
    path = os.fspath(path)
    if (not path or path == "-" or path.replace("\\", "/").startswith("//")
            or re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:", os.path.splitdrive(path)[1])):
        raise ValueError("expected a local file path")
    return path


def inspect_flake_lock(flake_lock_path):
    """Inspect supplied bytes and header metadata; never resolve the dependency graph."""
    if flake_lock_path is None:
        return None
    try:
        raw = safe.read_small_file(_local_input(flake_lock_path), limit=FLAKE_LOCK_MAX_BYTES)
    except FileNotFoundError:
        return {"state": "missing", "sha256": None, "reason": "flake.lock not found"}
    except PermissionError:
        return {"state": "denied", "sha256": None, "reason": "permission denied"}
    except (OSError, ValueError):
        return {"state": "error", "sha256": None, "reason": "cannot read bounded local regular file"}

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


def _store_path_state(store_fd, path):
    """One descriptor-relative metadata observation; never follow the final symlink."""
    try:
        mode = os.stat(path.rsplit("/", 1)[-1], dir_fd=store_fd, follow_symlinks=False).st_mode
    except (FileNotFoundError, NotADirectoryError):
        return "missing"
    except PermissionError:
        return "denied"
    except OSError:
        return "error"
    return "present" if stat.S_ISREG(mode) or stat.S_ISDIR(mode) else "ambiguous"


def _canonical_store_path(value):
    """A canonical store path from a full path or, as newer exports give it, a bare store name."""
    if isinstance(value, str):
        if STORE_PATH_RE.fullmatch(value):
            return value
        if STORE_NAME_RE.fullmatch(value):
            return "/nix/store/" + value
    return None


def _size(value):
    # Nix's own path-info.hh says of narSize "0 = unknown"; no archive is empty.
    return value if type(value) is int and 0 < value < 2 ** 63 else None


def export_items(data):
    """(path or name, entry) pairs from parsed `nix path-info --json` output, or None if it is not one.

    Three shapes are read: an array of objects with a `path` field, an object keyed by path (JSON format 1), and
    format 2, `{"info": {...}, "storeDir": "/nix/store", "version": 2}`, which Nix 2.34 prints with
    `--json-format 2`. Another store directory or version is not read, on the wrapper
    or on one entry: Nix 2.34 repeats both on every entry, and an entry that disagrees contradicts its own export.
    """
    version = 1  # What Nix 2.33 and later write on each keyed entry; earlier ones write none.
    if isinstance(data, list):
        items = [(item.get("path") if isinstance(item, dict) else None, item) for item in data]
    elif not isinstance(data, dict):
        return None
    elif "info" in data and set(data) == {"info", "storeDir", "version"}:
        if (type(data["version"]) is not int or data["version"] != 2 or data["storeDir"] != "/nix/store"
                or not isinstance(data["info"], dict)):
            return None
        items, version = list(data["info"].items()), 2
    else:
        items = list(data.items())
    for _key, entry in items:
        if isinstance(entry, dict) and (
                entry.get("storeDir", "/nix/store") != "/nix/store"
                or "version" in entry and (type(entry["version"]) is not int or entry["version"] != version)):
            return None
    return items


def _parse_path_info(raw):
    """Paths, references and sizes from `nix path-info --json --recursive` output, or None if unrecognised.

    Accepts the forms `export_items` reads. The export is the
    operator's declaration: nothing here asks Nix, and narHash and signatures are not checked.
    """
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_fields, parse_constant=_reject_constant)
    except (ValueError, RecursionError):
        return None
    items = export_items(data)
    if items is None:
        return None
    if not items or len(items) > CLOSURE_MAX_PATHS:
        return None
    infos = {}
    edges = 0
    for key, info in items:
        path = _canonical_store_path(key)
        # A null entry is a path the exporting store did not hold: the export cannot describe it.
        if path is None or path in infos or not isinstance(info, dict) or not isinstance(info.get("references"), list):
            return None
        # In keyed exports an optional explicit path must agree with its key.
        # Do not attribute the references or local presence to a conflicting path.
        if "path" in info and _canonical_store_path(info["path"]) != path:
            return None
        references = [_canonical_store_path(ref) for ref in info["references"]]
        edges += len(references)
        if None in references or len(set(references)) != len(references) or edges > EXPORT_MAX_REFERENCES:
            return None
        infos[path] = {"references": references, "nar_size": _size(info.get("narSize")),
                       "closure_size": _size(info.get("closureSize"))}
    return infos


def _reference_receipt(infos):
    """Whether the declared reference graph stays inside the export, and whether declared sizes agree."""
    missing = sorted({ref for info in infos.values() for ref in info["references"] if ref not in infos})
    receipt = {"state": "missing" if missing else "self-contained",
               "listed_paths": len(infos),
               "reference_edges": sum(len(info["references"]) for info in infos.values()),
               "missing_path_sha256": [hashlib.sha256(ref.encode("ascii")).hexdigest() for ref in missing],
               "closure_size_check": "not-declared",
               "declared_nar_bytes": None}
    sizes = [info["nar_size"] for info in infos.values()]
    if None not in sizes:
        receipt["declared_nar_bytes"] = sum(sizes)
    declared = {path: info["closure_size"] for path, info in infos.items() if info["closure_size"] is not None}
    if not declared:
        return receipt
    if missing or None in sizes:
        receipt["closure_size_check"] = "unknown"
        return receipt
    agree = True
    for path, closure_size in declared.items():
        seen, stack = set(), [path]
        while stack:
            current = stack.pop()
            if current not in seen:
                seen.add(current)
                stack.extend(infos[current]["references"])
        agree = agree and sum(infos[item]["nar_size"] for item in seen) == closure_size
    receipt["closure_size_check"] = "consistent" if agree else "inconsistent"
    return receipt


def store_name_versions(paths, referenced=()):
    """Per runtime, the one version the listed runtime outputs' names state, or why there is not exactly one.

    A path that is only `referenced` is not in the export: it can contradict a version but not supply one."""
    listed = set(paths)
    result = {}
    for key, runtime in STORE_RUNTIME_NAMES.items():
        stated, related = set(), set()
        for path in listed.union(referenced):
            name = path[len("/nix/store/") + 33:]
            match = runtime.fullmatch(name)
            supplies = match is not None and path in listed
            match = match or STORE_RELATED_NAMES[key].fullmatch(name)
            if not match:
                continue
            version = match.group(1)  # None where it is not a plain release.
            prefix = CUDART_PREFIX.match(name)
            # The cudart version starts with the CUDA release in its own prefix. TensorRT's is unrelated to it.
            if prefix and version is not None and prefix.group(1).split(".") != version.split(".")[:2]:
                version = None
            (stated if supplies and version is not None else related).add(version)
        single = len(stated) == 1 and related <= stated
        result[key] = {"state": "single" if single else "conflicting" if stated else "none",
                       "value": next(iter(stated)) if single else None}
    return result


def inspect_closure_paths(closure_path, root=Path("/")):
    """Compare a supplied list or path-info export of store identities with visible filesystem entries.

    The input is declared, not derived from Nix. Presence is never proof that the store database knows an entry,
    its contents match, or a closure is complete. An export's references are checked only against the export.
    """
    if closure_path is None:
        return None
    receipt = {"scope": "declared-path-list-static-presence", "format": None, "sha256": None,
               "state": "unknown", "reason": None, "entries": [], "references": None,
               "store_name_versions": None, "closure_complete": None, "byte_identity_verified": False,
               "execution_verified": False}
    try:
        raw = safe.read_small_file(_local_input(closure_path), limit=EXPORT_MAX_BYTES)
    except FileNotFoundError:
        return dict(receipt, state="missing", reason="closure list not found")
    except PermissionError:
        return dict(receipt, state="denied", reason="permission denied")
    except (OSError, ValueError):
        return dict(receipt, state="error", reason="cannot read bounded local regular file")
    receipt["sha256"] = hashlib.sha256(raw).hexdigest()
    references, referenced = None, set()
    if raw.lstrip(b" \t\r\n")[:1] in (b"[", b"{"):
        receipt.update(scope="declared-path-info-export-static-presence", format="nix-path-info-json")
        infos = _parse_path_info(raw)
        if infos is None:
            return dict(receipt, state="error", reason="unrecognised, invalid or over-limit path-info export")
        lines = list(infos)
        references = _reference_receipt(infos)
        referenced.update(ref for info in infos.values() for ref in info["references"])
    else:
        receipt["format"] = "path-list"
        try:
            lines = raw.decode("ascii").replace("\r\n", "\n").split("\n")
        except UnicodeDecodeError:
            lines = []
        if lines and lines[-1] == "":
            lines.pop()
        if (len(raw) > CLOSURE_MAX_BYTES or not lines or len(lines) > CLOSURE_MAX_PATHS
                or len(set(lines)) != len(lines) or not all(STORE_PATH_RE.fullmatch(line) for line in lines)):
            return dict(receipt, state="error", reason="invalid or over-limit closure path list")

    # Resolve the selected root, Nix and store without following symlinks.
    # Lookup each canonical basename relative to the open store directory,
    # never reconstructing a pathname through a potentially redirected parent.
    def entries_for(store_fd=None, state=None):
        return [{"path_sha256": hashlib.sha256(path.encode("ascii")).hexdigest(),
                 "state": _store_path_state(store_fd, path) if state is None else state}
                for path in sorted(lines)]

    if not (hasattr(os, "O_DIRECTORY") and hasattr(os, "O_NOFOLLOW")
            and os.open in os.supports_dir_fd and os.stat in os.supports_dir_fd
            and os.stat in os.supports_follow_symlinks):
        entries = entries_for(state="error")
    else:
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
        nix_fd, error = _open_nix_directory(root, flags)
        if error is not None:
            entries = entries_for(state=error)
        else:
            try:
                store_fd, error = _open_space_directory("store", flags, dir_fd=nix_fd)
                if error is not None:
                    entries = entries_for(state=error)
                else:
                    try:
                        entries = entries_for(store_fd=store_fd)
                    finally:
                        os.close(store_fd)
            finally:
                os.close(nix_fd)
    states = {entry["state"] for entry in entries}
    state = "observed" if states == {"present"} else "incomplete" if "missing" in states else "unknown"
    reason = None if state == "observed" else "not every listed path was observed present"
    if references is not None and references["state"] == "missing":
        state = "incomplete"
        reason = "the export references paths it does not list" + ("" if reason is None else "; " + reason)
    elif references is not None and references["closure_size_check"] == "inconsistent" and state == "observed":
        state = "unknown"
        reason = "declared closure sizes disagree with the listed path sizes"
    return dict(receipt, state=state, entries=entries, references=references, reason=reason,
                store_name_versions=store_name_versions(lines, referenced))


def _filesystem_space(fd):
    """Report available bytes from the visible filesystem, not device capacity."""
    try:
        info = os.fstatvfs(fd)
    except PermissionError:
        return {"state": "denied", "available_bytes": None}
    except OSError:
        return {"state": "error", "available_bytes": None}
    fields = tuple(getattr(info, name, None) for name in ("f_bavail", "f_frsize", "f_blocks"))
    if any(type(v) is not int for v in fields):
        return {"state": "malformed", "available_bytes": None}
    available, fragment, blocks = fields
    if not (0 <= available <= blocks and 0 < fragment and blocks * fragment <= 2**63 - 1):
        return {"state": "malformed", "available_bytes": None}
    available_bytes = available * fragment
    # This receipt is read by JSON clients with binary64 numbers. Do not
    # emit an available-byte count they cannot use as a safe integer.
    if available_bytes > (1 << 53) - 1:
        return {"state": "unknown", "available_bytes": None}
    return {"state": "observed", "available_bytes": available_bytes}


def _open_space_directory(path, flags, **kwargs):
    try:
        return os.open(path, flags, **kwargs), None
    except FileNotFoundError:
        return None, "missing"
    except PermissionError:
        return None, "denied"
    except OSError as exc:
        return None, "ambiguous" if exc.errno in (errno.ELOOP, errno.ENOTDIR) else "error"


def _open_nix_directory(root, flags):
    # O_NOFOLLOW protects only the final component of an open. Open the
    # selected root itself before the relative "nix" child, otherwise a
    # symlink alternate root can silently redirect either evidence receipt.
    root_fd, error = _open_space_directory(Path(root), flags)
    if error is not None:
        return None, error
    try:
        return _open_space_directory("nix", flags, dir_fd=root_fd)
    finally:
        os.close(root_fd)


def inspect_staging_space(root):
    """Read-only available space on /nix and optionally its separate store mount.

    Never follow symlinks at the selected root or either Nix path component. An alternate-root
    measurement is about the filesystem visible to this process, not the
    declared target or a physical device.
    """
    result = {
        "scope": "visible-filesystem" if Path(root) == Path("/") else "alternate-root-filesystem",
        "nix": {"state": "unknown", "available_bytes": None},
        "store": {"state": "unknown", "available_bytes": None},
    }
    if not (hasattr(os, "O_DIRECTORY") and hasattr(os, "O_NOFOLLOW")
            and hasattr(os, "fstatvfs") and os.open in os.supports_dir_fd):
        return result
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
    nix_fd, error = _open_nix_directory(root, flags)
    if error is not None:
        result["nix"]["state"] = error
        # No independent store observation when its parent is inaccessible.
        result["store"]["state"] = error
        return result
    try:
        result["nix"] = _filesystem_space(nix_fd)
        store_fd, error = _open_space_directory("store", flags, dir_fd=nix_fd)
        if error is not None:
            result["store"]["state"] = error
        else:
            try:
                result["store"] = _filesystem_space(store_fd)
            finally:
                os.close(store_fd)
    finally:
        os.close(nix_fd)
    return result


def inspect_system_generations(root):
    """Observe visible NixOS system profile links, not their targets or recoverability."""
    root = Path(root)
    receipt = {
        "scope": "visible-profile-links" if root == Path("/") else "alternate-root-profile-links",
        "state": "unknown",
        "generations": None,
    }
    if not (hasattr(os, "O_DIRECTORY") and hasattr(os, "O_NOFOLLOW")
            and os.open in os.supports_dir_fd and os.scandir in os.supports_fd
            and os.readlink in os.supports_dir_fd):
        return receipt
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
    descriptors = []
    try:
        parent, error = _open_nix_directory(root, flags)
        if error:
            return dict(receipt, state=error)
        descriptors.append(parent)
        for component in ("var", "nix", "profiles"):
            child, error = _open_space_directory(component, flags, dir_fd=parent)
            if error:
                return dict(receipt, state=error)
            descriptors.append(child)
            parent = child
        names = []
        generations = []
        try:
            with os.scandir(parent) as entries:
                for count, entry in enumerate(entries, 1):
                    if count > GENERATION_SCAN_MAX_ENTRIES:
                        return dict(receipt, state="over-limit")
                    name = entry.name
                    if not (name.startswith("system-") and name.endswith("-link")):
                        continue
                    if len(names) >= GENERATION_MAX_LINKS:
                        return dict(receipt, state="over-limit")
                    names.append(name)
        except PermissionError:
            return dict(receipt, state="denied")
        except OSError:
            return dict(receipt, state="error")
        matches = [(name, SYSTEM_GENERATION_RE.fullmatch(name)) for name in names]
        if any(match is None for _, match in matches):
            return dict(receipt, state="malformed")
        if len(set(names)) != len(names):
            # A changing listing can repeat a generation name. Reading the
            # same link twice is not evidence of two retained generations.
            return dict(receipt, state="ambiguous")
        for name, match in sorted(matches, key=lambda item: int(item[1].group(1))):
            generation = {"generation": int(match.group(1)), "state": "unknown",
                          "store_path_sha256": None}
            # A directory entry may have changed since enumeration. Read only
            # its link text relative to the opened directory, never its target.
            try:
                target = os.readlink(name, dir_fd=parent)
                if STORE_PATH_RE.fullmatch(target):
                    generation.update(state="observed",
                                      store_path_sha256=hashlib.sha256(target.encode("ascii")).hexdigest())
                else:
                    generation["state"] = "ambiguous"
            except PermissionError:
                generation["state"] = "denied"
            except OSError as exc:
                generation["state"] = ("ambiguous" if exc.errno in (errno.EINVAL, errno.ENOENT)
                                       else "error")
            generations.append(generation)
        state = "observed" if all(item["state"] == "observed" for item in generations) else "ambiguous"
        return dict(receipt, state=state, generations=generations)
    finally:
        for descriptor in reversed(descriptors):
            os.close(descriptor)


def collect_nix_capability(runner=run, root=Path("/"), path_env=None, flake_lock_path=None, closure_path=None):
    """Collect bounded, read-only Nix and NixOS capability evidence."""
    root = Path(root)
    nix_bin, bin_state = _find_nix_binary(root, path_env=path_env)

    store_state = "missing"
    try:
        store_path = _rooted_observation_path(root, _under(root, "/nix/store"))
        if stat.S_ISDIR(store_path.stat().st_mode):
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
    sources = [release_path, "/run/current-system", "fstatvfs of visible /nix and /nix/store",
               "visible /nix/var/nix/profiles system generation links"]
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
    closure = inspect_closure_paths(closure_path, root=root)
    if flake_lock_path is not None:
        sources.append("supplied flake.lock")
    if closure_path is not None:
        sources.append("supplied closure path list; visible /nix/store metadata")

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
        "closure": closure,
        "staging_space": inspect_staging_space(root),
        "retained_system_generations": inspect_system_generations(root),
        "state": overall_state,
    }
    value["cache_configuration"] = inspect_cache_configuration(root, _under(root, "/etc"))
    sources.append("visible /etc/nix/nix.conf declarations")
    return {
        "value": value,
        "source": "; ".join(sources),
        "status": overall_status,
        "reason": reason,
    }
