"""Read-only evidence of an update client on a board without Nix, such as a Yocto image (#268).

Looks for the fixed files RAUC, SWUpdate and Mender keep, and for the slot the kernel command line names. Nothing is
run: no client, no D-Bus call, no bootloader query. A marker file shows that a client was installed or configured,
not that it works; a declared slot is a line in a configuration file, not a partition that holds a bootable system.
Slot, artifact and product names never reach the result: states and counts only. File locations are the clients'
usual ones, written from memory on 2026-12-23 and not checked against a board; RAUC's configuration directories
and `rauc.slot=` were checked against its reference on 2026-12-24, and its own test configuration is read correctly
once its relative device paths are made absolute. The rules for RAUC's slot sections were
read from RAUC's reference and its source on 2026-12-23; a configuration RAUC itself would refuse is ambiguous here.
"""

import posixpath
import re

from . import safe

SCHEMA_VERSION = 2  # 1 was never released: it could not say which slot stands beside the booted one.
SCOPE = ("Marker and configuration files visible to this process. No update client was run. A declared slot is a "
         "configuration entry, not a bootable system, and nothing here shows that an update or a rollback works.")
# RAUC loads system.conf from the first of these directories that holds one (its reference, read 2026-12-24).
RAUC_CONFIGS = ("/etc/rauc/system.conf", "/run/rauc/system.conf", "/usr/lib/rauc/system.conf")
CMDLINE = "/proc/cmdline"
MARKERS = {
    "swupdate": {"sw_versions": "/etc/sw-versions", "hwrevision": "/etc/hwrevision", "config": "/etc/swupdate.cfg"},
    "mender": {"artifact_info": "/etc/mender/artifact_info", "config": "/etc/mender/mender.conf",
               "device_type": "/var/lib/mender/device_type"},
}
FILE_STATES = {"observed", "missing", "denied", "malformed", "error"}
CONFIG_MAX_BYTES = 256 * 1024
MAX_SLOTS = 64
SECTION = re.compile(r"\[([A-Za-z0-9_.-]{1,96})\]")
SLOT = re.compile(r"slot\.([A-Za-z0-9_-]{1,48})\.([0-9]{1,3})")
KEY = re.compile(r"[A-Za-z0-9-]{1,64}")
BOOTNAME = re.compile(r"[A-Za-z0-9_-]{1,32}")
DEVICE = re.compile(r"/[!-~]{1,255}")
SLOT_TYPES = {"raw", "ext4", "ubifs", "ubivol", "nand", "nor", "vfat", "jffs2", "boot-emmc", "boot-mbr-switch",
              "boot-gpt-switch", "boot-raw-fallback"}
# These hold a bootloader in a region or boot partition of a device. Several may name one device, and none is a system
# to roll back to, whatever its boot name.
REGION_TYPES = {"boot-mbr-switch", "boot-gpt-switch", "boot-raw-fallback"}
BOOTLOADER_TYPES = REGION_TYPES | {"boot-emmc"}
SIZE = re.compile(r"[0-9]{1,18}[KMGT]?")
# The keys RAUC reads from a slot section; it refuses any other, so a misspelt one is not passed over here.
SLOT_KEYS = {"description", "device", "type", "extra-mkfs-opts", "bootname", "parent", "allow-mounted", "readonly",
             "install-same", "force-install-same", "ignore-checksum", "extra-mount-opts", "resize", "region-start",
             "region-size", "size-limit", "efi-loader", "efi-cmdline"}
# RAUC's own list, and whether the backend can select another slot. noop reports success and does nothing.
BOOTLOADERS = {"barebox": True, "grub": True, "uboot": True, "efi": True, "custom": True, "noop": False}
BY_LINK = {"LABEL=": "/dev/disk/by-label/", "PARTLABEL=": "/dev/disk/by-partlabel/", "PARTUUID=": "/dev/disk/by-partuuid/",
           "UUID=": "/dev/disk/by-uuid/"}
ROOT_KEYS = ("root=", "systemd.verity_root_data=", "systemd.verity_root_hash=")
BOOLEANS = {"true": True, "1": True, "false": False, "0": False}


def _text(root, path, limit=CONFIG_MAX_BYTES, encoding="ascii"):
    """(text, state): observed with clean text, else missing, denied, malformed or error with None."""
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
        text = raw.decode(encoding)
    except UnicodeDecodeError:
        return None, "malformed"
    if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]|\r(?!\n)", text):
        return None, "malformed"
    return text.replace("\r\n", "\n"), "observed"


