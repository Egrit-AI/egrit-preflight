"""An observed target record: the Jetson software versions this tool read from the filesystem it runs on.

`observed` here means read by this tool, on this filesystem, at the recorded time, from the files named with their
hashes. It does not authenticate the host, it establishes nothing about the GPU, CUDA or TensorRT at run time, and a
report that reads the record still grades its `target.*` checks `declared`, because they compare stated values.

The record is written only when every fact it carries was read: the architecture is aarch64, `/etc/nv_tegra_release`
names a Jetson Linux release, the `nvidia-jetpack` package names a JetPack release, and `/proc/device-tree/model` names
the board. A container marker refuses it, because a container's files need not be the device's. Anything missing is a
refusal with its reason, never a partial record, with one exception (#121): inside a container, when
`/proc/self/mountinfo` shows `/etc/nv_tegra_release` as a read-only bind mount from a block device, that one file is the
host's, so a partial record carries Jetson Linux alone. It never fills JetPack or the board from that evidence. Reads
only; nothing on the device is changed.
"""

import hashlib
import platform
import re
from datetime import datetime, timezone
from pathlib import Path

from . import __version__, safe
from .device import _bound_package_receipt, jetpack_package_complete, jetpack_version, l4t_release, read_l4t_bytes
from .runner import run
from . import outcomes as o

RELEASE_FILE = "/etc/nv_tegra_release"
CONTAINER_MARKERS = (".dockerenv", "run/.containerenv")
# Disk filesystems a device's own root partition can carry. Overlay, tmpfs and other pseudo filesystems never qualify.
BLOCK_FILESYSTEMS = ("ext2", "ext3", "ext4", "xfs", "btrfs", "f2fs")
PARTIAL_SCOPE = ("Partial: only Jetson Linux was read, from a host file bind-mounted read-only from a block device into "
                 "the container this tool ran in. JetPack and the board are not recorded. ")
SCOPE = ("Read by egrit-preflight from this filesystem at the recorded time. The host is not authenticated, and "
         "nothing about GPU, CUDA or TensorRT behaviour is established. Keep the raw outputs with this record.")


class Refused(Exception):
    """No observed record: every reason it could not be written."""

    def __init__(self, reasons):
        super().__init__("; ".join(reasons))
        self.reasons = reasons

    @property
    def missing(self):
        """Each reason with the word for it from the one vocabulary (#135), in the order of `reasons`."""
        return [classify(reason) for reason in self.reasons]


WHEN_ON_HOST = "the command runs on the device's host, outside a container"


def classify(reason):
    """Which outcome word a refusal reason is. A container is a limit of the environment; a machine that is not
    aarch64 is not a Jetson at all; anything else is a fact that could not be established."""
    if reason.startswith("a container marker"):
        return {"reason": reason, "outcome": o.UNKNOWN, "availability": o.NOT_AVAILABLE_HERE,
                "available_when": WHEN_ON_HOST}
    if reason.startswith("the architecture is"):
        return {"reason": reason, "outcome": o.REQUIRES_HARDWARE}
    return {"reason": reason, "outcome": o.UNKNOWN}


def _sha(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _read(root, path):
    try:
        if path == RELEASE_FILE:
            return read_l4t_bytes(root)
        if path == "/proc/device-tree/model":
            return safe.read_model_bytes(root, path, limit=65536)
        # In particular, an alternate root's mountinfo receipt must not
        # attribute the mounts of some other filesystem to this root.
        if Path(root) != Path("/"):
            return safe.read_inside(root, path, limit=65536)
        return safe.read_small_file(root / path.lstrip("/"), limit=65536)
    except OSError:
        return None


def _unescape(field):
    return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), field)


def parse_mountinfo(text, *, strict=False):
    """Mounts from /proc/self/mountinfo. Tolerant display parsing skips malformed lines; evidence requires a whole table."""
    if strict and (not text or not text.endswith("\n") or re.search(r"[\x00-\x09\x0b-\x1f\x7f]", text)):
        raise ValueError("mountinfo is incomplete or malformed")
    mounts, ids = [], set()
    # Kernel mountinfo rows are LF-delimited; do not let splitlines invent a row from another character.
    lines = text.split("\n")[:-1] if strict else text.splitlines()
    for line in lines:
        head, sep, tail = line.partition(" - ")
        fields, rest = (head.split(" "), tail.split(" ")) if strict else (head.split(), tail.split())
        if strict:
            if (not sep or len(fields) < 6 or len(rest) != 3 or not all(fields) or not all(rest)
                    or not re.fullmatch(r"[0-9]+", fields[0])
                    or not re.fullmatch(r"[0-9]+", fields[1])
                    or not re.fullmatch(r"[0-9]+:[0-9]+", fields[2])
                    or fields[0] in ids):
                raise ValueError("mountinfo has an invalid or repeated mount row")
            ids.add(fields[0])
        elif not sep or len(fields) < 6 or len(rest) < 2:
            continue
        mounts.append({"root": _unescape(fields[3]), "mount_point": _unescape(fields[4]),
                       "options": fields[5].split(","), "fstype": rest[0], "source": _unescape(rest[1])})
    return mounts


def _read_only_block(mount):
    options = mount["options"]
    # This is the per-mount access mode, not the superblock's separate mode.
    # Contradictory, repeated or empty option fields cannot attest a read-only
    # bind, and incomplete root/device spellings cannot attest its source.
    return (options.count("ro") == 1 and "rw" not in options and all(options)
            and mount["fstype"] in BLOCK_FILESYSTEMS
            and mount["source"].startswith("/dev/") and mount["source"] != "/dev/"
            and mount["root"].startswith("/") and mount["root"] != "/")


