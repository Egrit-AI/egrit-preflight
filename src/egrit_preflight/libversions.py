"""CUDA, TensorRT, cuDNN and VPI versions on a system without dpkg-query (#265).

Some Jetson images, such as those built with Yocto, have no dpkg. The installed libraries still carry a version in
their file names (libcudnn.so.9.3.0), and a CUDA install may carry version.json or version.txt. Only names and small
files in the fixed folders below are read. No library is loaded and no command is run, because loading a library runs
its code. A name or a file states a version; it does not show what a program loads. Nothing found is not evidence that
nothing is installed: other folders, such as the Nix store, are not searched.
"""

import json
import os
import re
import stat
from pathlib import Path

from . import safe

MAX_ENTRIES = 50000
SYSTEM_DIRS = ("usr/lib/aarch64-linux-gnu", "usr/lib", "usr/lib64")
CUDA_LIB_DIRS = ("lib", "lib64", "targets/aarch64-linux/lib", "targets/sbsa-linux/lib")
VPI_LIB_DIRS = ("lib/aarch64-linux-gnu", "lib", "lib64")
CUDA_DIR = re.compile(r"cuda(?:-[0-9]{1,3}\.[0-9]{1,3})?", re.ASCII)
VPI_DIR = re.compile(r"vpi[0-9]{0,3}", re.ASCII)
VERSION = r"[0-9]{1,4}(?:\.[0-9]{1,6}){1,4}"
VERSION_TEXT = re.compile(rf"CUDA Version ({VERSION})", re.ASCII)
# Library name, and how many parts NVIDIA's package version has. A file name with fewer is a partial version.
LIBRARIES = {"cuda": ("libcudart", 3), "tensorrt": ("libnvinfer", 4), "cudnn": ("libcudnn", 4), "vpi": ("libnvvpi", 3)}
ABSENT = "dpkg-query is not present on this system"
NOTHING_FOUND = ("no recognised library or version file was found in the folders searched, which does not "
                 "show that the software is absent")
# The reason when every source was read and none named the runtime, as opposed to denied or conflicting.
SILENT = f"{ABSENT}; {NOTHING_FOUND}"


class _Unreadable(Exception):
    pass


def _inside(root, path):
    """The real folder, or None when it is missing or a link leads out of an alternate root. One that cannot be
    looked at is not missing."""
    real = os.path.realpath(path)
    base = os.path.realpath(root)
    if base != "/" and os.path.commonpath([base, real]) != base:
        return None
    try:
        return real if stat.S_ISDIR(os.stat(real).st_mode) else None
    except (FileNotFoundError, NotADirectoryError):
        return None
    except OSError as exc:
        raise _Unreadable("a searched folder could not be read") from exc


def _entries(folder):
    found = []
    try:
        with os.scandir(folder) as entries:
            for entry in entries:
                if len(found) == MAX_ENTRIES:
                    raise _Unreadable("a searched folder has too many entries")
                found.append(entry)
    except OSError as exc:
        raise _Unreadable("a searched folder could not be read") from exc
    return found


def _installs(root, parent, pattern):
    """Install folders such as /usr/local/cuda-12.6, as (shown path, real path)."""
    real = _inside(root, root / parent)
    if real is None:
        return []
    names = sorted(entry.name for entry in _entries(real) if pattern.fullmatch(entry.name))
    pairs = [(f"{parent}/{name}", _inside(root, root / parent / name)) for name in names]
    return [(shown, folder) for shown, folder in pairs if folder]


def _is_elf(path):
    try:
        with open(path, "rb") as stream:
            return stream.read(4) == b"\x7fELF"
    except OSError as exc:
        raise _Unreadable("a matching library file could not be read") from exc


def _library_versions(root, library, folders):
    """({version: shown path}, whether a file named only a major version). Links are ignored: they shorten it."""
    name = re.compile(rf"{library}\.so\.([0-9]{{1,4}}(?:\.[0-9]{{1,6}}){{0,4}})", re.ASCII)
    versions, major_only, seen = {}, False, set()
    for shown, folder in folders:
        real = _inside(root, folder)
        if real is None or real in seen:
            continue
        seen.add(real)
        for entry in _entries(real):
            match = name.fullmatch(entry.name)
            if not match or not entry.is_file(follow_symlinks=False) or not _is_elf(entry.path):
                continue
            if "." in match.group(1):
                versions.setdefault(match.group(1), f"/{shown}/{entry.name}")
            else:
                major_only = True
    return versions, major_only


