"""The open verifier: signed packs and receipts checked against the caller's own trust roots, offline.

The signing keys here are generated inside each test run and thrown away: they are test keys, never production keys.
Tests that need a signature library skip when `cryptography` is not installed; the CI job `verifier` installs it, and
`NoLibrary` checks what happens without it.
"""

import base64
import copy
import io
import json
import os
import socket
import sys
import tempfile
import unittest
from unittest import mock

from egrit_preflight import cli, pack, verify

try:
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    HAVE = True
except ImportError:  # pragma: no cover - the CI verifier job installs it
    HAVE = False

RECORD = {"name": "JetPack 6.2 (declared)", "architecture": "aarch64", "status": "declared",
          "software": {"jetpack": "6.2", "jetson_linux": "36.4.3"}}


def b64url(raw):
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


class Keys:
    """Throwaway test keys and the trust-root entries that name them."""

    def __init__(self):
        self.pack = ec.generate_private_key(ec.SECP256R1())
        self.bundle = ec.generate_private_key(ec.SECP256R1())
        self.receipt = Ed25519PrivateKey.generate()
        self.other_receipt = Ed25519PrivateKey.generate()

    @staticmethod
    def es256_entry(key, role):
        nums = key.public_key().public_numbers()
        return {"role": role, "alg": "ES256", "x": b64url(nums.x.to_bytes(32, "big")),
                "y": b64url(nums.y.to_bytes(32, "big"))}

    @staticmethod
    def ed25519_entry(key):
        raw = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        return {"role": "receipt", "alg": "ed25519", "public_key": base64.b64encode(raw).decode("ascii")}

    def roots(self):
        return {"pack-1": self.es256_entry(self.pack, "pack"), "bundle-1": self.es256_entry(self.bundle, "bundle"),
                "receipt-1": self.ed25519_entry(self.receipt)}

    @staticmethod
    def sign_pack(body, key, key_id="pack-1"):
        sealed = pack.seal(body)
        sig = key.sign(pack.canonical(sealed), ec.ECDSA(hashes.SHA256()))
        sealed["signature"] = {"alg": "ES256", "key_id": key_id, "value": b64url(sig)}
        return sealed

    @staticmethod
    def sign_receipt(receipt, key, key_id="receipt-1"):
        body = {k: v for k, v in receipt.items() if k != "signature"}
        sig = key.sign(verify.canonical(body))
        return dict(body, signature={"alg": "ed25519", "key_id": key_id, "value": base64.b64encode(sig).decode()})


def a_pack(**over):
    body = {"format": pack.FORMAT, "pack_id": "test-pack", "issued_at": "2026-01-01T00:00:00Z",
            "expires_at": "2099-01-01T00:00:00Z", "records": [{"id": "jetpack-6.2", "record": RECORD}]}
    body.update(over)
    return body


A_RECEIPT = {"schema": "edge-receipt/5", "receipt_id": "r1", "kind": "verify", "claim": "CHECKED", "example": True,
             "image_digest": "sha256:" + "a" * 64}


