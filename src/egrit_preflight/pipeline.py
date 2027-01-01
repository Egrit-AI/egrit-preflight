"""Standalone, static application pipeline declaration comparison (#157).

Pins establish byte identity, not authenticity or physical compatibility.
Reads only the local files it is given; no network, execution, Egrit account or platform dependency.
"""
import datetime
import hashlib
import json
import os
import re
import stat

from . import assessment_v2

FORMAT = "egrit-preflight.pipeline/1"
FACTS = "egrit-preflight.pipeline-facts/1"
RESULT = "egrit-preflight.pipeline-assessment/3"
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
NAME = re.compile(r"[a-zA-Z0-9_.:/-]{1,128}")
FIELDS = ("inputs", "preprocessing", "postprocessing", "runtime_dependencies", "resources")
BINDINGS = ("workload_digest", "config_digest", "manifest_digest", "platform")
# Facts that a facts document may say the origin of (#157): every value an assessment compares.
GRADED = ("manifest_digest", "platform", "target_id") + FIELDS
GRADES = ("observed", "declared")  # strongest first
# What an application needs, and how each figure is known (#267). A declaration may grade only these.
REQUIRED = ("runtime_dependencies", "resources")
# Strongest first. An estimate is a named tool's prediction: above a bare statement, below a measurement.
REQUIREMENT_GRADES = ("observed", "estimated", "declared")
ORDER = ("observed", "estimated", "declared", "ungraded")  # strongest first, both sides; version 3 results
# pipeline-assessment/4 (#282), asked for by name. Version 3 stays the default until its readers are confirmed.
RESULT_4 = "egrit-preflight.pipeline-assessment/4"
RESULTS = (RESULT, RESULT_4)
# How a requirement is known in a version 4 result, strongest first. The place is the declaration's word, never
# proof of a physical run. An observation that names no place is not one made on the target.
REQUIREMENT_ORDER = ("observed-on-target", "observed-off-target", "observed-place-unknown", "estimated",
                     "declared", "ungraded")
FACT_ORDER = ("observed", "declared", "ungraded")  # strongest first; a facts document names no place
MEASURES = ("typical", "worst-case")
OBSERVED_ON = ("target", "off-target")
INSTRUMENT = re.compile(r"[^\x00-\x1f\x7f]{1,128}")
SUPPLIERS = ("vendor", "isv", "operator", "tool", "third-party")
REFERENCE = re.compile(r"[^\x00-\x1f\x7f]{1,256}")


MAX_DOCUMENT_BYTES = 1024 * 1024
MAX_ARTIFACT_BYTES = 256 * 1024 * 1024


def digest(raw):
    if not isinstance(raw, bytes):
        raise ValueError("expected exact artifact bytes")
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def digest_file(path, *, max_bytes=MAX_ARTIFACT_BYTES):
    """Stream-hash a regular file in bounded chunks without loading it into memory."""
    return _read_artifact(path, max_bytes, keep_document=False)


def read_workload_file(path):
    """Keep small workload records for inspection and stream larger artifacts to a digest."""
    return _read_artifact(path, MAX_ARTIFACT_BYTES, keep_document=True)


def _read_artifact(path, max_bytes, *, keep_document):
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(path, flags)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError("expected regular file")
        if st.st_size > max_bytes:
            raise ValueError("artifact exceeds maximum size")
        # Own the descriptor explicitly, even if fdopen fails before returning a stream.
        with os.fdopen(fd, "rb", closefd=False) as stream:
            prefix = stream.read(MAX_DOCUMENT_BYTES + 1) if keep_document else b""
            total = len(prefix)
            if total > max_bytes:
                raise ValueError("artifact exceeds maximum size")
            if keep_document and total <= MAX_DOCUMENT_BYTES:
                return prefix
            h = hashlib.sha256(prefix)
            for chunk in iter(lambda: stream.read(65536), b""):
                total += len(chunk)
                if total > max_bytes:
                    raise ValueError("artifact exceeds maximum size")
                h.update(chunk)
            return "sha256:" + h.hexdigest()
    finally:
        os.close(fd)


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _constant(value):
    raise ValueError("non-finite JSON number")


