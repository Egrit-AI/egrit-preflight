"""Offline assessment of an update before it is delivered (#268).

Compares two declarations of what a board carries, the current one and the candidate: two
`nix path-info --json --recursive` exports, or two Yocto image manifests. With a saved
`device --inventory --json` record it also compares the delta with what that inventory observed
on the board: Nix staging space, generations and cache keys, or for manifests a RAUC slot configuration. Nothing here runs Nix or BitBake, opens a network connection, reads a store or
applies anything. Exports and manifests are declarations; no signature or hash is verified.
Names from the inputs never reach the result: counts, categories and digests only.
"""

import base64
import binascii
import hashlib
import json
import os
import re
import stat

from . import nix, receipt, safe, update_client
from . import outcomes as o

FORMAT = "egrit-preflight.update-assessment/1"
FORMAT_2 = "egrit-preflight.update-assessment/2"  # Only when an execution receipt is supplied (#293).
SUBJECT_KINDS = {"nix-path-info": "closure-export", "yocto-image-manifest": "image-manifest"}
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
NIX32 = "0123456789abcdfghijklmnpqrsvwxyz"
GENERATION_MAX = 9999999999
SPACE_MAX = 2 ** 53 - 1  # The most the inventory writes.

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


Refused = receipt.Refused  # An input that cannot be assessed: the caller reports the reason and produces no assessment.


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


def _base64(text):
    try:
        return base64.b64decode(text.encode("ascii"), validate=True)
    except (UnicodeEncodeError, binascii.Error, ValueError):
        return None


def _nar_hash(value):
    """The 32 bytes a declared `narHash` names, in any spelling Nix has printed; ValueError if it is not one."""
    if not isinstance(value, str) or value[:7] not in ("sha256-", "sha256:"):
        raise ValueError("narHash")
    text, digest = value[7:], None
    if value[6] == ":" and SHA256_RE.fullmatch(text):
        digest = bytes.fromhex(text)
    elif value[6] == ":" and len(text) == 52 and set(text) <= set(NIX32):
        number = 0
        for char in text:
            number = number * 32 + NIX32.index(char)
        digest = number.to_bytes(32, "little") if number < 2 ** 256 else None
    elif len(text) == 44:
        digest = _base64(text)
    if digest is None or len(digest) != 32:
        raise ValueError("narHash")
    return digest


def _has_cycle(infos):
    """Whether listed paths reference each other in a circle. A path may reference itself; Nix allows no other."""
    waiting = {path: {ref for ref in info["references"] if ref != path and ref in infos}
               for path, info in infos.items()}
    users = {}
    for path, refs in waiting.items():
        for ref in refs:
            users.setdefault(ref, []).append(path)
    counts = {path: len(refs) for path, refs in waiting.items()}
    ready = [path for path, count in counts.items() if not count]
    done = 0
    while ready:
        done += 1
        for user in users.get(ready.pop(), ()):
            counts[user] -= 1
            if not counts[user]:
                ready.append(user)
    return done != len(infos)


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
        if info.get("valid", True) is not True:
            raise Refused(f"{what}: an entry is marked as not valid in its store")
        try:
            nar_hash = None if info.get("narHash") is None else _nar_hash(info["narHash"])
        except ValueError:
            raise Refused(f"{what}: malformed narHash")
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
            # Older Nix may print a signature without its padding.
            if not sep or not _base64(value + "=" * (-len(value) % 4)) or not KEY_NAME_RE.fullmatch(name):
                raise Refused(f"{what}: malformed signatures")
            names.add(name)
        infos[path] = {"references": references, "nar_size": nix._size(info.get("narSize")),
                       "nar_hash": nar_hash, "key_names": names}
    if len({path[:len("/nix/store/") + 32] for path in infos}) != len(infos):
        raise Refused(f"{what}: two paths share one store hash")
    if _has_cycle(infos):
        raise Refused(f"{what}: paths reference each other in a circle")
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
    # BitBake ends the file with a line ending; without one the last line may be cut short.
    if not text.endswith("\n"):
        raise Refused(f"{what}: no line ending after the last line, so the manifest may be cut short")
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


