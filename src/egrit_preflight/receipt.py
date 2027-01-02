"""Reader for a network-denied execution receipt (#293).

A receipt is a document somebody supplied saying that a workload ran with the network denied. Preflight did not see
the run, so everything read from a receipt is graded `declared` and `execution_verified` stays false. Nothing here
runs a workload, opens a connection or checks a signature. No name, path or free text from a receipt reaches the
result: digests and fixed words only.
"""

import datetime
import hashlib
import json
import re

from . import nix
from . import outcomes as o

FORMAT = "egrit-preflight.execution-receipt/1"
MAX_BYTES = 1024 * 1024
INTERFACES_MAX = 65535

SUBJECT_KINDS = ("closure-export", "image-manifest", "artifact")
METHODS = ("network-namespace-loopback-only", "network-namespace-no-interfaces", "container-network-none")
ATTEMPTS = ("refused", "unreachable", "succeeded", "not-attempted")
PLACES = {"target": "observed-on-target", "off-target": "observed-off-target"}
SUPPLIERS = ("vendor", "isv", "operator", "tool", "third-party")

DIGEST_RE = re.compile(r"sha256:[0-9a-f]{64}")
HEX_RE = re.compile(r"[0-9a-f]{64}")
PLATFORM_RE = re.compile(r"[a-z0-9]{1,16}/[a-z0-9_]{1,16}(/[a-z0-9]{1,16})?")
NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9+._:~-]{0,127}")
DATE_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")

FIELDS = {
    None: ("format", "subject", "run", "isolation", "place", "producer"),
    "subject": ("workload_digest", "subject_kind", "platform"),
    "run": ("completed", "exit_status"),
    "isolation": ("method", "non_loopback_interfaces", "outbound_attempt"),
    "place": ("observed_on", "target_id"),
    "producer": ("tool", "supplier", "as_of"),
    "tool": ("name", "version"),
}
OPTIONAL = {"producer": ("log_sha256",)}

LIMITATIONS = (
    "An execution receipt is a document somebody supplied. Preflight did not see the run, so the receipt does not "
    "show that the run happened, and execution_verified stays false.",
    "A pin shows that the receipt is the file the caller expected. It does not show who wrote it, and no signature "
    "or root of trust is checked.",
    "The receipt's date is the one its producer states. It is not a trusted time, and no expiry is applied.",
    "A network-denied run says nothing about other channels, about GPU, CUDA or TensorRT, or about a board the run "
    "did not take place on.",
)


class Refused(ValueError):
    """A receipt that cannot be read or bound. The caller reports the reason and produces no assessment."""


def _section(value, name, what):
    wanted, optional = FIELDS[name], OPTIONAL.get(name, ())
    label = "the receipt" if name is None else f"'{name}'"
    if not isinstance(value, dict):
        raise Refused(f"{what}: {label} is not an object")
    if any(key not in value for key in wanted):
        raise Refused(f"{what}: {label} lacks a required field")
    if any(key not in wanted and key not in optional for key in value):
        raise Refused(f"{what}: {label} has a field this format does not define")
    return value


def _word(value, words, field, what):
    if not isinstance(value, str) or value not in words:
        raise Refused(f"{what}: '{field}' is not one of its listed words")
    return value


def _match(value, pattern, field, what):
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise Refused(f"{what}: '{field}' is malformed")
    return value


def parse(raw, what="--execution-receipt"):
    """The checked fields of a receipt, as a flat dictionary. Refuses anything the format does not define."""
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=nix._unique_fields,
                          parse_constant=nix._reject_constant)
    except (ValueError, RecursionError):
        raise Refused(f"{what}: not valid JSON, or a repeated field")
    data = _section(data, None, what)
    if data["format"] != FORMAT:
        raise Refused(f"{what}: the format is not {FORMAT}")
    subject = _section(data["subject"], "subject", what)
    run = _section(data["run"], "run", what)
    isolation = _section(data["isolation"], "isolation", what)
    place = _section(data["place"], "place", what)
    producer = _section(data["producer"], "producer", what)
    tool = _section(producer["tool"], "tool", what)

    completed, status = run["completed"], run["exit_status"]
    if type(completed) is not bool:
        raise Refused(f"{what}: 'completed' is not true or false")
    if completed and (type(status) is not int or not 0 <= status <= 255):
        raise Refused(f"{what}: a completed run needs an exit status from 0 to 255")
    if not completed and status is not None:
        raise Refused(f"{what}: a run that did not complete cannot carry an exit status")
    interfaces = isolation["non_loopback_interfaces"]
    if type(interfaces) is not int or not 0 <= interfaces <= INTERFACES_MAX:
        raise Refused(f"{what}: 'non_loopback_interfaces' is not a count from 0 to {INTERFACES_MAX}")
    target = place["target_id"]
    if target is not None and not (isinstance(target, str) and 1 <= len(target) <= 128 and target.isprintable()):
        raise Refused(f"{what}: 'target_id' is not a name of up to 128 printable characters, or null")
    _match(tool["name"], NAME_RE, "tool.name", what)
    _match(tool["version"], NAME_RE, "tool.version", what)
    as_of = _match(producer["as_of"], DATE_RE, "as_of", what)
    try:
        datetime.date(int(as_of[:4]), int(as_of[5:7]), int(as_of[8:]))
    except ValueError:
        raise Refused(f"{what}: 'as_of' is not a real calendar date")
    if "log_sha256" in producer:
        _match(producer["log_sha256"], HEX_RE, "log_sha256", what)
    return {
        "workload_digest": _match(subject["workload_digest"], DIGEST_RE, "workload_digest", what),
        "subject_kind": _word(subject["subject_kind"], SUBJECT_KINDS, "subject_kind", what),
        "platform": _match(subject["platform"], PLATFORM_RE, "platform", what),
        "completed": completed,
        "exit_status": status,
        "method": _word(isolation["method"], METHODS, "method", what),
        "non_loopback_interfaces": interfaces,
        "outbound_attempt": _word(isolation["outbound_attempt"], ATTEMPTS, "outbound_attempt", what),
        "observed_on": _word(place["observed_on"], tuple(PLACES), "observed_on", what),
        "supplier": _word(producer["supplier"], SUPPLIERS, "supplier", what),
    }


