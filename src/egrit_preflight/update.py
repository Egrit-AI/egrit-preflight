"""Offline assessment of an update before it is delivered (#268).

Compares two declarations of what a board carries, the current one and the candidate: two
`nix path-info --json --recursive` exports, or two Yocto image manifests. With a saved
`device --inventory --json` record it also compares the delta with what that inventory observed
on the board: Nix staging space, generations and cache keys, or for manifests a RAUC slot configuration. Nothing here runs Nix or BitBake, opens a network connection, reads a store or
applies anything. Exports and manifests are declarations; no signature or hash is verified.
Names from the inputs never reach the result: counts, categories and digests only.
"""

import hashlib
import json
import re

from . import nix, safe, update_client
from . import outcomes as o

FORMAT = "egrit-preflight.update-assessment/1"
NIX = "nix-path-info"
YOCTO = "yocto-image-manifest"

EXPORT_MAX_BYTES = 64 * 1024 * 1024  # A system closure export carries hashes and signatures per path.
EXPORT_MAX_PATHS = 65536
EXPORT_MAX_REFERENCES = 2 * 1024 * 1024
MANIFEST_MAX_BYTES = 4 * 1024 * 1024
MANIFEST_MAX_PACKAGES = 32768
INVENTORY_MAX_BYTES = 8 * 1024 * 1024
SIGNATURES_MAX = 64

KEY_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
PACKAGE_FIELD_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9+._:~-]{0,255}")
SHA256_RE = re.compile(r"[0-9a-f]{64}")

# Name patterns for the layers a container or application update does not normally touch. A match
# means the change needs a check on the device; no match is a statement about names only.
_NOT_PLATFORM = re.compile(r"^linux-(pam|headers|libc-headers)(-|$)")
PLATFORM_LAYERS = (
    ("kernel", re.compile(r"^(linux|kernel)(-|$)|initrd|initramfs|kernel-modules?(-|$)")),
    ("bootloader", re.compile(r"u-boot|uefi|edk2|grub|systemd-boot|extlinux|cboot|optee|trusted-firmware|"
                              r"tegra-(boot|flash)")),
    ("firmware", re.compile(r"firmware|device-?tree|(^|-)dtbs?(-|$)")),
    # libnvme is an NVMe library in every NixOS system closure; libnvmedia is NVIDIA's.
    ("nvidia", re.compile(r"nvidia|l4t|tegra|cuda|cudnn|tensorrt|(^|-)vpi[0-9]*(-|$)|libnv(?!me(?![a-z]))|nvgpu|"
                          r"jetpack")),
)

LIMITATIONS = (
    "The exports or manifests are declarations by whoever produced them; no signature, hash or store "
    "database was checked, and nothing was fetched, staged or applied.",
    "Bytes are declared unpacked sizes, not download sizes, and space is a point-in-time observation, "
    "not a reservation.",
    "A retained generation link does not show that a rollback would boot.",
    "Platform layers are recognised by name only; a renamed kernel, bootloader or driver is not recognised.",
    "An inventory record is taken as supplied; it is not authenticated and may be stale.",
    "No NixOS or Yocto board has been tested with this command. The result is not a device result.",
)


class Refused(ValueError):
    """An input that cannot be assessed. The caller reports the reason and produces no assessment."""


def _sha256(data):
    return hashlib.sha256(data).hexdigest()


def _read(path, limit, what):
    try:
        return safe.read_small_file(path, limit=limit)
    except FileNotFoundError:
        raise Refused(f"{what}: file not found")
    except PermissionError:
        raise Refused(f"{what}: permission denied")
    except OSError:
        raise Refused(f"{what}: not a regular file of at most {limit} bytes")


def kind_of(raw):
    return NIX if raw.lstrip(b" \t\r\n")[:1] in (b"[", b"{") else YOCTO


