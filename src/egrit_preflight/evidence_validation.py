"""Bounded offline validation for selected, distinct Preflight evidence records."""

from datetime import datetime
import io
import json
import tarfile
import zipfile
import math

from . import assessment, assessment_v2, capture, contract, outcomes, pack, profile
from .image import DIGEST_RE, valid_reference
from .gpu_probe import _failure_reason, _success_evidence, _GENERIC_FAILURE
from .runner import CmdResult

MAX_EVIDENCE_BYTES = min(contract.MAX_REPORT_BYTES, profile.MAX_PROFILE_BYTES)
_ASSESSMENT_PREFIX = assessment.FORMAT.rsplit("/", 1)[0] + "/"
_PACK_PREFIX = pack.FORMAT.rsplit("/", 1)[0] + "/"
_CAPTURE_PREFIX = capture.FORMAT.rsplit("/", 1)[0] + "/"
_PASTE_PREFIX = capture.PASTE_HEADER.rsplit("/", 1)[0] + "/"
_GPU_PROBE_FORMAT = "gpu-probe/1"
_GPU_PROBE_PREFIX = _GPU_PROBE_FORMAT.rsplit("/", 1)[0] + "/"
_GPU_PROBE_FIELDS = {
    "schema_version", "reference", "digest", "platform", "access", "command_attempted", "probe_reported",
    "outcome", "hardware_verified", "scope", "reason",
}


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


def _gpu_probe_consistent(document, *, platform="linux/arm64", control_stopped=False):
    """Check the retained Docker probe record, not any command or child metadata."""
    if not _GPU_PROBE_FIELDS.issubset(document):
        return False
    optional = set(document) - _GPU_PROBE_FIELDS
    if (document["platform"] != platform or document["hardware_verified"] is not False
            or type(document["command_attempted"]) is not bool or type(document["probe_reported"]) is not bool
            or not isinstance(document["reference"], str) or not isinstance(document["access"], str)
            or not all(isinstance(document[key], str) and document[key].strip() for key in ("scope", "reason"))):
        return False

    attempted, reported, outcome = document["command_attempted"], document["probe_reported"], document["outcome"]
    digest = document["digest"]
    if control_stopped and (outcome != outcomes.FAIL or attempted or reported or digest is None):
        return False
    if digest is None:
        # A refusal before digest selection; the supplied image or access arguments can be invalid.
        return outcome == outcomes.FAIL and not attempted and not reported and not optional
    ref = document["reference"]
    pinned = DIGEST_RE.search(ref) if valid_reference(ref) else None
    if (pinned is None or digest != pinned.group(1)
            or document["access"] not in ("nvidia", "cdi")):
        return False

    if "command" in optional and not isinstance(document["command"], dict):
        return False
    if outcome == outcomes.PASS:
        evidence = document.get("probe")
        return (attempted and reported and optional == {"command", "probe"}
                and isinstance(evidence, dict) and set(evidence) == {"init", "query", "device_count"}
                and all(type(value) is int for value in evidence.values())
                and evidence["init"] == evidence["query"] == 0 and evidence["device_count"] > 0)
    if reported or "probe" in optional:
        return False
    if outcome == outcomes.UNKNOWN:
        # An optional command belongs to a pull failure; a cause belongs to a separate daemon refusal.
        if attempted:
            return False
        if optional in (set(), {"command"}):
            return True
        if optional not in ({"cause"}, {"cause", "availability", "available_when"}):
            return False
        cause = document["cause"]
        if cause not in ("docker.cli.missing", "docker.daemon.timeout", "docker.daemon.permission",
                         "docker.daemon.unreachable"):
            return False
        if "availability" in optional:
            when = document["available_when"]
            return (cause in ("docker.cli.missing", "docker.daemon.unreachable")
                    and document["availability"] == outcomes.NOT_AVAILABLE_HERE
                    and isinstance(when, str) and bool(when.strip()))
        return True
    if outcome != outcomes.FAIL:
        return False
    if control_stopped:
        return (not attempted and not reported and optional in (
            set(), {"cleanup_succeeded", "container_name"}))
    # Once selected, failures can report a cleanup attempt (timeout/failed exit) or no cleanup (malformed output).
    if optional == {"command"}:
        return True
    if optional != {"command", "cleanup_succeeded", "container_name"}:
        return False
    return (type(document["cleanup_succeeded"]) is bool and isinstance(document["container_name"], str)
            and bool(document["container_name"].strip()))


