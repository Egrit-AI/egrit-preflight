"""Read-only evidence of an update client on a board without Nix, such as a Yocto image (#268).

Looks for the fixed files RAUC, SWUpdate and Mender keep, and for the slot the kernel command line names. Nothing is
run: no client, no D-Bus call, no bootloader query. A marker file shows that a client was installed or configured,
not that it works; a declared slot is a line in a configuration file, not a partition that holds a bootable system.
Slot, artifact and product names never reach the result: states and counts only. File locations are the clients'
usual ones, written from memory on 2026-12-23 and not checked against each client's documentation or a board.
"""

import re

from . import safe

SCHEMA_VERSION = 1
SCOPE = ("Marker and configuration files visible to this process. No update client was run. A declared slot is a "
         "configuration entry, not a bootable system, and nothing here shows that an update or a rollback works.")
RAUC_CONFIG = "/etc/rauc/system.conf"
CMDLINE = "/proc/cmdline"
MARKERS = {
    "swupdate": {"sw_versions": "/etc/sw-versions", "hwrevision": "/etc/hwrevision", "config": "/etc/swupdate.cfg"},
    "mender": {"artifact_info": "/etc/mender/artifact_info", "config": "/etc/mender/mender.conf",
               "device_type": "/var/lib/mender/device_type"},
}
CONFIG_MAX_BYTES = 256 * 1024
MAX_SLOTS = 64
SECTION = re.compile(r"\[([A-Za-z0-9_.-]{1,96})\]")
SLOT = re.compile(r"slot\.([A-Za-z0-9_-]{1,48})\.([0-9]{1,3})")
BOOTNAME = re.compile(r"[A-Za-z0-9_-]{1,32}")


def _text(root, path, limit=CONFIG_MAX_BYTES):
    """(text, state): observed with clean ASCII text, else missing, denied, malformed or error with None."""
    try:
        raw = safe.read_inside(root, path, limit=limit)
    except FileNotFoundError:
        return None, "missing"
    except NotADirectoryError:
        return None, "missing"
    except PermissionError:
        return None, "denied"
    except OSError:
        return None, "error"
    try:
        text = raw.decode("ascii")
    except UnicodeDecodeError:
        return None, "malformed"
    if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]|\r(?!\n)", text):
        return None, "malformed"
    return text.replace("\r\n", "\n"), "observed"


def _rauc_slots(text):
    """{(class, index): bootname or None} from a RAUC system configuration, or None if it is ambiguous."""
    slots, current, seen = {}, None, set()
    for line in text.split("\n"):
        line = line.strip()
        if not line or line[0] in "#;":
            continue
        header = SECTION.fullmatch(line)
        if header:
            name = header.group(1)
            if name in seen:
                return None
            seen.add(name)
            slot = SLOT.fullmatch(name)
            current = (slot.group(1), int(slot.group(2))) if slot else None
            if current is not None:
                if current in slots or len(slots) == MAX_SLOTS:
                    return None
                slots[current] = None
            continue
        if line.startswith("["):
            return None
        key, sep, value = line.partition("=")
        if current is not None and sep and key.strip() == "bootname":
            value = value.strip()
            if slots[current] is not None or not BOOTNAME.fullmatch(value):
                return None
            slots[current] = value
    bootnames = [name for name in slots.values() if name is not None]
    return None if len(set(bootnames)) != len(bootnames) else slots


def _booted_slot(root, live):
    """The one `rauc.slot=` value on the kernel command line, with how it was established."""
    text, state = _text(root, CMDLINE, limit=8192)
    if text is None:
        return None, state
    values = [word[len("rauc.slot="):] for word in text.split() if word.startswith("rauc.slot=")]
    if not values:
        return None, "missing"
    if len(values) != 1 or not BOOTNAME.fullmatch(values[0]):
        return None, "ambiguous"
    # Under an alternate root the file is a copy, not the command line this kernel booted with.
    return values[0], "observed" if live else "declared"


def _rauc(root, live):
    result = {"config": "missing", "slots": None, "bootable_slots": None, "largest_bootable_class": None,
              "booted_slot": {"state": "unknown", "declared_in_config": None}}
    text, state = _text(root, RAUC_CONFIG)
    result["config"] = state
    slots = None
    if text is not None:
        slots = _rauc_slots(text)
        if slots is None:
            result["config"] = "ambiguous"
        else:
            per_class = {}
            for (slot_class, _), bootname in slots.items():
                if bootname is not None:
                    per_class[slot_class] = per_class.get(slot_class, 0) + 1
            result.update(slots=len(slots), bootable_slots=sum(per_class.values()),
                          largest_bootable_class=max(per_class.values(), default=0))
    booted, booted_state = _booted_slot(root, live)
    result["booted_slot"]["state"] = booted_state
    if booted is not None and slots is not None:
        result["booted_slot"]["declared_in_config"] = booted in slots.values()
    return result


def collect_update_clients(root="/"):
    """Which update clients' files are visible, and what RAUC's configuration declares. Nothing is run."""
    live = str(root) == "/"
    clients = {"rauc": _rauc(root, live)}
    for client, markers in MARKERS.items():
        clients[client] = {name: _text(root, path)[1] for name, path in markers.items()}
    detected = [name for name, value in sorted(clients.items())
                if (value["config"] if name == "rauc" else None) in ("observed", "ambiguous")
                or (name != "rauc" and any(state in ("observed", "malformed") for state in value.values()))]
    return {"schema_version": SCHEMA_VERSION,
            "scope": SCOPE if live else SCOPE + " Read under an alternate root, not this system.",
            "detected": detected, "clients": clients}
