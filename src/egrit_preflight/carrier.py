"""Read-only, offline-safe carrier-board and peripheral discovery (NVIDIA & Antmicro)."""

from __future__ import annotations

import os
import re
import stat
from itertools import islice
from pathlib import Path

from . import safe
from .context import CONTAINER_MARKERS

# Known NVIDIA reference carriers (carrier board IDs, distinct from module IDs like p3767/p3701)
_NVIDIA_CARRIERS = {
    "p3768-0000": ("NVIDIA", "Jetson Orin Nano Developer Kit Carrier (p3768-0000)"),
    "p3737-0000": ("NVIDIA", "Jetson AGX Orin Developer Kit Carrier (p3737-0000)"),
    "p3509-0000": ("NVIDIA", "Jetson Xavier NX Developer Kit Carrier (p3509-0000)"),
    "p3449-0000": ("NVIDIA", "Jetson Nano Developer Kit Carrier (p3449-0000)"),
}

# Known Antmicro carriers
_ANTMICRO_COMPATIBLES = {
    "antmicro,jetson-orin-baseboard": ("Antmicro", "Jetson Orin Baseboard"),
}


def _fact(value, source, reason="unavailable or unreadable"):
    return {
        "value": value,
        "source": source,
        "status": "observed" if value is not None else "unknown",
        "reason": None if value is not None else reason,
    }


def _read_bytes(root: Path, rel_path: str, limit: int = 4096):
    target = root / rel_path.lstrip("/")
    try:
        return safe.read_small_file(target, limit=limit), None
    except PermissionError:
        return None, "permission denied"
    except OSError:
        return None, "unavailable or unreadable"


def _read_text(root: Path, rel_path: str, limit: int = 4096):
    raw, err = _read_bytes(root, rel_path, limit=limit)
    if raw is None:
        return None, err
    text = raw.decode("utf-8", errors="replace").strip("\x00\n\r ")
    return (text if text else None), (None if text else "empty")


def _valid_compatible_token(token: bytes) -> bool:
    if not re.fullmatch(rb"[!-~]+", token):
        return False
    if token.startswith(b"nvidia,"):
        return all(token[len(b"nvidia,"):].split(b"+"))
    return True


def _read_compatible(root: Path):
    failures = {}
    observations = []
    for path in ("/proc/device-tree/compatible", "/sys/firmware/devicetree/base/compatible"):
        raw, err = _read_bytes(root, path, limit=4096)
        if raw is not None:
            if not raw.strip(b"\x00 \t\r\n"):
                err = "empty compatible list"
            else:
                # Never turn invalid bytes or padding into a recognised board ID.
                # Some saved observations omit the final NUL; interior empties are invalid.
                raw_items = raw.removesuffix(b"\x00").split(b"\x00")
                if all(_valid_compatible_token(item) for item in raw_items):
                    observations.append(([item.decode("ascii") for item in raw_items], path))
                    continue
                err = "malformed compatible list"
        failures.setdefault(err, path)
    if observations:
        primary_items, primary_path = observations[0]
        primary_ids = _compatible_carrier_ids(primary_items)
        for alternate_items, _ in observations[1:]:
            alternate_ids = _compatible_carrier_ids(alternate_items)
            if primary_ids and alternate_ids and primary_ids != alternate_ids:
                return [], primary_path, "conflicting carrier IDs across device-tree aliases"
        return primary_items, primary_path, None
    # Prefer a concrete access failure or empty property over a missing alias.
    reason = next(reason for reason in ("permission denied", "malformed compatible list",
                                      "empty compatible list", "unavailable or unreadable")
                  if reason in failures)
    return [], failures[reason], reason


def _compatible_carrier_ids(compatibles: list[str]):
    candidates = set()
    for compat in compatibles:
        if compat in _ANTMICRO_COMPATIBLES:
            candidates.add(compat)
        if compat.startswith("nvidia,"):
            board_ids = compat[len("nvidia,"):].split("+")
            candidates.update(_NVIDIA_CARRIERS.keys() & board_ids)

    return candidates


def _read_model(root, path, *, limit=4096):
    raw, _ = _read_bytes(root, path, limit=limit)
    if raw is None:
        return None
    # Device-tree strings normally have one terminating NUL. Also accept
    # a single line ending in saved observations, not concatenated fields.
    for terminator in (b"\x00", b"\r\n", b"\n"):
        if raw.endswith(terminator):
            raw = raw.removesuffix(terminator)
            break
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return None
    return text if text and text.isprintable() else None


