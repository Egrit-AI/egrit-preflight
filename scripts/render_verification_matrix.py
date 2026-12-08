"""Render the historical verification matrix; --check detects stale output."""
import argparse
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "docs" / "verification-matrix.json"
DEST = ROOT / "docs" / "verification-matrix.md"
HEADER = "# Verification matrix\n\nGenerated from [verification-matrix.json](verification-matrix.json). Historical evidence, not qualification of the latest release. `execution-only` means the command ran, not that every check passed. UNKNOWN is never a pass. Dates and versions belong to the evidence, not the current CLI. See [full verification narrative](verification.md).\n\n| Command | Environment | Hardware | Version | Date | Provenance | Result | Evidence |\n|---|---|---|---|---|---|---|---|\n"

def render(document):
    if document["schema_version"] != "1":
        raise ValueError("unknown matrix schema")
    seen = set()
    lines = []
    for entry in document["entries"]:
        if entry["id"] in seen:
            raise ValueError("duplicate matrix ID")
        seen.add(entry["id"])
        if entry["provenance"] not in {"observed", "contributor-reported", "rehearsed", "unit-tested", "not-run"}:
            raise ValueError("unknown evidence provenance")
        if entry["provenance"] == "not-run" and (entry["result"] != "UNKNOWN" or entry["date"] is not None):
            raise ValueError("unexecuted evidence cannot establish an outcome")
        if entry["provenance"] != "not-run" and not entry["date"]:
            raise ValueError("missing observation date")
        cells = [entry[key] for key in ("command", "environment", "hardware", "version")]
        cells += [entry["date"] or "—", entry["provenance"], entry["result"], "[source](" + entry["evidence"] + ")"]
        if any(not isinstance(cell, str) or not cell or "|" in cell or "\n" in cell for cell in cells):
            raise ValueError("invalid matrix cell")
        lines.append("| " + " | ".join(cells) + " |")
    return HEADER + "\n".join(lines) + "\n"

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    rendered = render(json.loads(SOURCE.read_text(encoding="utf-8")))
    if args.check:
        return 0 if DEST.read_text(encoding="utf-8") == rendered else 1
    DEST.write_text(rendered, encoding="utf-8")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
