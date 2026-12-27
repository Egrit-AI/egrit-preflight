"""Static NIM candidate assessment. Inputs are declarations; no container is run."""

import ipaddress
import re
from datetime import date
from urllib.parse import urlsplit

FORMAT = "egrit-preflight.nim-candidate/1"
ASSESSMENT_FORMAT = "egrit-preflight.nim-assessment/1"
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
VERSION = re.compile(r"[0-9]+(?:\.[0-9]+)*")
MAX_EXACT_JSON_INTEGER = (1 << 53) - 1
HOST_LABEL = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?")


def _version(value):
    if value is None:
        return None
    if not isinstance(value, str) or not VERSION.fullmatch(value):
        raise ValueError("expected a dotted numeric version")
    parts = [int(part) for part in value.split(".")]
    while len(parts) > 1 and parts[-1] == 0:
        parts.pop()
    return tuple(parts)


def _text(value, name):
    if not isinstance(value, str) or not value.strip() or len(value) > 300:
        raise ValueError("expected " + name)
    return value


def _source_authority(authority):
    """Accept DNS/IDNA names and bracketed IPv6, with an optional numeric port."""
    if authority.startswith("["):
        match = re.fullmatch(r"\[([0-9A-Fa-f:.]+)\](?::([0-9]+))?", authority)
        if not match:
            return False
        ipaddress.IPv6Address(match.group(1))
    else:
        match = re.fullmatch(r"([^:\[\]@%]+)(?::([0-9]+))?", authority)
        if not match:
            return False
        # IDNA conversion is local only. No percent-encoded authority, empty labels,
        # or punctuation that urlsplit alone may accept as a hostname.
        host = match.group(1).encode("idna").decode("ascii")
        if host.endswith("."):
            host = host[:-1]
        if len(host) > 253 or not all(HOST_LABEL.fullmatch(label) for label in host.split(".")):
            return False
    port = match.group(2)
    return port is None or 1 <= int(port) <= 65535


def _source_url(value):
    """Validate a declared reference; this does not fetch or authenticate it."""
    _text(value, "source_url")
    if (not value.startswith("https://") or not value.isprintable()
            or any(ch.isspace() for ch in value) or "\\" in value):
        raise ValueError("expected an https source_url")
    try:
        parsed = urlsplit(value)
        if not _source_authority(parsed.netloc):
            raise ValueError
    except (ValueError, UnicodeError):
        raise ValueError("expected an https source_url") from None


def _retrieved(value):
    _text(value, "retrieved")
    try:
        if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value) is None:
            raise ValueError
        date.fromisoformat(value)
    except ValueError:
        raise ValueError("expected a real YYYY-MM-DD retrieved date") from None


def _identity_token(value):
    """Bounded, printable exact identity; internal spaces may be meaningful."""
    return (isinstance(value, str) and 0 < len(value) <= 300
            and value == value.strip() and value.isprintable())


def _identity(value, name):
    if not _identity_token(value):
        raise ValueError("expected " + name)
    return value


def _optional_boolean(value, name):
    if value is not None and type(value) is not bool:
        raise ValueError(name + " must be true, false or unknown")


def _memory(value, field):
    if value is not None:
        if type(value) is not int or value < 1:
            raise ValueError(field + " must be a positive integer or unknown")
        if value > MAX_EXACT_JSON_INTEGER:
            raise ValueError(field + " exceeds the exact JSON integer range")
    return value