@unittest.skipUnless(HAVE, "cryptography is not installed")
class Signatures(unittest.TestCase):
    def setUp(self):
        self.keys = Keys()
        self.roots = self.keys.roots()

    def test_a_correctly_signed_pack_and_receipt_are_trusted_offline(self):
        # Prevents a verifier that needs the network, or that cannot pass a correct signature.
        signed_pack = self.keys.sign_pack(a_pack(), self.keys.pack)
        signed_receipt = self.keys.sign_receipt(A_RECEIPT, self.keys.receipt)
        with mock.patch.object(socket, "socket", side_effect=AssertionError("network used")):
            self.assertEqual(verify.check_pack_signature(signed_pack, self.roots)["state"], "trusted")
            self.assertEqual(verify.check_receipt(signed_receipt, self.roots)["state"], "trusted")
        pack.check_pack(signed_pack)  # the signature field does not disturb the digest

    def test_a_changed_byte_fails_the_signature(self):
        # Prevents an altered record passing because only its signature's shape was checked.
        signed_pack = self.keys.sign_pack(a_pack(), self.keys.pack)
        changed = copy.deepcopy(signed_pack)
        changed["records"][0]["record"]["software"]["jetpack"] = "6.1"
        self.assertEqual(verify.check_pack_signature(changed, self.roots)["reason"], "bad_signature")
        signed_receipt = self.keys.sign_receipt(A_RECEIPT, self.keys.receipt)
        self.assertEqual(verify.check_receipt(dict(signed_receipt, claim="PHYSICALLY_VERIFIED"), self.roots)["reason"],
                         "bad_signature")

    def test_a_key_of_another_role_is_refused(self):
        # Prevents a bundle key signing a pack, or a pack key standing in for any other role.
        by_bundle_key = self.keys.sign_pack(a_pack(), self.keys.bundle, key_id="bundle-1")
        self.assertEqual(verify.check_pack_signature(by_bundle_key, self.roots)["reason"], "wrong_role")
        receipt_named_as_pack = self.keys.sign_receipt(A_RECEIPT, self.keys.receipt, key_id="pack-1")
        self.assertEqual(verify.check_receipt(receipt_named_as_pack, self.roots)["reason"], "wrong_role")

    def test_unsigned_unknown_key_and_wrong_algorithm_are_refused_with_their_reasons(self):
        # Prevents an unsigned record, or one signed by a stranger, reading as anything but untrusted.
        self.assertEqual(verify.check_pack_signature(pack.seal(a_pack()), self.roots)["reason"], "not_signed")
        stranger = self.keys.sign_receipt(A_RECEIPT, self.keys.other_receipt, key_id="receipt-9")
        self.assertEqual(verify.check_receipt(stranger, self.roots)["reason"], "unknown_key")
        imposter = self.keys.sign_receipt(A_RECEIPT, self.keys.other_receipt)  # names receipt-1, signed by another key
        self.assertEqual(verify.check_receipt(imposter, self.roots)["reason"], "bad_signature")
        wrong_alg = self.keys.sign_pack(a_pack(), self.keys.pack)
        wrong_alg["signature"]["alg"] = "ed25519"
        self.assertEqual(verify.check_pack_signature(wrong_alg, self.roots)["reason"], "wrong_algorithm")
        for bad in ("text", {"alg": "ES256"}, {"alg": "ES256", "key_id": "", "value": "x"}):
            self.assertEqual(verify.check_signature(bad, b"m", self.roots, "pack")["reason"], "malformed_signature")

    def test_a_revoked_key_fails_whatever_the_record_says(self):
        # Prevents a record signed by a stolen key passing because it carries an early date.
        signed = self.keys.sign_pack(a_pack(issued_at="2026-01-01T00:00:00Z"), self.keys.pack)
        roots = copy.deepcopy(self.roots)
        roots["pack-1"]["revoked"] = True
        self.assertEqual(verify.check_pack_signature(signed, roots)["reason"], "revoked")
        roots["pack-1"]["revoked"] = "yes"
        self.assertEqual(verify.check_pack_signature(signed, roots)["reason"], "malformed_root")

    def test_after_a_rotation_the_old_unrevoked_key_still_verifies_what_it_signed(self):
        # Prevents a rotation breaking every record the old key signed.
        old = self.keys.sign_pack(a_pack(), self.keys.pack)
        new_key = ec.generate_private_key(ec.SECP256R1())
        roots = dict(self.roots, **{"pack-2": Keys.es256_entry(new_key, "pack")})
        new = self.keys.sign_pack(a_pack(pack_id="test-pack-2"), new_key, key_id="pack-2")
        self.assertEqual(verify.check_pack_signature(old, roots)["state"], "trusted")
        self.assertEqual(verify.check_pack_signature(new, roots)["state"], "trusted")

    def test_malformed_trust_roots_are_refused(self):
        # Prevents a trust-root entry with a missing key, an extra field or a mismatched algorithm vouching for anything.
        signed = self.keys.sign_pack(a_pack(), self.keys.pack)
        good = self.roots["pack-1"]
        for entry in ({"role": "pack", "alg": "ES256", "x": good["x"]}, dict(good, extra="1"), dict(good, alg="ed25519"),
                      dict(good, role="nobody"), "a bare key"):
            self.assertEqual(verify.check_pack_signature(signed, {"pack-1": entry})["reason"], "malformed_root", entry)
        self.assertEqual(verify.check_pack_signature(signed, ["not", "an", "object"])["reason"], "malformed_trust_roots")

    def test_a_non_canonical_signature_spelling_is_refused(self):
        # Prevents one signature being accepted under two spellings, padded and unpadded.
        signed = self.keys.sign_receipt(A_RECEIPT, self.keys.receipt)
        unpadded = dict(signed, signature=dict(signed["signature"], value=signed["signature"]["value"].rstrip("=")))
        self.assertEqual(verify.check_receipt(unpadded, self.roots)["reason"], "bad_signature")
        signed_pack = self.keys.sign_pack(a_pack(), self.keys.pack)
        padded = copy.deepcopy(signed_pack)
        padded["signature"]["value"] += "=="
        self.assertEqual(verify.check_pack_signature(padded, self.roots)["reason"], "bad_signature")


