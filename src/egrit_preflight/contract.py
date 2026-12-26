"""The report contract, as code: what a consumer of a Preflight report may rely on, and how to read one safely.

This is a reference implementation of docs/report-contract.md. It uses the standard library only, makes no network
call and needs no account. A consumer written in another language should follow the document and use the fixtures in
tests/fixtures/reports/ as its test data.

Reading is fail closed: a report that is too large, not valid JSON, from an unsupported schema version, or that breaks
any rule below is rejected whole. Nothing is partly accepted.
"""

from datetime import datetime
import json
import math
import re

SUPPORTED_SCHEMA_VERSIONS = ("1",)
MAX_REPORT_BYTES = 1024 * 1024
MAX_CHECKS = 200
MAX_TEXT = 4000

OUTCOMES = ("PASS", "FAIL", "UNKNOWN", "REQUIRES_HARDWARE")
UNCERTAIN = ("UNKNOWN", "REQUIRES_HARDWARE")
EVIDENCE = ("observed", "declared", "none")
OVERALL = ("PASS", "FAIL", "UNKNOWN")
SECTIONS = ("doctor", "image", "smoke")
PROVENANCE_STATUSES = ("listed", "none-published", "no-manifest-list", "no-arm64-manifest", "unreadable")

TIMESTAMP_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
DIGEST_RE = re.compile(r"sha256:[0-9a-f]{64}")
CHECK_ID_RE = re.compile(r"[a-z0-9][a-z0-9_.-]{0,79}")
MODULE_ID_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")  # the same rule as image.MODULE_ID_RE
PACK_ID_RE = re.compile(r"[a-z0-9]+(?:[.-][a-z0-9]+)*")  # the same rule as pack.ID_RE
HEX64_RE = re.compile(r"[0-9a-f]{64}")
PACK_KEYS = {"pack_id", "record_id", "issued_at", "expires_at", "content_sha256", "archive_sha256"}

# What a consumer may import. Everything else in a report is text that came from the machine, the image or a registry
# (check `detail` and `command`, the top-level `commands`, image labels and environment values, `limitations`). It is
# useful to a person reading the report and is not a safe thing to import or upload automatically.
ALLOWLIST = {
    "schema_version": True,
    "tool": {"name": True, "version": True},
    "timestamp": True,
    "hardware_verified": True,
    "overall": True,
    "requires_hardware": True,
    "host": {"os": True, "architecture": True, "execution_mode": True},
    "docker": {"cli_version": True, "daemon_version": True, "buildx_version": True, "daemon_architecture": True},
    "target": {"architecture": True, "record": {"jetpack": True, "jetson_linux": True, "status": True, "module_id": True}},
    "image": {"reference": True, "digest": True, "architecture": True, "platforms": True,
              "provenance": {"status": True, "signature_verified": True,
                             "attestations": [{"predicate_types": True, "subject_digest": True}]}},
    "checks": [{"id": True, "section": True, "outcome": True, "evidence": True, "summary": True}],
    "uncertainties": [{"id": True, "section": True, "outcome": True, "summary": True}],
    "provenance": {"smoke_executed": True},
}


class Rejected(Exception):
    """The report cannot be accepted. str() lists every reason found."""


def load_report(data):
    """Parse report bytes or text. Returns (document, problems); the document is None if anything is wrong."""
    if not isinstance(data, (str, bytes, bytearray)):
        return None, ["report must be UTF-8 bytes or text"]
    try:
        raw = data.encode("utf-8") if isinstance(data, str) else data
    except UnicodeEncodeError:
        return None, ["report is not valid UTF-8 text"]
    if len(raw) > MAX_REPORT_BYTES:
        return None, [f"report is larger than {MAX_REPORT_BYTES} bytes"]

    def refuse_constant(name):
        raise ValueError(f"non-standard JSON constant {name}")

    def finite_float(token):
        value = float(token)
        if not math.isfinite(value):
            raise Rejected("report has a non-finite JSON number")
        return value

    def unique_object(pairs):
        result = {}
        for name, value in pairs:
            if name in result:
                raise Rejected("report has a duplicate JSON object key")
            result[name] = value
        return result

    try:
        doc = json.loads(raw.decode("utf-8"), parse_constant=refuse_constant,
                         parse_float=finite_float, object_pairs_hook=unique_object)
    except Rejected as exc:
        return None, [str(exc)]
    except RecursionError:
        return None, ["report is nested too deeply"]
    except (ValueError, UnicodeDecodeError) as exc:
        return None, [f"not valid JSON ({type(exc).__name__})"]
    problems = check_report(doc)
    return (None, problems) if problems else (doc, [])


