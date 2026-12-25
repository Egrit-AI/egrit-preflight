"""The published pipeline schemas and the code agree on which documents are valid (#157, review follow-up 6).

The code is authoritative. The only accepted divergences are KNOWN_STRICTER: JSON Schema 2020-12 counts 1.0 as an
integer, the code refuses it; a schema date pattern accepts 2026-02-30, the code refuses a date that does not exist;
and the schema cannot refuse provenance for a fact that is null or a requirement that is empty, the code does. Any other disagreement fails. Needs the real `jsonschema` package; the CI verifier job
installs it and fails if this module is skipped.
"""
import copy
import hashlib
import json
import unittest
from pathlib import Path

from egrit_preflight import pipeline
from tests import test_pipeline

try:
    from jsonschema import Draft202012Validator
except ImportError:  # pragma: no cover - exercised where jsonschema is absent
    Draft202012Validator = None

ROOT = Path(__file__).resolve().parents[1]
D = "sha256:" + "a" * 64

DECLARATION = {
    "format": pipeline.FORMAT, "workload_digest": D, "config_digest": D, "manifest_digest": D,
    "platform": "linux/arm64",
    "inputs": {"image": {"dtype": "float32", "shape": [1, 3, 64, 64], "layout": "NCHW"}},
    "preprocessing": [D], "postprocessing": [],
    "runtime_dependencies": {"onnxruntime": "1.31.0"}, "resources": {"memory_bytes": 100},
}
FACTS = dict(copy.deepcopy(DECLARATION), format=pipeline.FACTS, target_id="synthetic-orin")


def _set(doc, path, value):
    doc = copy.deepcopy(doc)
    *parents, last = path
    target = doc
    for key in parents:
        target = target[key]
    if value is _DELETE:
        del target[last]
    else:
        target[last] = value
    return doc


_DELETE = object()
MUTATIONS = [
    ("valid", (), None),
    ("missing field", ("resources",), _DELETE),
    ("extra field", ("extra",), 1),
    ("wrong format", ("format",), "egrit-preflight.pipeline/2"),
    ("bad digest", ("workload_digest",), "sha256:ABC"),
    ("no container image yet", ("manifest_digest",), None),
    ("manifest not a digest", ("manifest_digest",), "none"),
    ("workload digest null", ("workload_digest",), None),
    ("bad platform", ("platform",), "Linux/ARM64"),
    ("trailing LF digest", ("workload_digest",), D + "\n"),
    ("trailing LF stage digest", ("preprocessing",), [D + "\n"]),
    ("trailing LF platform", ("platform",), "linux/arm64\n"),
    ("trailing LF dtype", ("inputs", "image", "dtype"), "float32\n"),
    ("trailing LF input name", ("inputs", "image\n"), {"dtype": "float32", "shape": [1], "layout": "N"}),
    ("trailing LF dependency version", ("runtime_dependencies", "onnxruntime"), "1.31.0\n"),
    ("platform with variant", ("platform",), "linux/arm64/v8"),
    ("no inputs", ("inputs",), {}),
    ("bad input name", ("inputs", "bad name!"), {"dtype": "float32", "shape": [1], "layout": "N"}),
    ("zero dimension", ("inputs", "image", "shape"), [0, 3]),
    ("nine dimensions", ("inputs", "image", "shape"), [1] * 9),
    ("boolean dimension", ("inputs", "image", "shape"), [True, 3]),
    ("float dimension", ("inputs", "image", "shape"), [1.0, 3, 64, 64]),
    ("string dimension", ("inputs", "image", "shape"), ["1"]),
    ("tensor extra key", ("inputs", "image", "extra"), 1),
    ("stage not a digest", ("preprocessing",), ["resize"]),
    ("dependency bad version", ("runtime_dependencies", "x"), "1 0"),
    ("negative resource", ("resources", "memory_bytes"), -1),
    ("float resource", ("resources", "memory_bytes"), 100.0),
    ("huge resource", ("resources", "memory_bytes"), 2 ** 53),
    ("null section", ("runtime_dependencies",), None),
]
ENTRY = {"grade": "declared", "supplier": "vendor", "reference": "vendor answer", "as_of": "2026-12-20"}
# Facts documents only: where each fact came from (#157).
FACTS_MUTATIONS = [
    ("provenance", ("provenance",), {"inputs": ENTRY, "resources": dict(ENTRY, grade="observed", sha256=D)}),
    ("provenance null digest", ("provenance",), {"inputs": dict(ENTRY, sha256=None)}),
    ("provenance empty", ("provenance",), {}),
    ("provenance unknown fact", ("provenance",), {"target": ENTRY}),
    ("provenance bad grade", ("provenance",), {"inputs": dict(ENTRY, grade="verified")}),
    ("provenance named person", ("provenance",), {"inputs": dict(ENTRY, supplier="Jane Smith")}),
    ("provenance empty reference", ("provenance",), {"inputs": dict(ENTRY, reference="")}),
    ("provenance control character", ("provenance",), {"inputs": dict(ENTRY, reference="a\nb")}),
    ("provenance long reference", ("provenance",), {"inputs": dict(ENTRY, reference="x" * 257)}),
    ("provenance bad digest", ("provenance",), {"inputs": dict(ENTRY, sha256="sha256:ABC")}),
    ("provenance bad date form", ("provenance",), {"inputs": dict(ENTRY, as_of="20 December")}),
    ("provenance missing field", ("provenance",), {"inputs": {k: ENTRY[k] for k in ("grade", "supplier", "as_of")}}),
    ("provenance extra field", ("provenance",), {"inputs": dict(ENTRY, extra=1)}),
    ("provenance impossible date", ("provenance",), {"inputs": dict(ENTRY, as_of="2026-02-30")}),
]
ESTIMATE = dict(ENTRY, grade="estimated", supplier="tool", tool={"name": "example-estimator", "version": "1.2.3"},
                measures="worst-case")