def mount_evidence(root=Path("/")):
    """What mountinfo shows about host files: the release file's mount if it qualifies, and a count of the
    read-only block-device bind mounts whose path names tegra or nvidia (the NVIDIA Container Toolkit's CSV pattern).
    Returns None when mountinfo cannot be read as a complete table inside the inspected root. Alternate-root
    reads use resolved-path containment (not a race-safe open). No path other than the release file is reported."""
    raw = _read(root, "/proc/self/mountinfo")
    if raw is None:
        return None
    try:
        mounts = parse_mountinfo(raw.decode("utf-8"), strict=True)
    except (UnicodeDecodeError, ValueError):
        # A skipped upper mount could otherwise promote a hidden lower row as current host evidence.
        return None
    on_release = [m for m in mounts if m["mount_point"] == RELEASE_FILE]
    # The last mount on a path is the one that is visible.
    release = on_release[-1] if on_release else None
    pattern = sum(1 for m in mounts if _read_only_block(m)
                  and ("tegra" in m["mount_point"].lower() or "nvidia" in m["mount_point"].lower()))
    return {"release_file": ({"device": release["source"], "fstype": release["fstype"]}
                             if release and _read_only_block(release) else None),
            "nvidia_or_tegra_read_only_bind_mounts": pattern}


def _partial(arch, l4t, release, evidence, now):
    device = evidence["release_file"]["device"]
    collected = (now or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ")
    source = f"{RELEASE_FILE}: host file, read-only bind mount from {device}, seen from inside a container"
    return {"name": f"Observed (partial): Jetson Linux {l4t}", "status": "observed", "architecture": arch,
            "software": {"jetpack": None, "jetson_linux": l4t},
            "observation": {"schema_version": 1, "collected_at": collected,
                            "tool": f"egrit-preflight {__version__}", "model": None, "partial": True,
                            "not_recorded": ["jetpack", "model"],
                            "context": "container; Jetson Linux read through a read-only host mount",
                            "mount_evidence": {"release_file": evidence["release_file"],
                                               "nvidia_or_tegra_read_only_bind_mounts":
                                                   evidence["nvidia_or_tegra_read_only_bind_mounts"]},
                            "sources": [{"source": source, "sha256": _sha(release)}],
                            "scope": PARTIAL_SCOPE + SCOPE}}


def container_markers(root):
    """Return positively observed markers and whether every lookup was conclusive."""
    root = Path(root)
    found = []
    complete = True
    for marker in CONTAINER_MARKERS:
        try:
            path = root / marker if root == Path("/") else Path(safe.resolve_inside(root, marker))
            path.stat()
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError:
            complete = False
        else:
            found.append(marker)
    return found, complete


def observe_device(runner=run, root=Path("/"), machine=platform.machine, now=None):
    """The observed target record, or Refused with every reason. Reads files under `root` and one package query."""
    reasons, sources = [], []
    markers, complete = container_markers(root)
    for marker in markers:
        reasons.append(f"a container marker (/{marker}) is present: these files need not be the device's")
    if not markers and not complete:
        reasons.append("container markers could not be fully checked: the device's file scope is not established")
    arch = machine() or None
    if arch != "aarch64":
        reasons.append(f"the architecture is {arch or 'unknown'}, not aarch64")

    release = _read(root, "/etc/nv_tegra_release")
    l4t = None
    if release is None:
        reasons.append("/etc/nv_tegra_release could not be read")
    else:
        sources.append({"source": "/etc/nv_tegra_release", "sha256": _sha(release)})
        l4t = l4t_release(release)
        if l4t is None:
            reasons.append("/etc/nv_tegra_release names no Jetson Linux release this tool recognises")

    query = ("dpkg-query", "-W", "-f=${Status}\t${Version}", "nvidia-jetpack")
    package = runner(list(query), timeout=5)
    jetpack = None
    if not _bound_package_receipt(package, query):
        reasons.append("the nvidia-jetpack package query returned a malformed or unrelated receipt")
    elif not jetpack_package_complete(package):
        reasons.append("the nvidia-jetpack package query failed, timed out or was truncated")
    else:
        jetpack = jetpack_version(package)
        if jetpack is None:
            reasons.append("no installed nvidia-jetpack version was found")
        else:
            sources.append({"source": " ".join(query), "sha256": _sha(package.stdout.encode("utf-8"))})

    raw_model = _read(root, "/proc/device-tree/model")
    model = None
    if raw_model is None:
        reasons.append("/proc/device-tree/model could not be read")
    else:
        sources.append({"source": "/proc/device-tree/model", "sha256": _sha(raw_model)})
        model_text = safe.device_tree_model(raw_model, identity=True)
        if model_text == "":
            reasons.append("/proc/device-tree/model is empty")
        elif model_text is None:
            reasons.append("/proc/device-tree/model is not a valid printable model name")
        else:
            model = model_text

    if reasons:
        if markers and arch == "aarch64" and l4t is not None:
            evidence = mount_evidence(root)
            if evidence and evidence["release_file"]:
                return _partial(arch, l4t, release, evidence, now)
        raise Refused(reasons)
    collected = (now or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"name": f"Observed: {model}", "status": "observed", "architecture": arch,
            "software": {"jetpack": jetpack, "jetson_linux": l4t},
            "observation": {"schema_version": 1, "collected_at": collected,
                            "tool": f"egrit-preflight {__version__}", "model": model,
                            "context": "no container marker found", "sources": sources, "scope": SCOPE}}