def parse_export(raw, what):
    """Paths with references, declared size and signature key names from a path-info export."""
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=nix._unique_fields,
                          parse_constant=nix._reject_constant)
    except (ValueError, RecursionError):
        raise Refused(f"{what}: not valid JSON, or a repeated field")
    items = nix.export_items(data)
    if items is None:
        raise Refused(f"{what}: not a path-info export")
    if not items or len(items) > EXPORT_MAX_PATHS:
        raise Refused(f"{what}: no paths, or more than {EXPORT_MAX_PATHS}")
    infos, edges = {}, 0
    for key, info in items:
        path = nix._canonical_store_path(key)
        if path is None or path in infos or not isinstance(info, dict) or not isinstance(info.get("references"), list):
            raise Refused(f"{what}: an entry is not a canonical store path with references, or is repeated")
        # As in the inventory's reader: an explicit path must agree with its key.
        if "path" in info and nix._canonical_store_path(info["path"]) != path:
            raise Refused(f"{what}: an entry's path disagrees with its key")
        references = [nix._canonical_store_path(ref) for ref in info["references"]]
        edges += len(references)
        if None in references or len(set(references)) != len(references) or edges > EXPORT_MAX_REFERENCES:
            raise Refused(f"{what}: malformed, repeated or too many references")
        signatures = info.get("signatures", [])
        if signatures is None:
            signatures = []
        if not isinstance(signatures, list) or len(signatures) > SIGNATURES_MAX:
            raise Refused(f"{what}: malformed signatures")
        names = set()
        for signature in signatures:
            name, sep, value = signature.partition(":") if isinstance(signature, str) else ("", "", "")
            if not sep or not value or not KEY_NAME_RE.fullmatch(name):
                raise Refused(f"{what}: malformed signatures")
            names.add(name)
        infos[path] = {"references": references, "nar_size": nix._size(info.get("narSize")),
                       "key_names": names}
    return infos


def parse_manifest(raw, what):
    """Package name to (architecture, version) from a Yocto image manifest: `name arch version` per line."""
    try:
        text = raw.decode("ascii").replace("\r\n", "\n")
    except UnicodeDecodeError:
        raise Refused(f"{what}: not ASCII text")
    # Only spaces, tabs and line endings are separators in a text manifest.
    # str.split() also treats several ASCII control characters as whitespace.
    if re.search(r"[\x00-\x08\x0b-\x1f\x7f]", text):
        raise Refused(f"{what}: an unexpected control character in the manifest")
    lines = text.split("\n")
    packages = {}
    for line in lines:
        if not line.strip():
            continue
        fields = line.split()
        if len(fields) != 3 or not all(PACKAGE_FIELD_RE.fullmatch(field) for field in fields):
            raise Refused(f"{what}: a line is not 'name architecture version'")
        if fields[0] in packages:
            raise Refused(f"{what}: a package is listed twice")
        packages[fields[0]] = (fields[1], fields[2])
        if len(packages) > MANIFEST_MAX_PACKAGES:
            raise Refused(f"{what}: more than {MANIFEST_MAX_PACKAGES} packages")
    if not packages:
        raise Refused(f"{what}: no packages")
    return packages


def _load_record(raw, what):
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=nix._unique_fields,
                          parse_constant=nix._reject_constant)
    except (ValueError, RecursionError):
        data = None
    if not isinstance(data, dict):
        raise Refused(f"{what}: not a 'device --inventory --json' record")
    return data


def parse_inventory(raw, what):
    """The Nix facts of a saved `device --inventory --json` record."""
    try:
        value = _load_record(raw, what)["inventory"]["facts"]["nix"]["value"]
    except (KeyError, TypeError):
        raise Refused(f"{what}: not a 'device --inventory --json' record with Nix facts")
    return value if isinstance(value, dict) else {}


def parse_update_clients(raw, what):
    """The update-client evidence of a saved `device --inventory --json` record, and whether it was not a container.

    In a container the configuration can be the container's while the kernel command line is the host's."""
    record = _load_record(raw, what)
    section = _get(record, "update_clients")
    if not isinstance(_get(section, "clients"), dict):
        raise Refused(f"{what}: not a 'device --inventory --json' record with update-client evidence")
    # The two fields are written together; a record in which they disagree does not show where it was taken.
    outside = (_get(record, "inventory", "facts", "container", "value") is False
               and _get(record, "inventory", "context") == "unestablished")
    return section, outside


def _layers(names):
    counts = {layer: 0 for layer, _ in PLATFORM_LAYERS}
    for name in names:
        name = name.lower()
        if _NOT_PLATFORM.search(name):
            continue
        for layer, pattern in PLATFORM_LAYERS:
            if pattern.search(name):
                counts[layer] += 1
                break
    return counts