def _identify_carrier(models: list[str], compatibles: list[str]):
    """Return a configured carrier only when explicit compatible IDs agree."""
    candidates = _compatible_carrier_ids(compatibles)
    if not candidates:
        return None, "no recognised carrier ID in device-tree compatible"

    # Keep each alias separate: two partial texts cannot form one model.
    # A complete model can contradict a compatible but never establish it.
    model_ids = set()
    for model in models:
        model_tokens = set(re.findall(r"[a-z0-9-]+", model.lower()))
        model_ids.update(_NVIDIA_CARRIERS.keys() & model_tokens)
        if {"antmicro", "baseboard"} <= model_tokens:
            model_ids.add("antmicro,jetson-orin-baseboard")
    if len(candidates | model_ids) != 1:
        return None, "conflicting configured carrier identities"

    carrier_id = candidates.pop()
    profiles = {**_NVIDIA_CARRIERS, **_ANTMICRO_COMPATIBLES}
    vendor, name = profiles[carrier_id]
    return {"vendor": vendor, "name": name, "id": carrier_id}, None


def _discover_eeproms(root, entries):
    eeproms = []
    for dev in entries:
        eeprom_path = dev / "eeprom"
        # Device directories may be sysfs aliases, but an attribute must
        # itself be a regular file, not a symlink to unrelated metadata.
        try:
            if not stat.S_ISREG(eeprom_path.lstat().st_mode):
                continue
        except OSError:
            # Unreadable metadata cannot establish this attribute's presence.
            # It does not erase independently observed entries in the listing.
            continue
        rel = ("/" + str(eeprom_path.relative_to(root))
               if re.fullmatch(r"[0-9]{1,5}-[0-9a-f]{4}", dev.name) else None)
        eeproms.append({"path": rel, "status": "observed", "presence_only": True})
    return eeproms


def _public_id(value, pattern):
    """Keep the sysfs spelling only when it matches the field's identifier format."""
    return value if value is not None and re.fullmatch(pattern, value) else None


def _read_pcie_id(root, name, field, digits):
    raw, _ = _read_bytes(root, f"sys/bus/pci/devices/{name}/{field}", limit=32)
    # A sysfs ID is a complete hexadecimal token, not text to trim.
    match = (re.fullmatch(rb"(0x[0-9a-fA-F]{%d})(?:\r?\n)?" % digits, raw)
             if raw is not None else None)
    return match.group(1).decode("ascii") if match else None


def _discover_pcie(root, entries):
    return [{"slot": _public_id(dev.name, r"[0-9a-f]{4}:[0-9a-f]{2}:[0-1][0-9a-f]\.[0-7]"),
             "vendor": _read_pcie_id(root, dev.name, "vendor", 4),
             "device": _read_pcie_id(root, dev.name, "device", 4),
             "class": _read_pcie_id(root, dev.name, "class", 6)}
            for dev in entries]


def _usb_id_value(raw):
    # A captured sysfs ID must be one complete hexadecimal token. No
    # stripped padding, multiple line endings, or replacement characters.
    match = re.fullmatch(rb"([0-9a-fA-F]{4})(?:\r?\n)?", raw) if raw is not None else None
    return match.group(1).decode("ascii") if match else None


def _discover_usb(root, entries):
    devices = []
    for dev in entries:
        vid, _ = _read_bytes(root, f"sys/bus/usb/devices/{dev.name}/idVendor")
        pid, _ = _read_bytes(root, f"sys/bus/usb/devices/{dev.name}/idProduct")
        # Keep the existing distinction between USB device entries and
        # entries with neither ID available; never use stripped bytes as an ID.
        if not any(raw and raw.strip(b"\x00\n\r ") for raw in (vid, pid)):
            continue
        devices.append({"bus_id": _public_id(dev.name, r"(?:usb[0-9]{1,3}|[0-9]{1,3}-[0-9]{1,3}(?:\.[0-9]{1,3}){0,6})"),
                        "idVendor": _usb_id_value(vid),
                        "idProduct": _usb_id_value(pid)})
    return devices


def _discover_storage(root, entries):
    devices = []
    for dev in entries:
        if dev.name.startswith(("loop", "ram", "zram")):
            continue
        name = _public_id(dev.name,
                          r"(?:nvme[0-9]{1,5}(?:c[0-9]{1,5})?n[0-9]{1,5}|mmcblk[0-9]{1,5}(?:boot[01]|rpmb)?"
                          r"|(?:sd|vd|xvd)[a-z]{1,3}|(?:dm-|md|nbd|sr)[0-9]{1,5})")
        devices.append({"name": name})
    return devices


def _discover_network(root, entries):
    ifaces = []
    for dev in entries:
        if dev.name == "lo":
            continue
        raw, _ = _read_bytes(root, f"sys/class/net/{dev.name}/operstate", limit=32)
        # Accept one complete state, not a known token recovered by stripping
        # padding or binary separators from an ambiguous capture.
        status = (re.fullmatch(rb"(unknown|notpresent|down|lowerlayerdown|testing|dormant|up)(?:\r?\n)?", raw)
                  if raw is not None else None)
        operstate = status.group(1).decode("ascii") if status else None
        # Names can encode a MAC address or a site label. Keep the device row.
        name = dev.name if re.fullmatch(r"(?:eth|wlan|can|usb)[0-9]{1,3}", dev.name) else None
        ifaces.append({"name": name, "operstate": operstate})
    return ifaces