def _pin(pin, what):
    """The 64 hex digits of a pin given as bare hex or with a `sha256:` prefix."""
    text = pin[7:] if isinstance(pin, str) and pin.startswith("sha256:") else pin
    if not isinstance(text, str) or not HEX_RE.fullmatch(text):
        raise Refused(f"{what}: not a SHA-256 digest of 64 lowercase hex digits")
    return text


def _checks(fields, pinned):
    checks = []
    if pinned:
        checks.append(o.check("receipt.binding", o.PASS,
                              "The receipt's bytes match the pin, and its subject digest is the candidate file's.",
                              evidence=o.DECLARED,
                              detail="Identity only: not who wrote the receipt, or that the run happened."))
    else:
        checks.append(o.check("receipt.binding", o.UNKNOWN,
                              "No pin was supplied, so the receipt is not shown to be the one the caller expected.",
                              remediation="Supply the receipt's SHA-256, obtained separately, with "
                                          "--execution-receipt-pin."))

    if fields["completed"] and fields["exit_status"] == 0:
        checks.append(o.check("receipt.completed", o.PASS, "The receipt says the run completed with exit status 0.",
                              evidence=o.DECLARED, detail="An exit status is claimed; correctness is not."))
    elif fields["completed"]:
        checks.append(o.check("receipt.completed", o.FAIL,
                              "The receipt says the run completed with a non-zero exit status.", evidence=o.DECLARED))
    else:
        checks.append(o.check("receipt.completed", o.FAIL, "The receipt says the run did not complete.",
                              evidence=o.DECLARED))

    if fields["non_loopback_interfaces"] or fields["outbound_attempt"] == "succeeded":
        checks.append(o.check("receipt.isolation", o.FAIL,
                              "The receipt records an interface other than loopback, or an outbound attempt that "
                              "succeeded.", evidence=o.DECLARED))
    elif fields["outbound_attempt"] == "not-attempted":
        checks.append(o.check("receipt.isolation", o.UNKNOWN,
                              "The receipt records no deliberate outbound attempt, so the isolation was not tested "
                              "in the run.",
                              detail="The method and interface count are the producer's word alone."))
    else:
        checks.append(o.check("receipt.isolation", o.PASS,
                              "The receipt records a listed isolation method, no interface other than loopback, "
                              "and a deliberate outbound attempt that did not get out.", evidence=o.DECLARED,
                              detail="Network only; other channels are not described."))

    if fields["observed_on"] == "off-target":
        checks.append(o.check("receipt.place", o.REQUIRES_HARDWARE,
                              "The receipt says the run took place off the target.", evidence=o.DECLARED,
                              detail="An off-target run is not evidence about the board. Run on the device."))
    else:
        checks.append(o.check("receipt.place", o.UNKNOWN,
                              "The receipt says the run took place on the target; nothing ties that claim to a "
                              "device.",
                              detail="A stated place is the producer's word, not physical qualification."))
    return checks


def assess(raw, pin, subject_sha256, subject_kind, what="--execution-receipt"):
    """The `execution_receipt` section for a receipt bound to the candidate file whose SHA-256 is `subject_sha256`."""
    if len(raw) > MAX_BYTES:
        raise Refused(f"{what}: not a regular file of at most {MAX_BYTES} bytes")
    digest = hashlib.sha256(raw).hexdigest()
    if pin is not None and _pin(pin, what + "-pin") != digest:
        raise Refused(f"{what}: the file's SHA-256 disagrees with the pin")
    fields = parse(raw, what)
    if fields["subject_kind"] != subject_kind:
        raise Refused(f"{what}: the subject kind is not that of the candidate file ({subject_kind})")
    if fields["workload_digest"] != "sha256:" + subject_sha256:
        raise Refused(f"{what}: the subject digest is not the candidate file's")
    return {
        "state": "valid",
        "sha256": digest,
        "pinned": pin is not None,
        "claims": PLACES[fields["observed_on"]],
        "evidence": o.DECLARED,
        "execution_verified": False,
        "checks": _checks(fields, pin is not None),
    }
