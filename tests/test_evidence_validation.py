"""Validate retained record fixtures through the public library entry point."""

from contextlib import ExitStack
import datetime
from io import BytesIO
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from egrit_preflight import capture, pack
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


class TargetPackEvidenceValidationTests(unittest.TestCase):
    def setUp(self):
        # Read only the repository's existing signed test fixture before blocking file I/O.
        self.raw = (FIXTURES.parents[1] / "examples" / "kit" / "sample-pack.json").read_bytes()
        guard = ExitStack()
        self.addCleanup(guard.close)
        for name in ("socket.socket", "socket.getaddrinfo", "subprocess.Popen",
                     "builtins.open", "pathlib.Path.open"):
            guard.enter_context(patch(name, side_effect=AssertionError(name)))

    def validate_at(self, data, year=2026, month=12, day=15, **kwargs):
        now = datetime.datetime(year, month, day, tzinfo=datetime.timezone.utc)

        class Clock(datetime.datetime):
            @classmethod
            def now(cls, tz=None):
                assert tz is datetime.timezone.utc
                return now

        with patch.object(pack, "datetime", SimpleNamespace(datetime=Clock, timezone=datetime.timezone,
                                                            timedelta=datetime.timedelta)):
            return validate_evidence(data, **kwargs)

    def seal(self, **overrides):
        document = json.loads(self.raw)
        document.update(overrides)
        return pack.seal(document)

    def test_existing_pack_and_sealed_pack(self):
        expected = {"valid": True, "kind": "target-pack", "version": "1", "code": None}
        self.assertEqual(self.validate_at(self.raw), expected)
        self.assertEqual(self.validate_at(encode(self.seal()).decode()), expected)
        # The pack's signature is deliberately not checked by this envelope reader.
        signed = dict(self.seal(), signature="not an accepted signature")
        self.assertEqual(self.validate_at(encode(signed)), expected)
        # Nested records only have to be objects here, not valid standalone records.
        arbitrary_record = self.seal(records=[{"id": "example", "record": {}}])
        self.assertEqual(self.validate_at(encode(arbitrary_record)), expected)

    def test_current_clock_at_validity_bounds(self):
        self.assertEqual(self.validate_at(self.raw, day=3)["code"], "pack_not_yet_valid")
        self.assertTrue(self.validate_at(self.raw, day=4)["valid"])
        self.assertTrue(self.validate_at(self.raw, year=2036, day=3)["valid"])
        self.assertEqual(self.validate_at(self.raw, year=2036, day=4)["code"], "pack_expired")

    def test_malformed_sealed_pack_is_refused(self):
        for changes in ({"issued_at": "2026-02-30T00:00:00Z"},
                        {"expires_at": "2026-12-04T00:00:00Z"},
                        {"records": []},
                        {"records": [{"id": "a", "record": "not an object"}]},
                        {"records": [{"id": "a", "record": {}}, {"id": "a", "record": {}}]}):
            with self.subTest(changes=changes):
                self.assertEqual(self.validate_at(encode(self.seal(**changes))),
                                 {"valid": False, "kind": "target-pack", "version": "1", "code": "invalid_evidence"})

    def test_digest_mismatch_does_not_return_pack_contents(self):
        document = json.loads(self.raw)
        document["pack_id"] = "changed-after-sealing"
        self.assertEqual(self.validate_at(encode(document)),
                         {"valid": False, "kind": "target-pack", "version": "1", "code": "pack_digest_mismatch"})

    def test_unknown_pack_version_and_ambiguous_tags(self):
        self.assertEqual(self.validate_at(encode(self.seal(format="egrit-preflight.target-pack/99"))),
                         {"valid": False, "kind": "target-pack", "version": None, "code": "unsupported_version"})
        ambiguous = self.seal(schema_version="1", tool={"name": "egrit-preflight"})
        self.assertEqual(self.validate_at(encode(ambiguous))["code"], "ambiguous_format")
        duplicate = b'{"format":"another-format/1",' + self.raw.lstrip()[1:]
        self.assertEqual(self.validate_at(duplicate)["code"], "invalid_json")

    def test_assessment_reference_pin_is_not_a_pack_pin(self):
        self.assertEqual(self.validate_at(self.raw, expected_reference_sha256=REFERENCE_SHA256)["code"],
                         "unexpected_reference_pin")


