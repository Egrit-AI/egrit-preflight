"""The shipped target records: each one loads, cites an NVIDIA page read on a stated date, and is indexed."""

import json
import re
import unittest
from datetime import date
from pathlib import Path

from egrit_preflight.image import inspect_image, load_target
from tests.fakes import DIGEST, FakeRunner, image_inspect, ok

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"
TARGETS = EXAMPLES / "targets"
RECORDS = sorted(TARGETS.glob("*.json"))
DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


def by_id(r, cid):
    return next(c for c in r["checks"] if c["id"] == cid)


class TargetLibrary(unittest.TestCase):
    def test_the_library_is_not_empty(self):
        # Prevents every other test here passing vacuously after a move or a glob change.
        self.assertGreaterEqual(len(RECORDS), 3)

    def test_each_record_loads_and_states_what_a_comparison_needs(self):
        # Prevents a record that loads but leaves the four comparisons UNKNOWN for want of a field.
        for path in RECORDS:
            rec, err = load_target(str(path))
            self.assertIsNone(err, path.name)
            self.assertEqual(rec["status"], "declared", path.name)
            self.assertEqual(rec["architecture"], "aarch64", path.name)
            for section, key in (("software", "jetpack"), ("software", "jetson_linux"),
                                 ("runtimes", "cuda"), ("runtimes", "tensorrt")):
                self.assertIsInstance(rec[section][key], str, f"{path.name}: {section}.{key}")
            self.assertEqual(path.name, f"jetpack-{rec['software']['jetpack']}.json")

    def test_each_record_cites_a_vendor_page_read_on_a_stated_date(self):
        # Prevents an unsourced or undated record, the "not re-checked" state this library replaced. A record cites
        # the vendor that publishes the platform: NVIDIA for JetPack, Microsoft Learn for an Azure Local image.
        # examples/kit holds the board kit's sample inputs (#122), examples/update a synthetic update assessment
        # (#268) and examples/public-accuracy a prepared session's policy and run files; none holds target records.
        # tests/test_public_accuracy_example.py checks the last.
        not_targets = {"kit", "update", "public-accuracy"}
        for path in sorted(p for p in EXAMPLES.rglob("*.json") if not not_targets & set(p.relative_to(EXAMPLES).parts)):
            rec = json.loads(path.read_text(encoding="utf-8"))
            sources = rec.get("sources")
            self.assertTrue(sources, path.name)
            vendor = ("https://learn.microsoft.com/" if path.name.startswith("target-azure-local-")
                      else "https://developer.nvidia.com/")
            for s in sources:
                self.assertTrue(s["url"].startswith(vendor), f"{path.name}: {s['url']}")
                retrieved = s["retrieved"]
                with self.subTest(example=path.name, source=s["url"], retrieved=retrieved):
                    self.assertIsInstance(retrieved, str)
                    self.assertIsNotNone(DATE.fullmatch(retrieved))
                    try:
                        date.fromisoformat(retrieved)
                    except ValueError as exc:
                        self.fail(str(exc))
            self.assertNotIn("not re-checked", path.read_text(encoding="utf-8"), path.name)

    def test_each_record_compares_cleanly_against_an_arm64_image(self):
        # Prevents a record the tool refuses (target.record FAIL) or reads as another architecture.
        for path in RECORDS:
            rec = json.loads(path.read_text(encoding="utf-8"))
            major = rec["software"]["jetson_linux"].split(".")[0]
            ref = f"nvcr.io/nvidia/l4t-base:r{major}.4.0@{DIGEST}"
            runner = FakeRunner([(("docker", "image", "inspect"), ok(image_inspect("arm64")))])
            r = inspect_image(ref, str(path), runner=runner)
            ids = {c["id"]: c for c in r["checks"]}
            self.assertNotIn("target.record", ids, path.name)
            self.assertEqual(by_id(r, "target.jetpack")["outcome"], "PASS", path.name)
            self.assertNotEqual(ids.get("target.architecture", {}).get("outcome"), "FAIL", path.name)
            self.assertNotEqual(by_id(r, "target.l4t")["outcome"], "FAIL", path.name)

    def test_the_folder_readme_indexes_every_record_and_only_those(self):
        # Prevents the index drifting from the folder, which the README's own procedure says not to allow.
        index = (TARGETS / "README.md").read_text(encoding="utf-8")
        linked = set(re.findall(r"\]\(([^)/]+\.json)\)", index))
        self.assertEqual(linked, {p.name for p in RECORDS})


