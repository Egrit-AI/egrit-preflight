"""An open, offline verifier for signed target-record packs and signed receipts.

Nothing here contacts a network or holds a private key. It answers one question about a record: was it signed, by a
key the caller's own trust roots list for that kind of record, over exactly these bytes? Each answer is one of:

- `trusted`: the signature verifies with a listed, unrevoked key of the right role and algorithm;
- `untrusted`: it does not, and `reason` says which rule failed (one key of REASONS);
- `unverifiable`: no signature library is installed here, so nothing can be called signed. Never a pass.

The formats, documented in docs/verifier.md:

- A signature is a field of the record: `{"alg": "ES256" | "ed25519", "key_id": "<id>", "value": "<signature>"}`.
- ES256 is ECDSA over P-256 with SHA-256. The value is the DER encoding of the signature, in unpadded base64url; a
  public key is its `x` and `y` coordinates, each 32 bytes in unpadded base64url. This is not JWS ES256, whose
  signature is the raw 64-byte r || s.
- Ed25519 signs the message itself. The value and the public key are standard base64.
- The signed bytes are the record without its `signature` field (and, for a pack, without `content_sha256` too), as
  JSON with sorted keys, no spaces, ASCII escapes and no NaN or infinity: `pack.canonical` for a pack, `canonical`
  here for a receipt.
- Trust roots are a JSON object `{key_id: entry}`. Each entry names one role and that role's one algorithm (ROLE_ALGS):
  `{"role": "pack" | "bundle", "alg": "ES256", "x": ..., "y": ...}` or `{"role": "receipt", "alg": "ed25519",
  "public_key": ...}`, optionally with `"revoked": true`. A key outside its role is never trusted, and a revoked key
  fails everything it signed, whatever date that record carries.

A signature attests who signed and that nothing changed since. It says nothing about whether a record is true, and a
signed receipt is no more physical than an unsigned one. Revocation is known only from the trust roots the caller
holds: offline, a newer revocation cannot be seen, which is why packs expire.

ES256 and Ed25519 verification use the `cryptography` package when it is installed (`pip install
egrit-preflight[verify]`). Everything else in this module is the standard library.
"""

import base64
import binascii
import json
import re

from . import pack as packmod
from . import safe

ROLE_ALGS = {"pack": "ES256", "bundle": "ES256", "receipt": "ed25519"}
ROOT_FIELDS = {"ES256": {"role", "alg", "x", "y"}, "ed25519": {"role", "alg", "public_key"}}
SIGNATURE_FIELDS = {"alg", "key_id", "value"}
B64URL_RE = re.compile(r"[A-Za-z0-9_-]+")
KEY_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")
MAX_SIGNATURE = 512
REASONS = {
    "not_signed": "the record has no signature field",
    "malformed_signature": 'the signature is not {"alg", "key_id", "value"} with text values',
    "wrong_algorithm": "the signature's algorithm is not the one this kind of record is signed with",
    "unknown_key": "the signing key is not in the trust roots",
    "malformed_root": "the trust-root entry for the signing key is not of the documented shape",
    "wrong_role": "the signing key is trusted for another kind of record",
    "revoked": "the signing key is marked revoked in the trust roots",
    "not_canonical": "the signed content cannot be written as canonical JSON",
    "bad_signature": "the signature does not verify over the record's bytes",
    "no_verifier": "no signature library is installed here (pip install egrit-preflight[verify])",
    "malformed_trust_roots": "the trust roots are not a JSON object of key ids to entries",
}