def _utc_timestamp(value):
    if not isinstance(value, str) or TIMESTAMP_RE.fullmatch(value) is None:
        return False
    try:
        datetime.fromisoformat(value[:-1])
    except ValueError:
        return False
    return True


def check_report(doc):
    """Every reason the document is not an acceptable report. An empty list means it is."""
    if not isinstance(doc, dict):
        return ["report is not a JSON object"]
    version = doc.get("schema_version")
    if version not in SUPPORTED_SCHEMA_VERSIONS:
        return [f"unsupported schema_version {version!r} (supported: {', '.join(SUPPORTED_SCHEMA_VERSIONS)})"]

    problems = []

    def need(cond, message):
        if not cond:
            problems.append(message)
        return cond

    tool = doc.get("tool")
    if need(isinstance(tool, dict), "tool must be an object"):
        need(tool.get("name") == "egrit-preflight", "tool.name must be 'egrit-preflight'")
        need(isinstance(tool.get("version"), str) and 0 < len(tool["version"]) <= 40, "tool.version must be a string")
    need(_utc_timestamp(doc.get("timestamp")),
         "timestamp must be UTC to the second, like 2026-10-26T12:00:00Z")
    need(doc.get("hardware_verified") is False,
         "hardware_verified must be false: this tool never verifies hardware")
    need(doc.get("overall") in OVERALL, f"overall must be one of {OVERALL}")
    for key in ("host", "docker", "target", "provenance"):
        need(isinstance(doc.get(key), dict), f"{key} must be an object")
    if isinstance(doc.get("target"), dict):
        need(doc["target"].get("architecture") == "linux/arm64",
             "target.architecture must be 'linux/arm64': a version 1 report is about linux/arm64 only")
        # Rule 13: the allowlist exports the record's module_id, so it must be null or a well-formed module id. A report
        # from before it existed has no module_id at all, which is read as not stated.
        record = doc["target"].get("record")
        if isinstance(record, dict) and "module_id" in record:
            need(record["module_id"] is None or (isinstance(record["module_id"], str) and len(record["module_id"]) <= 64
                                                 and bool(MODULE_ID_RE.fullmatch(record["module_id"]))),
                 "target.record.module_id must be null or a module id such as jetson-orin-nano-8gb-devkit")
        # Rule 14: a pack entry names what was checked; its archive digest is the read the provenance digest describes.
        if isinstance(record, dict) and "pack" in record:
            origin = record["pack"]
            need(isinstance(origin, dict) and set(origin) == PACK_KEYS,
                 "target.record.pack must hold exactly " + ", ".join(sorted(PACK_KEYS)))
            if isinstance(origin, dict) and set(origin) == PACK_KEYS:
                need(all(isinstance(origin[k], str) and PACK_ID_RE.fullmatch(origin[k]) for k in ("pack_id", "record_id")),
                     "target.record.pack ids must be lowercase words joined by hyphens or dots")
                if need(all(_utc_timestamp(origin[k]) for k in ("issued_at", "expires_at")),
                        "target.record.pack dates must be UTC times"):
                    need(origin["issued_at"] < origin["expires_at"],
                         "target.record.pack expires_at must be after issued_at")
                need(isinstance(origin["content_sha256"], str) and HEX64_RE.fullmatch(origin["content_sha256"]),
                     "target.record.pack.content_sha256 must be 64 lower-case hexadecimal characters")
                inputs = (doc.get("provenance") or {}).get("inputs") if isinstance(doc.get("provenance"), dict) else None
                need(isinstance(origin["archive_sha256"], str) and DIGEST_RE.fullmatch(origin["archive_sha256"])
                     and isinstance(inputs, dict) and inputs.get("target_record_sha256") == origin["archive_sha256"],
                     "target.record.pack.archive_sha256 must equal provenance.inputs.target_record_sha256")
    need("image" in doc and (doc["image"] is None or isinstance(doc["image"], dict)), "image must be an object or null")
    _check_image_shape(doc.get("image"), need)
    for key in ("limitations", "uncertainties", "commands", "requires_hardware"):
        need(isinstance(doc.get(key), list), f"{key} must be an array")
    need(isinstance(doc.get("limitations"), list) and len(doc["limitations"]) > 0
         and all(isinstance(x, str) for x in doc["limitations"]), "limitations must be a non-empty array of strings")

    checks = doc.get("checks")
    if need(isinstance(checks, list), "checks must be an array") and checks is not None:
        need(len(checks) <= MAX_CHECKS, f"more than {MAX_CHECKS} checks")
        for i, c in enumerate(checks[:MAX_CHECKS]):
            where = f"checks[{i}]"
            if not need(isinstance(c, dict), f"{where} must be an object"):
                continue
            need(isinstance(c.get("id"), str) and bool(CHECK_ID_RE.fullmatch(c["id"])), f"{where}.id is not a valid id")
            need(c.get("section") in SECTIONS, f"{where}.section must be one of {SECTIONS}")
            need(c.get("outcome") in OUTCOMES, f"{where}.outcome must be one of {OUTCOMES}")
            # Rule 15 (#135): "not available here" is a statement that nothing ran, so it never sits on an answer.
            if "availability" in c or "available_when" in c:
                need(c.get("availability") == "NOT_AVAILABLE_HERE",
                     f"{where}.availability must be 'NOT_AVAILABLE_HERE' when present")
                need(isinstance(c.get("available_when"), str) and 0 < len(c["available_when"]) <= 400,
                     f"{where}.available_when must say what would change it, in at most 400 characters")
                need(c.get("outcome") in UNCERTAIN and c.get("evidence") == "none",
                     f"{where}.availability goes only with UNKNOWN or REQUIRES_HARDWARE and evidence 'none': "
                     "a check that could not run has no answer")
            need(c.get("evidence") in EVIDENCE, f"{where}.evidence must be one of {EVIDENCE}")
            need(isinstance(c.get("summary"), str) and len(c["summary"]) <= MAX_TEXT, f"{where}.summary must be text")
        problems += _invariants(doc, [c for c in checks[:MAX_CHECKS] if isinstance(c, dict)])

    uncertainties = doc.get("uncertainties")
    if isinstance(uncertainties, list):
        # Rule 10 (egrit-preflight #32): an uncertainty is a record of a check that is UNKNOWN or REQUIRES_HARDWARE,
        # once per id and outcome. allowlisted_view exports these fields, so an unchecked word here would reach a
        # consumer as data the contract does not define.
        pairs = []
        for i, u in enumerate(uncertainties[:MAX_CHECKS]):
            where = f"uncertainties[{i}]"
            if not need(isinstance(u, dict), f"{where} must be an object"):
                continue
            need(isinstance(u.get("id"), str) and bool(CHECK_ID_RE.fullmatch(u["id"])), f"{where}.id is not a valid id")
            need(u.get("section") in SECTIONS, f"{where}.section must be one of {SECTIONS}")
            if need(u.get("outcome") in UNCERTAIN, f"{where}.outcome must be one of {UNCERTAIN}"):
                if isinstance(u.get("id"), str):
                    pairs.append((u["id"], u["outcome"]))
            need(isinstance(u.get("summary"), str) and len(u["summary"]) <= MAX_TEXT, f"{where}.summary must be text")
        need(len(uncertainties) <= MAX_CHECKS, f"more than {MAX_CHECKS} uncertainties")
        if isinstance(checks, list):
            expected = {(c["id"], c["outcome"]) for c in checks[:MAX_CHECKS] if isinstance(c, dict)
                        and isinstance(c.get("id"), str) and c.get("outcome") in UNCERTAIN}
            need(len(pairs) == len(set(pairs)) and set(pairs) == expected,
                 "uncertainties must list each UNKNOWN and REQUIRES_HARDWARE check once per id and outcome")

    image = doc.get("image")
    if isinstance(image, dict):
        need(image.get("digest") is None or (isinstance(image.get("digest"), str)
                                             and bool(DIGEST_RE.fullmatch(image["digest"]))),
             "image.digest must be null or sha256:<64 hex digits>")
        prov = image.get("provenance")
        if prov is not None:
            need(isinstance(prov, dict) and prov.get("signature_verified") is False,
                 "image.provenance.signature_verified must be false: this tool never verifies signatures")
            if isinstance(prov, dict):
                need(prov.get("status") in PROVENANCE_STATUSES,
                     f"image.provenance.status must be one of {PROVENANCE_STATUSES}")
                need(isinstance(prov.get("attestations"), list),
                     "image.provenance.attestations must be an array")
    _check_environment_shape(doc, need)
    return problems


