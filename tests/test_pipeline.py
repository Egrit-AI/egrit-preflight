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
        self.assertEqual(plain["format"], "egrit-preflight.pipeline-assessment/3")
        checks = {c["id"]: c for c in plain["checks"]}
        for key in ("declaration", "facts", "workload_manifest"):
            self.assertNotIn("evidence", checks[key])
        for key in pipeline.GRADED:
            self.assertEqual(checks[key]["evidence"], "ungraded")
        self.assertEqual(plain["weakest_match_grade"], "ungraded")

        entry = {"grade": "observed", "supplier": "tool", "reference": "read from the pinned model", "as_of": "2026-12-16"}
        self.facts["provenance"] = {key: dict(entry) for key in pipeline.GRADED}
        # The figures the application needs are graded too (#267); observed here, so the facts decide the weakest.
        self.declaration["provenance"] = {key: dict(entry) for key in pipeline.REQUIRED}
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
        # A declaration grades only what the application needs (#267), not its interface.
        self.facts["runtime_dependencies"] = {}
        self.declaration["provenance"] = {"inputs": entry}
        with self.assertRaisesRegex(ValueError, "unknown fact"):
            self.run_assessment()

    ESTIMATE = {"grade": "estimated", "supplier": "tool", "reference": "estimate from the pinned model file",
                "as_of": "2026-12-23", "tool": {"name": "example-estimator", "version": "1.2.3"},
                "measures": "worst-case"}

    def test_requirement_grade_is_reported_and_never_decides(self):
        # Bug class: a figure a tool predicted is shown or counted as observed or declared, or changes a decision.
        self.facts["provenance"] = {key: {"grade": "observed", "supplier": "tool", "reference": "read on the device",
                                          "as_of": "2026-12-16"} for key in pipeline.GRADED}
        plain = self.run_assessment()
        checks = {c["id"]: c for c in plain["checks"]}
        for key in pipeline.REQUIRED:
            self.assertEqual(checks[key]["requirement_evidence"], "ungraded")
        for key in set(checks) - set(pipeline.REQUIRED):
            self.assertNotIn("requirement_evidence", checks[key])
        self.assertEqual(plain["weakest_match_grade"], "ungraded")

        observed = {"grade": "observed", "supplier": "isv", "reference": "run log", "as_of": "2026-12-22",
                    "observed_on": "off-target", "instrument": "resident set size after the run"}
        self.declaration["provenance"] = {"resources": dict(self.ESTIMATE, sha256=None),
                                          "runtime_dependencies": observed}
        graded = self.run_assessment()
        checks = {c["id"]: c for c in graded["checks"]}
        self.assertEqual(checks["resources"]["requirement_evidence"],
                         {"grade": "estimated", "supplier": "tool", "as_of": "2026-12-23",
                          "tool": {"name": "example-estimator", "version": "1.2.3"}, "measures": "worst-case"})
        self.assertEqual(checks["resources"]["evidence"]["grade"], "observed")
        self.assertEqual(checks["runtime_dependencies"]["requirement_evidence"],
                         {"grade": "observed", "supplier": "isv", "as_of": "2026-12-22",
                          "observed_on": "off-target", "instrument": "resident set size after the run"})
        self.assertEqual(graded["weakest_match_grade"], "estimated")
        self.assertEqual(graded["decision"], plain["decision"])
        self.assertEqual([c["outcome"] for c in graded["checks"]], [c["outcome"] for c in plain["checks"]])

        # The order, weakest first: ungraded, declared, estimated, observed.
        self.declaration["provenance"]["runtime_dependencies"] = {
            "grade": "declared", "supplier": "isv", "reference": "release notes", "as_of": "2026-12-01"}
        self.assertEqual(self.run_assessment()["weakest_match_grade"], "declared")

        # An estimate never turns unknown into match, and one behind a mismatch is not counted.
        self.declaration["provenance"] = {"resources": dict(self.ESTIMATE)}
        self.declaration["runtime_dependencies"] = {}
        available = self.facts["resources"].pop("memory_bytes")
        unknown = self.run_assessment()
        self.assertEqual({c["id"]: c["outcome"] for c in unknown["checks"]}["resources"], "unknown")
        self.assertEqual((unknown["decision"], unknown["weakest_match_grade"]), ("unresolved", "observed"))
        self.facts["resources"]["memory_bytes"] = self.declaration["resources"]["memory_bytes"] - 1
        rejected = self.run_assessment()
        self.assertEqual((rejected["decision"], rejected["weakest_match_grade"]), ("reject", "observed"))
        # Nothing required: nothing to grade on the requirement side.
        self.facts["resources"]["memory_bytes"] = available
        del self.declaration["provenance"]
        checks = {c["id"]: c for c in self.run_assessment()["checks"]}
        self.assertNotIn("requirement_evidence", checks["runtime_dependencies"])

    def test_version_3_gives_every_observation_place_one_grade(self):
        # Bug class: a later format step re-ranks version 3 results by place, or reads an observation
        # that names no place as one made on the target (#282).
        self.facts["provenance"] = {key: {"grade": "observed", "supplier": "tool", "reference": "read on the device",
                                          "as_of": "2026-12-16"} for key in pipeline.GRADED}
        observed = {"grade": "observed", "supplier": "isv", "reference": "run log", "as_of": "2026-12-22"}
        results = {}
        for place in (None, "off-target", "target"):
            entry = dict(observed) if place is None else dict(observed, observed_on=place)
            self.declaration["provenance"] = {key: dict(entry) for key in pipeline.REQUIRED}
            result = results[place] = self.run_assessment()
            self.assertEqual(result["format"], "egrit-preflight.pipeline-assessment/3")
            self.assertEqual((result["decision"], result["weakest_match_grade"]), ("static-match", "observed"))
            for check in result["checks"]:
                if check["id"] in pipeline.REQUIRED:
                    # The place is carried as given and never filled in.
                    self.assertEqual(check["requirement_evidence"].get("observed_on"), place)
                    self.assertEqual("observed_on" in check["requirement_evidence"], place is not None)
        outcomes = [[c["outcome"] for c in r["checks"]] for r in results.values()]
        self.assertEqual(outcomes[0], outcomes[1])
        self.assertEqual(outcomes[0], outcomes[2])
        # An estimate still ranks below all three, whatever place the other requirement names.
        self.declaration["provenance"]["resources"] = dict(self.ESTIMATE)
        self.assertEqual(self.run_assessment()["weakest_match_grade"], "estimated")

    def run_version_4(self):
        d, f = raw(self.declaration), raw(self.facts)
        return pipeline.assess(self.workload, self.config, d, f,
                               declaration_pin=pipeline.digest(d), facts_pin=pipeline.digest(f),
                               expected_manifest=self.declaration["manifest_digest"],
                               expected_platform=self.declaration["platform"],
                               expected_target=self.facts["target_id"], result_format=pipeline.RESULT_4)

    OBSERVED = {"grade": "observed", "supplier": "isv", "reference": "run log", "as_of": "2026-12-22"}
    DECLARED = {"grade": "declared", "supplier": "isv", "reference": "release notes", "as_of": "2026-12-01"}

    def test_version_4_tells_the_observation_places_apart(self):
        # Bug class: an observation off the target, or one that names no place, is graded as one made on it (#282).
        self.facts["provenance"] = {key: {"grade": "observed", "supplier": "tool", "reference": "read on the device",
                                          "as_of": "2026-12-16"} for key in pipeline.GRADED}
        entries = {
            "ungraded": None,
            "declared": self.DECLARED,
            "estimated": self.ESTIMATE,
            "observed-place-unknown": self.OBSERVED,
            "observed-off-target": dict(self.OBSERVED, observed_on="off-target"),
            "observed-on-target": dict(self.OBSERVED, observed_on="target", instrument="tegrastats RAM"),
        }
        self.assertEqual(tuple(reversed(pipeline.REQUIREMENT_ORDER)), tuple(entries))
        names = list(entries)
        for index, name in enumerate(names):
            # The other requirement is always at least as strong, so the one under test is the weakest.
            for other in names[index:]:
                with self.subTest(weakest=name, other=other):
                    self.declaration.pop("provenance", None)
                    # Only an estimated resource says what it measures.
                    given = {key: {k: v for k, v in entry.items() if key == "resources" or k != "measures"}
                             for key, entry in
                             (("runtime_dependencies", entries[name]), ("resources", entries[other])) if entry}
                    if given:
                        self.declaration["provenance"] = given
                    result = self.run_version_4()
                    self.assertEqual(result["format"], "egrit-preflight.pipeline-assessment/4")
                    self.assertEqual(result["weakest_requirement_grade"], name)
                    self.assertEqual(result["weakest_fact_grade"], "observed")
                    self.assertNotIn("weakest_match_grade", result)
                    # A claimed place is never hardware evidence, and never decides anything by itself.
                    self.assertFalse(result["hardware_verified"])
                    self.assertFalse(result["execution_authorised"])
                    legacy = self.run_assessment()
                    self.assertEqual(result["checks"], legacy["checks"])
                    checks = {c["id"]: c for c in result["checks"]}
                    if name == "observed-place-unknown":
                        self.assertNotIn("observed_on", checks["runtime_dependencies"]["requirement_evidence"])

    def test_version_4_grades_each_side_on_its_own_scale(self):
        # Bug class: a strong grade on one side hides a weak one on the other, as one combined grade did.
        self.declaration["provenance"] = {key: dict(self.OBSERVED, observed_on="target") for key in pipeline.REQUIRED}
        plain = self.run_version_4()
        self.assertEqual((plain["weakest_requirement_grade"], plain["weakest_fact_grade"]),
                         ("observed-on-target", "ungraded"))
        self.facts["provenance"] = {"resources": {"grade": "declared", "supplier": "vendor",
                                                  "reference": "datasheet", "as_of": "2026-12-01"}}
        self.assertEqual(self.run_version_4()["weakest_fact_grade"], "ungraded")
        self.facts["provenance"] = {key: dict(self.facts["provenance"]["resources"]) for key in pipeline.GRADED}
        self.assertEqual(self.run_version_4()["weakest_fact_grade"], "declared")
        # Nothing matched that compared a fact or a requirement: nothing to grade.
        empty = pipeline.assess(self.workload, self.config, result_format=pipeline.RESULT_4)
        self.assertEqual((empty["weakest_requirement_grade"], empty["weakest_fact_grade"],
                          empty["estimate_only_matches"], empty["decision"]), (None, None, [], "unresolved"))

    def test_version_4_an_estimate_alone_does_not_establish_a_match(self):
        # Bug class: a figure a tool predicted is enough for a static match and a zero exit status (#282).
        self.declaration["provenance"] = {"resources": dict(self.ESTIMATE)}
        result = self.run_version_4()
        outcomes = {c["id"]: c["outcome"] for c in result["checks"]}
        self.assertEqual(set(outcomes.values()), {"match"})
        self.assertEqual((result["decision"], result["estimate_only_matches"]), ("unresolved", ["resources"]))
        # Version 3 keeps its rule for the same documents: the grade is reported and decides nothing.
        self.assertEqual(self.run_assessment()["decision"], "static-match")
        # Both requirements estimated: both are named, in order.
        self.declaration["provenance"]["runtime_dependencies"] = {
            k: v for k, v in self.ESTIMATE.items() if k != "measures"}
        both = self.run_version_4()
        self.assertEqual((both["decision"], both["estimate_only_matches"]),
                         ("unresolved", ["resources", "runtime_dependencies"]))
        # Any stronger or weaker statement in the estimate's place gives a static match again.
        for entry in (self.DECLARED, self.OBSERVED, dict(self.OBSERVED, observed_on="off-target")):
            self.declaration["provenance"] = {key: dict(entry) for key in pipeline.REQUIRED}
            supported = self.run_version_4()
            self.assertEqual((supported["decision"], supported["estimate_only_matches"]), ("static-match", []))
        del self.declaration["provenance"]
        self.assertEqual(self.run_version_4()["decision"], "static-match")
        # An estimate behind a check that did not match is not listed, and a mismatch still rejects.
        self.declaration["provenance"] = {"resources": dict(self.ESTIMATE)}
        available = self.facts["resources"].pop("memory_bytes")
        unknown = self.run_version_4()
        self.assertEqual((unknown["decision"], unknown["estimate_only_matches"]), ("unresolved", []))
        self.facts["resources"]["memory_bytes"] = self.declaration["resources"]["memory_bytes"] - 1
        rejected = self.run_version_4()
        self.assertEqual((rejected["decision"], rejected["estimate_only_matches"]), ("reject", []))
        self.facts["resources"]["memory_bytes"] = available
        self.facts["platform"] = "linux/amd64"
        mixed = self.run_version_4()
        self.assertEqual((mixed["decision"], mixed["estimate_only_matches"]), ("reject", ["resources"]))

    def test_result_format_is_chosen_by_name_and_version_3_is_the_default(self):
        # Bug class: a caller that asks for nothing starts to receive the new format, or a typo picks one silently.
        default = self.run_assessment()
        self.assertEqual(default["format"], pipeline.RESULT)
        self.assertEqual(pipeline.RESULT, "egrit-preflight.pipeline-assessment/3")
        d, f = raw(self.declaration), raw(self.facts)
        for bad in ("egrit-preflight.pipeline-assessment/2", "4", None, "egrit-preflight.pipeline-assessment/5"):
            with self.subTest(result_format=bad), self.assertRaisesRegex(ValueError, "unsupported result format"):
                pipeline.assess(self.workload, self.config, d, f, result_format=bad)
        self.assertEqual(self.run_version_4(), self.run_version_4())
        self.assertEqual(list(self.run_version_4())[-5:], ["checks", "weakest_requirement_grade", "weakest_fact_grade",
                                                           "estimate_only_matches", "decision"])

    def test_requirement_provenance_is_validated(self):
        # Bug class: an estimate with no named, versioned tool, or a grade's fields on the wrong grade, is accepted.
        declared = {"grade": "declared", "supplier": "isv", "reference": "release notes", "as_of": "2026-12-01"}
        observed = dict(declared, grade="observed")
        estimate = self.ESTIMATE
        good = [
            {"resources": declared}, {"resources": estimate}, {"resources": observed},
            {"resources": dict(observed, observed_on="target", instrument="tegrastats RAM",
                               tool={"name": "tegrastats", "version": "36.4.3"})},
            {"runtime_dependencies": {k: v for k, v in estimate.items() if k != "measures"}},
        ]
        for provenance in good:
            with self.subTest(good=provenance):
                self.declaration["provenance"] = provenance
                self.run_assessment()
        without = lambda key: {k: v for k, v in estimate.items() if k != key}  # noqa: E731
        bad = [
            ({"resources": without("tool")}, "names its tool"),
            ({"resources": dict(estimate, tool={"name": "example-estimator"})}, "provenance tool"),
            ({"resources": dict(estimate, tool={"name": "example-estimator", "version": ""})}, "provenance tool"),
            ({"resources": dict(estimate, tool={"name": "a b", "version": "1"})}, "provenance tool"),
            ({"resources": dict(estimate, tool="example-estimator 1.2.3")}, "provenance tool"),
            ({"resources": without("measures")}, "what it measures"),
            ({"resources": dict(estimate, measures="peak")}, "provenance measure"),
            ({"runtime_dependencies": estimate}, "what it measures"),
            ({"resources": dict(estimate, observed_on="target")}, "not allowed for this grade"),
            ({"resources": dict(declared, tool=estimate["tool"])}, "not allowed for this grade"),
            ({"resources": dict(observed, measures="typical")}, "not allowed for this grade"),
            ({"resources": dict(observed, observed_on="nearby")}, "observation place"),
            ({"resources": dict(observed, instrument="line\nbreak")}, "provenance instrument"),
            ({"resources": dict(observed, instrument="x" * 129)}, "provenance instrument"),
            ({"resources": dict(declared, grade="verified")}, "grade or supplier"),
            ({"resources": dict(declared, supplier="Jane Smith")}, "grade or supplier"),
            ({"platform": declared}, "unknown fact"),
            ({}, "non-empty provenance"),
        ]
        for provenance, message in bad:
            with self.subTest(provenance=provenance):
                self.declaration["provenance"] = provenance
                with self.assertRaisesRegex(ValueError, message):
                    self.run_assessment()
        # Nothing to grade where nothing is required.
        self.declaration["runtime_dependencies"] = {}
        self.declaration["provenance"] = {"runtime_dependencies": declared}
        with self.assertRaisesRegex(ValueError, "empty requirement"):
            self.run_assessment()
        # The facts side keeps its two grades: a target's fact is not an estimate here.
        del self.declaration["provenance"]
        self.facts["provenance"] = {"resources": estimate}
        with self.assertRaisesRegex(ValueError, "provenance fields"):
            self.run_assessment()
        self.facts["provenance"] = {"resources": dict(declared, grade="estimated")}
        with self.assertRaisesRegex(ValueError, "grade or supplier"):
            self.run_assessment()

    def test_documents_valid_under_0_7_0_decide_as_before(self):
        # Bug class: adding requirement provenance changes an outcome or decision for a document that has none.
        expected = ["match"] * 11
        self.assertEqual([c["outcome"] for c in self.run_assessment()["checks"]], expected)
        self.declaration["provenance"] = {"resources": dict(self.ESTIMATE)}
        with_estimate = self.run_assessment()
        self.assertEqual([c["outcome"] for c in with_estimate["checks"]], expected)
        self.assertEqual(with_estimate["decision"], "static-match")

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