class CaptureManifestValidationTests(unittest.TestCase):
    def setUp(self):
        guard = ExitStack()
        self.addCleanup(guard.close)
        for name in ("socket.socket", "socket.getaddrinfo", "subprocess.Popen",
                     "builtins.open", "pathlib.Path.open", "egrit_preflight.capture.bundle_hash",
                     "egrit_preflight.capture.restore"):
            guard.enter_context(patch(name, side_effect=AssertionError(name)))

    def manifest(self, results, steps, environment=None):
        # Invoke the real writer, but replace its exclusive file writes by BytesIO.
        output = {}

        class File(BytesIO):
            def __init__(self, name):
                super().__init__()
                self.name = name

            def close(self):
                if not self.closed:
                    output[self.name] = self.getvalue()
                super().close()

        def open_output(path, mode):
            self.assertEqual(mode, "xb")
            self.assertNotIn(path.name, output)
            return File(path.name)

        now = datetime.datetime(2026, 12, 8, tzinfo=datetime.timezone.utc)
        with patch.object(capture.Path, "mkdir"), patch.object(capture, "open", side_effect=open_output, create=True):
            capture.write_bundle("mock-output-only", results, dict(steps), environment, now=now)
        return output[capture.MANIFEST]

    def mixed(self):
        return self.manifest({"device-inventory": {"overall": "UNKNOWN"}},
                             {"image": capture.not_run("not requested")},
                             {"kind": "synthetic", "future_field": [None, 7]})

    def test_accepts_writer_manifest_for_mixed_empty_and_all_skipped_steps(self):
        expected = {"valid": True, "kind": "capture-manifest", "version": "1", "code": None}
        for data in (self.mixed(), self.manifest({}, {}),
                     self.manifest({}, {"image": capture.not_run("not requested")})):
            with self.subTest(data=data):
                self.assertEqual(validate_evidence(data), expected)

    def test_refuses_logically_inconsistent_writer_references(self):
        for fault in ("missing file entry", "unreferenced file entry", "wrong result filename",
                      "non-null skip file", "blank skip reason", "ran flag is integer",
                      "non-null run reason", "bad digest token", "missing environment"):
            with self.subTest(fault=fault):
                manifest = json.loads(self.mixed())
                steps, files = manifest["steps"], manifest["files"]
                if fault == "missing file entry":
                    del files["device-inventory.json"]
                elif fault == "unreferenced file entry":
                    files["report.json"] = files["device-inventory.json"]
                elif fault == "wrong result filename":
                    steps["device-inventory"]["file"] = "report.json"
                    files["report.json"] = files.pop("device-inventory.json")
                elif fault == "non-null skip file":
                    steps["image"]["file"] = "image.json"
                elif fault == "blank skip reason":
                    steps["image"]["reason"] = " "
                elif fault == "ran flag is integer":
                    steps["device-inventory"]["ran"] = 1
                elif fault == "non-null run reason":
                    steps["device-inventory"]["reason"] = "not requested"
                elif fault == "bad digest token":
                    files["device-inventory.json"] = "not-a-sha256-token"
                else:
                    del manifest["environment"]
                self.assertEqual(validate_evidence(encode(manifest)),
                                 {"valid": False, "kind": "capture-manifest", "version": "1",
                                  "code": "invalid_evidence"})

    def test_refuses_invalid_utc_creation_timestamps(self):
        for invalid in ("not a timestamp", "2026-02-30T00:00:00Z", "2026-12-08T24:00:00Z",
                        "2026-12-08T00:00:00+00:00", "２０２６-12-08T00:00:00Z"):
            with self.subTest(invalid=invalid):
                manifest = json.loads(self.mixed())
                manifest["created_at"] = invalid
                self.assertEqual(validate_evidence(encode(manifest))["code"], "invalid_evidence")

    def test_refuses_a_run_reference_to_the_manifest_itself(self):
        # A malformed external manifest may still refer to its own reserved
        # filename even though the writer now refuses that step name.
        data = json.loads(self.mixed())
        row = data["steps"].pop("device-inventory")
        data["steps"]["manifest"] = dict(row, file="manifest.json")
        data["files"]["manifest.json"] = data["files"].pop("device-inventory.json")
        self.assertEqual(validate_evidence(encode(data))["code"], "invalid_evidence")

    def test_is_metadata_only_and_refuses_unsupported_version_or_pin(self):
        manifest = json.loads(self.mixed())
        # Correctly shaped digest tokens are declarations, not comparisons with result bytes.
        manifest["files"]["device-inventory.json"] = "sha256:" + "0" * 64
        self.assertTrue(validate_evidence(encode(manifest))["valid"])
        self.assertEqual(validate_evidence(encode(manifest), expected_reference_sha256=REFERENCE_SHA256)["code"],
                         "unexpected_reference_pin")
        manifest["format"] = "egrit-preflight.capture/99"
        self.assertEqual(validate_evidence(encode(manifest)),
                         {"valid": False, "kind": "capture-manifest", "version": None,
                          "code": "unsupported_version"})