def _store_name(path):
    return path[len("/nix/store/") + 33:]


def _root_sha256(infos):
    """Digest of the one path nothing else in the export references, or None if there is not exactly one."""
    referenced = {ref for path, info in infos.items() for ref in info["references"] if ref != path}
    roots = [path for path in infos if path not in referenced]
    return _sha256(roots[0].encode("ascii")) if len(roots) == 1 else None


def _get(value, *keys):
    for key in keys:
        value = value.get(key) if isinstance(value, dict) else None
    return value


def _system_sha256(inventory):
    """The store path digest the inventory's current-system link names, directly or through a generation link."""
    digest = _get(inventory, "nixos", "referenced_system_store_path_sha256")
    number = _get(inventory, "nixos", "referenced_system_generation")
    # The inventory producer records a direct reference OR a generation link.
    # Both together are an ambiguous imported record, even if they happen to agree.
    if digest is not None and number is not None:
        return None
    if isinstance(digest, str) and SHA256_RE.fullmatch(digest):
        return digest
    generations = _get(inventory, "retained_system_generations", "generations")
    if (type(number) is not int or not 1 <= number <= 9999999999
            or not isinstance(generations, list)):
        return None
    found = [g for g in generations if isinstance(g, dict) and g.get("generation") == number]
    if len(found) == 1 and type(found[0].get("generation")) is int and found[0].get("state") == "observed":
        value = found[0].get("store_path_sha256")
        if isinstance(value, str) and SHA256_RE.fullmatch(value):
            return value
    return None


NEEDS_INVENTORY = "Supply the board's saved 'device --inventory --json' record with --inventory."


def _binding(check_id, declared_root, inventory, which, flag):
    if inventory is None:
        return o.check(check_id, o.UNKNOWN, f"No inventory taken {which} was supplied.",
                       remediation=f"Supply a 'device --inventory --json' record taken {which} with {flag}.")
    observed = _system_sha256(inventory)
    if declared_root is None or observed is None:
        return o.check(check_id, o.UNKNOWN,
                       "The export has no single root path." if declared_root is None
                       else "The inventory does not show which store path the current-system link names.")
    if observed == declared_root:
        return o.check(check_id, o.PASS, "The inventory's current-system link names the export's root path.",
                       evidence=o.DECLARED,
                       detail="A link is a reference; it does not show what booted or what the path contains.")
    return o.check(check_id, o.FAIL, "The inventory's current-system link names a different path from the "
                   "export's root.", evidence=o.DECLARED)