@unittest.skipUnless(HAVE, "cryptography is not installed")
class Command(unittest.TestCase):
    def setUp(self):
        self.keys = Keys()
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.roots = self.write("roots.json", self.keys.roots())

    def write(self, name, value):
        path = os.path.join(self.dir.name, name)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(value, f)
        return path

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        return cli.main(list(argv), out=out, err=err), out.getvalue()

    def test_verify_rejects_ambiguous_raw_documents_and_trust_roots(self):
        signed = self.keys.sign_pack(a_pack(), self.keys.pack)
        valid_pack = self.write("valid-pack.json", signed)
        valid_receipt = self.write("valid-receipt.json", self.keys.sign_receipt(A_RECEIPT, self.keys.receipt))
        self.assertEqual(self.run_cli("verify", "pack", valid_pack, "--trust-roots", self.roots, "--json")[0], 0)
        self.assertEqual(self.run_cli("verify", "receipt", valid_receipt, "--trust-roots", self.roots, "--json")[0], 0)
        cases = (
            (valid_pack, '"pack_id":', '"pack_id": "other", "pack_id":', "pack", self.roots),
            (valid_pack, '"jetpack":', '"jetpack": "8.0", "jetpack":', "pack", self.roots),
            (valid_receipt, '"claim":', '"claim": "OTHER", "claim":', "receipt", self.roots),
            (self.roots, '"role":', '"role": "receipt", "role":', "pack", valid_pack),
        )
        for source, marker, insert, kind, other in cases:
            with self.subTest(kind=kind, source=source, marker=marker):
                with open(source, encoding="utf-8") as f:
                    original = f.read()
                self.assertIn(marker, original)
                altered = os.path.join(self.dir.name, "altered.json")
                with open(altered, "w", encoding="utf-8") as f:
                    f.write(original.replace(marker, insert, 1))
                # The final parsed object has the same signed bytes under permissive last-key-wins JSON,
                # but the received byte stream is contradictory and must be refused as malformed.
                record, trust = (other, altered) if source == self.roots else (altered, other)
                out, err = io.StringIO(), io.StringIO()
                code = cli.main(["verify", kind, record, "--trust-roots", trust, "--json"], out=out, err=err)
                self.assertEqual(code, 2)
                self.assertEqual(out.getvalue(), "")
                self.assertIn("not valid JSON", err.getvalue())

    def test_verify_exits_0_only_for_a_trusted_record(self):
        # Prevents the command exiting 0 for an expired, altered or unsigned pack, or an untrusted receipt.
        good = self.write("good.json", self.keys.sign_pack(a_pack(), self.keys.pack))
        code, text = self.run_cli("verify", "pack", good, "--trust-roots", self.roots, "--json")
        self.assertEqual((code, json.loads(text)["state"]), (0, "trusted"))
        expired = self.write("old.json", self.keys.sign_pack(
            a_pack(issued_at="2020-01-01T00:00:00Z", expires_at="2020-02-01T00:00:00Z"), self.keys.pack))
        code, text = self.run_cli("verify", "pack", expired, "--trust-roots", self.roots, "--json")
        self.assertEqual((code, json.loads(text)["reason"]), (1, "pack_expired"))
        unsigned = self.write("unsigned.json", pack.seal(a_pack()))
        code, text = self.run_cli("verify", "pack", unsigned, "--trust-roots", self.roots, "--json")
        self.assertEqual((code, json.loads(text)["reason"]), (1, "not_signed"))
        receipt = self.write("receipt.json", self.keys.sign_receipt(A_RECEIPT, self.keys.receipt))
        code, text = self.run_cli("verify", "receipt", receipt, "--trust-roots", self.roots)
        self.assertEqual(code, 0)
        self.assertIn("TRUSTED", text)


