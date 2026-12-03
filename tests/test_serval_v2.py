"""Offline target assessment, version 2 (#71). Static declarations only; nothing here runs a package."""
import copy
import io
import json
from pathlib import Path
import unittest

from egrit_preflight import assessment, assessment_v2, cli
from egrit_preflight.assessment_v2 import assess, load_reference, read_assessment
from tests.jsonschema_lite import validate
from tests.make_serval_fixtures import ARM64, ATTESTATION, CASES, DECLARED, EMULATED, INDEX, workload

ROOT = Path(__file__).resolve().parents[1]
V2 = ROOT / "tests" / "fixtures" / "serval-v2"
V1 = ROOT / "tests" / "fixtures" / "serval"
SCHEMA = json.loads((ROOT / "schema" / "target-assessment-2.schema.json").read_text())
WORKLOAD_SCHEMA = json.loads((ROOT / "schema" / "target-workload-2.schema.json").read_text())


def decision(**changes):
    return assess(workload(**changes))["decision"]


def outcome(check, **changes):
    return {c["id"]: c for c in assess(workload(**changes))["checks"]}[check]


class Fixtures(unittest.TestCase):
    def test_fixtures_reproduce_and_match_the_schema(self):
        for name, (load, expected) in CASES.items():
            doc = json.loads((V2 / f"{name}.assessment.json").read_text())
            self.assertEqual(json.loads((V2 / f"{name}.workload.json").read_text()), load, name)
            self.assertEqual(read_assessment(doc), assess(load), name)
            self.assertEqual(doc["decision"], expected, name)
            self.assertIs(doc["hardware_verified"], False, name)
            self.assertEqual(validate(doc, SCHEMA), [], name)
            self.assertEqual(validate(load, WORKLOAD_SCHEMA), [], name)

    def test_version_1_fixtures_are_unchanged(self):
        # Egrit-demo vendors version 1; its documents must still read and reproduce exactly.
        for file in V1.glob("*.assessment.json"):
            doc = json.loads(file.read_text())
            self.assertEqual(doc["format"], "egrit-preflight.target-assessment/1")
            self.assertEqual(assessment.read_assessment(doc), doc)
        with self.assertRaises(ValueError):
            read_assessment(json.loads((V1 / "eurosat-cpu.assessment.json").read_text()))
        with self.assertRaises(ValueError):
            assessment.read_assessment(json.loads((V2 / "eurosat-cpu.assessment.json").read_text()))


class Reference(unittest.TestCase):
    def test_vendor_facts_unknowns_and_proposals_are_kept_apart(self):
        ref, sha = load_reference("kp-labs-serval-nano")
        self.assertRegex(sha, r"^sha256:[0-9a-f]{64}$")
        self.assertEqual(ref["grade"], "declared")
        self.assertEqual(ref["vendor_facts"]["installed_memory_bytes"], 8 * 1024**3)
        self.assertEqual(set(ref["unknown"]), {"board_revision", "bsp_revision", "payload_memory_bytes",
                                               "accelerator_runtime", "container_runtime"})
        self.assertNotIn("Podman", json.dumps(ref["vendor_facts"]))
        self.assertTrue(all(p["is_vendor_fact"] is False for p in ref["proposals"]))

    def test_every_reference_unknown_is_listed_as_unresolved(self):
        ids = {u["id"] for u in assess(workload())["unresolved"]}
        self.assertTrue({"target.board_revision", "target.bsp_revision", "target.payload_memory_bytes",
                         "target.accelerator_runtime", "target.container_runtime"} <= ids)

    def test_unknown_target_or_configuration_is_refused(self):
        with self.assertRaisesRegex(ValueError, "unknown configuration"):
            assess(workload(), configuration="board-rev-b-2027")
        with self.assertRaisesRegex(ValueError, "unknown target"):
            assess(workload(), target="kp-labs-leopard")

    def test_binding_to_target_image_model_and_evaluator(self):
        doc = assess(workload())
        self.assertEqual(doc["image_digest"], workload()["manifests"][1]["digest"])
        self.assertEqual(doc["model_digest"], workload()["model_digest"])
        for path, value in [(("target", "configuration"), "other"), (("target", "reference_sha256"), "sha256:" + "0" * 64),
                            (("evaluator_version",), "1"), (("image_digest",), "sha256:" + "1" * 64),
                            (("model_digest",), None), (("decision",), "reject"),
                            (("unresolved",), []), (("hardware_verified",), True)]:
            changed = copy.deepcopy(doc)
            node = changed
            for key in path[:-1]:
                node = node[key]
            node[path[-1]] = value
            with self.assertRaises(ValueError, msg=path):
                read_assessment(changed)


