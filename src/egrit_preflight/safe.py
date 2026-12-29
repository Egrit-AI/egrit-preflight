"""Small helpers for handling untrusted input: JSON from a registry or an image, files named on the command line,
and text that came from a container before it reaches a terminal."""

import json
import os
import re
import stat
from pathlib import Path

MAX_FILE_BYTES = 1024 * 1024
# Control characters other than tab and newline, including ESC (so no terminal escape sequence survives).
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


def clean(text):
    """Make text safe to print: control characters become '?'."""
    return _CONTROL.sub("?", str(text))


def loads(text):
    """json.loads that returns None instead of raising on malformed or absurdly nested input."""
    try:
        return json.loads(text)
    except (ValueError, TypeError, RecursionError):
        return None


def as_str(value, limit=200):
    """A short, printable string, or None if the value is not a string."""
    return clean(value)[:limit] if isinstance(value, str) else None


def _static_os_assignment(line):
    """One inert os-release assignment, without shell expansion or concatenation."""
    field = re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=(.*)", line)
    if not field:
        return False
    value = field.group(1)
    if "\t" in value:
        return False
    if value.startswith("'"):
        # Single quotes keep their contents literal.
        return re.fullmatch(r"'[^']*'", value) is not None
    if value.startswith('"'):
        # Quoted literal shell-special characters are fine, but unescaped
        # dollar/backtick would denote expansion rather than a static value.
        return re.fullmatch(r'"(?:[^"\\$`]|\\.)*"', value) is not None
    # An unquoted value is one token. A backslash may quote a literal next
    # character; other whitespace, quotes and shell metacharacters are not
    # part of a static unquoted os-release value.
    index = 0
    while index < len(value):
        char = value[index]
        if char == "\\":
            index += 2
            if index > len(value):
                return False
        elif char.isspace() or char in "\"'`$;|&<>(){}[]*?~!#":
            return False
        else:
            index += 1
    return True


def _assignment_padding(line):
    """Remove outside horizontal padding, retaining escaped trailing spaces."""
    line = line.lstrip(" \t")
    end = len(line)
    while end and line[end - 1] in " \t":
        start = end - 1
        while start and line[start - 1] == "\\":
            start -= 1
        if (end - 1 - start) % 2:
            break
        end -= 1
    return line[:end]


def os_release_assignment_lines(text):
    """Lexical os-release records; None denotes invalid record delimiters."""
    if not isinstance(text, str):
        return None
    lines = []
    raw_lines = text.split("\n")
    for index, raw in enumerate(raw_lines):
        line = raw.removesuffix("\r") if index < len(raw_lines) - 1 else raw
        if any(not char.isprintable() and char != "\t" for char in line):
            return None
        trimmed = _assignment_padding(line)
        if trimmed and not trimmed.startswith("#"):
            lines.append(trimmed)
    return lines


def os_release_id(text):
    """Read one complete ID assignment, returning (value, number of attempts).

    This is lexical only: never expand or execute a shell assignment. Count
    competing malformed delimiter spellings, but do not accept them as ID.
    """
    lines = os_release_assignment_lines(text)
    if lines is None:
        return None, 0
    assignments = [line for line in lines if re.match(r"ID[ \t]*=", line)]
    attempts = len(assignments)
    if (attempts != 1 or not assignments[0].startswith("ID=")
            or not all(_static_os_assignment(line) for line in lines)):
        return None, attempts
    value = assignments[0][3:]
    if len(value) >= 2 and value[0] in ('"', "'") and value[-1] == value[0]:
        value = value[1:-1]
    return (value if re.fullmatch(r"[a-z0-9._-]+", value) else None), attempts


def device_tree_model(raw, *, identity=False):
    """One printable UTF-8 model string with at most one native or saved terminator.

    Identity consumers may trim ordinary surrounding spaces but must not
    truncate the value or turn malformed bytes into a different board name.
    Display-only carrier/inventory readers retain their existing bounds.
    """
    if not isinstance(raw, bytes):
        return None
    for terminator in (b"\x00", b"\r\n", b"\n"):
        if raw.endswith(terminator):
            raw = raw.removesuffix(terminator)
            break
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return None
    if text and not text.isprintable():
        return None
    if identity:
        text = text.strip(" ")
        if len(text) > 200:
            return None
    return text


def read_small_file(path, limit=MAX_FILE_BYTES):
    """Bytes of a regular file of at most `limit` bytes. Refuses FIFOs, devices and directories without blocking."""
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError("not a regular file")
        data = os.read(fd, limit + 1)
        while len(data) <= limit:
            more = os.read(fd, limit + 1 - len(data))
            if not more:
                break
            data += more
    finally:
        os.close(fd)
    if len(data) > limit:
        raise OSError(f"file is larger than {limit} bytes")
    return data


class OutsideRootError(OSError):
    """A resolved input path leaves its declared inspected filesystem."""


def resolve_inside(root, relative):
    """Resolve a path under root, rejecting escaped alternate-root paths (not a race-safe open)."""
    path = os.path.join(str(root), relative.lstrip("/"))
    real, base = os.path.realpath(path), os.path.realpath(str(root))
    if base != "/" and os.path.commonpath([base, real]) != base:
        raise OutsideRootError("link leads out of the inspected root")
    return real


def read_inside(root, relative, limit=MAX_FILE_BYTES):
    """Read within the declared filesystem, refusing a link that leads out of an alternate root."""
    return read_small_file(resolve_inside(root, relative), limit=limit)


def read_model_bytes(root, relative, limit=65536):
    """Read model bytes within the inspected root, preserving live-root reads.

    This is resolved-path containment, not a race-safe filesystem open.
    """
    if Path(root) == Path("/"):
        return read_small_file(Path(root) / relative.lstrip("/"), limit=limit)
    return read_inside(root, relative, limit=limit)


def output_path_problem(path):
    """Why a report cannot be written to `path`, or None. Checked before any work is done."""
    if os.path.islink(path):
        return f"{path} is a symbolic link; refusing to write through it"
    if os.path.exists(path) and not os.path.isfile(path):
        return f"{path} exists and is not a regular file"
    parent = os.path.dirname(os.path.abspath(path))
    if not os.path.isdir(parent):
        return f"directory {parent} does not exist"
    if not os.access(parent, os.W_OK | os.X_OK):
        return f"directory {parent} is not writable"
    return None


def write_private(path, text):
    """Write text to `path` without following a symbolic link; a new file is created with mode 0600."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
