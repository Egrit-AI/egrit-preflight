"""Bounded declarations from the visible system nix.conf, not effective cache trust (#222)."""

import base64
import binascii
import errno
import ipaddress
import os
import re
import stat
from pathlib import Path
from urllib.parse import urlsplit

MAX_CONFIG_BYTES = 64 * 1024
MAX_VALUES = 256
SETTINGS = {"substituters", "extra-substituters", "trusted-public-keys", "extra-trusted-public-keys"}
OLD_SETTINGS = {"binary-caches", "extra-binary-caches", "binary-cache-public-keys",
                "extra-binary-cache-public-keys"}
KEY_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")


class _Uncertain(Exception):
    """A fixed state only; never interpolate source text into a receipt."""


def _read_config(root, etc):
    """No symlink traversal, includes, blocking special files or arbitrary paths."""
    if not (hasattr(os, "O_DIRECTORY") and hasattr(os, "O_NOFOLLOW")
            and os.open in os.supports_dir_fd and os.stat in os.supports_dir_fd
            and os.stat in os.supports_follow_symlinks):
        raise _Uncertain("unknown")
    flags = os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
    descriptors = []
    try:
        # Open the chosen root itself without following a symlink, then resolve
        # only directory-relative names under that descriptor. A symlink root
        # must not turn an alternate-root receipt into a read from elsewhere.
        if Path(etc) != Path(root) / "etc":
            raise _Uncertain("ambiguous")
        descriptors.append(os.open(root, flags | os.O_DIRECTORY))
        descriptors.append(os.open("etc", flags | os.O_DIRECTORY, dir_fd=descriptors[-1]))
        descriptors.append(os.open("nix", flags | os.O_DIRECTORY, dir_fd=descriptors[-1]))
        descriptors.append(os.open("nix.conf", flags | getattr(os, "O_NONBLOCK", 0),
                                   dir_fd=descriptors[-1]))
        fd = descriptors[-1]
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise _Uncertain("ambiguous")
        if info.st_size > MAX_CONFIG_BYTES:
            raise _Uncertain("over-limit")
        data = bytearray()
        while len(data) <= MAX_CONFIG_BYTES:
            chunk = os.read(fd, MAX_CONFIG_BYTES + 1 - len(data))
            if not chunk:
                break
            data.extend(chunk)
        if len(data) > MAX_CONFIG_BYTES:
            raise _Uncertain("over-limit")
        # A short read or changing source cannot establish even a file declaration.
        # Compare the opened regular file and its current directory entry; never
        # follow a replacement symlink. Ignore atime (our read can update it).
        def version(st):
            return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)

        try:
            after = os.fstat(fd)
            named = os.stat("nix.conf", dir_fd=descriptors[-2], follow_symlinks=False)
            # An unchanged leaf in a renamed directory is no longer the
            # visible system declaration. Rebind both directory entries,
            # rejecting substituted symlinks without following them.
            nix_named = os.stat("nix", dir_fd=descriptors[1], follow_symlinks=False)
            etc_named = os.stat("etc", dir_fd=descriptors[0], follow_symlinks=False)
            root_named = os.stat(root, follow_symlinks=False)
            for directory_fd, directory_named in zip(descriptors[:3], (root_named, etc_named, nix_named)):
                opened = os.fstat(directory_fd)
                if (not stat.S_ISDIR(directory_named.st_mode)
                        or (opened.st_dev, opened.st_ino) != (directory_named.st_dev, directory_named.st_ino)):
                    raise _Uncertain("ambiguous")
        except OSError:
            raise _Uncertain("ambiguous") from None
        if (len(data) != info.st_size or version(info) != version(after)
                or not stat.S_ISREG(named.st_mode) or version(after) != version(named)):
            raise _Uncertain("ambiguous")
        return bytes(data)
    finally:
        for descriptor in reversed(descriptors):
            os.close(descriptor)