class ArchiveAndTargetRecordValidationTests(unittest.TestCase):
    def test_valid_and_invalid_standalone_target_record(self):
        from pathlib import Path as _Path
        from egrit_preflight import evidence_validation
        sample = (_Path(__file__).resolve().parent.parent / "src" / "egrit_preflight" / "targets" / "jetpack-6.2.json").read_bytes()
        self.assertEqual(
            evidence_validation.validate_evidence(sample),
            {"valid": True, "kind": "target-record", "version": "1", "code": None},
        )
        self.assertEqual(
            evidence_validation.validate_evidence(sample, expected_reference_sha256="sha256:" + "0" * 64),
            {"valid": False, "kind": "target-record", "version": "1", "code": "unexpected_reference_pin"},
        )
        bad = b'{"name": "", "architecture": "aarch64", "software": {}, "runtimes": {}, "status": "declared", "sources": []}'
        self.assertEqual(
            evidence_validation.validate_evidence(bad),
            {"valid": False, "kind": "target-record", "version": "1", "code": "invalid_evidence"},
        )

    def test_valid_and_unsafe_archives(self):
        import io, tarfile, zipfile
        from egrit_preflight import evidence_validation

        # Valid zip
        zbuf = io.BytesIO()
        with zipfile.ZipFile(zbuf, "w") as zf:
            zf.writestr("manifest.json", "{}")
        self.assertEqual(
            evidence_validation.validate_evidence(zbuf.getvalue()),
            {"valid": True, "kind": "archive", "version": "1", "code": None},
        )

        # Path traversal zip
        zbad = io.BytesIO()
        with zipfile.ZipFile(zbad, "w") as zf:
            zf.writestr("../escape.txt", "x")
        self.assertEqual(
            evidence_validation.validate_evidence(zbad.getvalue()),
            {"valid": False, "kind": "archive", "version": "1", "code": "invalid_evidence"},
        )

        # Valid tar.gz
        tbuf = io.BytesIO()
        with tarfile.open(fileobj=tbuf, mode="w:gz") as tf:
            info = tarfile.TarInfo("a.txt")
            info.size = 2
            tf.addfile(info, io.BytesIO(b"hi"))
        self.assertEqual(
            evidence_validation.validate_evidence(tbuf.getvalue()),
            {"valid": True, "kind": "archive", "version": "1", "code": None},
        )

        # Symlink in tar
        tbad = io.BytesIO()
        with tarfile.open(fileobj=tbad, mode="w:gz") as tf:
            info = tarfile.TarInfo("link")
            info.type = tarfile.SYMTYPE
            info.linkname = "/etc/passwd"
            tf.addfile(info)
        self.assertEqual(
            evidence_validation.validate_evidence(tbad.getvalue()),
            {"valid": False, "kind": "archive", "version": "1", "code": "invalid_evidence"},
        )