def _load(raw):
    if not isinstance(raw, bytes) or len(raw) > MAX_DOCUMENT_BYTES:
        raise ValueError("expected JSON bytes, at most 1 MiB")
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=_pairs, parse_constant=_constant)
    except (UnicodeError, RecursionError) as exc:
        raise ValueError("invalid JSON") from exc


def _name(value):
    return isinstance(value, str) and NAME.fullmatch(value) is not None


def _digest(value):
    return isinstance(value, str) and DIGEST.fullmatch(value) is not None


def _exact(value, keys):
    if not isinstance(value, dict) or set(value) != set(keys):
        raise ValueError("unexpected or missing document fields")


def _map(value, validator):
    if not isinstance(value, dict) or len(value) > 128:
        raise ValueError("expected bounded object")
    for key, item in value.items():
        if not _name(key) or not validator(item):
            raise ValueError("invalid named entry")


def _tensor(value):
    if not isinstance(value, dict) or set(value) != {"dtype", "shape", "layout"}:
        return False
    shape = value["shape"]
    return (_name(value["dtype"]) and _name(value["layout"]) and isinstance(shape, list)
            and 1 <= len(shape) <= 8 and all(type(n) is int and 0 < n <= 2**31-1 for n in shape))


def _stages(value):
    return isinstance(value, list) and len(value) <= 128 and all(_digest(x) for x in value)


def _resource(value):
    return type(value) is int and 0 <= value <= 2**53-1


def _date(value):
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return False
    try:
        datetime.date.fromisoformat(value)
    except ValueError:
        return False
    return True


def _tool(value):
    return (isinstance(value, dict) and set(value) == {"name", "version"}
            and _name(value["name"]) and _name(value["version"]))


def _requirement_extras(key, entry):
    """What an estimated or observed requirement must or may say about how it was produced (#267)."""
    grade = entry["grade"]
    allowed = {"estimated": {"tool", "measures"}, "observed": {"tool", "observed_on", "instrument"}}.get(grade, set())
    if not set(entry) & {"tool", "measures", "observed_on", "instrument"} <= allowed:
        raise ValueError("provenance field not allowed for this grade")
    if grade == "estimated" and "tool" not in entry:
        raise ValueError("an estimate names its tool and version")
    if "tool" in entry and not _tool(entry["tool"]):
        raise ValueError("invalid provenance tool")
    # An estimated resource says whether it is a typical or a worst-case figure; a dependency has no such reading.
    if (grade == "estimated" and key == "resources") != ("measures" in entry):
        raise ValueError("an estimated resource says what it measures, and nothing else does")
    if "measures" in entry and entry["measures"] not in MEASURES:
        raise ValueError("invalid provenance measure")
    if "observed_on" in entry and entry["observed_on"] not in OBSERVED_ON:
        raise ValueError("invalid provenance observation place")
    if "instrument" in entry and (not isinstance(entry["instrument"], str)
                                  or not INSTRUMENT.fullmatch(entry["instrument"])):
        raise ValueError("invalid provenance instrument")


def _provenance(value, doc, requirement=False):
    """Where each fact came from: a grade and a supplier role, never a person's name.

    In a declaration (`requirement`), how each figure the application needs is known (#267).
    """
    if not isinstance(value, dict) or not value:
        raise ValueError("expected a non-empty provenance object")
    extras = {"tool", "measures", "observed_on", "instrument"} if requirement else set()
    for key, entry in value.items():
        if key not in (REQUIRED if requirement else GRADED):
            raise ValueError("provenance names an unknown fact")
        if doc[key] is None:
            raise ValueError("provenance for a null fact")
        if requirement and not doc[key]:
            raise ValueError("provenance for an empty requirement")
        if not isinstance(entry, dict) or not {"grade", "supplier", "reference", "as_of"} <= set(entry) \
                or not set(entry) <= {"grade", "supplier", "reference", "sha256", "as_of"} | extras:
            raise ValueError("unexpected or missing provenance fields")
        if entry["grade"] not in (REQUIREMENT_GRADES if requirement else GRADES) \
                or entry["supplier"] not in SUPPLIERS:
            raise ValueError("invalid provenance grade or supplier")
        if requirement:
            _requirement_extras(key, entry)
        if not isinstance(entry["reference"], str) or not REFERENCE.fullmatch(entry["reference"]):
            raise ValueError("invalid provenance reference")
        if entry.get("sha256") is not None and not _digest(entry["sha256"]):
            raise ValueError("invalid provenance digest")
        if not _date(entry["as_of"]):
            raise ValueError("invalid provenance date")