def _invariants(doc, checks):
    """The rules JSON Schema cannot state: what a report must never claim."""
    problems = []
    # Only string outcomes take part: a non-string one is already reported by the enum check, and must not crash
    # the set below (an unhashable list or dict raised TypeError here, egrit-preflight #31).
    outcomes = {o for o in (c.get("outcome") for c in checks) if isinstance(o, str)}
    expected_overall = "FAIL" if "FAIL" in outcomes else "UNKNOWN" if "UNKNOWN" in outcomes else "PASS"
    if doc.get("overall") in OVERALL and doc["overall"] != expected_overall:
        problems.append(f"overall is {doc['overall']} but the checks give {expected_overall}")
    hw = sorted({c["id"] for c in checks if c.get("outcome") == "REQUIRES_HARDWARE" and isinstance(c.get("id"), str)})
    listed = doc.get("requires_hardware")
    if isinstance(listed, list):
        if not all(isinstance(x, str) for x in listed):
            # sorted() over mixed types raised TypeError here (egrit-preflight #31); the schema requires strings.
            problems.append("requires_hardware must be an array of strings")
        elif sorted(listed) != hw:
            problems.append("requires_hardware does not list exactly the REQUIRES_HARDWARE checks")
    for c in checks:
        cid, outcome, evidence = c.get("id"), c.get("outcome"), c.get("evidence")
        if cid == "jetson.gpu" and outcome != "REQUIRES_HARDWARE":
            problems.append("jetson.gpu must be REQUIRES_HARDWARE: a GPU result cannot come from this tool")
        if cid == "jetson.gpu" and evidence != "none":
            # egrit-preflight #44: the writer always says "none"; observed or declared would read as GPU evidence.
            problems.append("jetson.gpu evidence must be 'none': this tool neither observes nor reads a GPU result")
        if isinstance(cid, str) and cid.startswith(("runtime.", "target.")) and evidence == "observed":
            problems.append(f"{cid} compares declared values and cannot be 'observed'")
        if cid in ("image.sbom", "image.provenance") and outcome == "PASS" and evidence != "declared":
            problems.append(f"{cid} is a registry declaration, not verified: evidence must be 'declared'")
    # egrit-preflight #45: a report that checked nothing, or left out the GPU check, must not read as a clean PASS.
    if not checks:
        problems.append("checks must not be empty: a report that checked nothing cannot pass")
    elif not any(c.get("id") == "jetson.gpu" for c in checks):
        problems.append("checks must include jetson.gpu: every report lists the GPU check it cannot run")
    if isinstance(listed, list) and all(isinstance(x, str) for x in listed) and "jetson.gpu" not in listed:
        problems.append("requires_hardware must include jetson.gpu")
    problems += _registry_names(doc.get("image"))
    return problems


