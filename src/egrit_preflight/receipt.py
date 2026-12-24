"""Offline assessment of a receipt for a workload run with networking denied (#222, #268).

The receipt is written by whoever ran the workload. Nothing here runs a workload, enters a namespace or opens
a connection, so every result is `declared` and `execution_verified` stays false.
"""

import hashlib
import json
import re
from datetime import datetime

from . import nix, safe
from . import outcomes as o

RECEIPT_FORMAT = "egrit-preflight.execution-receipt/1"
FORMAT = "egrit-preflight.execution-receipt-assessment/1"
MAX_BYTES = 64 * 1024
WORKLOAD_MAX_BYTES = 16 * 1024 ** 3  # An image archive can be many gigabytes; it is hashed in chunks.
MAX_COUNT = 2 ** 31 - 1

ARCHITECTURES = ("aarch64", "x86_64")
WORKLOAD_KINDS = ("nix-path-info", "oci-image-archive", "source-archive")
PROBES = ("network-unreachable", "timed-out", "refused", "connected")
SHA256_RE = re.compile(r"[0-9a-f]{64}")
TIME_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")

LIMITATIONS = (
    "The receipt is a declaration by whoever ran the workload. It is not signed or authenticated, and nothing "
    "in it was observed by this tool.",
    "A network namespace shares the machine's kernel and disk. It is not a separate host or a physical air gap.",
    "The isolation is what was recorded before the workload started; it does not show what the workload did.",
    "An exit code of 0 does not show that the workload's output was correct.",
    "An aarch64 run is not a Jetson result, and no GPU was checked.",
)


class Refused(ValueError):
    """An input that cannot be assessed. The caller reports the reason and produces no assessment."""


def _bool(value):
    return type(value) is bool


def _count(value):
    return type(value) is int and 0 <= value <= MAX_COUNT


def _time(value):
    if not isinstance(value, str) or not TIME_RE.fullmatch(value):
        return False
    try:
        datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return False
    return True


def _optional(accepts):
    return lambda value: value is None or accepts(value)


def _one_of(words):
    return lambda value: isinstance(value, str) and value in words


# Every field must be present. In `isolation` and `execution`, null means "not recorded".
FIELDS = {
    "format": lambda value: value == RECEIPT_FORMAT,
    "recorded_at": _time,
    "architecture": _one_of(ARCHITECTURES),
    "workload": {
        "kind": _one_of(WORKLOAD_KINDS),
        "sha256": lambda value: isinstance(value, str) and SHA256_RE.fullmatch(value) is not None,
    },
    "isolation": {
        "separate_network_namespace": _optional(_bool),
        "non_loopback_interfaces": _optional(_count),
        "ipv4_routes": _optional(_count),
        "ipv6_routes": _optional(_count),
        "outbound_probe": _optional(_one_of(PROBES)),
    },
    "execution": {
        "started_after_isolation_recorded": _optional(_bool),
        "exit_code": _optional(lambda value: type(value) is int and 0 <= value <= 255),
    },
}


def _matches(value, fields):
    """The first field path that is missing, unexpected or malformed, or None."""
    if not isinstance(value, dict) or set(value) != set(fields):
        return "its fields"
    for name, rule in fields.items():
        if isinstance(rule, dict):
            problem = _matches(value[name], rule)
            if problem:
                return name if problem == "its fields" else f"{name}.{problem}"
        elif not rule(value[name]):
            return name
    return None


def parse(raw):
    if len(raw) > MAX_BYTES:
        raise Refused(f"the receipt is larger than {MAX_BYTES} bytes")
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=nix._unique_fields,
                          parse_constant=nix._reject_constant)
    except (ValueError, RecursionError):
        raise Refused("the receipt is not valid JSON, or has a repeated field")
    problem = _matches(data, FIELDS)
    if problem:
        raise Refused(f"not an {RECEIPT_FORMAT} document: {problem} missing, unexpected or malformed")
    return data


def _network_check(isolation, execution):
    against = []
    if isolation["separate_network_namespace"] is False:
        against.append("no separate network namespace")
    for field, what in (("non_loopback_interfaces", "non-loopback interface(s)"), ("ipv4_routes", "IPv4 route(s)"),
                        ("ipv6_routes", "IPv6 route(s)")):
        if isolation[field]:
            against.append(f"{isolation[field]} {what}")
    if isolation["outbound_probe"] in ("connected", "refused"):
        against.append("an outbound probe that got an answer")
    if against:
        return o.check("receipt.network_denied", o.FAIL, "The receipt records " + ", ".join(against) + ".",
                       evidence=o.DECLARED)
    missing = [name for name, value in isolation.items() if value is None]
    if missing:
        return o.check("receipt.network_denied", o.UNKNOWN, "The receipt does not record " + ", ".join(missing) + ".")
    if isolation["outbound_probe"] != "network-unreachable":
        return o.check("receipt.network_denied", o.UNKNOWN, "The outbound probe timed out, which does not show that "
                       "no route existed.")
    if execution["started_after_isolation_recorded"] is not True:
        return o.check("receipt.network_denied", o.UNKNOWN, "The receipt does not say that the isolation was recorded "
                       "before the workload started.")
    return o.check("receipt.network_denied", o.PASS, "The receipt records a separate network namespace with only "
                   "loopback, no routes and an unreachable network, before the workload started.",
                   evidence=o.DECLARED, detail="Recorded by whoever ran it; not observed by this tool.")


def _completed_check(code):
    if code is None:
        return o.check("receipt.completed", o.UNKNOWN, "The receipt does not record an exit code.")
    if code:
        return o.check("receipt.completed", o.FAIL, f"The receipt records exit code {code}.", evidence=o.DECLARED)
    return o.check("receipt.completed", o.PASS, "The receipt records exit code 0.", evidence=o.DECLARED,
                   detail="It does not show that the output was correct.")


def _workload_check(recorded, supplied):
    if supplied is None:
        return o.check("receipt.workload", o.UNKNOWN, "No workload file was supplied to compare.",
                       remediation="Supply the exact file the receipt is about with --workload.")
    if supplied != recorded:
        return o.check("receipt.workload", o.FAIL, "The supplied file's SHA-256 is not the one the receipt names.",
                       evidence=o.DECLARED)
    return o.check("receipt.workload", o.PASS, "The supplied file's SHA-256 is the one the receipt names.",
                   evidence=o.DECLARED, detail="It does not show that this file is what ran.")


def assess(raw, workload_sha256=None):
    """An `execution-receipt-assessment/1` dictionary from a receipt's bytes and the workload file's digest."""
    receipt = parse(raw)
    checks = [
        _network_check(receipt["isolation"], receipt["execution"]),
        _completed_check(receipt["execution"]["exit_code"]),
        _workload_check(receipt["workload"]["sha256"], workload_sha256),
    ]
    return {
        "format": FORMAT,
        "receipt": {"sha256": hashlib.sha256(raw).hexdigest(), "recorded_at": receipt["recorded_at"],
                    "architecture": receipt["architecture"], "workload_kind": receipt["workload"]["kind"]},
        "workload_file_sha256": workload_sha256,
        "checks": checks,
        "overall": o.overall(checks),
        "execution_verified": False,
        "hardware_verified": False,
        "limitations": list(LIMITATIONS),
    }