def _unique_version_fields(pairs):
    document = {}
    for key, value in pairs:
        if key in document:
            raise ValueError("repeated field in CUDA version file")
        document[key] = value
    return document


def _read_version_json(path):
    # An ambiguous file is not a version receipt, even when the repeated values agree.
    document = json.loads(safe.read_small_file(path, limit=65536).decode("utf-8"),
                          object_pairs_hook=_unique_version_fields)
    values = []
    # cuda_cudart is the runtime the package query names; cuda is the toolkit release it came with.
    for key in ("cuda_cudart", "cuda"):
        if key in document:
            value = document[key]["version"]
            if not isinstance(value, str) or not re.fullmatch(VERSION, value, re.ASCII):
                raise ValueError(key)
            values.append(value)
    if not values:
        raise ValueError("no CUDA version")
    return values


def _read_version_txt(path):
    match = VERSION_TEXT.fullmatch(safe.read_small_file(path, limit=4096).decode("ascii").strip())
    if not match:
        raise ValueError("not a CUDA version line")
    return [match.group(1)]


def _cuda_files(root, installs):
    """([(shown path, [versions, preferred first])], whether a version file was present but unusable)."""
    found, unusable = [], False
    for shown, folder in installs:
        for name, reader in (("version.json", _read_version_json), ("version.txt", _read_version_txt)):
            path = os.path.join(folder, name)
            if not os.path.lexists(path):
                continue
            real = os.path.realpath(path)
            try:
                if _inside(root, os.path.dirname(real)) is None:
                    raise ValueError("outside the root")
                found.append((f"/{shown}/{name}", reader(real)))
            except (OSError, ValueError, TypeError, KeyError, RecursionError):
                unusable = True
    return found, unusable


def _unknown(source, reason):
    return {"value": None, "source": source, "status": "unknown", "reason": f"{ABSENT}; {reason}"}


def _known(key, value, source, basis):
    return {"value": value, "source": source, "status": "observed", "reason": None, "basis": basis,
            "partial": value.count(".") + 1 < LIBRARIES[key][1]}


def _short(version):
    return tuple(int(part) for part in version.split(".")[:2])


def library_version(key, root=Path("/")):
    """One runtime's version as an inventory fact, with the `basis` it rests on, or unknown with the reason."""
    root = Path(root)
    library = LIBRARIES[key][0]
    source = f"{library} file name" + (" or CUDA version file" if key == "cuda" else "")
    files, unusable = [], False
    try:
        folders = [(name, root / name) for name in SYSTEM_DIRS]
        if key == "cuda":
            installs = _installs(root, "usr/local", CUDA_DIR)
            folders += [(f"{shown}/{name}", Path(real) / name) for shown, real in installs for name in CUDA_LIB_DIRS]
            files, unusable = _cuda_files(root, installs)
        elif key == "vpi":
            installs = _installs(root, "opt/nvidia", VPI_DIR)
            folders += [(f"{shown}/{name}", Path(real) / name) for shown, real in installs for name in VPI_LIB_DIRS]
        versions, major_only = _library_versions(root, library, folders)
    except _Unreadable as exc:
        return _unknown(source, str(exc))
    except OSError:
        return _unknown(source, "a searched folder could not be read")
    if len(versions) > 1:
        return _unknown(source, "several different versions were found")
    if len({_short(value) for _, values in files for value in values} | {_short(value) for value in versions}) > 1:
        return _unknown(source, "the library file name and the CUDA version files disagree, or the files do")
    if versions:
        (value, path), = versions.items()
        return _known(key, value, f"library file name {path}", "library-file-name")
    if unusable:
        return _unknown(source, "a CUDA version file was present but could not be read as one")
    if len({values[0] for _, values in files}) > 1:
        return _unknown(source, "the CUDA version files disagree")
    if files:
        path, values = files[0]
        return _known(key, values[0], f"CUDA version file {path}", "cuda-version-file")
    if major_only:
        return _unknown(source, "the library file name gives only a major version")
    return _unknown(source, NOTHING_FOUND)