def allowlisted_view(doc, allow=ALLOWLIST):
    """The part of a (valid) report a consumer may import. Raises Rejected if the report is not acceptable."""
    problems = check_report(doc)
    if problems:
        raise Rejected("; ".join(problems))
    return _pick(doc, allow)


def _pick(value, allow):
    if allow is True:
        return value
    if isinstance(allow, dict):
        if not isinstance(value, dict):
            return None
        return {k: _pick(value[k], sub) for k, sub in allow.items() if k in value}
    if isinstance(allow, list):
        if not isinstance(value, list):
            return None
        return [_pick(item, allow[0]) for item in value]
    return None


def _registry_names(image):
    """Rule 12: the image names the allowlist exports come from a registry, so each must be a short token.

    A registry controls an image's architecture, its platform list and the predicate types of its attestations. An
    escape sequence, a bidi override or 3000 characters there must not reach a consumer that imports the allowlist.
    """
    problems = []
    if not isinstance(image, dict):
        return problems
    arch = image.get("architecture")
    if arch is not None and not (isinstance(arch, str) and ARCH_NAME_RE.fullmatch(arch)):
        problems.append("image.architecture must be a short lowercase token")
    platforms = image.get("platforms")
    if isinstance(platforms, list) and not all(isinstance(x, str) and PLATFORM_NAME_RE.fullmatch(x) for x in platforms):
        problems.append("image.platforms entries must be os/architecture[/variant] tokens")
    prov = image.get("provenance")
    for att in (prov.get("attestations") if isinstance(prov, dict) and isinstance(prov.get("attestations"), list) else []):
        if not isinstance(att, dict):
            problems.append("image.provenance attestation must be an object")
            break
        if "subject_digest" in att and not (isinstance(att["subject_digest"], str)
                                            and DIGEST_RE.fullmatch(att["subject_digest"])):
            problems.append("image.provenance attestation subject_digest must be a SHA-256 digest")
            break
        if "predicate_types" in att:
            types = att["predicate_types"]
            if not isinstance(types, list) or not all(isinstance(t, str) and PREDICATE_RE.fullmatch(t) for t in types):
                problems.append("image.provenance attestation predicate_types must be an array of printable ASCII tokens")
                break
    return problems