OBSERVED = dict(ENTRY, grade="observed")
# Declarations only: how each figure the application needs is known (#267).
DECLARATION_MUTATIONS = [
    ("requirement declared", ("provenance",), {"resources": ENTRY, "runtime_dependencies": dict(ENTRY, sha256=D)}),
    ("requirement estimated", ("provenance",), {"resources": ESTIMATE}),
    ("requirement observed", ("provenance",), {"resources": dict(
        OBSERVED, observed_on="target", instrument="tegrastats RAM", tool={"name": "tegrastats", "version": "36.4.3"})}),
    ("requirement observed off target", ("provenance",), {"runtime_dependencies": dict(OBSERVED, observed_on="off-target")}),
    ("dependency estimated", ("provenance",),
     {"runtime_dependencies": {k: v for k, v in ESTIMATE.items() if k != "measures"}}),
    ("requirement empty", ("provenance",), {}),
    ("requirement names an interface fact", ("provenance",), {"inputs": ENTRY}),
    ("requirement bad grade", ("provenance",), {"resources": dict(ENTRY, grade="verified")}),
    ("requirement named person", ("provenance",), {"resources": dict(ENTRY, supplier="Jane Smith")}),
    ("requirement missing field", ("provenance",), {"resources": {k: ENTRY[k] for k in ("grade", "supplier", "as_of")}}),
    ("requirement extra field", ("provenance",), {"resources": dict(ENTRY, extra=1)}),
    ("requirement long reference", ("provenance",), {"resources": dict(ENTRY, reference="x" * 257)}),
    ("requirement bad digest", ("provenance",), {"resources": dict(ENTRY, sha256="sha256:ABC")}),
    ("estimate without tool", ("provenance",), {"resources": {k: v for k, v in ESTIMATE.items() if k != "tool"}}),
    ("estimate without tool version", ("provenance",), {"resources": dict(ESTIMATE, tool={"name": "x"})}),
    ("estimate with empty tool version", ("provenance",), {"resources": dict(ESTIMATE, tool={"name": "x", "version": ""})}),
    ("estimate tool extra key", ("provenance",),
     {"resources": dict(ESTIMATE, tool={"name": "x", "version": "1", "vendor": "y"})}),
    ("estimate tool as text", ("provenance",), {"resources": dict(ESTIMATE, tool="x 1")}),
    ("estimate trailing LF tool version", ("provenance",), {"resources": dict(ESTIMATE, tool={"name": "x", "version": "1\n"})}),
    ("estimated resource without measure", ("provenance",),
     {"resources": {k: v for k, v in ESTIMATE.items() if k != "measures"}}),
    ("estimate bad measure", ("provenance",), {"resources": dict(ESTIMATE, measures="peak")}),
    ("dependency with a measure", ("provenance",), {"runtime_dependencies": ESTIMATE}),
    ("estimate with observation place", ("provenance",), {"resources": dict(ESTIMATE, observed_on="target")}),
    ("estimate with instrument", ("provenance",), {"resources": dict(ESTIMATE, instrument="x")}),
    ("declared with tool", ("provenance",), {"resources": dict(ENTRY, tool=ESTIMATE["tool"])}),
    ("declared with measure", ("provenance",), {"resources": dict(ENTRY, measures="typical")}),
    ("declared with observation place", ("provenance",), {"resources": dict(ENTRY, observed_on="target")}),
    ("observed with measure", ("provenance",), {"resources": dict(OBSERVED, measures="typical")}),
    ("observed bad place", ("provenance",), {"resources": dict(OBSERVED, observed_on="nearby")}),
    ("observed instrument control character", ("provenance",), {"resources": dict(OBSERVED, instrument="a\nb")}),
    ("observed long instrument", ("provenance",), {"resources": dict(OBSERVED, instrument="x" * 129)}),
    ("observed empty instrument", ("provenance",), {"resources": dict(OBSERVED, instrument="")}),
    ("requirement impossible date", ("provenance",), {"resources": dict(ENTRY, as_of="2026-02-30")}),
]
# The facts side keeps observed and declared only: no estimate, and none of an estimate's or observation's fields.
FACTS_MUTATIONS += [
    ("facts provenance estimated", ("provenance",), {"resources": ESTIMATE}),
    ("facts provenance estimated grade only", ("provenance",), {"resources": dict(ENTRY, grade="estimated")}),
    ("facts provenance observation place", ("provenance",), {"resources": dict(OBSERVED, observed_on="target")}),
]
# Names whose documents the schema accepts and the code refuses, by design.
KNOWN_STRICTER = {"float dimension", "float resource", "provenance impossible date", "requirement impossible date"}


