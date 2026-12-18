"""Read-only Nix staging space, cache trust and rollback generation evidence (#222, from #197 P2).

Evidence only. Nothing here stages, fetches, switches or rolls back: delivery and recovery belong elsewhere. The system
nix.conf is a declaration of what the daemon is configured to trust; user configuration, NIX_CONFIG and daemon command
line options are not read. A retained generation link says a rollback target is referenced, not that its closure is
complete or that it would boot.
"""

import hashlib
import os
import re
import stat
from pathlib import Path
from urllib.parse import urlsplit

from . import safe

NIX_CONF = "/etc/nix/nix.conf"
NIX_CONF_MAX_BYTES = 64 * 1024
PROFILES = "/nix/var/nix/profiles"
MAX_LINK_HOPS = 8
MAX_ENTRIES = 1024
MAX_GENERATIONS = 1024
# Shown by name; anything else is reported by digest, since a private cache host or key name can identify a site.
PUBLIC_CACHE_HOSTS = frozenset({"cache.nixos.org"})
PUBLIC_KEY_NAMES = frozenset({"cache.nixos.org-1"})
SUBSTITUTER_KEYS = ("substituters", "extra-substituters", "trusted-substituters", "extra-trusted-substituters")
KEY_KEYS = ("trusted-public-keys", "extra-trusted-public-keys")
GENERATION_RE = re.compile(r"system-([1-9][0-9]{0,9})-link")
STORE_PATH_RE = re.compile(r"/nix/store/[0-9abcdfghijklmnpqrsvwxyz]{32}-[A-Za-z0-9+._?=-]{1,211}")