# Defined after the functions so that the line numbers the mutation runner pins (assurance/preflight/mutants.py) hold.
ARCH_NAME_RE = re.compile(r"[a-z0-9_-]{1,32}")
PLATFORM_NAME_RE = re.compile(r"[a-z0-9_]{1,32}(/[a-z0-9_]{1,32}){1,2}")
PREDICATE_RE = re.compile(r"[\x21-\x7e]{1,200}")


def _check_image_shape(image, need):
    """Check the schema's image boundary before allowlisted fields are projected."""
    if not isinstance(image, dict):
        return
    need("reference" not in image or isinstance(image["reference"], str), "image.reference must be a string")
    need(image.get("platforms") is None or isinstance(image["platforms"], list),
         "image.platforms must be an array or null")


def _check_environment_shape(doc, need):
    """Keep the v1 host, Docker and target block types before projection."""
    host = doc.get("host")
    if isinstance(host, dict):
        for field in ("os", "architecture", "execution_mode"):
            need(isinstance(host.get(field), str), f"host.{field} must be present as text")
        if "python" in host:
            need(isinstance(host["python"], str), "host.python must be text")
        if "binfmt_qemu_aarch64" in host:
            value = host["binfmt_qemu_aarch64"]
            need(value is None or isinstance(value, str), "host.binfmt_qemu_aarch64 must be null or text")
    docker = doc.get("docker")
    if isinstance(docker, dict):
        for field in ("cli_version", "daemon_version", "buildx_version"):
            need(field in docker and (docker[field] is None or isinstance(docker[field], str)),
                 f"docker.{field} must be present as null or text")
        for field in ("daemon_architecture", "daemon_os"):
            value = docker.get(field)
            need(value is None or isinstance(value, str), f"docker.{field} must be null or text")
        value = docker.get("docker_desktop")
        need(value is None or isinstance(value, bool), "docker.docker_desktop must be null or a boolean")
    target = doc.get("target")
    if isinstance(target, dict):
        record = target.get("record")
        need(record is None or isinstance(record, dict), "target.record must be null or an object")
        if isinstance(record, dict):
            for field in ("jetpack", "jetson_linux", "status"):
                value = record.get(field)
                need(value is None or isinstance(value, str), f"target.record.{field} must be null or text")