@unittest.skipIf(Draft202012Validator is None, "needs the jsonschema package (installed in the CI verifier job)")
class PipelineSchemaParity(unittest.TestCase):
    def test_schema_and_code_agree(self):
        for base, filename, format in ((DECLARATION, "pipeline.schema.json", pipeline.FORMAT),
                                       (FACTS, "pipeline-facts.schema.json", pipeline.FACTS)):
            schema = json.loads((ROOT / "schema" / filename).read_text(encoding="utf-8"))
            validator = Draft202012Validator(schema)
            for name, path, value in MUTATIONS + (FACTS_MUTATIONS if base is FACTS else DECLARATION_MUTATIONS):
                doc = base if name == "valid" else _set(base, path, value)
                with self.subTest(schema=filename, case=name):
                    schema_ok = validator.is_valid(doc)
                    try:
                        pipeline._document(json.dumps(doc).encode(), format)
                        code_ok = True
                    except ValueError:
                        code_ok = False
                    if name in KNOWN_STRICTER:
                        self.assertEqual((schema_ok, code_ok), (True, False))
                    else:
                        self.assertEqual(schema_ok, code_ok)


    def test_provenance_for_a_null_fact_is_the_only_other_divergence(self):
        # The schema cannot tie a provenance key to its fact being non-null; the code refuses it.
        doc = _set(_set(FACTS, ("runtime_dependencies",), None), ("provenance",), {"runtime_dependencies": ENTRY})
        validator = Draft202012Validator(json.loads((ROOT / "schema" / "pipeline-facts.schema.json").read_text()))
        self.assertTrue(validator.is_valid(doc))
        with self.assertRaisesRegex(ValueError, "null fact"):
            pipeline._document(json.dumps(doc).encode(), pipeline.FACTS)
        # The same on the application's side (#267): provenance for a requirement that lists nothing.
        doc = _set(_set(DECLARATION, ("runtime_dependencies",), {}), ("provenance",), {"runtime_dependencies": ENTRY})
        validator = Draft202012Validator(json.loads((ROOT / "schema" / "pipeline.schema.json").read_text()))
        self.assertTrue(validator.is_valid(doc))
        with self.assertRaisesRegex(ValueError, "empty requirement"):
            pipeline._document(json.dumps(doc).encode(), pipeline.FORMAT)

    def test_result_schema_carries_the_requirement_grade_and_nothing_stronger(self):
        # Bug class: the result schema lets an estimate pass as another grade, or drops its tool.
        validator = Draft202012Validator(json.loads(
            (ROOT / "schema" / "pipeline-assessment-3.schema.json").read_text(encoding="utf-8")))
        fixture = test_pipeline.PipelineTest()
        fixture.setUp()
        fixture.declaration["provenance"] = {
            "resources": ESTIMATE,
            "runtime_dependencies": dict(OBSERVED, observed_on="off-target", instrument="package list")}
        result = fixture.run_assessment()
        self.assertTrue(validator.is_valid(result))
        self.assertEqual(result["weakest_match_grade"], "ungraded")

        def forged(check_id, change):
            doc = copy.deepcopy(result)
            check = next(c for c in doc["checks"] if c["id"] == check_id)
            change(check)
            return doc

        estimate = next(c for c in result["checks"] if c["id"] == "resources")["requirement_evidence"]
        controls = [
            ("estimate without its tool", forged("resources", lambda c: c["requirement_evidence"].pop("tool"))),
            ("estimate without tool version",
             forged("resources", lambda c: c["requirement_evidence"]["tool"].pop("version"))),
            ("estimate relabelled observed with its measure kept",
             forged("resources", lambda c: c["requirement_evidence"].update(grade="observed"))),
            ("declared with a tool", forged("resources", lambda c: c["requirement_evidence"].update(
                grade="declared", measures=None) or c["requirement_evidence"].pop("measures"))),
            ("estimate with an observation place",
             forged("resources", lambda c: c["requirement_evidence"].update(observed_on="target"))),
            ("unknown grade", forged("resources", lambda c: c["requirement_evidence"].update(grade="verified"))),
            ("requirement grade on an interface check",
             forged("inputs", lambda c: c.update(requirement_evidence=estimate))),
            ("estimate as the facts-side evidence", forged("resources", lambda c: c.update(evidence=estimate))),
            ("estimated grade on the facts side",
             forged("resources", lambda c: c.update(evidence={"grade": "estimated", "supplier": "tool",
                                                              "as_of": "2026-12-23"}))),
            ("unknown weakest grade", dict(result, weakest_match_grade="verified")),
        ]
        for label, doc in controls:
            with self.subTest(case=label):
                self.assertFalse(validator.is_valid(doc))
        self.assertTrue(validator.is_valid(dict(result, weakest_match_grade="estimated")))
        # The version 2 schema stays for 0.7.0 results and refuses a version 3 result.
        old = Draft202012Validator(json.loads(
            (ROOT / "schema" / "pipeline-assessment-2.schema.json").read_text(encoding="utf-8")))
        self.assertFalse(old.is_valid(result))

    def test_released_result_schemas_keep_their_bytes(self):
        # Bug class: a released result schema is edited in place, so old results are judged by new rules (#282).
        released = {
            "pipeline-assessment.schema.json": "93b51672e9f86f70e14e5125272669e0c399263a017076e528ab53d835dd04be",
            "pipeline-assessment-2.schema.json": "62cf622b49bd56e96902f3da7ad92323711e2d78082017233575ea12aff3e787",
            "pipeline-assessment-3.schema.json": "9d16f9fc752266663c25052818b47183d249da5903ce351d10c7b6d8be8908ed",
        }
        for name, expected in released.items():
            with self.subTest(schema=name):
                text = (ROOT / "schema" / name).read_bytes().replace(b"\r\n", b"\n")
                self.assertEqual(hashlib.sha256(text).hexdigest(), expected)

    def test_version_3_schema_takes_an_observation_with_or_without_a_place(self):
        # Bug class: the version 3 schema starts to require, default or rank the observation place (#282).
        validator = Draft202012Validator(json.loads(
            (ROOT / "schema" / "pipeline-assessment-3.schema.json").read_text(encoding="utf-8")))
        for place in (None, "off-target", "target"):
            with self.subTest(place=place):
                fixture = test_pipeline.PipelineTest()
                fixture.setUp()
                entry = dict(OBSERVED) if place is None else dict(OBSERVED, observed_on=place)
                fixture.declaration["provenance"] = {key: dict(entry) for key in pipeline.REQUIRED}
                result = fixture.run_assessment()
                self.assertTrue(validator.is_valid(result))
                # A place the declaration did not give cannot be added afterwards as a ranked grade.
                self.assertFalse(validator.is_valid(dict(result, weakest_match_grade="observed-on-target")))
        self.assertFalse(validator.is_valid(dict(result, format="egrit-preflight.pipeline-assessment/4")))

    def test_version_4_schema_accepts_what_the_producer_writes(self):
        # Bug class: the version 4 schema and the producer disagree, so a real result is refused by its own schema.
        validator = Draft202012Validator(json.loads(
            (ROOT / "schema" / "pipeline-assessment-4.schema.json").read_text(encoding="utf-8")))
        old = Draft202012Validator(json.loads(
            (ROOT / "schema" / "pipeline-assessment-3.schema.json").read_text(encoding="utf-8")))
        variants = [None, ENTRY, ESTIMATE, OBSERVED, dict(OBSERVED, observed_on="off-target"),
                    dict(OBSERVED, observed_on="target", instrument="tegrastats RAM")]
        seen = set()
        for first in variants:
            for second in variants:
                fixture = test_pipeline.PipelineTest()
                fixture.setUp()
                given = {key: {k: v for k, v in entry.items() if key == "resources" or k != "measures"}
                         for key, entry in (("resources", first), ("runtime_dependencies", second)) if entry}
                if given:
                    fixture.declaration["provenance"] = given
                for change in (lambda f: None, lambda f: f.facts["resources"].pop("memory_bytes"),
                               lambda f: f.facts.update(platform="linux/amd64")):
                    change(fixture)
                    result = fixture.run_version_4()
                    with self.subTest(first=first and first["grade"], second=second and second["grade"],
                                      decision=result["decision"]):
                        self.assertTrue(validator.is_valid(result), list(validator.iter_errors(result))[:1])
                        # Neither format's schema takes the other's result.
                        self.assertFalse(old.is_valid(result))
                        self.assertFalse(validator.is_valid(fixture.run_assessment()))
                    seen.add((result["decision"], result["weakest_requirement_grade"]))
        self.assertEqual({d for d, _ in seen}, {"static-match", "unresolved", "reject"})
        self.assertEqual({g for _, g in seen}, set(pipeline.REQUIREMENT_ORDER))
        empty = pipeline.assess(D, D, result_format=pipeline.RESULT_4)
        self.assertTrue(validator.is_valid(empty))
        for field, word in (("weakest_requirement_grade", "ungraded"), ("weakest_fact_grade", "ungraded")):
            self.assertFalse(validator.is_valid(dict(empty, **{field: word})))
        self.assertIsNone(empty["weakest_requirement_grade"])

    def test_version_4_schema_refuses_a_match_that_rests_on_an_estimate(self):
        # Bug class: a result is edited so that an estimate gives a static match, or a place becomes a stronger grade.
        validator = Draft202012Validator(json.loads(
            (ROOT / "schema" / "pipeline-assessment-4.schema.json").read_text(encoding="utf-8")))
        fixture = test_pipeline.PipelineTest()
        fixture.setUp()
        fixture.declaration["provenance"] = {"resources": ESTIMATE,
                                             "runtime_dependencies": dict(OBSERVED, observed_on="off-target")}
        result = fixture.run_version_4()
        self.assertTrue(validator.is_valid(result))
        self.assertEqual((result["decision"], result["estimate_only_matches"]), ("unresolved", ["resources"]))
        fixture.declaration["provenance"]["resources"] = ENTRY
        supported = fixture.run_version_4()
        self.assertEqual((supported["decision"], supported["estimate_only_matches"]), ("static-match", []))

        fixture.declaration["provenance"] = {key: dict(OBSERVED, observed_on="off-target") for key in pipeline.REQUIRED}
        off_target = fixture.run_version_4()
        self.assertEqual(off_target["weakest_requirement_grade"], "observed-off-target")
        self.assertTrue(validator.is_valid(off_target))

        def forged(doc, check_id, change):
            doc = copy.deepcopy(doc)
            change(next(c for c in doc["checks"] if c["id"] == check_id))
            return doc

        estimate = next(c for c in result["checks"] if c["id"] == "resources")["requirement_evidence"]
        controls = [
            ("static match over an estimate", dict(result, decision="static-match")),
            ("static match with the estimate unlisted", dict(result, decision="static-match", estimate_only_matches=[])),
            ("estimate unlisted", dict(result, estimate_only_matches=[])),
            ("wrong check listed", dict(result, estimate_only_matches=["runtime_dependencies"])),
            ("extra check listed", dict(result, estimate_only_matches=["resources", "runtime_dependencies"])),
            ("a check that has no requirement listed", dict(result, estimate_only_matches=["resources", "inputs"])),
            ("listed twice", dict(result, estimate_only_matches=["resources", "resources"])),
            ("list missing", {k: v for k, v in result.items() if k != "estimate_only_matches"}),
            ("reject without a mismatch", dict(result, decision="reject")),
            ("estimate listed where none matched", dict(supported, estimate_only_matches=["resources"])),
            ("unresolved with everything supported", dict(supported, decision="unresolved")),
            ("estimate slipped under a static match",
             forged(supported, "resources", lambda c: c.update(requirement_evidence=estimate))),
            ("version 3 combined grade kept", dict(result, weakest_match_grade="estimated")),
            # A summary is bound to the checks: each of these is a listed word, and still refused.
            ("requirement summary stronger than the checks", dict(result, weakest_requirement_grade="observed-off-target")),
            ("requirement summary weaker than the checks", dict(result, weakest_requirement_grade="declared")),
            ("requirement summary emptied", dict(result, weakest_requirement_grade=None)),
            ("fact summary stronger than the checks", dict(result, weakest_fact_grade="observed")),
            ("fact summary emptied", dict(result, weakest_fact_grade=None)),
            ("place dropped in a check without the summary",
             forged(off_target, "runtime_dependencies", lambda c: c["requirement_evidence"].pop("observed_on"))),
            ("summary raised to on-target over an off-target check",
             dict(off_target, weakest_requirement_grade="observed-on-target")),
            ("version 3 grade word", dict(result, weakest_requirement_grade="observed")),
            ("unknown requirement grade", dict(result, weakest_requirement_grade="observed-on-device")),
            ("place on the facts scale", dict(result, weakest_fact_grade="observed-on-target")),
            ("estimate on the facts scale", dict(result, weakest_fact_grade="estimated")),
            ("estimated grade on the facts side",
             forged(result, "resources", lambda c: c.update(evidence={"grade": "estimated", "supplier": "tool",
                                                                      "as_of": "2026-12-23"}))),
            ("place on the facts side",
             forged(result, "resources", lambda c: c.update(evidence={"grade": "observed", "supplier": "tool",
                                                                      "as_of": "2026-12-23", "observed_on": "target"}))),
            ("unknown place", forged(result, "runtime_dependencies",
                                     lambda c: c["requirement_evidence"].update(observed_on="nearby"))),
            ("hardware verified by a claimed place", dict(result, hardware_verified=True)),
            ("version 3 format name", dict(result, format="egrit-preflight.pipeline-assessment/3")),
        ]
        for label, doc in controls:
            with self.subTest(case=label):
                self.assertFalse(validator.is_valid(doc))

    def test_result_schema_requires_exact_end_of_identity_tokens(self):
        schema = json.loads((ROOT / "schema" / "pipeline-assessment-3.schema.json").read_text(encoding="utf-8"))
        validator = Draft202012Validator(schema)
        result = pipeline.assess(D, D, expected_manifest=D,
                                 expected_platform="linux/arm64", expected_target="synthetic-orin")
        self.assertTrue(validator.is_valid(result))
        for key in ("workload_digest", "expected_manifest_digest", "expected_platform", "expected_target_id"):
            with self.subTest(field=key):
                doc = dict(result, **{key: result[key] + "\n"})
                self.assertFalse(validator.is_valid(doc))


    def test_result_schema_accepts_producer_decisions(self):
        validator = Draft202012Validator(json.loads(
            (ROOT / "schema" / "pipeline-assessment-3.schema.json").read_text(encoding="utf-8")))
        fixture = test_pipeline.PipelineTest()
        fixture.setUp()
        match = fixture.run_assessment()
        missing = pipeline.assess(fixture.workload, fixture.config)
        fixture.facts["resources"]["memory_bytes"] = 0
        reject = fixture.run_assessment()
        fixture.facts["runtime_dependencies"] = {}
        mixed = fixture.run_assessment()
        self.assertIn("unknown", {c["outcome"] for c in mixed["checks"]})
        for doc, decision in ((match, "static-match"), (missing, "unresolved"), (reject, "reject"), (mixed, "reject")):
            with self.subTest(decision=decision):
                self.assertEqual(doc["decision"], decision)
                self.assertTrue(validator.is_valid(doc))
                # Ordering is an output convention, not a new condition on the portable schema.
                self.assertTrue(validator.is_valid(dict(doc, checks=list(reversed(doc["checks"])))))

    def test_result_schema_refuses_impossible_check_sets_and_decisions(self):
        validator = Draft202012Validator(json.loads(
            (ROOT / "schema" / "pipeline-assessment-3.schema.json").read_text(encoding="utf-8")))
        fixture = test_pipeline.PipelineTest()
        fixture.setUp()
        match = fixture.run_assessment()
        missing = pipeline.assess(fixture.workload, fixture.config)
        fixture.facts["resources"]["memory_bytes"] = 0
        reject = fixture.run_assessment()
        for doc in (match, missing, reject):
            for decision in {"static-match", "unresolved", "reject"} - {doc["decision"]}:
                with self.subTest(actual=doc["decision"], forged=decision):
                    self.assertFalse(validator.is_valid(dict(doc, decision=decision)))
        checks = match["checks"]
        for name, rows in (
            ("empty", []), ("missing", checks[:-1]), ("duplicate", checks[:-1] + checks[:1]),
            ("unexpected", checks[:-1] + [dict(checks[-1], id="unrecognised")]),
            ("extra", checks + checks[:1]),
        ):
            with self.subTest(check_set=name):
                self.assertFalse(validator.is_valid(dict(match, checks=rows)))
        for key in ("declaration_digest", "facts_digest", "expected_declaration_digest",
                    "expected_facts_digest", "expected_manifest_digest", "expected_platform",
                    "expected_target_id", "target_id"):
            with self.subTest(null_match_binding=key):
                self.assertFalse(validator.is_valid(dict(match, **{key: None})))


    def test_binding_check_rows_agree_with_presence_and_prerequisites(self):
        validator = Draft202012Validator(json.loads(
            (ROOT / "schema" / "pipeline-assessment-3.schema.json").read_text(encoding="utf-8")))
        fixture = test_pipeline.PipelineTest()
        fixture.setUp()
        match = fixture.run_assessment()
        missing = pipeline.assess(fixture.workload, fixture.config)
        # Both unpinned and one-sided facts-pinned results are legitimate producer outputs.
        d = test_pipeline.raw(fixture.declaration)
        f = test_pipeline.raw(fixture.facts)
        facts_only = pipeline.assess(fixture.workload, fixture.config, facts=f,
                                     facts_pin=pipeline.digest(f), expected_target=fixture.facts["target_id"])
        unpinned = pipeline.assess(fixture.workload, fixture.config, d, f)
        self.assertIsNotNone(facts_only["target_id"])
        for result in (match, missing, facts_only, unpinned):
            self.assertTrue(validator.is_valid(result))

        def change(doc, check_id, outcome, decision):
            result = copy.deepcopy(doc)
            next(c for c in result["checks"] if c["id"] == check_id)["outcome"] = outcome
            result["decision"] = decision
            return result

        controls = [
            ("unbound declaration claims match", change(missing, "declaration", "match", "unresolved")),
            ("unbound facts claims match", change(missing, "facts", "match", "unresolved")),
            ("declaration mismatch is refusal not assessment", change(match, "declaration", "mismatch", "reject")),
            ("facts mismatch is refusal not assessment", change(match, "facts", "mismatch", "reject")),
            ("downstream mismatch before documents match", change(missing, "inputs", "mismatch", "reject")),
            ("downstream match before documents match", change(facts_only, "resources", "match", "unresolved")),
            ("target attributed without a facts pin", dict(missing, target_id="synthetic-orin")),
            ("target attribution conflicts with mismatch", change(match, "target_id", "mismatch", "reject")),
        ]
        # Preserve document comparison but remove individual expectations. The corresponding check
        # must be UNKNOWN; make another row unknown so the original decision-only rule does not catch it.
        unresolved = change(match, "resources", "unknown", "unresolved")
        for name, field in (("manifest_digest", "expected_manifest_digest"),
                            ("platform", "expected_platform"), ("target_id", "expected_target_id")):
            controls.append((name + " match without expectation", dict(unresolved, **{field: None})))
        for label, doc in controls:
            with self.subTest(case=label):
                self.assertFalse(validator.is_valid(doc))


if __name__ == "__main__":
    unittest.main()