def _discover_video(root, entries):
    return [{"device": _public_id(dev.name, r"video[0-9]{1,3}")} for dev in entries]


def _dt_status_value(raw):
    if raw is None:
        return None
    # Accept the device-tree string delimiter, or a single line ending in
    # a saved observation. Do not recover a status by stripping padding.
    for terminator in (b"\x00", b"\r\n", b"\n"):
        if raw.endswith(terminator):
            raw = raw.removesuffix(terminator)
            break
    try:
        value = raw.decode("utf-8")
    except UnicodeDecodeError:
        return None
    if value in {"ok", "okay", "disabled", "reserved", "fail"}:
        return value
    # The reason is board-specific; never emit it as part of the receipt.
    if value.startswith("fail-"):
        suffix = value[len("fail-"):]
        if suffix and suffix.isprintable() and suffix == suffix.strip():
            return "fail"
    return None


def _discover_dt_node_statuses(root, entries):
    nodes = []
    for entry in entries:
        try:
            if not entry.is_dir():
                continue
        except OSError:
            # The directory enumeration remains evidence; this entry's kind is unknown.
            continue
        try:
            # The node directory may be an alias; its status leaf must be
            # a real attribute, not a symlink to unrelated bytes.
            metadata = (entry / "status").lstat()
        except FileNotFoundError:
            continue
        except OSError:
            # Do not confuse an inaccessible status attribute with an absent one.
            raw = None
        else:
            if not stat.S_ISREG(metadata.st_mode):
                continue
            # Metadata established the attribute, even if its payload cannot be read.
            raw, _ = _read_bytes(root, f"proc/device-tree/{entry.name}/status")
        name = _public_id(entry.name, r"(?:pcie|usb|i2c|spi|ethernet|camera|serial|gpio|mmc)(?:@[0-9a-f]{1,16})?")
        nodes.append({"node": name, "status": _dt_status_value(raw)})
    return nodes


_ENTRY_LIMIT = 256


def _scan_directory(root, source, reader, scope):
    """Report the number of visible directory entries before device filtering."""
    count = None
    reason = None
    values = []
    try:
        with os.scandir(root / source.lstrip("/")) as listing:
            names = [entry.name for entry in islice(listing, _ENTRY_LIMIT + 1)]
        if len(names) > _ENTRY_LIMIT:
            reason = "directory entry limit exceeded"
        else:
            directory = root / source.lstrip("/")
            values = reader(root, [directory / name for name in sorted(names)])
            count = len(names)
    except PermissionError:
        reason = "permission denied"
    except OSError:
        reason = "unavailable or unreadable"
    return values, dict(_fact(count, source, reason), scope=scope)


def collect_carrier_discovery(root: Path = Path("/")) -> dict:
    """Collect read-only, offline-safe carrier-board and peripheral evidence."""
    root = Path(root)
    models = [model for path in ("/proc/device-tree/model", "/sys/firmware/devicetree/base/model")
              if (model := _read_model(root, path)) is not None]
    compatibles, compat_src, read_error = _read_compatible(root)

    carrier_info, reason = _identify_carrier(models, compatibles)
    carrier_fact = _fact(carrier_info, compat_src, read_error or reason)
    if carrier_info is not None:
        carrier_fact["status"] = "declared"

    scope = "host-or-unestablished"
    for marker in CONTAINER_MARKERS:
        try:
            (root / marker).stat()
        except OSError:
            continue
        scope = "container"
        break
    sources = {
        "eeproms": ("/sys/bus/i2c/devices", _discover_eeproms),
        "pcie": ("/sys/bus/pci/devices", _discover_pcie),
        "usb": ("/sys/bus/usb/devices", _discover_usb),
        "storage": ("/sys/block", _discover_storage),
        "network": ("/sys/class/net", _discover_network),
        "video": ("/sys/class/video4linux", _discover_video),
        "dt_node_statuses": ("/proc/device-tree", _discover_dt_node_statuses),
    }
    listings = {}
    enumeration = {}
    for name, (source, reader) in sources.items():
        listings[name], enumeration[name] = _scan_directory(root, source, reader, scope)

    return {
        "schema_version": 1,
        "enumeration": enumeration,
        "scope": scope,
        "device_tree": {
            # Raw model/compatible strings and build paths can contain site identifiers.
            "node_statuses": listings["dt_node_statuses"],
        },
        "carrier": carrier_fact,
        "eeproms": listings["eeproms"],
        "peripherals": {
            "pcie": listings["pcie"],
            "usb": listings["usb"],
            "storage": listings["storage"],
            "network": listings["network"],
            "video": listings["video"],
        },
    }
