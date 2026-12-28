"""Installed CUDA and TensorRT packages, read from a local image's Debian package database without running it.

`docker image save` streams the image as a tar archive (Docker's archive format or an OCI image layout). Each layer is
read as a stream and only `/var/lib/dpkg/status` and `/var/lib/dpkg/status.d/*` are kept, in memory. The layers are
then applied in the order the image's manifest gives, with OCI whiteouts (`.wh.NAME` deletes NAME from the layers
below, `.wh..wh..opq` empties a directory of them), so the database is the one a container of this image would see.
Nothing is extracted to disk, nothing is pulled and nothing in the image is executed.

What is read is an observation of the image's files, not of a device: a package database records what was installed
when the image was built, and says nothing about whether the libraries work on a Jetson.

Package names, from NVIDIA's public documentation (retrieved 2026-11-29):
- CUDA runtime: `cuda-cudart-<major>-<minor>`, NVIDIA's versioned package naming (`cuda-<component>-X-Y`) in the CUDA
  installation guide, https://docs.nvidia.com/cuda/archive/12.6.3/cuda-installation-guide-linux/index.html, and the
  JetPack 6 repository's `cuda-cudart-dev-12-6 (= 12.6.68-1)` in
  https://forums.developer.nvidia.com/t/dependencies-conflict-trying-to-update-jetpack/317298
- TensorRT runtime: `libnvinfer<major>` such as `libnvinfer10`, versions shaped `10.x.x.x-1+cudax.x`, in
  https://docs.nvidia.com/deeplearning/tensorrt/10.x.x/installing-tensorrt/install-debian.html
Metapackages (`cuda-runtime-X-Y`, `tensorrt`) are not used: their version numbers follow a different scheme from the
library they pull in, so mixing them would report a disagreement that is not there.
"""

import json
import posixpath
import re
import tarfile
import time
import zlib

from . import safe

STATUS = "var/lib/dpkg/status"
STATUS_D = "var/lib/dpkg/status.d"
# Directories on the way to the database. A whiteout or an opaque marker for any of them hides it.
DB_DIRS = ("var", "var/lib", "var/lib/dpkg", STATUS_D)
MAX_DB_FILE = 32 * 1024 * 1024
MAX_STATUS_D_FILES = 2048
MAX_JSON = 4 * 1024 * 1024
# Shared by all layers and JSON documents, including ones the manifest does not select.
MAX_STORED_BYTES = 64 * 1024 * 1024
MAX_RETAINED_ENTRIES = 8192
PEEK = 4096
SAVE_TIMEOUT = 600.0

PACKAGE_RE = re.compile(r"[a-z0-9][a-z0-9+.-]{0,99}")
VERSION_RE = re.compile(r"[A-Za-z0-9.+:~-]{1,64}")
INSTALLED_RE = re.compile(r"(?:unknown|install|hold|deinstall|purge) ok installed")
# The image inspector currently compares linux/arm64; amd64 is also inspected to explain an architecture failure.
PACKAGE_ARCHITECTURES = {"arm64": "arm64", "amd64": "amd64"}
RECOGNISED = {
    "cuda": (re.compile(r"cuda-cudart-(\d{1,4})-(\d{1,4})"), "cuda-cudart-<major>-<minor>"),
    "tensorrt": (re.compile(r"libnvinfer(\d{1,4})"), "libnvinfer<major>"),
}

GZIP_MAGIC = b"\x1f\x8b"
ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"


class _Unreadable:
    def __init__(self, reason, code):
        self.reason = _ArchiveReason(reason, code)


class _Layer:
    def __init__(self):
        self.files, self.deleted, self.opaque, self.problem = {}, set(), set(), None


class _Prefixed:
    """A read-only stream that first returns bytes already read from `rest`, then the rest of it."""

    def __init__(self, head, rest):
        self.head, self.rest = head, rest

    def read(self, size=-1):
        if size is None or size < 0:
            data, self.head = self.head + self.rest.read(), b""
            return data
        if self.head:
            data, self.head = self.head[:size], self.head[size:]
            return data
        return self.rest.read(size)


class _Timeout(Exception):
    pass


class _Limit(Exception):
    pass


class _DuplicateJsonMember(ValueError):
    pass


class _DuplicateArchivePath(ValueError):
    pass


class _ExplicitPlatformConflict(ValueError):
    pass


_AMBIGUOUS_JSON = object()