def _nix_checks(old, new, added, inventory, after):
    checks = []
    missing = {ref for info in new.values() for ref in info["references"] if ref not in new}
    if missing:
        checks.append(o.check("update.candidate_closure", o.UNKNOWN,
                              f"The candidate export references {len(missing)} path(s) it does not list.",
                              remediation="Export the whole closure with 'nix path-info --json --recursive'."))
    else:
        checks.append(o.check("update.candidate_closure", o.PASS,
                              "Every reference in the candidate export is listed in it.", evidence=o.DECLARED,
                              detail="Declared graph only; the store database and contents were not checked."))
    sizes = [new[path]["nar_size"] for path in added]
    added_bytes = None if missing or None in sizes else sum(sizes)

    available = _get(inventory, "staging_space", "store", "available_bytes")
    store_state = _get(inventory, "staging_space", "store", "state")
    if inventory is None:
        checks.append(o.check("update.staging_space", o.UNKNOWN, "No inventory was supplied.",
                              remediation=NEEDS_INVENTORY))
    elif added_bytes is None:
        checks.append(o.check("update.staging_space", o.UNKNOWN,
                              "The size of the added paths is not fully declared."))
    elif store_state != "observed" or type(available) is not int or available < 0:
        checks.append(o.check("update.staging_space", o.UNKNOWN,
                              "The inventory did not observe available space at /nix/store."))
    elif added_bytes > available:
        checks.append(o.check("update.staging_space", o.FAIL,
                              f"The added paths declare {added_bytes} unpacked bytes; the inventory observed "
                              f"{available} available at /nix/store.", evidence=o.DECLARED,
                              remediation="Free space on the board (for example by collecting old generations) "
                                          "and take a new inventory."))
    else:
        checks.append(o.check("update.staging_space", o.PASS,
                              f"The added paths declare {added_bytes} unpacked bytes; the inventory observed "
                              f"{available} available at /nix/store.", evidence=o.DECLARED,
                              detail="A point-in-time observation, not a reservation; download and temporary "
                                     "space are not counted."))

    generations = _get(inventory, "retained_system_generations", "generations")
    if inventory is None:
        checks.append(o.check("update.rollback", o.UNKNOWN, "No inventory was supplied.",
                              remediation=NEEDS_INVENTORY))
    elif (_get(inventory, "retained_system_generations", "state") != "observed"
          or not isinstance(generations, list) or not generations):
        checks.append(o.check("update.rollback", o.UNKNOWN,
                              "The inventory shows no fully observed system generation link."))
    else:
        checks.append(o.check("update.rollback", o.PASS,
                              f"The inventory observed {len(generations)} system generation link(s).",
                              evidence=o.DECLARED,
                              detail="Links only: not that the generation's closure is complete or that it boots."))

    trusted = _get(inventory, "cache_configuration", "trusted_key_names")
    if inventory is None:
        checks.append(o.check("update.cache_keys", o.UNKNOWN, "No inventory was supplied.",
                              remediation=NEEDS_INVENTORY))
    elif not added:
        checks.append(o.check("update.cache_keys", o.PASS, "No path is added, so none needs a cache.",
                              evidence=o.DECLARED))
    elif (_get(inventory, "cache_configuration", "state") != "observed" or not isinstance(trusted, list)
          or not all(isinstance(name, str) for name in trusted)):
        checks.append(o.check("update.cache_keys", o.UNKNOWN,
                              "The inventory holds no explicit trusted key names from the board's nix.conf.",
                              detail="An omitted setting means Nix's defaults apply; they are not read."))
    else:
        uncovered = sum(1 for path in added if not new[path]["key_names"] & set(trusted))
        if uncovered:
            checks.append(o.check("update.cache_keys", o.UNKNOWN,
                                  f"{uncovered} of {len(added)} added path(s) declare no signature under a key "
                                  "name the board's nix.conf names.",
                                  detail="Such a path may still arrive by a trusted copy or be content-addressed."))
        else:
            checks.append(o.check("update.cache_keys", o.PASS,
                                  f"All {len(added)} added path(s) declare a signature under a key name the "
                                  "board's nix.conf names.", evidence=o.DECLARED,
                                  detail="Key names were compared; no signature was verified."))

    checks.append(_binding("update.base", _root_sha256(old), inventory, "before the update", "--inventory"))
    if after is not None:
        checks.append(_binding("update.applied", _root_sha256(new), after, "after the update", "--after"))
    return checks, added_bytes


def _yocto_checks(clients):
    checks = [o.check("update.staging_space", o.UNKNOWN,
                      "An image manifest carries no sizes, and slot capacity is not observed.")]
    if clients is None:
        checks.append(o.check("update.rollback", o.UNKNOWN, "No inventory was supplied.",
                              remediation=NEEDS_INVENTORY))
    elif clients[1] and update_client.shows_second_slot(clients[0]):
        checks.append(o.check("update.rollback", o.PASS,
                              "The inventory shows a RAUC configuration with a second bootable slot in the "
                              "booted slot's class.", evidence=o.DECLARED,
                              detail="Configuration entries and a kernel command line only: not that the other "
                                     "slot holds a bootable system or that RAUC works."))
    else:
        checks.append(o.check("update.rollback", o.UNKNOWN,
                              "The inventory does not show a RAUC configuration with a second bootable slot "
                              "in the booted slot's class, or its evidence is incomplete, "
                              "inconsistent or not shown to be from outside a container.",
                              detail="SWUpdate and Mender markers are recorded in the inventory, but their slot "
                                     "layout is not read."))
    return checks