def _amd64_probe_consistent(document):
    """Check the v2 diagnostic shape without promoting it to a Jetson record."""
    new = {"default_runtime", "default_runtime_consent", "isolation_controls"}
    if (not new.issubset(document) or document.get("platform") != "linux/amd64"
            or document["default_runtime"] not in (None, "runc", "nvidia")
            or type(document["default_runtime_consent"]) is not bool):
        return False
    controls = document["isolation_controls"]
    if not isinstance(controls, dict) or set(controls) != {"runc", "nvidia-void", "default"}:
        return False
    stopped = False
    previous_control_missing = False
    for route in ("runc", "nvidia-void", "default"):
        row = controls[route]
        if not isinstance(row, dict) or row.get("observation") not in (
                "UNKNOWN", "DRIVER_VISIBLE", "NO_DRIVER_RESPONSE"):
            return False
        obs = row["observation"]
        if "command" not in row:
            if (set(row) != {"observation", "reason"} or obs != "UNKNOWN"
                    or not isinstance(row["reason"], str) or not row["reason"].strip()):
                return False
            if route != "default":
                previous_control_missing = True
            continue
        if (stopped or previous_control_missing or document.get("digest") is None
                or (route == "default" and (not document["default_runtime_consent"]
                                            or document["default_runtime"] is None))):
            return False
        if (set(row) - {"observation", "command", "container_name", "cleanup_succeeded", "reason"}
                or not isinstance(row.get("container_name"), str) or not row["container_name"].strip()
                or ("cleanup_succeeded" in row and type(row["cleanup_succeeded"]) is not bool)
                or ("reason" in row and not isinstance(row["reason"], str))):
            return False
        cmd = row["command"]
        if (not isinstance(cmd, dict) or type(cmd.get("returncode")) is not int
                or type(cmd.get("timed_out")) is not bool
                or type(cmd.get("output_truncated", False)) is not bool
                or not isinstance(cmd.get("stdout"), str) or not isinstance(cmd.get("stderr"), str)
                or not isinstance(cmd.get("argv"), list) or not all(isinstance(a, str) for a in cmd["argv"])):
            return False
        argv = cmd["argv"]
        # Check the recorded route is the one the row names. This is still
        # only saved-command consistency, not authentication or execution.
        def selected(flag):
            if argv.count(flag) != 1 or argv.index(flag) + 1 == len(argv):
                return None
            return argv[argv.index(flag) + 1]
        visible = "NVIDIA_VISIBLE_DEVICES=0" if route == "default" else "NVIDIA_VISIBLE_DEVICES=void"
        if (argv[:2] != ["docker", "run"] or selected("--name") != row["container_name"]
                or selected("--platform") != "linux/amd64" or selected("--pull") != "never"
                or "--device" in argv or "--gpus" in argv
                or len([a for a in argv if a.startswith("NVIDIA_VISIBLE_DEVICES=")]) != 1
                or visible not in argv
                or (route == "default" and "--runtime" in argv)
                or (route != "default" and selected("--runtime") != ("runc" if route == "runc" else "nvidia"))):
            return False
        r = CmdResult(cmd["argv"], cmd["returncode"], cmd["stdout"], cmd["stderr"],
                      cmd["timed_out"], truncated=cmd.get("output_truncated", False))
        expected = "UNKNOWN"
        if _success_evidence(r) is not None:
            expected = "DRIVER_VISIBLE"
        elif not r.timed_out and row.get("cleanup_succeeded") is True and _failure_reason(r) != _GENERIC_FAILURE:
            expected = "NO_DRIVER_RESPONSE"
        if obs != expected:
            return False
        if row.get("cleanup_succeeded") is False or (route != "default" and obs == "DRIVER_VISIBLE"):
            stopped = True
    # Reuse the base outcome/digest rules without changing the v1 platform contract.
    common = {key: value for key, value in document.items() if key not in new}
    if stopped:
        cleanup_failed = [r for r in controls.values() if r.get("cleanup_succeeded") is False]
        if cleanup_failed:
            if (len(cleanup_failed) != 1 or common.get("cleanup_succeeded") is not False
                    or common.get("container_name") != cleanup_failed[0]["container_name"]):
                return False
        elif "cleanup_succeeded" in common or "container_name" in common:
            return False
    elif common.get("command_attempted") is True:
        required = ["runc", "nvidia-void"]
        if document["default_runtime_consent"] and document["default_runtime"] is not None:
            required.append("default")
        if any("command" not in controls[route] for route in required):
            return False
    return _gpu_probe_consistent(common, platform="linux/amd64", control_stopped=stopped)



