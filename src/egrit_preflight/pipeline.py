"""Standalone, static application pipeline declaration comparison (#157).

Pins establish byte identity, not authenticity or physical compatibility.
No I/O, network, execution, Egrit account or platform dependency.
"""
import hashlib
import json
import os
import re
import stat

FORMAT = "egrit-preflight.pipeline/1"
FACTS = "egrit-preflight.pipeline-facts/1"
RESULT = "egrit-preflight.pipeline-assessment/1"
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
NAME = re.compile(r"[a-zA-Z0-9_.:/-]{1,128}")
FIELDS = ("inputs", "preprocessing", "postprocessing", "runtime_dependencies", "resources")
BINDINGS = ("workload_digest", "config_digest", "manifest_digest", "platform")


MAX_ARTIFACT_BYTES = 256 * 1024 * 1024


def digest(raw):
    if not isinstance(raw, bytes):
        raise ValueError("expected exact artifact bytes")
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def digest_file(path, *, max_bytes=MAX_ARTIFACT_BYTES):
    """Stream-hash a regular file in bounded chunks without loading it into memory."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError("expected regular file")
        if st.st_size > max_bytes:
            raise ValueError("artifact exceeds maximum size")
        h = hashlib.sha256()
        total = 0
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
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
    if not isinstance(raw, bytes) or len(raw) > 1024 * 1024:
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


def _document(raw, format):
    doc = _load(raw)
    extra = ("target_id",) if format == FACTS else ()
    _exact(doc, ("format",) + BINDINGS + FIELDS + extra)
    if doc["format"] != format:
        raise ValueError("unsupported pipeline format")
    for key in BINDINGS[:3]:
        if not _digest(doc[key]):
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
    return doc


def assess(workload, config, declaration=None, facts=None, *, declaration_pin=None, facts_pin=None,
           expected_manifest=None, expected_platform=None, expected_target=None):
    """Compare exact, independently pinned local documents; unknown is not success.

    Facts are caller-supplied static evidence, not authenticated observations.
    Resource keys have explicit units by contract; versions compare exactly.
    """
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
            add(name, "mismatch", "Document bytes disagree with expected digest")
        elif doc["workload_digest"] != workload_id or doc["config_digest"] != config_id:
            add(name, "mismatch", "Document binds different workload or configuration bytes")
        else:
            add(name, "match", "Exact document and workload/configuration bindings match")

    if all(c["outcome"] == "match" for c in checks):
        for key, expected in (("manifest_digest", expected_manifest), ("platform", expected_platform)):
            if expected is None:
                add(key, "unknown", "Supply an independent expected " + key)
            else:
                add(key, "match" if d[key] == expected and f[key] == expected else "mismatch",
                    "Compare declared and evidenced " + key + " with the independent expectation")
        if expected_target is None:
            add("target_id", "unknown", "Supply an independent expected target identity")
        else:
            add("target_id", "match" if f["target_id"] == expected_target else "mismatch",
                "Compare the reported target with the independent expectation")
        for key in FIELDS:
            required, available = d[key], f[key]
            if available is None:
                add(key, "unknown", "Supply independent static facts")
            elif key in ("runtime_dependencies", "resources"):
                missing = set(required) - set(available)
                bad = any((available[k] < required[k] if key == "resources" else available[k] != required[k])
                          for k in set(required) & set(available))
                add(key, "mismatch" if bad else "unknown" if missing else "match",
                    "Compare required versions or minimum resources; supply any missing entries")
            else:
                add(key, "match" if required == available else "mismatch",
                    "Compare complete input interface or ordered stage identities")
    else:
        for key in ("manifest_digest", "platform", "target_id") + FIELDS:
            add(key, "unknown", "Resolve document identity before comparison")

    outcomes = {c["outcome"] for c in checks}
    facts_verified = next(c for c in checks if c["id"] == "facts")["outcome"] == "match"
    target_verified = facts_verified and expected_target is not None and f["target_id"] == expected_target
    return {"format": RESULT, "scope": "static-declarations", "hardware_verified": False,
            "execution_authorised": False, "workload_digest": workload_id, "config_digest": config_id,
            "declaration_digest": digest(declaration) if declaration is not None else None,
            "facts_digest": digest(facts) if facts is not None else None,
            "expected_declaration_digest": declaration_pin, "expected_facts_digest": facts_pin,
            "expected_manifest_digest": expected_manifest,
            "expected_platform": expected_platform,
            "expected_target_id": expected_target,
            "target_id": f["target_id"] if target_verified else None,
            "checks": checks, "decision": "reject" if "mismatch" in outcomes else
            "unresolved" if "unknown" in outcomes else "static-match"}