def _unique_json_members(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise _DuplicateJsonMember()
        result[key] = value
    return result


class _ArchiveReason(str):
    """Human archive reason plus a stable code, without changing the reader's tuple."""

    def __new__(cls, reason, code):
        obj = super().__new__(cls, reason)
        obj.code = code
        return obj


class _LimitReason(_ArchiveReason):
    """A quota refusal survives the export process being stopped and must not trigger another export."""


class _Budget:
    def __init__(self):
        self.bytes, self.entries = 0, 0

    def keep(self, size=0):
        if size < 0 or self.bytes + size > MAX_STORED_BYTES:
            raise _Limit(f"retained image metadata exceeds {MAX_STORED_BYTES} bytes or has an invalid size")
        if self.entries >= MAX_RETAINED_ENTRIES:
            raise _Limit(f"retained image metadata exceeds {MAX_RETAINED_ENTRIES} entries")
        self.bytes += size
        self.entries += 1


def _norm(name):
    """A relative POSIX image path; backslashes are literal names, never directory separators."""
    if name.startswith("/") or "\\" in name or ".." in name.split("/"):
        return None
    return posixpath.normpath("/" + name).lstrip("/")


def _is_db_file(path):
    if path == STATUS:
        return True
    head, _, base = path.rpartition("/")
    return head == STATUS_D and bool(base) and not base.startswith(".wh.")


def _hides_db(target):
    """True when deleting `target` deletes the database or one of the directories that hold it."""
    return target in DB_DIRS or _is_db_file(target)


def _read_member(tf, member, path, budget):
    if member.size > MAX_DB_FILE:
        raise _Limit(f"/{path} is larger than {MAX_DB_FILE} bytes")
    budget.keep(member.size)
    f = tf.extractfile(member)
    data = f.read(MAX_DB_FILE + 1) if f else None
    if data is None or len(data) > MAX_DB_FILE:
        return _Unreadable(f"/{path} is larger than {MAX_DB_FILE} bytes or unreadable", "database_unreadable")
    return data


def _scan_layer(stream, mode, deadline, budget):
    layer = _Layer()
    with tarfile.open(fileobj=stream, mode=mode) as tf:
        for member in tf:
            if time.monotonic() > deadline:
                raise _Timeout()
            path = _norm(member.name)
            if not path:
                continue
            parent, base = posixpath.split(path)
            if base == ".wh..wh..opq":
                if not parent or parent in DB_DIRS:
                    budget.keep()
                    layer.opaque.add(parent)
            elif base.startswith(".wh."):
                target = posixpath.join(parent, base[4:])
                if _hides_db(target):
                    budget.keep()
                    layer.deleted.add(target)
            elif path in DB_DIRS:
                if not member.isdir():
                    layer.problem = _ArchiveReason(f"/{path} is not a directory in one of the image's layers",
                                                   "database_unreadable")
            elif _is_db_file(path):
                if path != STATUS and path not in layer.files and \
                        sum(1 for p in layer.files if p != STATUS) >= MAX_STATUS_D_FILES:
                    raise _Limit(f"more than {MAX_STATUS_D_FILES} files in /{STATUS_D}")
                if member.isfile():
                    layer.files[path] = _read_member(tf, member, path, budget)
                else:
                    budget.keep()
                    layer.files[path] = _Unreadable(f"/{path} is not a regular file in one of the image's layers",
                                                    "database_unreadable")
    return layer


def _blob(outer, member, deadline, budget):
    """One file of the outer archive: a layer, a small JSON document, or None (anything else)."""
    f = outer.extractfile(member)
    if f is None:
        return None
    head = f.read(PEEK)
    try:
        if head[:2] == GZIP_MAGIC:
            return _scan_layer(_Prefixed(head, f), "r|gz", deadline, budget)
        if head[:4] == ZSTD_MAGIC:
            return _Unreadable("a layer is zstd-compressed, which this tool cannot read with the Python standard library",
                               "layer_unreadable")
        if head[257:262] == b"ustar" or (len(head) >= 1024 and not head[:1024].strip(b"\0")):
            return _scan_layer(_Prefixed(head, f), "r|", deadline, budget)
    except (tarfile.TarError, EOFError, OSError, zlib.error):
        return _Unreadable("a layer could not be read as a tar archive", "layer_unreadable")
    if member.size <= MAX_JSON and head.lstrip()[:1] in (b"{", b"["):
        budget.keep(member.size)
        data = head + f.read(MAX_JSON)
        try:
            return {"json": json.loads(data.decode("utf-8"), object_pairs_hook=_unique_json_members)}
        except _DuplicateJsonMember:
            # Retain ambiguity separately from absent or unparseable metadata. A selected
            # manifest with repeated members must not fall through to another description.
            return {"json": _AMBIGUOUS_JSON}
        except (ValueError, UnicodeDecodeError, RecursionError):
            return None
    return None


def _digest_path(digest):
    if isinstance(digest, str) and re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
        return "blobs/sha256/" + digest.split(":", 1)[1]
    return None


INDEX_TYPES = ("application/vnd.oci.image.index.v1+json", "application/vnd.docker.distribution.manifest.list.v2+json")


def _has_explicit_platform(descriptor):
    platform = descriptor.get("platform")
    return (isinstance(platform, dict) and all(
        isinstance(value := platform.get(key), str) and value != "unknown"
        and re.fullmatch(r"[a-z0-9][a-z0-9_.-]{0,63}", value)
        for key in ("os", "architecture")))


def _from_index(doc, jsons, architecture, repeated, depth=0):
    """Layer paths of one unambiguous inspected platform in an OCI index, or None."""
    if doc is _AMBIGUOUS_JSON:
        raise _DuplicateJsonMember()
    if depth > 4 or not isinstance(doc, dict):
        return None
    if "layers" in doc:
        if not isinstance(doc["layers"], list):
            return None
        paths = [_digest_path(l.get("digest")) if isinstance(l, dict) else None for l in doc["layers"]]
        return paths if all(paths) else None
    manifests = doc.get("manifests")
    if not isinstance(manifests, list) or any(not isinstance(m, dict) or not _digest_path(m.get("digest"))
                                            for m in manifests):
        return None
    plat = [m for m in manifests if isinstance(m.get("platform"), dict)
            and m["platform"].get("os") == "linux" and m["platform"].get("architecture") == architecture]
    images = [m for m in manifests if not (isinstance(m.get("annotations"), dict)
                                           and m["annotations"].get("vnd.docker.reference.type") == "attestation-manifest")]
    if len(plat) > 1:
        raise _ExplicitPlatformConflict()
    # A populated index with only explicitly incompatible image platforms is negative evidence,
    # not missing metadata. Do not use an unbound legacy manifest to override that selection.
    if not plat and images and all(_has_explicit_platform(m) for m in images):
        raise _ExplicitPlatformConflict()
    # A nested index may omit its platform. A descriptor that names a different platform cannot be substituted.
    chosen = plat or ([images[0]] if len(images) == 1 and "platform" not in images[0] else [])
    for m in chosen:
        path = _digest_path(m["digest"])
        if path in repeated:
            raise _DuplicateArchivePath()
        sub = jsons.get(path)
        found = _from_index(sub, jsons, architecture, repeated, depth + 1)
        if found:
            return found
    return None


def _layer_order(jsons, architecture, repeated):
    """The image's layers, bottom first, as archive paths: from an OCI index, else from Docker's manifest.json."""
    if "index.json" in repeated:
        raise _DuplicateArchivePath()
    found = _from_index(jsons.get("index.json"), jsons, architecture, repeated)
    if found:
        return found
    if "manifest.json" in repeated:
        raise _DuplicateArchivePath()
    manifest = jsons.get("manifest.json")
    if manifest is _AMBIGUOUS_JSON:
        raise _DuplicateJsonMember()
    if isinstance(manifest, list) and len(manifest) == 1 and isinstance(manifest[0], dict):
        layers = manifest[0].get("Layers")
        if isinstance(layers, list) and all(isinstance(x, str) for x in layers):
            return [_norm(x) for x in layers]
    return None


def read_archive(stream, deadline=None, architecture="arm64"):
    """The package database of the image in a `docker image save` stream: (text, paths, reason).

    `text` is the merged database (status first, then status.d files by name), `paths` the files it came from, and
    `reason` says why there is none. Never raises on a malformed archive.
    """
    deadline = deadline or time.monotonic() + SAVE_TIMEOUT
    blobs, jsons, links = {}, {}, {}
    seen, repeated = set(), set()
    budget = _Budget()
    try:
        with tarfile.open(fileobj=stream, mode="r|") as outer:
            for member in outer:
                if time.monotonic() > deadline:
                    raise _Timeout()
                name = _norm(member.name)
                if not name:
                    continue
                budget.keep()
                # Outer TAR paths name evidence objects; repeated names are ambiguous even if
                # their retained data looks the same. Only selected paths will refuse evidence.
                if name in seen:
                    repeated.add(name)
                seen.add(name)
                if member.issym():
                    target = posixpath.normpath(posixpath.join(posixpath.dirname(name), member.linkname))
                    links[name] = None if target.startswith(("..", "/")) else target
                elif member.islnk():
                    links[name] = _norm(member.linkname)
                elif member.isfile():
                    found = _blob(outer, member, deadline, budget)
                    if isinstance(found, dict):
                        jsons[name] = found["json"]
                    elif found is not None:
                        blobs[name] = found
    except _Timeout:
        return None, [], _ArchiveReason(f"reading the image archive took longer than {int(SAVE_TIMEOUT)} seconds",
                                       "export_timeout")
    except _Limit as exc:
        return None, [], _LimitReason(str(exc), "archive_limit")
    except (tarfile.TarError, EOFError, OSError, zlib.error):
        return None, [], _ArchiveReason("the exported image is not a readable tar archive", "archive_unreadable")

    try:
        order = _layer_order(jsons, architecture, repeated)
    except _DuplicateArchivePath:
        return None, [], _ArchiveReason(
            "the exported archive repeats a selected manifest or index path", "manifest_unusable")
    except _DuplicateJsonMember:
        return None, [], _ArchiveReason(
            "the exported archive has repeated JSON object members in its selected image manifest or index",
            "manifest_unusable")
    except _ExplicitPlatformConflict:
        return None, [], _ArchiveReason(
            "the exported archive names no single image for the inspected platform: "
            "explicit OCI platform selection is ambiguous or incompatible", "manifest_unusable")
    if not order:
        return None, [], _ArchiveReason(
            "the exported archive names no single image and its layers (no usable index.json or manifest.json)",
            "manifest_unusable")
    state = {}
    removed_database_entry = False
    for path in order:
        for _ in range(8):
            if path in repeated or path not in links:
                break
            path = links[path]
        if path in repeated:
            return None, [], _ArchiveReason(
                "the exported archive repeats a selected layer or link target path", "layer_unavailable")
        layer = blobs.get(path)
        if isinstance(layer, _Unreadable):
            return None, [], layer.reason
        if not isinstance(layer, _Layer):
            return None, [], _ArchiveReason(
                "a layer the manifest names is missing from the archive or is not a tar archive",
                "layer_unavailable")
        entries_before = len(state)
        for d in layer.opaque:
            state = {p: v for p, v in state.items() if d and not p.startswith(d + "/")}
        for t in layer.deleted:
            state = {p: v for p, v in state.items() if p != t and not p.startswith(t + "/")}
        # A marker alone proves nothing; it must actually remove a retained path.
        removed_database_entry |= len(state) < entries_before
        state.update(layer.files)
        if layer.problem:
            return None, [], layer.problem
    bad = [v.reason for v in state.values() if isinstance(v, _Unreadable)]
    if bad:
        return None, [], bad[0]
    paths = ([STATUS] if STATUS in state else []) + sorted(p for p in state if p != STATUS)
    if not paths:
        if removed_database_entry:
            return None, [], _ArchiveReason(
                "the image has no Debian package database after a layer whiteout or opaque marker "
                "removed a retained database entry", "database_removed_by_whiteout")
        return None, [], _ArchiveReason("the image has no Debian package database (/var/lib/dpkg/status or status.d)",
                                       "database_absent")
    text = "\n\n".join(state[p].decode("utf-8", errors="replace") for p in paths)
    return text, ["/" + p for p in paths], None


def _parse_status(text, architecture):
    """Return installed rows and whether repeated evidence fields or identities made the database ambiguous."""
    package_architecture = PACKAGE_ARCHITECTURES.get(architecture)
    if package_architecture is None:
        return [], False
    installed, seen_packages = [], set()
    for stanza in re.split(r"\n\s*\n", text or ""):
        fields, seen = {}, {}
        for line in stanza.splitlines():
            if line[:1] in (" ", "\t") or ":" not in line:
                continue
            key, _, value = line.partition(":")
            key = key.strip()
            # Evidence headers cannot have competing values in one stanza.
            # Check case variants too; do not mistake continuation lines for headers.
            folded = key.lower()
            if folded in {"package", "version", "status", "architecture"}:
                if folded in seen:
                    return [], True
                seen[folded] = value.strip()
            fields.setdefault(key, value.strip())
        # Each package/architecture identity has one stanza in a coherent status database.
        # Include case variants when detecting repeats, but retain the existing canonical
        # header requirement for a positive installed observation.
        identity = seen.get("package")
        if identity and seen.get("architecture") == package_architecture and PACKAGE_RE.fullmatch(identity):
            # Detect repeats before filtering installed rows, including removed or incomplete ones.
            if identity in seen_packages:
                return [], True
            seen_packages.add(identity)
        name, version, status = fields.get("Package"), fields.get("Version"), fields.get("Status", "")
        if (name and version and fields.get("Architecture") == package_architecture
                and INSTALLED_RE.fullmatch(status) and PACKAGE_RE.fullmatch(name)
                and VERSION_RE.fullmatch(version)):
            installed.append((name, version))
    return installed, False


def parse_status(text, architecture="arm64"):
    """Installed packages matching the inspected image: [(name, version)], safe names and versions only."""
    installed, _ = _parse_status(text, architecture)
    return installed


def upstream(version):
    """A Debian version without its epoch and revision: 1:12.6.68-1 gives 12.6.68."""
    version = re.sub(r"^\d+:", "", version)
    return version.rsplit("-", 1)[0] if "-" in version else version


def _numbers(text):
    m = re.match(r"(\d{1,9}(?:\.\d{1,9}){0,5})", text)
    return tuple(int(p) for p in m.group(1).split(".")) if m else ()


def runtime_versions(text, paths, architecture="arm64"):
    """{"cuda": entry, "tensorrt": entry}: each the version observed from recognised packages, or why there is none."""
    installed, ambiguous = _parse_status(text, architecture)
    if ambiguous:
        return {key: {"value": None, "packages": [], "database": paths,
                      "reason": "the image's package database repeats a package evidence field or package identity",
                      "reason_code": "database_unreadable"} for key in RECOGNISED}
    out = {}
    for key, (pattern, shape) in RECOGNISED.items():
        packages, inconsistent = [], []
        for name, version in installed:
            m = pattern.fullmatch(name)
            if not m:
                continue
            want = tuple(int(g) for g in m.groups())
            (packages if _numbers(upstream(version))[:len(want)] == want else inconsistent).append(
                {"name": name, "version": version})
        entry = {"database": paths, "packages": sorted(packages + inconsistent, key=lambda p: p["name"])}
        values = sorted({upstream(p["version"]) for p in packages})
        if inconsistent:
            entry.update(value=None, reason="a recognised package's version does not match the version in its name",
                         reason_code="package_version_inconsistent")
        elif len(values) > 1:
            entry.update(value=None, reason="several installed packages give different versions: " + ", ".join(values),
                         reason_code="package_versions_ambiguous")
        elif values:
            entry.update(value=values[0], reason=None)
        else:
            entry.update(value=None, reason=f"no installed {shape} package in the image's package database",
                         reason_code="package_absent")
        out[key] = entry
    return out


def read_image_packages(ref, runner, architecture=None):
    """Export the local image with `docker image save` and read its runtime packages.

    Returns {"cuda": entry, "tensorrt": entry}. Each entry has `value` (a version or None) and `reason`; a
    missing version also carries a stable `reason_code`. The runner must offer `stream(argv, consume, timeout)`;
    one that does not reads as not established, never as absent.
    """
    stream = getattr(runner, "stream", None)

    def unknown(reason, code):
        return {k: {"value": None, "reason": str(reason), "reason_code": code, "packages": [], "database": []}
                for k in RECOGNISED}

    if architecture not in PACKAGE_ARCHITECTURES:
        return unknown("the image's package database was not read: its package architecture is not established",
                       "architecture_unknown")
    if stream is None:
        return unknown("the image's package database was not read: this runner cannot stream an image export",
                       "stream_unavailable")
    last = None
    for argv in (["docker", "image", "save", ref],
                 ["docker", "image", "save", "--platform", "linux/" + architecture, ref]):
        start = time.monotonic()
        r, got = stream(argv, lambda f: read_archive(f, start + SAVE_TIMEOUT, architecture), SAVE_TIMEOUT)
        last = r
        if r.timed_out:
            return unknown(f"the image's package database was not read: 'docker image save' took longer than "
                           f"{int(SAVE_TIMEOUT)} seconds", "export_timeout")
        if got is not None and isinstance(got[2], _LimitReason):
            return unknown(got[2], got[2].code)
        if r.returncode == 0 and got is not None:
            text, paths, reason = got
            if reason:
                return unknown(reason, getattr(reason, "code", "archive_unreadable"))
            return runtime_versions(text, paths, architecture)
    why = safe.clean((last.stderr or "").strip()[-200:]) or "no output"
    return unknown(f"the image's package database was not read: 'docker image save' failed ({why})", "export_failed")