def _sections(text):
    """{section: {key: value}}, or None if a section or key is repeated or a line is neither."""
    sections, current = {}, None
    for line in text.split("\n"):
        line = line.strip(" \t")
        if not line or line[0] == "#":
            continue
        header = SECTION.fullmatch(line)
        if header:
            if header.group(1) in sections:
                return None
            current = sections[header.group(1)] = {}
            continue
        key, sep, value = line.partition("=")
        key = key.strip(" \t")
        if current is None or not sep or not KEY.fullmatch(key) or key in current:
            return None
        current[key] = value.strip(" \t")
    return sections


def _device(path):
    """One spelling of a device path. posixpath alone would keep two leading slashes; UUIDs ignore case."""
    path = posixpath.normpath("/" + path.lstrip("/"))
    return path.lower() if path.startswith((BY_LINK["UUID="], BY_LINK["PARTUUID="])) else path


def _shared_device(slots):
    """Whether a slot's device is also another's. Bootloader slots may share one among themselves."""
    systems = [slot["device"] for slot in slots if not slot["bootloader"]]
    return len(set(systems)) != len(systems) or bool(set(systems) & {s["device"] for s in slots if s["bootloader"]})


def _rauc_slots(text):
    """[slot] from a RAUC system configuration, or None if it is incomplete, contradictory or ambiguous.

    A slot has its class, device, parent, bootname and whether an update may write it."""
    sections = _sections(text)
    if sections is None or not all(sections.get("system", {}).get(key) for key in ("compatible", "bootloader")):
        return None
    switches = BOOTLOADERS.get(sections["system"]["bootloader"])
    if switches is None or (sections["system"]["bootloader"] == "custom"
                            and not sections.get("handlers", {}).get("bootloader-custom-backend")):
        return None
    slots, numbers = {}, set()
    for name, keys in sections.items():
        if name != "slot" and not name.startswith("slot."):
            continue
        match = SLOT.fullmatch(name)
        number = match and (match.group(1), int(match.group(2)))
        readonly = BOOLEANS.get(keys.get("readonly", "false"))
        region = keys.get("type", "raw") in REGION_TYPES
        if (not match or not set(keys) <= SLOT_KEYS or number in numbers or len(slots) == MAX_SLOTS or readonly is None
                or not DEVICE.fullmatch(keys.get("device", "")) or keys.get("type", "raw") not in SLOT_TYPES
                or (region and not all(SIZE.fullmatch(keys.get(key, "")) for key in ("region-start", "region-size")))
                or ("bootname" in keys and ("parent" in keys or not BOOTNAME.fullmatch(keys["bootname"])))):
            return None
        numbers.add(number)
        slots[name[len("slot."):]] = {"class": match.group(1), "device": _device(keys["device"]),
                                      "bootloader": keys.get("type") in BOOTLOADER_TYPES, "parent": keys.get("parent"),
                                      "bootname": keys.get("bootname"), "writable": switches and not readonly,
                                      "group": None}
    for first in slots:
        name = first
        seen = {name}
        while slots[name]["parent"] is not None:
            name = slots[name]["parent"]
            if name not in slots or name in seen:
                return None
            seen.add(name)
        # The boot name that selects this slot: its own, or that of the slot it belongs to.
        slots[first]["group"] = slots[name]["bootname"]
    bootnames = [slot["bootname"] for slot in slots.values() if slot["bootname"] is not None]
    if len(set(bootnames)) != len(bootnames) or _shared_device(slots.values()):
        return None
    return list(slots.values())


def _root_devices(text):
    """The device paths a kernel command line names as the root file system, in the spelling a slot would use."""
    found = set()
    for word in text.replace('"', "").split():
        for key in ROOT_KEYS:
            if word.startswith(key):
                value = word[len(key):]
                for prefix, folder in BY_LINK.items():
                    if value.startswith(prefix):
                        value = folder + value[len(prefix):]
                if value.startswith("/"):
                    found.add(_device(value))
    return found


def _booted_slot(root, live, slots):
    """The one `rauc.slot=` value on the kernel command line, with how it was established."""
    text, state = _text(root, CMDLINE, limit=8192)
    if text is None:
        return None, state
    values = [word[len("rauc.slot="):] for word in text.split() if word.startswith("rauc.slot=")]
    if "rauc.external" in text or "root=/dev/nfs" in text.split():
        return None, "ambiguous"  # RAUC then treats the system as booted from outside its slots.
    if not values:
        return None, "missing"
    if len(values) != 1 or not BOOTNAME.fullmatch(values[0]):
        return None, "ambiguous"
    # A root file system on the device of a slot outside the booted one's group contradicts the slot name. A device no
    # slot declares, such as a mapped one, does not.
    if _root_devices(text) & {slot["device"] for slot in slots or () if slot["group"] != values[0]}:
        return None, "ambiguous"
    # Under an alternate root the file is a copy, not the command line this kernel booted with.
    return values[0], "observed" if live else "declared"


