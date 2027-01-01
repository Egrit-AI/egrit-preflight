"""The bundled JetPack target records as a list, the nearest ones to a Jetson Linux release (#130), and the vendor
boards that can be a report's target.

A neighbour is never this device's release. Nothing here fills a device's JetPack, changes an exit status or hands a
neighbour to another command: a user who wants one as a target names it with `target --jetpack VERSION`, and that
record is graded `declared` like every bundled record.

A board record names one vendor board and is written from the reference `assess` uses, so there is one copy of each
fact. Its versions stay "not established": the vendor's page does not give the installed ones.
"""

import json
import re
from importlib.resources import files

from . import assessment_v2

JETPACK_TEMPLATES = ("5.1.8", "6.1", "6.2", "6.2.1", "6.2.3", "7.2")
BOARD_NAMES = {"edgx-morus": "EDGX Morus", "edgx-sterna": "EDGX Sterna"}
FIELDS = ("jetpack", "jetson_linux", "cuda", "tensorrt")
L4T_RE = re.compile(r"[0-9]{1,4}(?:\.[0-9]{1,4}){0,3}")


def record_bytes(jetpack):
    return files("egrit_preflight").joinpath("targets").joinpath(f"jetpack-{jetpack}.json").read_bytes()


def board_record(board):
    """A declared target record for one vendor board, for image and report --target."""
    reference, _ = assessment_v2.load_reference(board)
    source, open_fact = reference["source"], "not established"
    return {
        "name": f"{BOARD_NAMES[board]} (declared from {source['publisher']}'s published page, not read from a device)",
        "module_id": board,
        "software": {"jetpack": open_fact, "jetson_linux": open_fact},
        "runtimes": {"cuda": open_fact, "tensorrt": open_fact},
        "status": reference["grade"],
        "sources": [{"what": "; ".join(f"{k}: {v}" for k, v in reference["vendor_facts"].items()),
                     "url": source["url"], "retrieved": source["retrieved"]}],
        "to_confirm": reference["unknown"],
    }


def boards():
    """Every board that `target --board` exports, by id."""
    records = ((board, board_record(board)) for board in sorted(BOARD_NAMES))
    return [{"id": board, "name": BOARD_NAMES[board], "status": r["status"], "sources": r["sources"]}
            for board, r in records]


def parse_l4t(text):
    """A Jetson Linux version as a comparable tuple padded to three parts (36.4 is 36.4.0), or None."""
    if not isinstance(text, str) or not L4T_RE.fullmatch(text.strip()):
        return None
    parts = tuple(int(p) for p in text.strip().split("."))
    return parts + (0,) * (3 - len(parts)) if len(parts) < 3 else parts


def _row(jetpack):
    record = json.loads(record_bytes(jetpack))
    software, runtimes = record.get("software") or {}, record.get("runtimes") or {}
    return {"id": f"jetpack-{jetpack}", "jetpack": software.get("jetpack"),
            "jetson_linux": software.get("jetson_linux"), "cuda": runtimes.get("cuda"),
            "tensorrt": runtimes.get("tensorrt"), "status": record.get("status"),
            "sources": [{"url": s.get("url"), "retrieved": s.get("retrieved")} for s in record.get("sources") or []]}


def listing():
    """Every bundled record, oldest Jetson Linux first."""
    return sorted((_row(j) for j in JETPACK_TEMPLATES), key=lambda r: parse_l4t(r["jetson_linux"]) or (0,))


def _differences(row, device):
    out = {}
    for field in FIELDS:
        theirs, ours = row.get(field), device.get(field)
        if ours is None:
            state = "device value not known"
        elif field == "jetson_linux":
            state = "same" if parse_l4t(theirs) == parse_l4t(ours) else "differs"
        else:
            state = "same" if theirs == ours else "differs"
        out[field] = {"record": theirs, "device": ours, "state": state}
    return out


def nearest(device, source):
    """The bundled records either side of `device["jetson_linux"]`. `device` may also carry cuda, tensorrt, jetpack.

    Returns None when the version does not parse. `same_release` lists bundled records for exactly this Jetson Linux.
    """
    version = parse_l4t(device.get("jetson_linux"))
    if version is None:
        return None
    rows = listing()
    same = [r for r in rows if parse_l4t(r["jetson_linux"]) == version]
    below = [r for r in rows if parse_l4t(r["jetson_linux"]) < version]
    above = [r for r in rows if parse_l4t(r["jetson_linux"]) > version]

    def neighbour(row):
        return None if row is None else dict(row, differences=_differences(row, device))
    result = {"format": "egrit-preflight.target-nearest/1", "device": {f: device.get(f) for f in FIELDS},
              "device_source": source, "same_release": [r["id"] for r in same],
              "below": neighbour(below[-1] if below else None), "above": neighbour(above[0] if above else None),
              "outside_bundled_range": None}
    if not below and not same:
        result["outside_bundled_range"] = "below"
    elif not above and not same:
        result["outside_bundled_range"] = "above"
    result["scope"] = ("Neighbours from the bundled records, which are declared from NVIDIA's release pages. A "
                       "neighbour is not this device's release: the device's JetPack is not inferred from it, and no "
                       "command uses it unless you name it with target --jetpack VERSION, as a declared record.")
    return result


def listing_text():
    lines = ["Bundled target records (declared from NVIDIA's release pages, not read from a device):"]
    for r in listing():
        sources = "; ".join(f"{s['url']} (retrieved {s['retrieved']})" for s in r["sources"]) or "no source"
        lines.append(f"  JetPack {r['jetpack']}: Jetson Linux {r['jetson_linux']}, CUDA {r['cuda']}, "
                     f"TensorRT {r['tensorrt']}")
        lines.append(f"      source: {sources}")
    lines.append("Export one with: egrit-preflight target --jetpack VERSION")
    lines.append("Boards (declared from the vendor's published page; installed versions not established):")
    for b in boards():
        lines.append(f"  {b['id']}: {b['name']}")
        for s in b["sources"]:
            lines.append(f"      source: {s['what']}, {s['url']} (retrieved {s['retrieved']})")
    lines.append("Export one with: egrit-preflight target --board BOARD")
    return lines


def nearest_text(result):
    l4t = result["device"]["jetson_linux"]
    lines = []
    if result["same_release"]:
        names = ", ".join(result["same_release"])
        lines.append(f"Jetson Linux {l4t} ({result['device_source']}): the bundled record for this release is {names}.")
    else:
        lines.append(f"Jetson Linux {l4t} ({result['device_source']}): no bundled record is for this release, so "
                     "JetPack stays UNKNOWN.")
    edge = result["outside_bundled_range"]
    if edge:
        end = result["above"] if edge == "below" else result["below"]
        lines.append(f"This release is {edge} every bundled record; the nearest end is JetPack {end['jetpack']} "
                     f"(Jetson Linux {end['jetson_linux']}).")
    lines.append("Nearest bundled records (neighbours, not this device's release):")
    for side in ("below", "above"):
        row = result[side]
        if row is None:
            lines.append(f"  {side}: none")
            continue
        lines.append(f"  {side}: JetPack {row['jetpack']} (Jetson Linux {row['jetson_linux']}), "
                     f"retrieved {', '.join(sorted({s['retrieved'] or '?' for s in row['sources']}))}")
        for field, d in row["differences"].items():
            if d["device"] is None:
                lines.append(f"      {field}: record {d['record']}, device not known")
            else:
                lines.append(f"      {field}: record {d['record']}, device {d['device']} ({d['state']})")
    lines.append(result["scope"])
    return lines