class IndexProvenance(unittest.TestCase):
    """The root OCI index digest is provenance only; the image is always the selected runnable child."""

    def test_target_binding_requires_explicit_text(self):
        original = json.loads((V2 / "eurosat-cpu.assessment.json").read_text())
        for key in ("id", "configuration"):
            for invalid in (None, False, 0, "", [], ["default"], {}, {"value": "default"}):
                with self.subTest(key=key, invalid=invalid):
                    damaged = copy.deepcopy(original)
                    damaged["target"][key] = invalid
                    with self.assertRaisesRegex(ValueError, "target binding"):
                        read_assessment(damaged)
        self.assertEqual(read_assessment(original), original)

    def test_unknown_explicit_configurations_do_not_choose_default(self):
        target = "kp-labs-serval-nano"
        explicit = "vendor-reference-2026-12-01"
        self.assertEqual(load_reference(target), load_reference(target, explicit))
        for invalid in (False, 0, "", [], ["default"], {}, {"value": "default"}):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "configuration"):
                load_reference(target, invalid)

    def test_index_digest_is_echoed_and_bound(self):
        doc = assess(workload(index_digest=INDEX))
        self.assertEqual(doc["index_digest"], INDEX)
        self.assertEqual(doc["workload"]["index_digest"], INDEX)
        self.assertEqual(read_assessment(copy.deepcopy(doc)), doc)
        for path in [("index_digest",), ("workload", "index_digest")]:
            changed = copy.deepcopy(doc)
            node = changed
            for key in path[:-1]:
                node = node[key]
            node[path[-1]] = "sha256:" + "2" * 64
            with self.assertRaises(ValueError, msg=path):
                read_assessment(changed)
        dropped = copy.deepcopy(doc)
        del dropped["index_digest"]
        with self.assertRaises(ValueError):
            read_assessment(dropped)

    def test_index_digest_is_never_the_image(self):
        doc = assess(workload(index_digest=INDEX))
        self.assertEqual(doc["image_digest"], ARM64["digest"])
        self.assertNotEqual(doc["image_digest"], INDEX)
        amd64_only = assess(workload(manifests=[workload()["manifests"][0]], index_digest=INDEX))
        self.assertIsNone(amd64_only["image_digest"])
        self.assertEqual(amd64_only["decision"], "reject")

    def test_attestation_sibling_is_never_selected(self):
        doc = assess(workload(manifests=[ATTESTATION, ARM64], index_digest=INDEX))
        self.assertEqual(doc["image_digest"], ARM64["digest"])
        self.assertEqual(doc["decision"], "cpu-bench-candidate")
        alone = assess(workload(manifests=[ATTESTATION], index_digest=INDEX))
        self.assertIsNone(alone["image_digest"])
        self.assertEqual(alone["decision"], "reject")
        self.assertIn("unknown/unknown", {c["id"]: c for c in alone["checks"]}["platform"]["reason"])

    def test_image_mismatch_uses_the_selected_child(self):
        doc = assess(workload(manifests=[ARM64, ATTESTATION], index_digest=INDEX))
        for wrong in (INDEX, ATTESTATION["digest"]):
            changed = dict(doc, image_digest=wrong)
            with self.assertRaises(ValueError, msg=wrong):
                read_assessment(changed)

    def test_index_equal_to_a_child_is_refused(self):
        for child in (ARM64, ATTESTATION):
            with self.assertRaisesRegex(ValueError, "index_digest: equals a child manifest digest"):
                assess(workload(manifests=[ARM64, ATTESTATION], index_digest=child["digest"]))

    def test_malformed_index_digest_is_refused(self):
        for value in ["sha256:" + "A" * 64, "sha512:" + "0" * 64, INDEX[:-1], 1, ""]:
            with self.assertRaisesRegex(ValueError, "workload.index_digest", msg=value):
                assess(workload(index_digest=value))

    def test_null_index_digest_is_kept(self):
        doc = assess(workload(index_digest=None))
        self.assertIsNone(doc["index_digest"])
        self.assertEqual(doc["image_digest"], ARM64["digest"])
        self.assertEqual(validate(doc, SCHEMA), [])

    def test_absent_key_leaves_the_assessment_unchanged(self):
        doc = assess(workload())
        self.assertNotIn("index_digest", doc)
        self.assertNotIn("index_digest", doc["workload"])
        expected = (V2 / "eurosat-cpu.assessment.json").read_text()
        self.assertEqual(json.dumps(doc, indent=2) + "\n", expected)
        with_index = assess(workload(index_digest=INDEX))
        del with_index["index_digest"]
        del with_index["workload"]["index_digest"]
        self.assertEqual(with_index, doc)