def canonical(obj):
    """Sorted keys, no spaces, ASCII escapes, no NaN or infinity: the bytes a receipt's signature covers."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode("ascii")


def _b64(value):
    """Raw bytes of a canonical standard base64 string, else None: one signature has one spelling."""
    if not isinstance(value, str) or len(value) > 4 * MAX_SIGNATURE:
        return None
    try:
        raw = base64.b64decode(value, validate=True)
    except (ValueError, binascii.Error):
        return None
    return raw if base64.b64encode(raw).decode("ascii") == value else None


def _b64url(value):
    """Raw bytes of a canonical unpadded base64url string, else None."""
    if not isinstance(value, str) or len(value) > 4 * MAX_SIGNATURE or not B64URL_RE.fullmatch(value):
        return None
    try:
        raw = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    except (ValueError, binascii.Error):
        return None
    return raw if base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=") == value else None


def _library():
    try:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    except ImportError:
        return None
    return InvalidSignature, hashes, ec, Ed25519PublicKey


def available():
    """True when signatures can be checked here."""
    return _library() is not None


def _verify(alg, entry, value, message):
    """True or False; None when no library is installed."""
    lib = _library()
    if lib is None:
        return None
    invalid, hashes, ec, ed25519_public = lib
    if alg == "ES256":
        x, y, sig = _b64url(entry["x"]), _b64url(entry["y"]), _b64url(value)
        if x is None or y is None or sig is None or len(x) != 32 or len(y) != 32:
            return False
        try:
            key = ec.EllipticCurvePublicNumbers(int.from_bytes(x, "big"), int.from_bytes(y, "big"),
                                                ec.SECP256R1()).public_key()
            key.verify(sig, message, ec.ECDSA(hashes.SHA256()))
            return True
        except (invalid, ValueError, TypeError):  # ValueError: a point not on the curve
            return False
    if alg == "ed25519":
        key, sig = _b64(entry["public_key"]), _b64(value)
        if key is None or sig is None or len(key) != 32 or len(sig) != 64:
            return False
        try:
            ed25519_public.from_public_bytes(key).verify(sig, message)
            return True
        except (invalid, ValueError, TypeError):
            return False
    return False


def _entry_problem(entry, role):
    """The REASONS key for why a trust-root entry cannot vouch for a record of `role`, or None."""
    if not isinstance(entry, dict):
        return "malformed_root"
    held, alg = entry.get("role"), entry.get("alg")
    if (not isinstance(held, str) or not isinstance(alg, str)
            or held not in ROLE_ALGS or alg not in ROOT_FIELDS or ROLE_ALGS[held] != alg):
        return "malformed_root"
    fields = set(entry) - {"revoked"}
    if fields != ROOT_FIELDS[alg] or any(not isinstance(entry[f], str) or not entry[f] for f in fields):
        return "malformed_root"
    if "revoked" in entry and not isinstance(entry["revoked"], bool):
        return "malformed_root"
    if held != role:
        return "wrong_role"
    if entry.get("revoked"):
        return "revoked"
    return None


def answer(state, reason=None, key_id=None):
    return {"state": state, "reason": reason, "message": REASONS.get(reason, "") if reason else "", "key_id": key_id}


def check_signature(signature, message, trust_roots, role):
    """Check one signature over `message` (bytes) for a record of `role`. Returns an answer dict."""
    if role not in ROLE_ALGS:
        raise ValueError(f"role is one of {sorted(ROLE_ALGS)}")
    if not isinstance(trust_roots, dict) or not all(isinstance(k, str) for k in trust_roots):
        return answer("untrusted", "malformed_trust_roots")
    if signature is None:
        return answer("untrusted", "not_signed")
    if not isinstance(signature, dict) or set(signature) != SIGNATURE_FIELDS \
            or not all(isinstance(signature[f], str) and signature[f] for f in SIGNATURE_FIELDS) \
            or not KEY_ID_RE.fullmatch(signature["key_id"]) or len(signature["value"]) > 4 * MAX_SIGNATURE:
        return answer("untrusted", "malformed_signature")
    key_id = signature["key_id"]
    if signature["alg"] != ROLE_ALGS[role]:
        return answer("untrusted", "wrong_algorithm", key_id)
    if key_id not in trust_roots:
        return answer("untrusted", "unknown_key", key_id)
    problem = _entry_problem(trust_roots[key_id], role)
    if problem:
        return answer("untrusted", problem, key_id)
    ok = _verify(signature["alg"], trust_roots[key_id], signature["value"], message)
    if ok is None:
        return answer("unverifiable", "no_verifier", key_id)
    return answer("trusted", None, key_id) if ok else answer("untrusted", "bad_signature", key_id)


def check_receipt(receipt, trust_roots):
    """The signature state of a receipt: Ed25519 by a `receipt` key over the receipt without `signature`."""
    if not isinstance(receipt, dict):
        return answer("untrusted", "not_canonical")
    body = {k: v for k, v in receipt.items() if k != "signature"}
    try:
        message = canonical(body)
    except (ValueError, TypeError, RecursionError, OverflowError):
        return answer("untrusted", "not_canonical")
    return check_signature(receipt.get("signature"), message, trust_roots, "receipt")


def check_pack_signature(pack, trust_roots):
    """The signature state of a pack: ES256 by a `pack` key over `pack.canonical` (without digest and signature).

    This checks the signature only; `pack.check_pack` checks the format, digest and dates."""
    if not isinstance(pack, dict):
        return answer("untrusted", "not_canonical")
    try:
        message = packmod.canonical(pack)
    except (ValueError, TypeError, RecursionError, OverflowError):
        return answer("untrusted", "not_canonical")
    return check_signature(pack.get("signature"), message, trust_roots, "pack")


def load_json(path):
    """A small JSON file as a value. Raises ValueError with a plain reason."""
    try:
        data = safe.read_small_file(path)
    except FileNotFoundError:
        raise ValueError(f"file not found: {safe.clean(path)}") from None
    except OSError as e:
        raise ValueError(f"cannot read {safe.clean(path)}: {safe.clean(e.strerror or e)}") from None
    try:
        value = safe.loads_unique(data.decode("utf-8"))
    except UnicodeDecodeError:
        value = None
    if value is None:
        raise ValueError(f"{safe.clean(path)} is not valid JSON")
    return value