_MAX_ARCHIVE_ENTRIES = 1024
_MAX_ARCHIVE_UNCOMPRESSED_BYTES = 16 * 1024 * 1024


def _is_safe_archive_member_name(name):
    if not isinstance(name, str) or not name or name.startswith("/") or "\\" in name:
        return False
    parts = name.split("/")
    return ".." not in parts


def _looks_like_archive(raw):
    if raw.startswith(b"\x1f\x8b") or raw.startswith(b"PK\x03\x04") or raw.startswith(b"PK\x05\x06"):
        return True
    return len(raw) > 262 and raw[257:262] == b"ustar"


def _validate_archive(raw, expected_reference_sha256):
    kind = "archive"
    if expected_reference_sha256 is not None:
        return _outcome("unexpected_reference_pin", kind, "1")
    if raw.startswith(b"PK\x03\x04") or raw.startswith(b"PK\x05\x06"):
        try:
            with zipfile.ZipFile(io.BytesIO(raw), "r") as zf:
                infos = zf.infolist()
                if len(infos) > _MAX_ARCHIVE_ENTRIES:
                    return _outcome("invalid_evidence", kind, "1")
                total = 0
                for info in infos:
                    if not _is_safe_archive_member_name(info.filename):
                        return _outcome("invalid_evidence", kind, "1")
                    if (info.external_attr >> 16) & 0o170000 == 0o120000:
                        return _outcome("invalid_evidence", kind, "1")
                    total += info.file_size
                    if total > _MAX_ARCHIVE_UNCOMPRESSED_BYTES:
                        return _outcome("invalid_evidence", kind, "1")
                if zf.testzip() is not None:
                    return _outcome("invalid_evidence", kind, "1")
        except (zipfile.BadZipFile, OSError, ValueError):
            return _outcome("invalid_evidence", kind, "1")
        return _outcome(None, kind, "1")
    try:
        mode = "r:gz" if raw.startswith(b"\x1f\x8b") else "r:"
        with tarfile.open(fileobj=io.BytesIO(raw), mode=mode) as tf:
            count = 0
            total = 0
            for member in tf:
                count += 1
                if count > _MAX_ARCHIVE_ENTRIES:
                    return _outcome("invalid_evidence", kind, "1")
                if not _is_safe_archive_member_name(member.name):
                    return _outcome("invalid_evidence", kind, "1")
                if not (member.isfile() or member.isdir()):
                    return _outcome("invalid_evidence", kind, "1")
                total += member.size
                if total > _MAX_ARCHIVE_UNCOMPRESSED_BYTES:
                    return _outcome("invalid_evidence", kind, "1")
    except (tarfile.TarError, EOFError, OSError, ValueError):
        return _outcome("invalid_evidence", kind, "1")
    return _outcome(None, kind, "1")