def _platform_check(layers, subject, one):
    touched = {layer: count for layer, count in layers.items() if count}
    if touched:
        listed = ", ".join(f"{layer} ({count})" for layer, count in touched.items())
        return o.check("update.platform_layers", o.REQUIRES_HARDWARE,
                       f"{subject} carry a platform layer name: {listed}.", evidence=o.DECLARED,
                       detail="Recognised by name. Check the kernel, boot chain and NVIDIA stack on the device "
                              "after the update.")
    return o.check("update.platform_layers", o.PASS,
                   f"No {one} carries a kernel, bootloader, firmware or NVIDIA "
                   "stack name.", evidence=o.DECLARED,
                   detail="A statement about names only; a renamed component is not recognised.")


def assess(old_raw, new_raw, inventory_raw=None, after_raw=None):
    """An `update-assessment/1` dictionary from the bytes of the current and candidate declarations."""
    kind = kind_of(old_raw)
    if kind_of(new_raw) != kind:
        raise Refused("--from and --to are not the same kind of file")
    if kind == YOCTO and after_raw is not None:
        raise Refused("--after is compared only with Nix exports")
    if kind == YOCTO:
        clients = None if inventory_raw is None else parse_update_clients(inventory_raw, "--inventory")
    else:
        inventory = None if inventory_raw is None else parse_inventory(inventory_raw, "--inventory")
        after = None if after_raw is None else parse_inventory(after_raw, "--after")
    if kind == NIX:
        old, new = parse_export(old_raw, "--from"), parse_export(new_raw, "--to")
        common = set(old) & set(new)
        # A common canonical path must not contradict its other declaration.
        # Unknown sizes are not measurements; reference order is immaterial.
        for path in common:
            before, after_info = old[path], new[path]
            sizes = before["nar_size"], after_info["nar_size"]
            if (set(before["references"]) != set(after_info["references"])
                    or (None not in sizes and sizes[0] != sizes[1])):
                raise Refused("The exports disagree on the declarations for a common path")
        added = sorted(set(new) - set(old))
        delta = {"added": len(added), "removed": len(set(old) - set(new)), "changed": None,
                 "unchanged": len(common)}
        checks, added_bytes = _nix_checks(old, new, added, inventory, after)
        delta["added_declared_bytes"] = added_bytes
        layers = _layers(_store_name(path) for path in added)
        checks.append(_platform_check(layers, "Added paths", "added path"))
    else:
        old, new = parse_manifest(old_raw, "--from"), parse_manifest(new_raw, "--to")
        added = sorted(set(new) - set(old))
        changed = sorted(name for name in set(old) & set(new) if old[name] != new[name])
        delta = {"added": len(added), "removed": len(set(old) - set(new)), "changed": len(changed),
                 "unchanged": len(set(old) & set(new)) - len(changed), "added_declared_bytes": None}
        checks = _yocto_checks(clients)
        layers = _layers(added + changed)
        checks.append(_platform_check(layers, "Added or changed packages", "added or changed package"))

    def receipt(raw, entries):
        return {"sha256": _sha256(raw), "entries": entries}

    return {
        "format": FORMAT,
        "kind": kind,
        "inputs": {
            "from": receipt(old_raw, len(old)),
            "to": receipt(new_raw, len(new)),
            "inventory": None if inventory_raw is None else {"sha256": _sha256(inventory_raw)},
            "after": None if after_raw is None else {"sha256": _sha256(after_raw)},
        },
        "delta": delta,
        "platform_layers": layers,
        "checks": checks,
        "overall": o.overall(checks),
        "requires_hardware": [c["id"] for c in checks if c["outcome"] == o.REQUIRES_HARDWARE],
        "hardware_verified": False,
        "limitations": list(LIMITATIONS),
    }


def assess_files(old_path, new_path, inventory_path=None, after_path=None):
    first = _read(old_path, EXPORT_MAX_BYTES, "--from")
    limit = EXPORT_MAX_BYTES if kind_of(first) == NIX else MANIFEST_MAX_BYTES
    if len(first) > limit:
        raise Refused(f"--from: not a regular file of at most {limit} bytes")
    return assess(
        first,
        _read(new_path, limit, "--to"),
        None if inventory_path is None else _read(inventory_path, INVENTORY_MAX_BYTES, "--inventory"),
        None if after_path is None else _read(after_path, INVENTORY_MAX_BYTES, "--after"),
    )
