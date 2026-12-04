"""Navigate bundled Jetson Linux declarations without selecting a target."""

import re

_L4T = re.compile(r"(?:0|[1-9][0-9]{0,8})(?:\.(?:0|[1-9][0-9]{0,8})){1,2}", re.ASCII)
_FIELDS = ("jetson_linux", "jetpack", "cuda", "tensorrt")
NAVIGATION_FORMAT = "egrit-preflight.bundled-reference-navigation/1"


def _order(label):
    if not isinstance(label, str) or _L4T.fullmatch(label) is None:
        raise ValueError("Use an explicit Jetson Linux release in X.Y or X.Y.Z form.")
    # Keep an abbreviated published label as written; do not infer a patch component.
    return tuple(int(part) for part in label.split("."))


def _row(record_id, record):
    if record.get("status") != "declared":
        raise ValueError("Neighbour lookup only accepts declared bundled records.")
    software = record["software"]
    runtime = record.get("runtimes") or {}
    return {
        "bundled_jetpack_id": record_id,
        "jetson_linux": software["jetson_linux"],
        "jetpack": software["jetpack"],
        "cuda": runtime.get("cuda"),
        "tensorrt": runtime.get("tensorrt"),
        "evidence": "declared",
        "sources": [{key: source[key] for key in ("what", "url", "retrieved") if key in source}
                    for source in record.get("sources", ())],
    }


def _field_comparison(lower_rows, upper_rows):
    fields = {}
    for field in _FIELDS:
        lower = list(dict.fromkeys(row[field] for row in lower_rows))
        upper = list(dict.fromkeys(row[field] for row in upper_rows))
        if len(lower) != 1 or len(upper) != 1 or None in lower or None in upper:
            relation = "not_established"
        else:
            relation = "same" if lower == upper else "different"
        fields[field] = {"below_declared": lower, "above_declared": upper, "relation": relation}
    return fields


def nearest(l4t, bundled_records):
    """Describe neighbours of an explicit version; never read a device or choose a target."""
    requested = _order(l4t)
    by_release = {}
    for record_id, record in sorted(bundled_records.items()):
        row = _row(record_id, record)
        by_release.setdefault(_order(row["jetson_linux"]), []).append(row)

    keys = sorted(by_release)
    lower = [key for key in keys if key < requested]
    upper = [key for key in keys if key > requested]
    below = by_release[lower[-1]] if lower else []
    above = by_release[upper[0]] if upper else []
    if not keys:
        position = "no_bundled_records"
    elif requested < keys[0]:
        position = "before_first_bundled_label"
    elif requested > keys[-1]:
        position = "after_last_bundled_label"
    elif requested in by_release:
        position = "equal_bundled_label"
    else:
        position = "between_bundled_labels"
    return {
        "format": NAVIGATION_FORMAT,
        "requested_l4t": l4t,
        "purpose": "bundled reference navigation only",
        "range_position": position,
        "equal_label": by_release.get(requested, []),
        "below": below,
        "above": above,
        "declared_neighbour_fields": _field_comparison(below, above),
    }

def catalogue(bundled_records):
    """List bundled declarations without exporting a selected target."""
    rows = [_row(key, record) for key, record in bundled_records.items()]
    rows.sort(key=lambda row: (_order(row["jetson_linux"]), row["bundled_jetpack_id"]))
    return {"format": NAVIGATION_FORMAT, "purpose": "bundled reference navigation only",
            "bundled_references": rows}
