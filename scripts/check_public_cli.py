"""Check the core CLI of a previously installed standalone Preflight release."""

import argparse
import hashlib
from importlib import metadata
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import sysconfig
import tempfile


class BaselineError(ValueError):
    """The installed CLI did not meet the public baseline."""


def _catalogue_object(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise BaselineError("duplicate JSON object member")
        if key == "hardware_verified" and value is not False:
            raise BaselineError("catalogue must not claim hardware verification")
        obj[key] = value
    return obj


def _reject_constant(_value):
    raise BaselineError("nonfinite JSON number")


def _finite_float(value):
    number = float(value)
    if not math.isfinite(number):
        raise BaselineError("nonfinite JSON number")
    return number


def baseline(expected, installed, invoke):
    if installed != expected:
        raise BaselineError("installed distribution does not match the expected release")
    if invoke("--version").decode("utf-8").strip() != f"egrit-preflight {expected}":
        raise BaselineError("console version does not match the expected release")
    help_text = invoke("--help").decode("utf-8")
    if "usage: egrit-preflight " not in help_text or "target" not in help_text:
        raise BaselineError("help does not describe the Preflight target command")
    first = invoke("target", "--list", "--json")
    try:
        target_list = json.loads(first.decode("utf-8"), object_pairs_hook=_catalogue_object,
                                 parse_constant=_reject_constant, parse_float=_finite_float)
        if not isinstance(target_list, dict) or target_list.get("format") != "egrit-preflight.target-list/1":
            raise BaselineError("unexpected target catalogue format")
        records = target_list.get("records")
        if not isinstance(records, list) or not records:
            raise BaselineError("expected a nonempty target catalogue")
        ids = []
        for row in records:
            if (not isinstance(row, dict) or row.get("status") != "declared"
                    or not isinstance(row.get("id"), str) or not row["id"].strip()):
                raise BaselineError("expected declared catalogue rows with nonblank IDs")
            ids.append(row["id"])
        if len(set(ids)) != len(ids):
            raise BaselineError("duplicate catalogue IDs")
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise BaselineError("catalogue output is not JSON") from exc
    if first != invoke("target", "--list", "--json"):
        raise BaselineError("catalogue output changed between identical invocations")
    return {
        "baseline": "egrit-preflight.public-cli-baseline/1",
        "installed_version": installed,
        "catalogue_format": target_list["format"],
        "catalogue_records": len(ids),
        "catalogue_sha256": hashlib.sha256(first).hexdigest(),
    }


def check_installed(expected):
    prefix = Path(sys.prefix).resolve()
    if prefix == Path(sys.base_prefix).resolve():
        raise BaselineError("run this script with the release virtual environment's Python")
    dist = metadata.distribution("egrit-preflight")
    if not Path(dist.locate_file("")).resolve().is_relative_to(prefix):
        raise BaselineError("the distribution is not installed in this virtual environment")
    cli = Path(sysconfig.get_path("scripts")) / "egrit-preflight"
    if not cli.resolve().is_relative_to(prefix) or not cli.is_file():
        raise BaselineError("the installed console script is missing from this virtual environment")
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        home = root / "home"
        cwd = root / "run"
        home.mkdir()
        cwd.mkdir()
        env = {
            "HOME": str(home), "PATH": os.defpath, "PYTHONNOUSERSITE": "1",
            "PYTHONDONTWRITEBYTECODE": "1", "LANG": "C.UTF-8", "TZ": "UTC",
        }

        def invoke(*args):
            result = subprocess.run(
                (str(cli), *args), cwd=cwd, env=env, timeout=15,
                capture_output=True, check=False,
            )
            if result.returncode:
                raise BaselineError(f"console command exited {result.returncode}: {' '.join(args)}")
            if any(cwd.iterdir()):
                raise BaselineError("console command wrote to its working directory")
            return result.stdout

        return baseline(expected, dist.version, invoke)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expect-version", required=True, help="exact version from the release metadata")
    args = parser.parse_args()
    try:
        result = check_installed(args.expect_version)
    except (BaselineError, OSError, UnicodeError, metadata.PackageNotFoundError, subprocess.TimeoutExpired) as exc:
        parser.exit(1, f"Preflight public CLI baseline failed: {exc}\n")
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