def assess(candidate, target):
    candidate_fields = {
        "format", "nim_version", "image_digest", "model", "profile_id",
        "cpu_architectures", "supported_gpu_skus", "min_cuda", "min_driver",
        "minimum_memory_mib", "access", "access_authorized", "offline_mode",
        "cache_complete", "manifest_present", "assets_present", "source_url", "retrieved",
    }
    target_fields = {"architecture", "gpu_sku", "cuda", "driver", "memory_mib"}
    if not isinstance(candidate, dict) or set(candidate) != candidate_fields:
        raise ValueError("unexpected NIM candidate fields")
    if not isinstance(target, dict) or set(target) != target_fields:
        raise ValueError("unexpected target fields")
    digest = candidate["image_digest"]
    if candidate["format"] != FORMAT or not isinstance(digest, str) or not DIGEST.fullmatch(digest):
        raise ValueError("unsupported candidate format or image digest")
    for field in ("nim_version", "model"):
        _text(candidate[field], field)
    _source_url(candidate["source_url"])
    _retrieved(candidate["retrieved"])
    if candidate["profile_id"] is not None:
        _identity(candidate["profile_id"], "profile_id")
    for field in ("cpu_architectures", "supported_gpu_skus"):
        values = candidate[field]
        if (not isinstance(values, list) or len(values) > 64
                or any(not _identity_token(value) for value in values)
                or len(set(values)) != len(values)):
            raise ValueError("expected distinct " + field)
    if candidate["access"] not in ("public", "credential-required", "unknown"):
        raise ValueError("invalid access")
    if candidate["offline_mode"] not in ("cached-manifest", "local-assets", "unknown"):
        raise ValueError("invalid offline_mode")
    for field in ("access_authorized", "cache_complete", "manifest_present", "assets_present"):
        _optional_boolean(candidate[field], field)
    offline_fields = ("cache_complete", "manifest_present", "assets_present")
    if candidate["offline_mode"] != "cached-manifest" and any(candidate[field] is not None for field in offline_fields):
        raise ValueError("cache, manifest and asset flags only apply to cached-manifest mode")
    minimum_memory = _memory(candidate["minimum_memory_mib"], "minimum_memory_mib")
    min_cuda, target_cuda = _version(candidate["min_cuda"]), _version(target["cuda"])
    min_driver, target_driver = _version(candidate["min_driver"]), _version(target["driver"])
    target_memory = _memory(target["memory_mib"], "memory_mib")
    for field in ("architecture", "gpu_sku"):
        if target[field] is not None:
            _identity(target[field], field)

    checks = []

    def add(check_id, outcome, reason):
        checks.append({"id": check_id, "outcome": outcome, "reason": reason, "evidence": "declared"})

    architecture = target["architecture"]
    if architecture is None or not candidate["cpu_architectures"]:
        add("architecture", "unknown", "Target architecture or candidate image architecture is unestablished")
    else:
        match = architecture in candidate["cpu_architectures"]
        add("architecture", "match" if match else "mismatch",
            "Target architecture is listed for the candidate image" if match else
            "Target architecture is not listed for the candidate image")

    gpu_sku = target["gpu_sku"]
    if candidate["profile_id"] is None or gpu_sku is None or not candidate["supported_gpu_skus"]:
        add("profile", "unknown", "An exact published profile and target GPU match is unestablished")
    else:
        match = gpu_sku in candidate["supported_gpu_skus"]
        add("profile", "match" if match else "mismatch",
            "Exact target GPU is listed for the selected profile" if match else
            "Selected profile does not list the exact target GPU")

    for check_id, required, observed in (("cuda", min_cuda, target_cuda), ("driver", min_driver, target_driver)):
        if required is None or observed is None:
            add(check_id, "unknown", check_id.upper() + " requirement or target version is unestablished")
        else:
            match = observed >= required
            add(check_id, "match" if match else "mismatch",
                "Declared target version meets the candidate minimum" if match else
                "Declared target version is below the candidate minimum")

    if minimum_memory is None or target_memory is None:
        add("memory", "unknown", "Candidate or target GPU memory is unestablished")
    else:
        match = target_memory >= minimum_memory
        add("memory", "match" if match else "mismatch",
            "Declared target memory meets the profile minimum" if match else
            "Declared target memory is below the profile minimum")

    if candidate["offline_mode"] == "cached-manifest":
        offline = [candidate[field] for field in offline_fields]
        if False in offline:
            add("offline-assets", "mismatch", "Required offline cache, manifest or model asset is absent")
        elif None in offline:
            add("offline-assets", "unknown", "Offline cache, manifest and model assets are not all established")
        else:
            add("offline-assets", "match", "Offline cache, manifest and model assets are declared present")
    else:
        add("offline-assets", "unknown", "Local-asset offline compatibility is outside the cached-manifest assessment")

    authorised = candidate["access_authorized"]
    if authorised is False:
        # Public catalogue visibility does not override a declared denial.
        add("access", "mismatch", "Required access is not authorised")
    elif candidate["access"] == "public":
        add("access", "match", "Candidate is declared public; image and model terms still require review")
    elif candidate["access"] == "credential-required":
        add("access", "match" if authorised is True else "unknown",
            "Required access is declared authorised" if authorised is True else
            "Required access authorisation is unestablished")
    else:
        add("access", "unknown", "Candidate access and entitlement are unestablished")

    outcomes = {check["outcome"] for check in checks}
    decision = "reject" if "mismatch" in outcomes else "static-candidate" if outcomes == {"match"} else "unresolved"
    return {"format": ASSESSMENT_FORMAT, "scope": "static-declarations", "hardware_verified": False,
            "candidate": candidate, "target": target, "checks": checks, "decision": decision}