class Decisions(unittest.TestCase):
    def test_amd64_only_image_is_rejected(self):
        self.assertEqual(decision(manifests=[workload()["manifests"][0]]), "reject")

    def test_multi_architecture_child_selection(self):
        amd64, arm64 = workload()["manifests"]
        v8 = dict(arm64, platform="linux/arm64/v8")
        self.assertEqual(assess(workload(manifests=[v8, amd64]))["image_digest"], arm64["digest"])
        arm32 = {"platform": "linux/arm/v7", "digest": "sha256:" + "7" * 64}
        self.assertEqual(decision(manifests=[amd64, arm32]), "reject")
        with self.assertRaisesRegex(ValueError, "more than one linux/arm64"):
            assess(workload(manifests=[arm64, dict(v8, digest="sha256:" + "8" * 64)]))
        windows = {"platform": "windows/arm64", "digest": "sha256:" + "9" * 64}
        self.assertEqual(decision(manifests=[windows]), "reject")

    def test_arm64_label_alone_is_not_a_candidate(self):
        self.assertEqual(decision(binary=dict(result="unknown", evidence=DECLARED)), "unresolved")
        self.assertEqual(decision(cpu_path=dict(isa="unknown", dependencies="resolved", evidence=DECLARED)),
                         "unresolved")

    def test_mandatory_and_optional_runtimes(self):
        nvidia = {"runtime": "nvidia", "mandatory": True}
        self.assertEqual(decision(accelerators=[nvidia]), "reject")
        self.assertEqual(decision(accelerators=[dict(nvidia, mandatory=False)]), "cpu-bench-candidate")
        self.assertEqual(decision(accelerators=[{"runtime": "vitis", "mandatory": True}]), "unresolved")
        self.assertEqual(decision(accelerators=[{"runtime": "vitis", "mandatory": False}]), "cpu-bench-candidate")
        self.assertEqual(decision(accelerators=[{"runtime": "other", "mandatory": True}]), "unresolved")
        self.assertEqual(outcome("accelerator", accelerators=[{"runtime": "vitis", "mandatory": True}])["outcome"],
                         "unknown")

    def test_optional_nvidia_without_a_cpu_fallback_is_unresolved(self):
        self.assertEqual(decision(accelerators=[{"runtime": "nvidia", "mandatory": False}], cpu_path=None),
                         "unresolved")

    def test_missing_dependencies_and_memory_bounds_stay_unresolved(self):
        for deps in ("unresolved", "unknown"):
            self.assertEqual(decision(cpu_path=dict(isa="armv8.0-a", dependencies=deps, evidence=DECLARED)),
                             "unresolved")
        unbounded = assess(workload(memory=dict(resident_bytes=None, evidence=DECLARED)))
        self.assertEqual(unbounded["decision"], "unresolved")
        self.assertIn("check.memory", {u["id"] for u in unbounded["unresolved"]})

    def test_proven_mismatches_are_rejected(self):
        self.assertEqual(decision(binary=dict(result="incompatible", evidence=EMULATED)), "reject")
        self.assertEqual(decision(cpu_path=dict(isa="beyond-armv8.0-a", dependencies="resolved", evidence=EMULATED)),
                         "reject")
        self.assertEqual(decision(memory=dict(resident_bytes=8 * 1024**3 + 1, evidence=DECLARED)), "reject")
        self.assertEqual(decision(memory=dict(resident_bytes=8 * 1024**3, evidence=DECLARED)), "cpu-bench-candidate")

    def test_a_candidate_still_carries_its_open_questions(self):
        doc = assess(workload())
        self.assertEqual(doc["decision"], "cpu-bench-candidate")
        self.assertIn("check.board", {u["id"] for u in doc["unresolved"]})


