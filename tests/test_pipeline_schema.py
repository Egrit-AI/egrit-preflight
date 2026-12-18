"""The published pipeline schemas and the code agree on which documents are valid (#157, review follow-up 6).

The code is authoritative. The only accepted divergence is KNOWN_STRICTER: JSON Schema 2020-12 counts 1.0 as an
integer, the code refuses it. Any other disagreement fails. Needs the real `jsonschema` package; the CI verifier job
installs it and fails if this module is skipped.
"""
import copy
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
# Names whose documents the schema accepts and the code refuses, by design.
KNOWN_STRICTER = {"float dimension", "float resource"}


@unittest.skipIf(Draft202012Validator is None, "needs the jsonschema package (installed in the CI verifier job)")
class PipelineSchemaParity(unittest.TestCase):
    def test_schema_and_code_agree(self):
        for base, filename, format in ((DECLARATION, "pipeline.schema.json", pipeline.FORMAT),
                                       (FACTS, "pipeline-facts.schema.json", pipeline.FACTS)):
            schema = json.loads((ROOT / "schema" / filename).read_text(encoding="utf-8"))
            validator = Draft202012Validator(schema)
            for name, path, value in MUTATIONS:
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


    def test_result_schema_requires_exact_end_of_identity_tokens(self):
        schema = json.loads((ROOT / "schema" / "pipeline-assessment.schema.json").read_text(encoding="utf-8"))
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
            (ROOT / "schema" / "pipeline-assessment.schema.json").read_text(encoding="utf-8")))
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
            (ROOT / "schema" / "pipeline-assessment.schema.json").read_text(encoding="utf-8")))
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


if __name__ == "__main__":
    unittest.main()