def _document(raw, format):
    doc = _load(raw)
    extra = ("target_id",) if format == FACTS else ()
    provenance = doc.pop("provenance", None) if isinstance(doc, dict) else None
    _exact(doc, ("format",) + BINDINGS + FIELDS + extra)
    if doc["format"] != format:
        raise ValueError("unsupported pipeline format")
    for key in BINDINGS[:2]:
        if not _digest(doc[key]):
            raise ValueError("invalid binding digest")
    # null: no container image exists yet (for example, a bare model file).
    if doc["manifest_digest"] is not None and not _digest(doc["manifest_digest"]):
        raise ValueError("invalid binding digest")
    if not isinstance(doc["platform"], str) or not re.fullmatch(r"[a-z0-9_-]+/[a-z0-9_-]+(/[a-z0-9_-]+)?", doc["platform"]):
        raise ValueError("invalid platform")
    if extra and not _name(doc["target_id"]):
        raise ValueError("invalid target identity")
    for key in FIELDS:
        value = doc[key]
        if value is None and format == FACTS:
            continue
        if key == "inputs":
            _map(value, _tensor)
            if not value and format == FORMAT:
                raise ValueError("declare at least one input")
        elif key in ("preprocessing", "postprocessing"):
            if not _stages(value):
                raise ValueError("expected ordered artifact digests")
        elif key == "runtime_dependencies":
            _map(value, _name)
        elif key == "resources":
            _map(value, _resource)
    if provenance is not None:
        _provenance(provenance, doc, requirement=format == FORMAT)
    doc["provenance"] = provenance or {}
    return doc


def _resource_check(required, available):
    # memory_bytes is a minimum capacity and the only resource compared.
    # Other names stay unknown until a source defines their unit and rule.
    if "memory_bytes" in required and "memory_bytes" in available:
        if available["memory_bytes"] < required["memory_bytes"]:
            return "mismatch", "Available memory_bytes is below the required minimum"
    unsupported = sorted(set(required) - {"memory_bytes"})
    if unsupported:
        return "unknown", "No comparison rule for: " + ", ".join(unsupported)
    if "memory_bytes" in required and "memory_bytes" not in available:
        return "unknown", "Supply available memory_bytes"
    return "match", "All declared minimum capacities are satisfied"


def _workload_manifest_check(workload, platform, expected):
    if platform is None or expected is None:
        return "unknown", "Supply the expected platform and manifest digest"
    try:
        record = _load(workload)
    except ValueError:
        record = None
    if not isinstance(record, dict) or record.get("format") != assessment_v2.WORKLOAD_FORMAT:
        return "unknown", "Manifest selection requires a bounded target-workload/2 record"
    assessment_v2.validate_workload(record)
    for child in record["manifests"]:
        if child["platform"] == platform:
            if child["digest"] != expected:
                return "mismatch", "The selected workload record entry names a different manifest"
            if "unknown" in platform.split("/")[:2]:
                return "unknown", "The manifest entry lacks a known operating system or architecture"
            return "match", "The selected workload record entry matches the expected manifest digest"
    # Same operating system and architecture, different or absent variant (linux/arm64 against
    # linux/arm64/v8): a naming difference the caller must settle, not a verified contradiction.
    base = platform.split("/")[:2]
    variants = sorted(c["platform"] for c in record["manifests"] if c["platform"].split("/")[:2] == base)
    if variants:
        return "unknown", ("The workload record names " + ", ".join(variants) + ", not exactly " + platform
                           + "; confirm the variant and supply that platform")
    return "mismatch", "The workload record contains no manifest for the expected platform"


