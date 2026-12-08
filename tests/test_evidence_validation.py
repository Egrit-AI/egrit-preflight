"""Validate retained record fixtures through the public library entry point."""

from contextlib import ExitStack
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from egrit_preflight.evidence_validation import MAX_EVIDENCE_BYTES, validate_evidence

FIXTURES = Path(__file__).parent / "fixtures"
REPORT = "reports/valid/doctor-only.json"
PROFILE = "profiles/valid/complete-declared.json"
V1 = "serval/eurosat-cpu.assessment.json"
V2 = "serval-v2/eurosat-cpu.assessment.json"
REFERENCE_SHA256 = "sha256:fa65fc47e3a6336d43f7dc3122490ceb00a8b9da30b31fb51685360c3d09d8b5"


def fixture(name):
    return (FIXTURES / name).read_bytes()


def encode(document):
    return json.dumps(document).encode("utf-8")


class EvidenceValidationTests(unittest.TestCase):
    def setUp(self):
        # No socket or child is needed even for bundled-reference replay.
        self.guard = ExitStack()
        self.addCleanup(self.guard.close)
        for target in ("socket.socket", "socket.getaddrinfo", "subprocess.Popen"):
            self.guard.enter_context(patch(target, side_effect=AssertionError(target)))

    def test_existing_valid_fixtures_and_types(self):
        cases = (
            (REPORT, "report", "1", None),
            (PROFILE, "vendor-profile", "1", None),
            (V1, "target-assessment", "1", None),
            (V2, "target-assessment", "2", REFERENCE_SHA256),
        )
        for name, kind, version, pin in cases:
            with self.subTest(name=name):
                raw = fixture(name)
                expected = {"valid": True, "kind": kind, "version": version, "code": None}
                self.assertEqual(validate_evidence(raw, expected_reference_sha256=pin), expected)
                self.assertEqual(validate_evidence(raw.decode(), expected_reference_sha256=pin), expected)

    def test_existing_invalid_fixtures(self):
        for name, kind in (("reports/invalid/bad-outcome.json", "report"),
                           ("profiles/invalid/identity-vendor-empty.json", "vendor-profile")):
            with self.subTest(name=name):
                self.assertEqual(validate_evidence(fixture(name)),
                                 {"valid": False, "kind": kind, "version": "1", "code": "invalid_evidence"})

    def test_tampered_assessments_cannot_replay(self):
        for name, pin in ((V1, None), (V2, REFERENCE_SHA256)):
            with self.subTest(name=name):
                document = json.loads(fixture(name))
                document["hardware_verified"] = True
                self.assertEqual(validate_evidence(encode(document), expected_reference_sha256=pin)["code"],
                                 "invalid_evidence")

    def test_v2_requires_independent_reference_pin(self):
        raw = fixture(V2)
        self.assertEqual(validate_evidence(raw)["code"], "reference_required")
        self.assertEqual(validate_evidence(raw, expected_reference_sha256=True)["code"],
                         "invalid_reference_pin")
        self.assertEqual(validate_evidence(raw, expected_reference_sha256="sha256:" + "0" * 64)["code"],
                         "reference_mismatch")
        self.assertEqual(validate_evidence(fixture(V1), expected_reference_sha256=REFERENCE_SHA256)["code"],
                         "unexpected_reference_pin")
        self.assertEqual(validate_evidence(fixture(REPORT), expected_reference_sha256=REFERENCE_SHA256)["code"],
                         "unexpected_reference_pin")

    def test_v2_can_only_replay_against_the_installed_reference(self):
        document = json.loads(fixture(V2))
        changed_pin = "sha256:" + "0" * 64
        document["target"]["reference_sha256"] = changed_pin
        self.assertEqual(validate_evidence(encode(document), expected_reference_sha256=changed_pin)["code"],
                         "invalid_evidence")
        document["target"]["reference_sha256"] = REFERENCE_SHA256
        with patch("egrit_preflight.assessment_v2.load_reference", side_effect=OSError("not installed")):
            self.assertEqual(validate_evidence(encode(document), expected_reference_sha256=REFERENCE_SHA256)["code"],
                             "reference_unavailable")

    def test_unknown_versions_and_formats_are_not_guessed(self):
        for name, field, value, kind in (
            (REPORT, "schema_version", "not-public", "report"),
            (PROFILE, "profile_version", "not-public", "vendor-profile"),
            (V1, "format", "egrit-preflight.target-assessment/not-public", "target-assessment"),
        ):
            with self.subTest(name=name):
                document = json.loads(fixture(name))
                document[field] = value
                self.assertEqual(validate_evidence(encode(document)),
                                 {"valid": False, "kind": kind, "version": None, "code": "unsupported_version"})
        for raw in (b"[]", b"{}", b'{"format":"gpu-probe/1"}', b'{"schema_version":"1"}'):
            with self.subTest(raw=raw):
                self.assertEqual(validate_evidence(raw)["code"], "unsupported_format")

    def test_ambiguous_formats_fail_closed(self):
        document = json.loads(fixture(REPORT))
        document["format"] = "another-format/1"
        self.assertEqual(validate_evidence(encode(document))["code"], "ambiguous_format")

    def test_bounded_input_and_strict_json(self):
        for raw in (b"\xff", b"{", b'{"a":1,"a":2}', b'{"a":{"a":1,"a":2}}', b'{"a":NaN}',
                    b'{"a":1e999}', b"[" * 1500, "\ud800"):
            with self.subTest(raw=repr(raw)[:50]):
                self.assertEqual(validate_evidence(raw)["code"], "invalid_json")
        for raw in (b" " * (MAX_EVIDENCE_BYTES + 1), "\xe9" * (MAX_EVIDENCE_BYTES // 2 + 1)):
            with self.subTest(raw_type=type(raw)):
                self.assertEqual(validate_evidence(raw)["code"], "input_too_large")
        self.assertEqual(validate_evidence({"kind": "report"})["code"], "invalid_input_type")

    def test_input_claimed_reference_does_not_choose_a_path(self):
        document = json.loads(fixture(V2))
        document["target"]["id"] = "unrecognised board"
        with patch("egrit_preflight.assessment_v2.TARGETS") as root:
            self.assertEqual(validate_evidence(encode(document), expected_reference_sha256=REFERENCE_SHA256)["code"],
                             "invalid_evidence")
        root.joinpath.assert_not_called()