def _no_container_sign(record):
    # The first two are written together from marker files; the Nix scope also reads the control-group path. A record
    # in which they disagree does not show where it was taken. A container that leaves none of these signs, such as
    # systemd-nspawn, is not recognised.
    return (_get(record, "inventory", "facts", "container", "value") is False
            and _get(record, "inventory", "context") == "unestablished"
            and _get(record, "inventory", "facts", "nix", "value", "scope", "scope") == "unestablished")


NOT_HOST = {}  # Compared by identity: a record with a sign of a container says nothing of the board.


def parse_inventory(raw, what):
    """The Nix facts of a saved `device --inventory --json` record, or NOT_HOST."""
    record = _load_record(raw, what)
    try:
        value = record["inventory"]["facts"]["nix"]["value"]
    except (KeyError, TypeError):
        raise Refused(f"{what}: not a 'device --inventory --json' record with Nix facts")
    if not _no_container_sign(record):
        return NOT_HOST
    return dict(value) if isinstance(value, dict) else {}


def parse_update_clients(raw, what):
    """The update-client evidence of a saved `device --inventory --json` record, and whether it shows no sign of a container.

    In a container the configuration can be the container's while the kernel command line is the host's."""
    record = _load_record(raw, what)
    section = _get(record, "update_clients")
    if not isinstance(_get(section, "clients"), dict):
        raise Refused(f"{what}: not a 'device --inventory --json' record with update-client evidence")
    return section, _no_container_sign(record)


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
    if _get(inventory, "nixos", "active_system_state") != "observed":
        return None
    digest = _get(inventory, "nixos", "referenced_system_store_path_sha256")
    number = _get(inventory, "nixos", "referenced_system_generation")
    # The inventory producer records a direct reference OR a generation link.
    # Both together are an ambiguous imported record, even if they happen to agree.
    if digest is not None and number is not None:
        return None
    if isinstance(digest, str) and SHA256_RE.fullmatch(digest):
        return digest
    generations = _get(inventory, "retained_system_generations", "generations")
    if (type(number) is not int or not 1 <= number <= GENERATION_MAX
            or not isinstance(generations, list)):
        return None
    found = [g for g in generations if isinstance(g, dict) and g.get("generation") == number]
    if len(found) == 1 and type(found[0].get("generation")) is int and found[0].get("state") == "observed":
        value = found[0].get("store_path_sha256")
        if isinstance(value, str) and SHA256_RE.fullmatch(value):
            return value
    return None


def _generation_count(inventory):
    """How many system generation links the inventory observed, or None unless every one is whole and distinct."""
    section = _get(inventory, "retained_system_generations")
    rows = _get(section, "generations")
    if _get(section, "state") != "observed" or not isinstance(rows, list) or not rows:
        return None
    numbers = set()
    for row in rows:
        number, digest = _get(row, "generation"), _get(row, "store_path_sha256")
        if (type(number) is not int or not 1 <= number <= GENERATION_MAX or number in numbers
                or _get(row, "state") != "observed" or not isinstance(digest, str)
                or not SHA256_RE.fullmatch(digest)):
            return None
        numbers.add(number)
    return len(rows)


NEEDS_INVENTORY = "Supply the board's saved 'device --inventory --json' record with --inventory."
IN_CONTAINER = "The inventory shows a sign of a container, or does not say, so it is not taken to describe the board."


