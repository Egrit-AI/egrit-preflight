import errno
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from egrit_preflight import pipeline


def raw(doc):
    return json.dumps(doc, sort_keys=True).encode()


class ArtifactReadTest(unittest.TestCase):
    def test_directory_rejected_without_leaking_descriptor(self):
        with tempfile.TemporaryDirectory() as directory:
            real_open = os.open
            try:
                probe = real_open(directory, os.O_RDONLY)
            except OSError:
                self.skipTest("platform does not permit opening a directory")
            os.close(probe)
            for reader in (pipeline.digest_file, pipeline.read_workload_file):
                with self.subTest(reader=reader.__name__):
                    opened = []

                    def track_open(path, flags):
                        fd = real_open(path, flags)
                        opened.append(fd)
                        return fd

                    try:
                        with patch.object(pipeline.os, "open", side_effect=track_open):
                            with self.assertRaises((OSError, ValueError)):
                                reader(directory)
                        self.assertEqual(len(opened), 1)
                        with self.assertRaises(OSError) as error:
                            os.fstat(opened[0])
                        self.assertEqual(error.exception.errno, errno.EBADF)
                    finally:
                        for fd in opened:
                            try:
                                os.close(fd)
                            except OSError:
                                pass

    def test_regular_file_streaming_and_size_bound(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "artifact"
            small = b"exact artifact"
            path.write_bytes(small)
            self.assertEqual(pipeline.read_workload_file(path), small)
            self.assertEqual(pipeline.digest_file(path, max_bytes=len(small)), pipeline.digest(small))
            with self.assertRaisesRegex(ValueError, "artifact exceeds maximum size"):
                pipeline.digest_file(path, max_bytes=len(small) - 1)
            large = b"x" * (pipeline.MAX_DOCUMENT_BYTES + 1)
            path.write_bytes(large)
            self.assertEqual(pipeline.read_workload_file(path), pipeline.digest(large))

    @unittest.skipUnless(hasattr(os, "mkfifo") and hasattr(os, "O_NOFOLLOW"), "requires POSIX FIFO and nofollow")
    def test_fifo_and_symlink_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            regular = root / "regular"
            regular.write_bytes(b"target")
            fifo = root / "fifo"
            os.mkfifo(fifo)
            link = root / "link"
            link.symlink_to(regular)
            for reader in (pipeline.digest_file, pipeline.read_workload_file):
                with self.subTest(reader=reader.__name__):
                    with self.assertRaises(ValueError):
                        reader(fifo)
                    with self.assertRaises(OSError):
                        reader(link)


class PipelineTest(unittest.TestCase):
    def setUp(self):
        self.manifest = pipeline.digest(b"manifest")
        self.workload_record = {
            "format": "egrit-preflight.target-workload/2",
            "manifests": [{"platform": "linux/arm64", "digest": self.manifest}],
            "model_digest": None, "accelerators": [], "cpu_path": None,
            "binary": {"result": "unknown", "evidence": {"kind": "declared"}},
            "memory": {"resident_bytes": None, "evidence": {"kind": "declared"}},
        }
        self.workload = raw(self.workload_record)
        self.config = b"config"
        self.declaration = dict(format=pipeline.FORMAT,
            workload_digest=pipeline.digest(self.workload),
            config_digest=pipeline.digest(self.config),
            manifest_digest=pipeline.digest(b"manifest"), platform="linux/arm64",
            inputs={"image": {"dtype": "float32", "shape": [1, 3, 64, 64], "layout": "NCHW"}},
            preprocessing=[pipeline.digest(b"resize")], postprocessing=[],
            runtime_dependencies={"tensorrt": "10.3.0"}, resources={"memory_bytes": 100})
        self.facts = json.loads(raw(self.declaration))
        self.facts.update(format=pipeline.FACTS, target_id="synthetic-orin")
        self.facts["resources"]["memory_bytes"] = 200

    def run_assessment(self):
        d, f = raw(self.declaration), raw(self.facts)
        return pipeline.assess(self.workload, self.config, d, f,
                               declaration_pin=pipeline.digest(d), facts_pin=pipeline.digest(f),
                               expected_manifest=self.declaration["manifest_digest"],
                               expected_platform=self.declaration["platform"],
                               expected_target=self.facts["target_id"])

    def test_match_and_replay(self):
        result = self.run_assessment()
        self.assertEqual(result["decision"], "static-match")
        self.assertFalse(result["hardware_verified"])
        self.assertFalse(result["execution_authorised"])
        self.assertEqual(result, self.run_assessment())

    def test_manifest_must_come_from_the_pinned_workload(self):
        for workload, decision in (
            (b"opaque model bytes", "unresolved"),
            (raw({**self.workload_record, "manifests": [
                {"platform": "linux/amd64", "digest": self.manifest}]}), "reject"),
            (raw({**self.workload_record, "manifests": [
                {"platform": "linux/arm64", "digest": pipeline.digest(b"another manifest")}]}), "reject"),
        ):
            with self.subTest(workload=workload):
                self.workload = workload
                self.declaration["workload_digest"] = self.facts["workload_digest"] = pipeline.digest(workload)
                self.assertEqual(self.run_assessment()["decision"], decision)

    def test_attestation_sibling_cannot_establish_a_platform_match(self):
        child = {"platform": "unknown/unknown", "digest": pipeline.digest(b"attestation")}
        self.workload_record["manifests"].append(child)
        self.workload = raw(self.workload_record)
        for document in (self.declaration, self.facts):
            document["workload_digest"] = pipeline.digest(self.workload)
        self.assertEqual(self.run_assessment()["decision"], "static-match")
        for document in (self.declaration, self.facts):
            document.update(platform=child["platform"], manifest_digest=child["digest"])
        result = self.run_assessment()
        self.assertEqual(result["decision"], "unresolved")
        check = next(c for c in result["checks"] if c["id"] == "workload_manifest")
        self.assertEqual(check["outcome"], "unknown")

    def test_digest_only_input_cannot_supply_manifest_evidence(self):
        self.workload = pipeline.digest(self.workload)
        self.assertEqual(self.run_assessment()["decision"], "unresolved")

    def test_duplicate_manifest_platform_is_invalid(self):
        self.workload_record["manifests"] *= 2
        self.workload = raw(self.workload_record)
        self.declaration["workload_digest"] = self.facts["workload_digest"] = pipeline.digest(self.workload)
        with self.assertRaisesRegex(ValueError, "platforms must be distinct"):
            self.run_assessment()

    def test_missing(self):
        self.assertEqual(pipeline.assess(self.workload, self.config)["decision"], "unresolved")
        self.facts["runtime_dependencies"] = {}
        self.assertEqual(self.run_assessment()["decision"], "unresolved")

    def test_resource_match_requires_known_capacity_units(self):
        # An unknown resource never passes and never rejects, whichever way the numbers fall.
        for key, available in (("memory", 100), ("max_latency_ms", 100), ("gpu_count", 1)):
            with self.subTest(key=key, available=available):
                self.declaration["resources"] = {key: 20}
                self.facts["resources"] = {key: available}
                report = self.run_assessment()
                self.assertEqual(report["decision"], "unresolved")
                check = next(c for c in report["checks"] if c["id"] == "resources")
                self.assertEqual(check["outcome"], "unknown")
                self.assertIn(key, check["reason"])

        self.declaration["resources"] = {"memory_bytes": 20, "custom": 1}
        self.facts["resources"] = {"memory_bytes": 10, "custom": 2}
        self.assertEqual(self.run_assessment()["decision"], "reject")
        del self.declaration["resources"]["custom"]
        self.facts["resources"]["memory_bytes"] = 20
        self.assertEqual(self.run_assessment()["decision"], "static-match")

    def test_mismatches(self):
        for field, value in (("platform", "linux/amd64"), ("preprocessing", []),
                             ("resources", {"memory_bytes": 99}),
                             ("runtime_dependencies", {"tensorrt": "9.0"})):
            with self.subTest(field=field):
                old = self.facts[field]
                self.facts[field] = value
                self.assertEqual(self.run_assessment()["decision"], "reject")
                self.facts[field] = old

    def test_extras_inputs_exact_dependencies_and_resources_lenient(self):
        # docs/pipeline.md: inputs match exactly; extra runtime facts impose nothing.
        self.assertEqual(self.run_assessment()["decision"], "static-match")
        self.facts["runtime_dependencies"]["cuda"] = "12.6"
        self.facts["resources"]["gpu_count"] = 1
        self.assertEqual(self.run_assessment()["decision"], "static-match")
        self.facts["inputs"]["mask"] = {"dtype": "uint8", "shape": [1, 1, 64, 64], "layout": "NCHW"}
        report = self.run_assessment()
        self.assertEqual(report["decision"], "reject")
        self.assertEqual(next(c for c in report["checks"] if c["id"] == "inputs")["outcome"], "mismatch")

    def test_variant_only_platform_difference_is_unknown(self):
        for listed, expected in (("linux/arm64/v8", "linux/arm64"), ("linux/arm64", "linux/arm64/v8")):
            with self.subTest(listed=listed):
                self.workload_record["manifests"] = [{"platform": listed, "digest": self.manifest}]
                self.workload = raw(self.workload_record)
                for doc in (self.declaration, self.facts):
                    doc["workload_digest"] = pipeline.digest(self.workload)
                    doc["platform"] = expected
                report = self.run_assessment()
                check = next(c for c in report["checks"] if c["id"] == "workload_manifest")
                self.assertEqual(check["outcome"], "unknown")
                self.assertIn(listed, check["reason"])
                self.assertEqual(report["decision"], "unresolved")
        # A different architecture is still a contradiction.
        self.workload_record["manifests"] = [{"platform": "linux/amd64", "digest": self.manifest}]
        self.workload = raw(self.workload_record)
        for doc in (self.declaration, self.facts):
            doc["workload_digest"] = pipeline.digest(self.workload)
        self.assertEqual(self.run_assessment()["decision"], "reject")

    def test_manifest_selection_uses_the_public_workload_validator(self):
        # The pipeline's workload/2 reading must follow assessment_v2's public validator, not a copy.
        from unittest.mock import patch
        from egrit_preflight import assessment_v2
        self.assertIs(assessment_v2._workload, assessment_v2.validate_workload)
        with patch.object(assessment_v2, "validate_workload", side_effect=ValueError("validator called")):
            with self.assertRaisesRegex(ValueError, "validator called"):
                self.run_assessment()

    def test_no_container_image_yet(self):
        # A null manifest_digest says no image exists yet: never a match, never a false contradiction.
        self.declaration["manifest_digest"] = self.facts["manifest_digest"] = None
        d, f = raw(self.declaration), raw(self.facts)
        common = dict(declaration_pin=pipeline.digest(d), facts_pin=pipeline.digest(f),
                      expected_platform="linux/arm64", expected_target="synthetic-orin")
        report = pipeline.assess(self.workload, self.config, d, f, **common)
        checks = {c["id"]: c for c in report["checks"]}
        for key in ("manifest_digest", "workload_manifest"):
            self.assertEqual(checks[key]["outcome"], "unknown")
            self.assertIn("No container image yet", checks[key]["reason"])
        self.assertEqual(report["decision"], "unresolved")
        # An independent expectation of an image contradicts "no image".
        report = pipeline.assess(self.workload, self.config, d, f, expected_manifest=self.manifest, **common)
        self.assertEqual({c["id"]: c["outcome"] for c in report["checks"]}["manifest_digest"], "mismatch")
        self.assertEqual(report["decision"], "reject")
        # Only one side null: still just missing an expectation.
        self.facts["manifest_digest"] = self.manifest
        f = raw(self.facts)
        report = pipeline.assess(self.workload, self.config, d, f, **dict(common, facts_pin=pipeline.digest(f)))
        check = next(c for c in report["checks"] if c["id"] == "manifest_digest")
        self.assertEqual((check["outcome"], check["reason"]), ("unknown", "Supply an independent expected manifest_digest"))
        # Anything other than a digest or null is still refused.
        self.declaration["manifest_digest"] = "none"
        with self.assertRaisesRegex(ValueError, "invalid binding digest"):
            pipeline.assess(self.workload, self.config, raw(self.declaration))

    def test_provenance_is_reported_and_never_decides(self):
        # Where a fact came from is reported on its check; the outcome and decision are unchanged (#157).
        plain = self.run_assessment()
        self.assertEqual(plain["format"], "egrit-preflight.pipeline-assessment/2")
        checks = {c["id"]: c for c in plain["checks"]}
        for key in ("declaration", "facts", "workload_manifest"):
            self.assertNotIn("evidence", checks[key])
        for key in pipeline.GRADED:
            self.assertEqual(checks[key]["evidence"], "ungraded")
        self.assertEqual(plain["weakest_match_grade"], "ungraded")

        entry = {"grade": "observed", "supplier": "tool", "reference": "read from the pinned model", "as_of": "2026-12-16"}
        self.facts["provenance"] = {key: dict(entry) for key in pipeline.GRADED}
        self.facts["provenance"]["runtime_dependencies"] = {
            "grade": "declared", "supplier": "vendor", "reference": "vendor answer", "sha256": None, "as_of": "2026-12-20"}
        graded = self.run_assessment()
        checks = {c["id"]: c for c in graded["checks"]}
        self.assertEqual(checks["inputs"]["evidence"], {"grade": "observed", "supplier": "tool", "as_of": "2026-12-16"})
        self.assertEqual(checks["runtime_dependencies"]["evidence"],
                         {"grade": "declared", "supplier": "vendor", "as_of": "2026-12-20"})
        self.assertEqual(graded["weakest_match_grade"], "declared")
        self.assertEqual(graded["decision"], plain["decision"])
        self.assertEqual([c["outcome"] for c in graded["checks"]], [c["outcome"] for c in plain["checks"]])

        # Every compared fact observed: the weakest is observed. One left ungraded: ungraded.
        self.facts["provenance"]["runtime_dependencies"] = dict(entry)
        self.assertEqual(self.run_assessment()["weakest_match_grade"], "observed")
        del self.facts["provenance"]["platform"]
        self.assertEqual(self.run_assessment()["weakest_match_grade"], "ungraded")

        # A declared fact behind a mismatch does not count towards the weakest match grade.
        self.facts["provenance"] = {key: dict(entry) for key in pipeline.GRADED}
        self.facts["provenance"]["resources"] = dict(entry, grade="declared")
        self.facts["resources"]["memory_bytes"] = 1
        rejected = self.run_assessment()
        self.assertEqual(rejected["decision"], "reject")
        self.assertEqual(rejected["weakest_match_grade"], "observed")

        # A null fact carries no evidence; nothing matched that compared a fact: null.
        report = pipeline.assess(self.workload, self.config)
        self.assertIsNone(report["weakest_match_grade"])
        self.assertTrue(all("evidence" not in c for c in report["checks"]))

    def test_provenance_is_validated(self):
        entry = {"grade": "declared", "supplier": "vendor", "reference": "vendor answer", "as_of": "2026-12-20"}
        self.facts["provenance"] = {"inputs": entry}
        self.run_assessment()
        bad = [
            ({}, "non-empty provenance"),
            ({"target": entry}, "unknown fact"),
            ({"inputs": dict(entry, grade="verified")}, "grade or supplier"),
            ({"inputs": dict(entry, supplier="Jane Smith")}, "grade or supplier"),
            ({"inputs": dict(entry, reference="")}, "reference"),
            ({"inputs": dict(entry, reference="line\nbreak")}, "reference"),
            ({"inputs": dict(entry, reference="x" * 257)}, "reference"),
            ({"inputs": dict(entry, sha256="sha256:ABC")}, "provenance digest"),
            ({"inputs": dict(entry, as_of="2026-02-30")}, "provenance date"),
            ({"inputs": dict(entry, as_of="20 December")}, "provenance date"),
            ({"inputs": dict(entry, extra=1)}, "provenance fields"),
            ({"inputs": {"grade": "declared", "supplier": "vendor", "as_of": "2026-12-20"}}, "provenance fields"),
            ([entry], "non-empty provenance"),
        ]
        for provenance, message in bad:
            with self.subTest(provenance=provenance):
                self.facts["provenance"] = provenance
                with self.assertRaisesRegex(ValueError, message):
                    self.run_assessment()
        # Nothing to grade on a null fact.
        self.facts["provenance"] = {"runtime_dependencies": entry}
        self.facts["runtime_dependencies"] = None
        with self.assertRaisesRegex(ValueError, "null fact"):
            self.run_assessment()
        # A declaration states the ISV's claim; it carries no provenance.
        self.facts["runtime_dependencies"] = {}
        self.declaration["provenance"] = {"inputs": entry}
        with self.assertRaisesRegex(ValueError, "unexpected or missing document fields"):
            self.run_assessment()

    def test_bad_pin_or_binding_is_refused_not_assessed(self):
        d = raw(self.declaration)
        with self.assertRaisesRegex(ValueError, "refused: declaration bytes disagree"):
            pipeline.assess(self.workload, self.config, d, declaration_pin=pipeline.digest(b"wrong"))
        for field in ("workload_digest", "config_digest"):
            with self.subTest(field=field):
                old = self.facts[field]
                self.facts[field] = pipeline.digest(b"other bytes")
                with self.assertRaisesRegex(ValueError, "refused: facts binds different"):
                    self.run_assessment()
                self.facts[field] = old
        with self.assertRaisesRegex(ValueError, "refused: declaration binds different"):
            pipeline.assess(b"changed workload", self.config, d, declaration_pin=pipeline.digest(d))

    def test_unpinned(self):
        result = pipeline.assess(self.workload, self.config, raw(self.declaration), raw(self.facts))
        self.assertEqual(result["decision"], "unresolved")
        self.assertIsNone(result["target_id"])

    def test_independent_expectations_are_required(self):
        declaration, facts = raw(self.declaration), raw(self.facts)
        result = pipeline.assess(
            self.workload,
            self.config,
            declaration,
            facts,
            declaration_pin=pipeline.digest(declaration),
            facts_pin=pipeline.digest(facts),
        )
        self.assertEqual(result["decision"], "unresolved")
        self.assertIsNone(result["target_id"])

    def test_wrong_independent_manifest_platform_or_target_is_rejected(self):
        declaration, facts = raw(self.declaration), raw(self.facts)
        common = dict(
            declaration_pin=pipeline.digest(declaration),
            facts_pin=pipeline.digest(facts),
            expected_manifest=self.declaration["manifest_digest"],
            expected_platform=self.declaration["platform"],
            expected_target=self.facts["target_id"],
        )
        for field, value in (
            ("expected_manifest", pipeline.digest(b"other manifest")),
            ("expected_platform", "linux/amd64"),
            ("expected_target", "other-target"),
        ):
            with self.subTest(field=field):
                arguments = {**common, field: value}
                result = pipeline.assess(self.workload, self.config, declaration, facts, **arguments)
                self.assertEqual(result["decision"], "reject")
                if field == "expected_target":
                    self.assertIsNone(result["target_id"])

    def test_mismatched_facts_pin_does_not_attribute_the_target(self):
        declaration, facts = raw(self.declaration), raw(self.facts)
        # Refused outright: no result exists, so no target can be attributed.
        with self.assertRaisesRegex(ValueError, "refused: facts bytes disagree"):
            pipeline.assess(
                self.workload,
                self.config,
                declaration,
                facts,
                declaration_pin=pipeline.digest(declaration),
                facts_pin=pipeline.digest(b"other facts"),
            )

    def test_invalid(self):
        for value in (b'{"format": 1, "format": 2}', b'{"x": NaN}', b'[]'):
            with self.assertRaises(ValueError):
                pipeline.assess(self.workload, self.config, value)
        for arguments in (
            {"expected_manifest": "sha256:bad"},
            {"expected_platform": 1},
            {"expected_target": ""},
        ):
            with self.assertRaises(ValueError):
                pipeline.assess(self.workload, self.config, **arguments)
        self.declaration["format"] = "unsupported"
        with self.assertRaises(ValueError):
            self.run_assessment()