class ThorExample(unittest.TestCase):
    def test_module_record_preserves_the_release_and_exact_module_identity(self):
        release = json.loads((TARGETS / "jetpack-7.2.json").read_text(encoding="utf-8"))
        record, error = load_target(str(EXAMPLES / "target-agx-thor-jetpack-7.2.json"))
        self.assertIsNone(error)
        self.assertEqual(record["module_id"], "jetson-agx-thor-devkit")
        self.assertNotIn("module_id", release)
        self.assertEqual(record["software"], {"jetpack": "7.2", "jetson_linux": "39.2"})
        self.assertEqual(record["runtimes"], {"cuda": "13.2.1", "tensorrt": "10.16.2"})
        for key in ("architecture", "software", "runtimes", "status"):
            self.assertEqual(record[key], release[key])
        self.assertEqual(record["status"], "declared")

    def test_thor_image_agreement_stays_declared_and_requires_hardware(self):
        runner = FakeRunner([(("docker", "image", "inspect"), ok(image_inspect("arm64", [
            "CUDA_VERSION=13.2.1", "TENSORRT_VERSION=10.16.2"])))])
        result = inspect_image(f"nvcr.io/nvidia/l4t-base:r39.2.0@{DIGEST}",
                               str(EXAMPLES / "target-agx-thor-jetpack-7.2.json"), runner=runner)
        self.assertEqual(result["target"]["module_id"], "jetson-agx-thor-devkit")
        self.assertEqual(result["target"]["status"], "declared")
        for key in ("target.jetpack", "target.l4t"):
            self.assertEqual(by_id(result, key)["outcome"], "PASS")
            self.assertEqual(by_id(result, key)["evidence"], "declared")
        for key in ("runtime.cuda", "runtime.tensorrt", "jetson.gpu"):
            self.assertEqual(by_id(result, key)["outcome"], "REQUIRES_HARDWARE")

    def test_an_orin_l4t_family_cannot_answer_the_thor_record(self):
        runner = FakeRunner([(("docker", "image", "inspect"), ok(image_inspect("arm64", [
            "CUDA_VERSION=12.6.10", "TENSORRT_VERSION=10.3.0"])))])
        result = inspect_image(f"nvcr.io/nvidia/l4t-base:r36.4.0@{DIGEST}",
                               str(EXAMPLES / "target-agx-thor-jetpack-7.2.json"), runner=runner)
        self.assertEqual(by_id(result, "target.l4t")["outcome"], "FAIL")
        self.assertEqual(by_id(result, "runtime.cuda")["outcome"], "FAIL")
        self.assertEqual(by_id(result, "jetson.gpu")["outcome"], "REQUIRES_HARDWARE")


class AgxOrinExample(unittest.TestCase):
    PATH = EXAMPLES / "target-agx-orin-64gb-jetpack-6.2.3.json"

    def test_module_record_preserves_the_release_and_exact_module_identity(self):
        # Prevents the module record drifting from the JetPack 6.2.3 release record it names for one module.
        release = json.loads((TARGETS / "jetpack-6.2.3.json").read_text(encoding="utf-8"))
        record, error = load_target(str(self.PATH))
        self.assertIsNone(error)
        self.assertEqual(record["module_id"], "jetson-agx-orin-64gb")
        self.assertEqual(record["software"], {"jetpack": "6.2.3", "jetson_linux": "36.5.2"})
        self.assertEqual(record["runtimes"], {"cuda": "12.6.10", "tensorrt": "10.3.0"})
        for key in ("architecture", "software", "runtimes", "status"):
            self.assertEqual(record[key], release[key])
        self.assertEqual(record["status"], "declared")

    def test_orin_image_agreement_stays_declared_and_requires_hardware(self):
        # Prevents a declared match being read as a device result: the GPU and runtimes still need the module itself.
        runner = FakeRunner([(("docker", "image", "inspect"), ok(image_inspect("arm64", [
            "CUDA_VERSION=12.6.10", "TENSORRT_VERSION=10.3.0"])))])
        result = inspect_image(f"nvcr.io/nvidia/l4t-base:r36.5.0@{DIGEST}", str(self.PATH), runner=runner)
        self.assertEqual(result["target"]["module_id"], "jetson-agx-orin-64gb")
        self.assertEqual(result["target"]["status"], "declared")
        for key in ("target.jetpack", "target.l4t"):
            self.assertEqual(by_id(result, key)["outcome"], "PASS")
            self.assertEqual(by_id(result, key)["evidence"], "declared")
        for key in ("runtime.cuda", "runtime.tensorrt", "jetson.gpu"):
            self.assertEqual(by_id(result, key)["outcome"], "REQUIRES_HARDWARE")

    def test_a_thor_l4t_family_cannot_answer_the_orin_record(self):
        # Prevents a JetPack 7 image passing against the JetPack 6 Orin record.
        runner = FakeRunner([(("docker", "image", "inspect"), ok(image_inspect("arm64", [
            "CUDA_VERSION=13.2.1", "TENSORRT_VERSION=10.16.2"])))])
        result = inspect_image(f"nvcr.io/nvidia/l4t-base:r39.2.0@{DIGEST}", str(self.PATH), runner=runner)
        self.assertEqual(by_id(result, "target.l4t")["outcome"], "FAIL")
        self.assertEqual(by_id(result, "runtime.cuda")["outcome"], "FAIL")
        self.assertEqual(by_id(result, "jetson.gpu")["outcome"], "REQUIRES_HARDWARE")


class AzureLocalRecord(unittest.TestCase):
    PATH = EXAMPLES / "target-azure-local-2610-agx-thor.json"

    def test_unstated_versions_stay_unknown_and_are_named(self):
        # Prevents a version Microsoft does not state being filled from NVIDIA's own image and compared as anything but UNKNOWN.
        rec, err = load_target(str(self.PATH))
        self.assertIsNone(err)
        self.assertIsNone(rec["software"]["jetson_linux"])
        self.assertIsNone(rec["runtimes"]["cuda"])
        self.assertIsNone(rec["runtimes"]["tensorrt"])
        named = " ".join(rec["not_established"])
        for key in ("software.jetson_linux", "runtimes.cuda", "runtimes.tensorrt"):
            self.assertIn(key, named)
        runner = FakeRunner([(("docker", "image", "inspect"), ok(image_inspect("arm64")))])
        r = inspect_image(f"nvcr.io/nvidia/l4t-base:r39.2.0@{DIGEST}", str(self.PATH), runner=runner)
        for cid in ("target.l4t", "runtime.cuda", "runtime.tensorrt"):
            self.assertEqual(by_id(r, cid)["outcome"], "UNKNOWN", cid)


if __name__ == "__main__":
    unittest.main()
