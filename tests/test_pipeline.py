import json
import unittest
from egrit_preflight import pipeline


def raw(doc):
    return json.dumps(doc, sort_keys=True).encode()


class PipelineTest(unittest.TestCase):
    def setUp(self):
        self.workload = b"workload"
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

    def test_missing(self):
        self.assertEqual(pipeline.assess(self.workload, self.config)["decision"], "unresolved")
        self.facts["runtime_dependencies"] = {}
        self.assertEqual(self.run_assessment()["decision"], "unresolved")

    def test_mismatches(self):
        for field, value in (("platform", "linux/amd64"), ("preprocessing", []),
                             ("resources", {"memory_bytes": 99}),
                             ("runtime_dependencies", {"tensorrt": "9.0"}),
                             ("config_digest", pipeline.digest(b"wrong"))):
            with self.subTest(field=field):
                old = self.facts[field]
                self.facts[field] = value
                self.assertEqual(self.run_assessment()["decision"], "reject")
                self.facts[field] = old

    def test_bad_pin(self):
        d = raw(self.declaration)
        self.assertEqual(pipeline.assess(self.workload, self.config, d,
                         declaration_pin=pipeline.digest(b"wrong"))["decision"], "reject")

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
        result = pipeline.assess(
            self.workload,
            self.config,
            declaration,
            facts,
            declaration_pin=pipeline.digest(declaration),
            facts_pin=pipeline.digest(b"other facts"),
        )
        self.assertEqual(result["decision"], "reject")
        self.assertIsNone(result["target_id"])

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