def _rauc(root, live):
    result = {"config": "missing", "slots": None, "bootable_slots": None, "largest_bootable_class": None,
              "booted_slot": {"state": "unknown", "declared_in_config": None, "alternatives": None}}
    for path in RAUC_CONFIGS:
        # Only the first file found counts, as for RAUC: one that cannot be read is not passed over for the next.
        text, state = _text(root, path, encoding="utf-8")
        if state != "missing":
            break
    result["config"] = state
    slots = None
    if text is not None:
        slots = _rauc_slots(text)
        if slots is None:
            result["config"] = "ambiguous"
        else:
            per_class = {}
            for slot in slots:
                if slot["bootname"] is not None:
                    per_class[slot["class"]] = per_class.get(slot["class"], 0) + 1
            result.update(slots=len(slots), bootable_slots=sum(per_class.values()),
                          largest_bootable_class=max(per_class.values(), default=0))
    booted, booted_state = _booted_slot(root, live, slots)
    result["booted_slot"]["state"] = booted_state
    if booted is not None and slots is not None:
        found = [slot for slot in slots if slot["bootname"] == booted]
        result["booted_slot"]["declared_in_config"] = bool(found)
        # Slots an update could write while the booted one stays as it is: same class, own boot name, own device.
        result["booted_slot"]["alternatives"] = sum(
            1 for slot in slots if found and slot is not found[0] and slot["class"] == found[0]["class"]
            and slot["bootname"] is not None and slot["writable"] and not slot["bootloader"])
    return result


def _count(value, low, high):
    return type(value) is int and low <= value <= high


def shows_second_slot(section):
    """Whether a saved `update_clients` section shows a bootable alternative to the booted RAUC slot.

    The record comes from a file, so every field must be of this version, present, in range and consistent."""
    if (not isinstance(section, dict) or set(section) != {"schema_version", "scope", "detected", "clients"}
            or type(section["schema_version"]) is not int or section["schema_version"] != SCHEMA_VERSION
            or not isinstance(section["scope"], str) or not isinstance(section["clients"], dict)
            or set(section["clients"]) != {"rauc", *MARKERS}):
        return False
    clients = section["clients"]
    for client, markers in MARKERS.items():
        states = clients[client]
        if (not isinstance(states, dict) or set(states) != set(markers)
                or not all(isinstance(state, str) and state in FILE_STATES for state in states.values())):
            return False
    rauc = clients["rauc"]
    booted = rauc.get("booted_slot") if isinstance(rauc, dict) else None
    if (not isinstance(booted, dict)
            or set(rauc) != {"config", "slots", "bootable_slots", "largest_bootable_class", "booted_slot"}
            or set(booted) != {"state", "declared_in_config", "alternatives"}):
        return False
    return (rauc["config"] == "observed" and section["detected"] == _detected(clients) and booted["state"] in ("observed", "declared")
            and booted["declared_in_config"] is True
            and _count(rauc["slots"], 2, MAX_SLOTS)
            and _count(rauc["bootable_slots"], 2, rauc["slots"])
            and _count(rauc["largest_bootable_class"], 2, rauc["bootable_slots"])
            and _count(booted["alternatives"], 1, rauc["largest_bootable_class"] - 1))


def _detected(clients):
    """The clients with a file that is present, whether or not it could be used."""
    states = {name: [value["config"]] if name == "rauc" else value.values() for name, value in clients.items()}
    return [name for name in sorted(states) if {"observed", "malformed", "ambiguous"} & set(states[name])]


def collect_update_clients(root="/"):
    """Which update clients' files are visible, and what RAUC's configuration declares. Nothing is run."""
    live = str(root) == "/"
    clients = {"rauc": _rauc(root, live)}
    for client, markers in MARKERS.items():
        clients[client] = {name: _text(root, path)[1] for name, path in markers.items()}
    return {"schema_version": SCHEMA_VERSION,
            "scope": SCOPE if live else SCOPE + " Read under an alternate root, not this system.",
            "detected": _detected(clients), "clients": clients}