class NoLibrary(unittest.TestCase):
    def test_non_text_trust_root_role_and_algorithm_are_structurally_refused(self):
        # Local operator-supplied metadata is JSON. No signature library
        # should be consulted for a malformed root, even with a shaped signature.
        controls = (
            (verify.check_receipt,
             dict(A_RECEIPT, signature={"alg": "ed25519", "key_id": "test", "value": "AA=="}),
             {"role": "receipt", "alg": "ed25519", "public_key": "AA=="}),
            (verify.check_pack_signature,
             dict(pack.seal(a_pack()), signature={"alg": "ES256", "key_id": "test", "value": "AA"}),
             {"role": "pack", "alg": "ES256", "x": "AA", "y": "AA"}),
        )
        with mock.patch.object(verify, "_verify", side_effect=AssertionError("verification attempted")):
            for checker, record, good_root in controls:
                for field in ("role", "alg"):
                    for value in ([], ["receipt"], {}, {"alg": "ed25519"}, 7, False, None):
                        with self.subTest(checker=checker.__name__, field=field, value=value):
                            result = checker(record, {"test": dict(good_root, **{field: value})})
                            self.assertEqual((result["state"], result["reason"], result["key_id"]),
                                             ("untrusted", "malformed_root", "test"))

    def test_cli_reports_documented_malformed_local_root(self):
        receipt = dict(A_RECEIPT, signature={"alg": "ed25519", "key_id": "test", "value": "AA=="})
        root = {"role": "receipt", "alg": "ed25519", "public_key": "AA=="}
        with tempfile.TemporaryDirectory() as directory:
            record_path = os.path.join(directory, "receipt.json")
            root_path = os.path.join(directory, "roots.json")
            with open(record_path, "w", encoding="utf-8") as f:
                json.dump(receipt, f)
            for field in ("role", "alg"):
                for value in ([], {}):
                    with self.subTest(field=field, value=value):
                        with open(root_path, "w", encoding="utf-8") as f:
                            json.dump({"test": dict(root, **{field: value})}, f)
                        out, err = io.StringIO(), io.StringIO()
                        with mock.patch.object(verify, "_verify", side_effect=AssertionError("verification attempted")):
                            code = cli.main(["verify", "receipt", record_path, "--trust-roots", root_path, "--json"],
                                            out=out, err=err)
                        self.assertEqual((code, err.getvalue()), (1, ""))
                        result = json.loads(out.getvalue())
                        self.assertEqual((result["state"], result["reason"]), ("untrusted", "malformed_root"))

    def test_without_a_signature_library_nothing_is_trusted(self):
        # Prevents a missing library reading as a pass, or a bad record hiding behind "unverifiable".
        roots = {"receipt-1": {"role": "receipt", "alg": "ed25519", "public_key": base64.b64encode(b"k" * 32).decode()}}
        receipt = dict(A_RECEIPT, signature={"alg": "ed25519", "key_id": "receipt-1",
                                             "value": base64.b64encode(b"s" * 64).decode()})
        with mock.patch.object(verify, "_library", return_value=None):
            self.assertFalse(verify.available())
            result = verify.check_receipt(receipt, roots)
            self.assertEqual((result["state"], result["reason"]), ("unverifiable", "no_verifier"))
            self.assertEqual(verify.check_receipt(dict(receipt, signature=None), roots)["reason"], "not_signed")

    def test_the_verifier_imports_nothing_beyond_the_standard_library_and_cryptography(self):
        # Prevents the open verifier depending on private code or a network client.
        import ast
        with open(verify.__file__, encoding="utf-8") as f:
            tree = ast.parse(f.read())
        names = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names.update(a.name.split(".")[0] for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                names.add(node.module.split(".")[0])
        allowed = set(getattr(sys, "stdlib_module_names", ())) | {"cryptography", "base64", "binascii", "json", "re"}
        self.assertLessEqual(names, allowed)
        self.assertNotIn("urllib", names)
        self.assertNotIn("socket", names)


if __name__ == "__main__":
    unittest.main()