def _host(value):
    # Never export user info, ports, paths, queries, fragments, or unparsed values.
    if not value.isascii() or any(ord(ch) < 33 or ord(ch) == 127 for ch in value) or "?" in value:
        raise _Uncertain("malformed")
    try:
        parsed = urlsplit(value)
        _ = parsed.port
        host = parsed.hostname
        if (parsed.scheme not in ("http", "https") or not host or parsed.username is not None
                or parsed.password is not None or parsed.query or parsed.fragment or "%" in host):
            raise ValueError
        try:
            return ipaddress.ip_address(host).compressed
        except ValueError:
            if len(host) > 253 or not all(LABEL.fullmatch(label) for label in host.split(".")):
                raise ValueError
            return host
    except ValueError:
        raise _Uncertain("malformed") from None


def _parse(raw):
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise _Uncertain("malformed") from None
    # A continuation/include could change which assignment applies. Do not guess.
    declarations = {}
    for raw_line in text.split("\n"):
        # Nix tokenizes configuration with ASCII space, tab, LF and CR.
        # Do not turn Unicode whitespace into evidence of a declaration.
        line = raw_line.partition("#")[0].strip(" \t\r")
        if not line:
            continue
        fields = re.split(r"[ \t\r]+", line)
        if chr(92) in line or fields[0] in {"include", "!include"}:
            raise _Uncertain("ambiguous")
        if len(fields) < 2 or fields[1] != "=" or not re.fullmatch(r"[a-zA-Z0-9_-]+", fields[0]):
            raise _Uncertain("malformed")
        name, _, *tokens = fields
        if name in OLD_SETTINGS:
            raise _Uncertain("ambiguous")
        if name not in SETTINGS:
            continue
        if name in declarations:
            raise _Uncertain("ambiguous")
        if len(tokens) > MAX_VALUES:
            raise _Uncertain("over-limit")
        declarations[name] = tokens

    def values_for(name):
        if name not in declarations and "extra-" + name not in declarations:
            return None
        base, extra = declarations.get(name, []), declarations.get("extra-" + name, [])
        # Apply the bound to the combined roster before projecting or
        # coalescing names. Repeated values still count as input evidence.
        if len(base) + len(extra) > MAX_VALUES:
            raise _Uncertain("over-limit")
        return base + extra

    urls = values_for("substituters")
    keys = values_for("trusted-public-keys")
    hosts = sorted({_host(value) for value in urls}) if urls is not None else None
    names = None
    if keys is not None:
        seen = {}
        for value in keys:
            name, separator, encoded = value.partition(":")
            try:
                if not separator or not KEY_NAME.fullmatch(name):
                    raise ValueError
                key = base64.b64decode(encoded, validate=True)
                if len(key) != 32:
                    raise ValueError
            except (ValueError, binascii.Error):
                raise _Uncertain("malformed") from None
            if name in seen and seen[name] != key:
                raise _Uncertain("ambiguous")
            seen[name] = key
        names = sorted(seen)
    return hosts, names


def inspect_cache_configuration(root, etc):
    """Report explicit file declarations; no defaults, includes, user/env overrides or trust check."""
    receipt = {
        "scope": "visible-system-nix-conf" if Path(root) == Path("/") else "alternate-root-system-nix-conf",
        "state": "unknown", "substituter_hosts": None, "trusted_key_names": None,
        "effective_configuration_verified": False, "cache_trust_verified": False,
    }
    try:
        hosts, names = _parse(_read_config(root, etc))
    except _Uncertain as exc:
        return dict(receipt, state=str(exc))
    except FileNotFoundError:
        return dict(receipt, state="missing")
    except PermissionError:
        return dict(receipt, state="denied")
    except OSError as exc:
        return dict(receipt, state="ambiguous" if exc.errno in (errno.ELOOP, errno.ENOTDIR) else "error")
    return dict(receipt, state="observed", substituter_hosts=hosts, trusted_key_names=names)
