"""Read-only, offline-safe carrier-board and peripheral discovery (NVIDIA & Antmicro)."""

from __future__ import annotations

import os
from pathlib import Path

from . import safe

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


def _read_compatible(root: Path):
    for path in ("/proc/device-tree/compatible", "/sys/firmware/devicetree/base/compatible"):
        raw, err = _read_bytes(root, path, limit=4096)
        if raw is not None:
            items = [s.decode("utf-8", errors="replace").strip() for s in raw.split(b"\x00") if s.strip()]
            if items:
                return items, path, None
    return [], "/proc/device-tree/compatible", "unavailable or unreadable"


def _identify_carrier(model: str | None, compatibles: list[str]):
    """Identify carrier board separately from module; never infer carrier from module alone."""
    for compat in compatibles:
        if compat in _ANTMICRO_COMPATIBLES:
            vendor, name = _ANTMICRO_COMPATIBLES[compat]
            return {"vendor": vendor, "name": name, "id": compat}, "device-tree compatible"
        for cid, (vendor, name) in _NVIDIA_CARRIERS.items():
            if cid in compat:
                return {"vendor": vendor, "name": name, "id": cid}, "device-tree compatible"

    if model:
        low = model.lower()
        if "antmicro" in low and "baseboard" in low:
            return {"vendor": "Antmicro", "name": model, "id": "antmicro-baseboard"}, "/proc/device-tree/model"
        for cid, (vendor, name) in _NVIDIA_CARRIERS.items():
            if cid in low:
                return {"vendor": vendor, "name": name, "id": cid}, "/proc/device-tree/model"

    return None, "carrier not identified in device-tree model or compatible (module-only or generic DT)"


def _discover_eeproms(root: Path):
    """Read-only check of exposed sysfs I2C EEPROMs; no arbitrary bus scanning, no serial/MAC export."""
    i2c_dir = root / "sys/bus/i2c/devices"
    if not i2c_dir.is_dir():
        return []
    eeproms = []
    try:
        entries = sorted(i2c_dir.iterdir(), key=lambda p: p.name)
    except OSError:
        return []
    for dev in entries:
        eeprom_path = dev / "eeprom"
        if not eeprom_path.exists():
            continue
        rel = "/" + str(eeprom_path.relative_to(root))
        raw, err = _read_bytes(root, rel, limit=256)
        if raw is None:
            eeproms.append({"path": rel, "status": "unknown", "reason": err})
        else:
            eeproms.append({"path": rel, "status": "observed", "bytes_read": len(raw)})
    return eeproms


def _discover_pcie(root: Path):
    pci_dir = root / "sys/bus/pci/devices"
    if not pci_dir.is_dir():
        return []
    devices = []
    try:
        entries = sorted(pci_dir.iterdir(), key=lambda p: p.name)
    except OSError:
        return []
    for dev in entries:
        vendor, _ = _read_text(root, f"sys/bus/pci/devices/{dev.name}/vendor")
        device, _ = _read_text(root, f"sys/bus/pci/devices/{dev.name}/device")
        cls, _ = _read_text(root, f"sys/bus/pci/devices/{dev.name}/class")
        devices.append({"slot": dev.name, "vendor": vendor, "device": device, "class": cls})
    return devices


def _discover_usb(root: Path):
    usb_dir = root / "sys/bus/usb/devices"
    if not usb_dir.is_dir():
        return []
    devices = []
    try:
        entries = sorted(usb_dir.iterdir(), key=lambda p: p.name)
    except OSError:
        return []
    for dev in entries:
        vid, _ = _read_text(root, f"sys/bus/usb/devices/{dev.name}/idVendor")
        pid, _ = _read_text(root, f"sys/bus/usb/devices/{dev.name}/idProduct")
        if vid is None and pid is None:
            continue
        product, _ = _read_text(root, f"sys/bus/usb/devices/{dev.name}/product")
        devices.append({"bus_id": dev.name, "idVendor": vid, "idProduct": pid, "product": product})
    return devices


def _discover_storage(root: Path):
    block_dir = root / "sys/block"
    if not block_dir.is_dir():
        return []
    devices = []
    try:
        entries = sorted(block_dir.iterdir(), key=lambda p: p.name)
    except OSError:
        return []
    for dev in entries:
        if dev.name.startswith(("loop", "ram", "zram")):
            continue
        devices.append({"name": dev.name})
    return devices


def _discover_network(root: Path):
    """Enumerate network interfaces without exporting MAC addresses."""
    net_dir = root / "sys/class/net"
    if not net_dir.is_dir():
        return []
    ifaces = []
    try:
        entries = sorted(net_dir.iterdir(), key=lambda p: p.name)
    except OSError:
        return []
    for dev in entries:
        if dev.name == "lo":
            continue
        operstate, _ = _read_text(root, f"sys/class/net/{dev.name}/operstate")
        ifaces.append({"name": dev.name, "operstate": operstate})
    return ifaces


def _discover_video(root: Path):
    v4l_dir = root / "sys/class/video4linux"
    if not v4l_dir.is_dir():
        return []
    devices = []
    try:
        entries = sorted(v4l_dir.iterdir(), key=lambda p: p.name)
    except OSError:
        return []
    for dev in entries:
        name, _ = _read_text(root, f"sys/class/video4linux/{dev.name}/name")
        devices.append({"device": dev.name, "name": name})
    return devices


def _discover_dt_node_statuses(root: Path):
    dt_dir = root / "proc/device-tree"
    if not dt_dir.is_dir():
        return []
    nodes = []
    try:
        entries = sorted(dt_dir.iterdir(), key=lambda p: p.name)
    except OSError:
        return []
    for entry in entries:
        if not entry.is_dir():
            continue
        status_file = entry / "status"
        if status_file.exists():
            val, _ = _read_text(root, f"proc/device-tree/{entry.name}/status")
            if val is not None:
                nodes.append({"node": entry.name, "status": val})
    return nodes


def collect_carrier_discovery(root: Path = Path("/")) -> dict:
    """Collect read-only, offline-safe carrier-board and peripheral evidence."""
    root = Path(root)
    model, model_err = _read_text(root, "/proc/device-tree/model")
    compatibles, compat_src, compat_err = _read_compatible(root)
    dts_filename, dts_err = _read_text(root, "/proc/device-tree/nvidia,dtsfilename")

    carrier_info, carrier_reason_or_src = _identify_carrier(model, compatibles)
    if carrier_info is not None:
        carrier_fact = _fact(carrier_info, carrier_reason_or_src)
    else:
        carrier_fact = _fact(None, "/proc/device-tree", carrier_reason_or_src)

    in_container = (root / ".dockerenv").exists() or (root / "run/.containerenv").exists()

    return {
        "schema_version": 1,
        "scope": "container" if in_container else "host-or-unestablished",
        "device_tree": {
            "model": _fact(model, "/proc/device-tree/model", model_err or "unavailable or unreadable"),
            "compatible": _fact(compatibles if compatibles else None, compat_src, compat_err or "unavailable or unreadable"),
            "dts_filename": _fact(dts_filename, "/proc/device-tree/nvidia,dtsfilename", dts_err or "unavailable or unreadable"),
            "node_statuses": _discover_dt_node_statuses(root),
        },
        "carrier": carrier_fact,
        "eeproms": _discover_eeproms(root),
        "peripherals": {
            "pcie": _discover_pcie(root),
            "usb": _discover_usb(root),
            "storage": _discover_storage(root),
            "network": _discover_network(root),
            "video": _discover_video(root),
        },
    }
