"""Bounded offline validation for selected, distinct Preflight evidence records."""

from datetime import datetime
import json
import math

from . import assessment, assessment_v2, capture, contract, pack, profile

MAX_EVIDENCE_BYTES = min(contract.MAX_REPORT_BYTES, profile.MAX_PROFILE_BYTES)
_ASSESSMENT_PREFIX = assessment.FORMAT.rsplit("/", 1)[0] + "/"
_PACK_PREFIX = pack.FORMAT.rsplit("/", 1)[0] + "/"
_CAPTURE_PREFIX = capture.FORMAT.rsplit("/", 1)[0] + "/"


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON member")
        result[key] = value
    return result


def _reject_constant(_):
    raise ValueError("non-standard JSON constant")


def _finite_float(value):
    result = float(value)
    if not math.isfinite(result):
        raise ValueError("non-finite JSON number")
    return result


def _outcome(code=None, kind=None, version=None):
    return {"valid": code is None, "kind": kind, "version": version, "code": code}


def _validate_assessment(document, version, expected_reference_sha256):
    if version == "2":
        if expected_reference_sha256 is None:
            return "reference_required"
        if not isinstance(expected_reference_sha256, str) or not assessment_v2.DIGEST.fullmatch(
            expected_reference_sha256
        ):
            return "invalid_reference_pin"
        target = document.get("target")
        if not isinstance(target, dict) or target.get("reference_sha256") != expected_reference_sha256:
            return "reference_mismatch"
        reader = assessment_v2.read_assessment
    else:
        if expected_reference_sha256 is not None:
            return "unexpected_reference_pin"
        reader = assessment.read_assessment
    try:
        reader(document)
    except OSError:
        return "reference_unavailable"
    except ValueError:
        return "invalid_evidence"
    return None


def _validate_pack(document, expected_reference_sha256):
    if expected_reference_sha256 is not None:
        return "unexpected_reference_pin"
    try:
        pack.check_pack(document)
    except pack.PackRefused as exc:
        return {"digest_mismatch": "pack_digest_mismatch", "expired": "pack_expired",
                "not_yet_valid": "pack_not_yet_valid"}.get(exc.reason, "invalid_evidence")
    except RecursionError:
        return "invalid_evidence"
    return None


def _capture_manifest_consistent(document):
    """Compare writer metadata and references without opening or verifying any result file."""
    created_at = document.get("created_at")
    if (not isinstance(created_at, str) or not created_at.isascii()
            or not contract.TIMESTAMP_RE.fullmatch(created_at)):
        return False
    try:
        datetime.strptime(created_at, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return False

    for field in ("tool_version", "scope"):
        text = document.get(field)
        if not isinstance(text, str) or not text.strip():
            return False
    steps, files = document.get("steps"), document.get("files")
    if "environment" not in document or not isinstance(steps, dict) or not isinstance(files, dict):
        return False

    expected = set()
    for name, row in steps.items():
        if (not capture.NAME_RE.fullmatch(name) or not isinstance(row, dict)
                or not {"ran", "reason", "file"}.issubset(row)):
            return False
        if row["ran"] is True:
            filename = f"{name}.json"
            if filename == capture.MANIFEST or row["reason"] is not None or row["file"] != filename:
                return False
            expected.add(filename)
        elif row["ran"] is False:
            reason = row["reason"]
            if row["file"] is not None or not isinstance(reason, str) or not reason.strip():
                return False
        else:
            return False
    return set(files) == expected and all(isinstance(digest, str) and contract.DIGEST_RE.fullmatch(digest)
                                         for digest in files.values())


def validate_evidence(data, *, expected_reference_sha256=None):
    """Return a stable validation result for bytes or text; never return input fields.

    Assessment v2 additionally requires an independently supplied reference digest.
    Only the installed evaluator's allowlisted reference may be read. A target pack
    is checked at the current clock time; its signature and record claims are not verified.
    Capture manifests are checked as JSON only; no bundle or listed file is read.
    """
    if not isinstance(data, (bytes, str)):
        return _outcome("invalid_input_type")
    if len(data) > MAX_EVIDENCE_BYTES:
        return _outcome("input_too_large")
    try:
        raw = data.encode("utf-8") if isinstance(data, str) else data
        if len(raw) > MAX_EVIDENCE_BYTES:
            return _outcome("input_too_large")
        document = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object,
                              parse_constant=_reject_constant, parse_float=_finite_float)
    except (ValueError, RecursionError):
        return _outcome("invalid_json")
    if not isinstance(document, dict):
        return _outcome("unsupported_format")

    tool = document.get("tool")
    is_report = isinstance(tool, dict) and tool.get("name") == "egrit-preflight" and "schema_version" in document
    is_profile = document.get("document") == profile.DOCUMENT
    has_format = "format" in document
    if sum((is_report, is_profile, has_format)) > 1:
        return _outcome("ambiguous_format")

    if is_report or is_profile:
        kind = "report" if is_report else "vendor-profile"
        version = document.get("schema_version" if is_report else "profile_version")
        if version != "1":
            return _outcome("unsupported_version", kind)
        if expected_reference_sha256 is not None:
            return _outcome("unexpected_reference_pin", kind, version)
        checker = contract.check_report if is_report else profile.check_profile
        return _outcome("invalid_evidence" if checker(document) else None, kind, version)

    record_format = document.get("format")
    if isinstance(record_format, str) and record_format.startswith(_CAPTURE_PREFIX):
        kind = "capture-manifest"
        if record_format != capture.FORMAT:
            return _outcome("unsupported_version", kind)
        if expected_reference_sha256 is not None:
            return _outcome("unexpected_reference_pin", kind, "1")
        return _outcome(None if _capture_manifest_consistent(document) else "invalid_evidence", kind, "1")
    if isinstance(record_format, str) and record_format.startswith(_PACK_PREFIX):
        if record_format != pack.FORMAT:
            return _outcome("unsupported_version", "target-pack")
        return _outcome(_validate_pack(document, expected_reference_sha256), "target-pack", "1")
    if isinstance(record_format, str) and record_format.startswith(_ASSESSMENT_PREFIX):
        if record_format not in (assessment.FORMAT, assessment_v2.FORMAT):
            return _outcome("unsupported_version", "target-assessment")
        version = "1" if record_format == assessment.FORMAT else "2"
        return _outcome(_validate_assessment(document, version, expected_reference_sha256),
                        "target-assessment", version)
    return _outcome("unsupported_format")