def _target_record_consistent(document):
    required = {"name", "architecture", "software", "runtimes", "status", "sources"}
    if not required.issubset(document.keys()):
        return False
    for key in ("name", "architecture", "status"):
        if not isinstance(document[key], str) or not document[key].strip():
            return False
    for key in ("software", "runtimes"):
        if not isinstance(document[key], dict):
            return False
    sources = document["sources"]
    if not isinstance(sources, list) or not sources:
        return False
    for item in sources:
        if not isinstance(item, dict):
            return False
        for field in ("what", "url", "retrieved"):
            if not isinstance(item.get(field), str) or not item[field].strip():
                return False
    return True


def _validate_paste(text, expected_reference_sha256):
    kind = "capture-paste"
    version_token = text[len(_PASTE_PREFIX):].split(None, 1)
    if not version_token or version_token[0] != "1":
        return _outcome("unsupported_version", kind)
    if expected_reference_sha256 is not None:
        return _outcome("unexpected_reference_pin", kind, "1")
    try:
        capture.decode_paste(text, standalone=True)
    except capture.Damaged:
        return _outcome("invalid_evidence", kind, "1")
    return _outcome(None, kind, "1")


def validate_evidence(data, *, expected_reference_sha256=None):
    """Return a stable validation result for bytes or text; never return input fields.

    Assessment v2 additionally requires an independently supplied reference digest.
    Only the installed evaluator's allowlisted reference may be read. A target pack
    is checked at the current clock time; its signature and record claims are not verified.
    Capture manifests are checked as JSON only; no bundle or listed file is read.
    GPU probe records are checked structurally; v2 also checks saved control-output consistency. No device is checked.
    """
    if not isinstance(data, (bytes, str)):
        return _outcome("invalid_input_type")
    if len(data) > MAX_EVIDENCE_BYTES:
        return _outcome("input_too_large")
    try:
        raw = data.encode("utf-8") if isinstance(data, str) else data
        if len(raw) > MAX_EVIDENCE_BYTES:
            return _outcome("input_too_large")
        if isinstance(data, bytes) and _looks_like_archive(raw):
            return _validate_archive(raw, expected_reference_sha256)
        text = raw.decode("utf-8")
        candidate = text.lstrip()
        if candidate.startswith(_PASTE_PREFIX):
            return _validate_paste(candidate, expected_reference_sha256)
        document = json.loads(text, object_pairs_hook=_unique_object,
                              parse_constant=_reject_constant, parse_float=_finite_float)
    except (ValueError, RecursionError):
        return _outcome("invalid_json")
    if not isinstance(document, dict):
        return _outcome("unsupported_format")

    tool = document.get("tool")
    is_report = isinstance(tool, dict) and tool.get("name") == "egrit-preflight" and "schema_version" in document
    is_profile = document.get("document") == profile.DOCUMENT
    schema_version = document.get("schema_version")
    is_gpu_probe = isinstance(schema_version, str) and schema_version.startswith(_GPU_PROBE_PREFIX)
    has_format = "format" in document
    if sum((is_report, is_profile, is_gpu_probe, has_format)) > 1:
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

    if is_gpu_probe:
        kind = "gpu-probe"
        if schema_version not in (_GPU_PROBE_FORMAT, "gpu-probe/2"):
            return _outcome("unsupported_version", kind)
        version = schema_version.rsplit("/", 1)[1]
        if expected_reference_sha256 is not None:
            return _outcome("unexpected_reference_pin", kind, version)
        checker = _gpu_probe_consistent if version == "1" else _amd64_probe_consistent
        return _outcome(None if checker(document) else "invalid_evidence", kind, version)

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
    if isinstance(document, dict) and {"name", "architecture", "software", "runtimes", "status", "sources"}.issubset(document.keys()):
        if expected_reference_sha256 is not None:
            return _outcome("unexpected_reference_pin", "target-record", "1")
        return _outcome(None if _target_record_consistent(document) else "invalid_evidence", "target-record", "1")
    return _outcome("unsupported_format")