class Evidence(unittest.TestCase):
    def test_host_and_emulated_evidence_keep_their_location(self):
        host = {"kind": "executed", "location": "host", "host_arch": "aarch64"}
        doc = assess(workload(binary=dict(result="compatible", evidence=host)))
        checks = {c["id"]: c for c in doc["checks"]}
        self.assertEqual(checks["binary"]["evidence"], host)
        self.assertEqual(checks["cpu_path"]["evidence"], EMULATED)
        self.assertEqual(checks["board"]["evidence"], DECLARED)
        self.assertIs(doc["hardware_verified"], False)

    def test_board_evidence_and_malformed_evidence_are_refused(self):
        for evidence in [{"kind": "executed", "location": "board", "host_arch": "aarch64"},
                         {"kind": "executed", "location": "host"}, {"kind": "observed"},
                         {"kind": "declared", "location": "host"}]:
            with self.assertRaises(ValueError, msg=evidence):
                assess(workload(binary=dict(result="compatible", evidence=evidence)))

    def test_malformed_workloads_are_refused(self):
        for changes in [{"format": "egrit-preflight.target-workload/1"}, {"manifests": []},
                        {"accelerators": [{"runtime": "cuda", "mandatory": True}]},
                        {"accelerators": [{"runtime": "nvidia", "mandatory": 1}]},
                        {"memory": dict(resident_bytes=-1, evidence=DECLARED)},
                        {"memory": dict(resident_bytes=True, evidence=DECLARED)}, {"extra": 1}]:
            with self.assertRaises(ValueError, msg=changes):
                assess(workload(**changes))


class Cli(unittest.TestCase):
    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        return cli.main(list(argv), out=out, err=err), out.getvalue(), err.getvalue()

    def test_three_decisions_and_exit_codes(self):
        for name, code in [("eurosat-cpu", 0), ("jetson-only", 1), ("versal-ai", 0), ("eurosat-cpu-no-memory-bound", 0),
                           ("eurosat-cpu-index-attestation", 0)]:
            status, out, _ = self.run_cli("assess", "--target", "kp-labs-serval-nano",
                                          "--workload", str(V2 / f"{name}.workload.json"))
            self.assertEqual(status, code, name)
            self.assertEqual(json.loads(out), json.loads((V2 / f"{name}.assessment.json").read_text()), name)

    def test_version_1_workload_still_produces_version_1(self):
        status, out, _ = self.run_cli("assess", "--target", "kp-labs-serval-nano",
                                      "--workload", str(V1 / "eurosat-cpu.workload.json"))
        self.assertEqual(status, 0)
        self.assertEqual(json.loads(out), json.loads((V1 / "eurosat-cpu.assessment.json").read_text()))

    def test_unknown_configuration_exits_2(self):
        status, _, err = self.run_cli("assess", "--target", "kp-labs-serval-nano", "--configuration", "rev-x",
                                      "--workload", str(V2 / "eurosat-cpu.workload.json"))
        self.assertEqual(status, 2)
        self.assertIn("unknown configuration", err)
        status, _, err = self.run_cli("assess", "--target", "kp-labs-serval-nano", "--configuration", "rev-x",
                                      "--workload", str(V1 / "eurosat-cpu.workload.json"))
        self.assertEqual(status, 2)


if __name__ == "__main__":
    unittest.main()