def _requirement_grade(evidence):
    """One requirement's place on the version 4 scale (#282)."""
    if evidence == "ungraded":
        return "ungraded"
    if evidence["grade"] != "observed":
        return evidence["grade"]
    return {"target": "observed-on-target", "off-target": "observed-off-target"}.get(
        evidence.get("observed_on"), "observed-place-unknown")


def _weakest(grades, order):
    return max(grades, key=order.index, default=None)


def assess(workload, config, declaration=None, facts=None, *, declaration_pin=None, facts_pin=None,
           expected_manifest=None, expected_platform=None, expected_target=None, result_format=RESULT):
    """Compare exact, independently pinned local documents; unknown is not success.

    A pinned document whose bytes disagree with its pin, or that binds other workload or
    configuration bytes, raises ValueError: the evidence is refused, not assessed.

    Facts are caller-supplied static evidence, not authenticated observations. A facts document may
    say where each fact came from (`provenance`), and a declaration how each figure the application
    needs is known (declared, estimated by a named tool, or observed). Each compared check reports
    those grades, and `weakest_match_grade` the weakest behind a match. A grade never changes an outcome.
    Resource keys have explicit units by contract; versions compare exactly.

    `result_format` chooses the result: version 3 by default, unchanged, or `RESULT_4` (#282). Version 4
    compares the same way and gives every check the same outcome. It differs in three things: it grades each
    side on its own scale, it tells an observation on the target from one off it and from one that names no
    place, and a match whose requirement is known only by an estimate cannot give a static match.
    """
    if result_format not in RESULTS:
        raise ValueError("unsupported result format")
    for pin in (declaration_pin, facts_pin):
        if pin is not None and not _digest(pin):
            raise ValueError("invalid expected digest")
    if expected_manifest is not None and not _digest(expected_manifest):
        raise ValueError("invalid expected manifest digest")
    if (expected_platform is not None
            and (not isinstance(expected_platform, str)
                 or not re.fullmatch(r"[a-z0-9_-]+/[a-z0-9_-]+(/[a-z0-9_-]+)?", expected_platform))):
        raise ValueError("invalid expected platform")
    if expected_target is not None and not _name(expected_target):
        raise ValueError("invalid expected target")
    workload_id = workload if _digest(workload) else digest(workload)
    config_id = config if _digest(config) else digest(config)
    d = _document(declaration, FORMAT) if declaration is not None else None
    f = _document(facts, FACTS) if facts is not None else None
    checks = []

    def add(key, outcome, reason):
        checks.append({"id": key, "outcome": outcome, "reason": reason})

    for name, raw, pin, doc in (("declaration", declaration, declaration_pin, d), ("facts", facts, facts_pin, f)):
        if raw is None or pin is None:
            add(name, "unknown", "Missing document or independently supplied digest")
        elif digest(raw) != pin:
            # Untrustworthy evidence is refused, not judged incompatible (#157).
            raise ValueError("refused: " + name + " bytes disagree with the expected digest")
        elif doc["workload_digest"] != workload_id or doc["config_digest"] != config_id:
            raise ValueError("refused: " + name + " binds different workload or configuration bytes")
        else:
            add(name, "match", "Exact document and workload/configuration bindings match")

    if all(c["outcome"] == "match" for c in checks):
        start = len(checks)
        no_image = d["manifest_digest"] is None and f["manifest_digest"] is None
        for key, expected in (("manifest_digest", expected_manifest), ("platform", expected_platform)):
            if key == "manifest_digest" and expected is None and no_image:
                add(key, "unknown", "No container image yet: both documents give a null manifest_digest")
            elif expected is None:
                add(key, "unknown", "Supply an independent expected " + key)
            else:
                add(key, "match" if d[key] == expected and f[key] == expected else "mismatch",
                    "Compare declared and evidenced " + key + " with the independent expectation")
        if expected_manifest is None and no_image:
            add("workload_manifest", "unknown", "No container image yet, so no manifest can be selected")
        else:
            add("workload_manifest", *_workload_manifest_check(workload, expected_platform, expected_manifest))
        if expected_target is None:
            add("target_id", "unknown", "Supply an independent expected target identity")
        else:
            add("target_id", "match" if f["target_id"] == expected_target else "mismatch",
                "Compare the reported target with the independent expectation")
        for key in FIELDS:
            required, available = d[key], f[key]
            if available is None:
                add(key, "unknown", "Supply independent static facts")
            elif key == "resources":
                add(key, *_resource_check(required, available))
            elif key == "runtime_dependencies":
                missing = set(required) - set(available)
                bad = any(available[k] != required[k]
                          for k in set(required) & set(available))
                add(key, "mismatch" if bad else "unknown" if missing else "match",
                    "Compare required versions; supply any missing entries")
            else:
                add(key, "match" if required == available else "mismatch",
                    "Compare complete input interface or ordered stage identities")
        # Where each compared fact came from (#157). Reported only; it never changes an outcome.
        for check in checks[start:]:
            key = check["id"]
            if key in GRADED and f[key] is not None:
                entry = f["provenance"].get(key)
                check["evidence"] = ({k: entry[k] for k in ("grade", "supplier", "as_of")}
                                     if entry else "ungraded")
            # How the application's own figure is known (#267). An empty requirement has nothing to grade.
            if key in REQUIRED and d[key]:
                entry = d["provenance"].get(key)
                check["requirement_evidence"] = (
                    {k: entry[k] for k in ("grade", "supplier", "as_of", "tool", "measures", "observed_on",
                                           "instrument") if k in entry} if entry else "ungraded")
    else:
        for key in ("manifest_digest", "platform", "workload_manifest", "target_id") + FIELDS:
            add(key, "unknown", "Resolve document identity before comparison")

    outcomes = {c["outcome"] for c in checks}
    matched = [c for c in checks if c["outcome"] == "match"]
    facts_verified = next(c for c in checks if c["id"] == "facts")["outcome"] == "match"
    target_verified = facts_verified and expected_target is not None and f["target_id"] == expected_target
    result = {"format": result_format, "scope": "static-declarations", "hardware_verified": False,
              "execution_authorised": False, "workload_digest": workload_id, "config_digest": config_id,
              "declaration_digest": digest(declaration) if declaration is not None else None,
              "facts_digest": digest(facts) if facts is not None else None,
              "expected_declaration_digest": declaration_pin, "expected_facts_digest": facts_pin,
              "expected_manifest_digest": expected_manifest,
              "expected_platform": expected_platform,
              "expected_target_id": expected_target,
              "target_id": f["target_id"] if target_verified else None,
              "checks": checks}
    decision = "reject" if "mismatch" in outcomes else "unresolved" if "unknown" in outcomes else "static-match"
    if result_format == RESULT:
        graded = [c[side] for c in matched for side in ("evidence", "requirement_evidence") if side in c]
        result["weakest_match_grade"] = _weakest(("ungraded" if e == "ungraded" else e["grade"] for e in graded),
                                                 ORDER)
    else:
        result["weakest_requirement_grade"] = _weakest(
            (_requirement_grade(c["requirement_evidence"]) for c in matched if "requirement_evidence" in c),
            REQUIREMENT_ORDER)
        result["weakest_fact_grade"] = _weakest(
            ("ungraded" if c["evidence"] == "ungraded" else c["evidence"]["grade"]
             for c in matched if "evidence" in c), FACT_ORDER)
        # An estimate is a prediction, not a supported fact: alone it does not establish a match (#282).
        estimates = sorted(c["id"] for c in matched
                           if _requirement_grade(c.get("requirement_evidence", "ungraded")) == "estimated")
        result["estimate_only_matches"] = estimates
        if estimates and decision == "static-match":
            decision = "unresolved"
    result["decision"] = decision
    return result