def _sha256(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _resolve(root, path, follow_final=True):
    """Resolve `path` one component at a time inside `root`, as a chroot would.

    Absolute link targets restart at `root` and `..` stops there, so an alternate root never reaches the host.
    """
    parts = [part for part in path.split("/") if part]
    resolved = []
    hops = 0
    while parts:
        name = parts.pop(0)
        if name == ".":
            continue
        if name == "..":
            if resolved:
                resolved.pop()
            continue
        candidate = resolved + [name]
        full = Path(root).joinpath(*candidate)
        if stat.S_ISLNK(full.lstat().st_mode) and (parts or follow_final):
            hops += 1
            if hops > MAX_LINK_HOPS:
                raise OSError("too many symbolic links")
            link = os.readlink(full)
            if link.startswith("/"):
                resolved = []
            parts = [part for part in link.split("/") if part] + parts
            continue
        resolved = candidate
    return Path(root).joinpath(*resolved)


def _substituter(url):
    """Scheme and host only: never a path, user, password, port or query."""
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
    except ValueError:
        return {"scheme": None, "host": None, "host_sha256": None, "recognised": False}
    scheme = parts.scheme.lower() or None
    if scheme not in ("https", "http", "s3", "ssh", "ssh-ng", "file", "daemon", "local") or (
            scheme in ("https", "http", "s3", "ssh", "ssh-ng") and not host):
        return {"scheme": scheme if scheme and re.fullmatch(r"[a-z][a-z0-9+.-]{0,15}", scheme) else None,
                "host": None, "host_sha256": None, "recognised": False}
    return {"scheme": scheme, "host": host if host in PUBLIC_CACHE_HOSTS else None,
            "host_sha256": _sha256(host) if host else None, "recognised": True}


def _public_key(entry):
    name, sep, key = entry.partition(":")
    if not sep or not name or not re.fullmatch(r"[A-Za-z0-9+/]{43}=", key):
        return {"name": None, "name_sha256": None, "key_sha256": _sha256(entry), "well_formed": False}
    return {"name": name if name in PUBLIC_KEY_NAMES else None, "name_sha256": _sha256(name),
            "key_sha256": _sha256(entry), "well_formed": True}


def _parse_nix_conf(text):
    """Settings Nix would apply from this one file: last assignment wins, `extra-` settings append."""
    settings, includes, ambiguous = {}, 0, False
    for raw_line in text.splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line:
            continue
        if re.match(r"!?include\s", line):
            includes += 1
            continue
        name, sep, value = line.partition("=")
        name = name.strip()
        if not sep or not re.fullmatch(r"[a-z][a-z0-9-]*", name):
            ambiguous = True
            continue
        words = value.split()
        if name.startswith("extra-"):
            settings.setdefault(name, []).extend(words)
        else:
            settings[name] = words
    return settings, includes, ambiguous


def collect_cache_trust(root=Path("/")):
    """What the system nix.conf declares about substituters, signing keys and signature checking."""
    receipt = {"source": NIX_CONF, "evidence": "none", "state": "unknown", "reason": None,
               "scope": "system nix.conf only; user configuration, NIX_CONFIG and daemon options are not read",
               "substituters": [], "trusted_substituters": [], "trusted_public_keys": [],
               "require_sigs": None, "includes_not_followed": 0}
    try:
        raw = safe.read_small_file(_resolve(root, NIX_CONF), limit=NIX_CONF_MAX_BYTES)
    except (FileNotFoundError, NotADirectoryError):
        return dict(receipt, state="missing", reason="no system nix.conf")
    except PermissionError:
        return dict(receipt, state="denied", reason="permission denied")
    except OSError:
        return dict(receipt, state="error", reason="cannot read bounded regular file inside the inspected root")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return dict(receipt, state="error", reason="nix.conf is not UTF-8")
    settings, includes, ambiguous = _parse_nix_conf(text)
    used = settings.get("substituters", []) + settings.get("extra-substituters", [])
    trusted = settings.get("trusted-substituters", []) + settings.get("extra-trusted-substituters", [])
    keys = settings.get("trusted-public-keys", []) + settings.get("extra-trusted-public-keys", [])
    if max(len(used), len(trusted), len(keys)) > MAX_ENTRIES:
        return dict(receipt, state="error", reason="over-limit setting list")
    require = settings.get("require-sigs")
    require_sigs = {("true",): True, ("false",): False}.get(tuple(require)) if require is not None else None
    state = "observed"
    reason = None
    if ambiguous or (require is not None and require_sigs is None):
        state, reason = "ambiguous", "unrecognised lines or values; the settings shown may not be complete"
    elif includes:
        state, reason = "partial", "include directives were not followed"
    return dict(receipt, evidence="declared", state=state, reason=reason,
                substituters=[_substituter(url) for url in used],
                trusted_substituters=[_substituter(url) for url in trusted],
                trusted_public_keys=[_public_key(entry) for entry in keys],
                require_sigs=require_sigs, includes_not_followed=includes)


def _target_state(profiles, name):
    """Whether a generation link's store target is visible, without reading it or following beyond the root."""
    root, directory = profiles
    try:
        target = os.readlink(directory / name)
    except OSError:
        return "error"
    if not STORE_PATH_RE.fullmatch(target):
        return "ambiguous"
    try:
        mode = _resolve(root, target, follow_final=False).lstat().st_mode
    except (FileNotFoundError, NotADirectoryError):
        return "missing"
    except PermissionError:
        return "denied"
    except OSError:
        return "error"
    return "present" if stat.S_ISDIR(mode) else "ambiguous"


def collect_generations(root=Path("/")):
    """System profile generation links retained for rollback, and which one the profile currently names."""
    receipt = {"source": PROFILES, "evidence": "none", "state": "unknown", "reason": None,
               "scope": "system profile links only; boot loader entries and closure completeness are not checked",
               "current_generation": None, "generations": []}
    try:
        directory = _resolve(root, PROFILES)
        with os.scandir(directory) as listing:
            names = []
            for entry in listing:
                names.append(entry.name)
                if len(names) > 4 * MAX_GENERATIONS:
                    return dict(receipt, state="error", reason="directory entry limit exceeded")
    except (FileNotFoundError, NotADirectoryError):
        return dict(receipt, state="missing", reason="no system profiles directory")
    except PermissionError:
        return dict(receipt, state="denied", reason="permission denied")
    except OSError:
        return dict(receipt, state="error", reason="cannot list system profiles")
    numbers = sorted(int(match.group(1)) for match in map(GENERATION_RE.fullmatch, names) if match)
    if len(numbers) > MAX_GENERATIONS:
        return dict(receipt, state="error", reason="generation limit exceeded")
    generations = []
    for number in numbers:
        name = f"system-{number}-link"
        try:
            is_link = stat.S_ISLNK((directory / name).lstat().st_mode)
        except OSError:
            is_link = False
        generations.append({"generation": number,
                            "target": _target_state((root, directory), name) if is_link else "ambiguous"})
    current = None
    state, reason = "observed", None
    if "system" in names:
        try:
            match = GENERATION_RE.fullmatch(os.readlink(directory / "system"))
        except OSError:
            match = None
        if match and int(match.group(1)) in numbers:
            current = int(match.group(1))
        else:
            state, reason = "ambiguous", "the system profile does not name a listed generation"
    elif numbers:
        state, reason = "ambiguous", "generation links without a system profile link"
    if not numbers and "system" not in names:
        return dict(receipt, state="missing", reason="no system generations")
    return dict(receipt, evidence="observed", state=state, reason=reason, current_generation=current,
                generations=generations)


def collect_store_space(root=Path("/"), statvfs=os.statvfs):
    """Free and total bytes on the filesystem holding /nix/store, as visible to this process."""
    receipt = {"source": "/nix/store statvfs", "evidence": "none", "state": "unknown", "reason": None,
               "free_bytes": None, "total_bytes": None,
               "scope": "space visible now; a staging run's needs and other writers are not known"}
    try:
        path = _resolve(root, "/nix/store")
        if not stat.S_ISDIR(path.lstat().st_mode):
            return dict(receipt, state="ambiguous", reason="/nix/store is not a directory")
        vfs = statvfs(path)
    except (FileNotFoundError, NotADirectoryError):
        return dict(receipt, state="missing", reason="no /nix/store")
    except PermissionError:
        return dict(receipt, state="denied", reason="permission denied")
    except OSError:
        return dict(receipt, state="error", reason="cannot query filesystem space")
    return dict(receipt, evidence="observed", state="observed", free_bytes=vfs.f_bavail * vfs.f_frsize,
                total_bytes=vfs.f_blocks * vfs.f_frsize)


def collect_staging_evidence(root=Path("/"), statvfs=os.statvfs):
    return {"store_space": collect_store_space(root, statvfs=statvfs),
            "cache_trust": collect_cache_trust(root),
            "generations": collect_generations(root)}