def _binding(check_id, declared_root, inventory, which, flag):
    if inventory is None:
        return o.check(check_id, o.UNKNOWN, f"No inventory taken {which} was supplied.",
                       remediation=f"Supply a 'device --inventory --json' record taken {which} with {flag}.")
    if inventory is NOT_HOST:
        return o.check(check_id, o.UNKNOWN, IN_CONTAINER)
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
    lacking = ("No inventory was supplied." if inventory is None
               else IN_CONTAINER if inventory is NOT_HOST else None)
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
    if lacking:
        checks.append(o.check("update.staging_space", o.UNKNOWN, lacking,
                              remediation=NEEDS_INVENTORY))
    elif added_bytes is None:
        checks.append(o.check("update.staging_space", o.UNKNOWN,
                              "The size of the added paths is not fully declared."))
    elif (store_state != "observed" or _get(inventory, "staging_space", "nix", "state") != "observed"
          or type(available) is not int or not 0 <= available <= SPACE_MAX):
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

    generations = _generation_count(inventory)
    if lacking:
        checks.append(o.check("update.rollback", o.UNKNOWN, lacking,
                              remediation=NEEDS_INVENTORY))
    elif generations is None:
        checks.append(o.check("update.rollback", o.UNKNOWN,
                              "The inventory shows no fully observed system generation link."))
    else:
        checks.append(o.check("update.rollback", o.PASS,
                              f"The inventory observed {generations} system generation link(s).",
                              evidence=o.DECLARED,
                              detail="Links only: not that the generation's closure is complete or that it boots."))

    trusted = _get(inventory, "cache_configuration", "trusted_key_names")
    if lacking:
        checks.append(o.check("update.cache_keys", o.UNKNOWN, lacking,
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
                              "inconsistent, or shows a sign of a container.",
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


def assess(old_raw, new_raw, inventory_raw=None, after_raw=None, receipt_raw=None, receipt_pin=None):
    """An `update-assessment/1` dictionary from the bytes of the current and candidate declarations.

    With an execution receipt the result is `update-assessment/2`: the same fields, an `execution_receipt` section
    and an `overall` that also counts the receipt's checks. Without one, the result is version 1, unchanged."""
    if receipt_raw is None and receipt_pin is not None:
        raise Refused("--execution-receipt-pin needs --execution-receipt")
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
        # Unknown sizes and hashes are not measurements; reference order is immaterial.
        for path in common:
            before, after_info = old[path], new[path]
            pairs = [(before[key], after_info[key]) for key in ("nar_size", "nar_hash")]
            if (set(before["references"]) != set(after_info["references"])
                    or any(None not in pair and pair[0] != pair[1] for pair in pairs)):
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

    def supplied(raw, entries):
        return {"sha256": _sha256(raw), "entries": entries}

    result = {
        "format": FORMAT,
        "kind": kind,
        "inputs": {
            "from": supplied(old_raw, len(old)),
            "to": supplied(new_raw, len(new)),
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
    if receipt_raw is None:
        return result
    section = receipt.assess(receipt_raw, receipt_pin, _sha256(new_raw), SUBJECT_KINDS[kind])
    counted = checks + section["checks"]
    result.update({
        "format": FORMAT_2,
        "execution_receipt": section,
        "overall": o.overall(counted),
        "requires_hardware": [c["id"] for c in counted if c["outcome"] == o.REQUIRES_HARDWARE],
        "limitations": list(LIMITATIONS + receipt.LIMITATIONS),
    })
    result["inputs"]["execution_receipt"] = {"sha256": section["sha256"]}
    return result


def _read_receipt(path):
    """The receipt's bytes. Where the platform allows, a link as the named file is refused at the open itself."""
    what, limit = "--execution-receipt", receipt.MAX_BYTES
    refusal = Refused(f"{what}: not a regular file of at most {limit} bytes")
    try:
        if os.path.islink(path):  # For a platform without O_NOFOLLOW.
            raise refusal
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0))
    except FileNotFoundError:
        raise Refused(f"{what}: file not found")
    except PermissionError:
        raise Refused(f"{what}: permission denied")
    except (OSError, ValueError):
        raise refusal
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise refusal
        data = b""
        while len(data) <= limit:
            more = os.read(fd, limit + 1 - len(data))
            if not more:
                break
            data += more
    except OSError:
        raise refusal
    finally:
        os.close(fd)
    if len(data) > limit:
        raise refusal
    return data


def assess_files(old_path, new_path, inventory_path=None, after_path=None, receipt_path=None, receipt_pin=None):
    if receipt_path is None and receipt_pin is not None:
        raise Refused("--execution-receipt-pin needs --execution-receipt")
    first = _read(old_path, EXPORT_MAX_BYTES, "--from")
    limit = EXPORT_MAX_BYTES if kind_of(first) == NIX else MANIFEST_MAX_BYTES
    if len(first) > limit:
        raise Refused(f"--from: not a regular file of at most {limit} bytes")
    return assess(
        first,
        _read(new_path, limit, "--to"),
        None if inventory_path is None else _read(inventory_path, INVENTORY_MAX_BYTES, "--inventory"),
        None if after_path is None else _read(after_path, INVENTORY_MAX_BYTES, "--after"),
        None if receipt_path is None else _read_receipt(receipt_path),
        receipt_pin,
    )
