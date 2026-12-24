"""Runtime versions a supplied Nix closure declares through its store names (#268). Synthetic names only."""
import json
import tempfile
import unittest
from pathlib import Path

from egrit_preflight.libversions import ABSENT, SILENT
from egrit_preflight.nix import inspect_closure_paths, store_name_versions
from egrit_preflight.stack import collect_stack_evidence


def store(name, letter="a"):
    return "/nix/store/" + letter * 32 + "-" + name


def nix_fact(versions):
    return {"value": {"closure": {"store_name_versions": versions}}}


def unknown(reason=SILENT):
    return {"value": None, "source": "fixture", "status": "unknown", "reason": reason}


class StoreNameVersionTests(unittest.TestCase):
    def test_single_version_per_runtime(self):
        got = store_name_versions([store("cuda_cudart-12.6.68"), store("cuda12.6-tensorrt-10.3.0.30-lib", "b"),
                                   store("glibc-2.40", "c")])
        self.assertEqual(got, {"cuda": {"state": "single", "value": "12.6.68"},
                               "tensorrt": {"state": "single", "value": "10.3.0.30"}})

    def test_outputs_of_one_version_agree(self):
        got = store_name_versions([store("cuda_cudart-12.6.68"), store("cuda_cudart-12.6.68-lib", "b"),
                                   store("cuda_cudart-12.6.68-dev", "c")])
        self.assertEqual(got["cuda"], {"state": "single", "value": "12.6.68"})

    def test_none_and_conflicting_stay_without_a_value(self):
        self.assertEqual(store_name_versions([store("glibc-2.40")]),
                         {"cuda": {"state": "none", "value": None}, "tensorrt": {"state": "none", "value": None}})
        got = store_name_versions([store("tensorrt-10.3.0.30"), store("python3.12-tensorrt-8.6.1", "b")])
        self.assertEqual(got["tensorrt"], {"state": "conflicting", "value": None})

    def test_lookalike_names_are_not_versions(self):
        for name in ("not-tensorrt-10.3", "fake-cuda_cudart-12.6", "tensorrt-10.3-rc", "tensorrt-10.3-doc",
                     "tensorrt-10.3.0.30-rc1", "cuda_cudart-12.6.68-dev", "tensorrt-10.3.0.30-bin",
                     "python3.12-tensorrt-10.3.0.30", "cuda-cudart-12.6.68", "xcuda12.6-tensorrt-10.3.0.30",
                     "cuda_cudart", "cuda_cudart-12", "cuda_cudart-latest", "cuda_cudart-12.6.68.drv",
                     "cudatoolkit-12.6.0", "tensorrt_plugins-10.3.0", "tensorrt-10.3.0-with-a-very-long-suffix",
                     "nottensorrt-10.3.0"):
            with self.subTest(name=name):
                got = store_name_versions([store(name)])
                self.assertEqual({entry["state"] for entry in got.values()}, {"none"}, name)

    def test_a_related_name_can_contradict_but_not_supply_a_version(self):
        runtime = store("cuda12.6-tensorrt-10.3.0.30-lib")
        for name, state in (("tensorrt-10.3.0.30-dev", "single"), ("python3.12-tensorrt-10.3.0.30", "single"),
                            ("tensorrt-10.3.0-dev", "conflicting"), ("tensorrt-11.0.0-rc", "conflicting"),
                            ("tensorrt-10.3.0.30-rc", "conflicting"), ("python3.12-tensorrt-8.6.1", "conflicting")):
            with self.subTest(name=name):
                got = store_name_versions([runtime, store(name, "b")])["tensorrt"]
                self.assertEqual(got, {"state": state, "value": "10.3.0.30" if state == "single" else None})

    def test_a_cuda_release_prefix_must_agree_with_the_cudart_version(self):
        for name, value in (("cuda12.6-cuda_cudart-13.2.86", None), ("cuda12.6-cuda_cudart-12.60.1", None),
                            ("cuda12.6-cuda_cudart-12.6.77", "12.6.77"), ("cuda12.6-cuda_cudart-12.6.77-lib", "12.6.77")):
            with self.subTest(name=name):
                self.assertEqual(store_name_versions([store(name)])["cuda"]["value"], value)
        got = store_name_versions([store("cuda_cudart-13.2.86"), store("cuda12.6-cuda_cudart-13.2.86", "b")])
        self.assertEqual(got["cuda"], {"state": "conflicting", "value": None})

    def test_a_contradictory_prefix_on_another_output_is_a_conflict(self):
        got = store_name_versions([store("cuda_cudart-13.2.86"), store("cuda12.6-cuda_cudart-13.2.86-dev", "b")])
        self.assertEqual(got["cuda"], {"state": "conflicting", "value": None})

    def test_a_referenced_path_can_contradict_but_not_supply_a_version(self):
        listed, other = store("tensorrt-10.3.0.30-lib"), store("tensorrt-11.0.0.1-lib", "b")
        for path, reference, expected in (
                (listed, other, {"state": "conflicting", "value": None}),
                (listed, store("tensorrt-10.3.0.30", "b"), {"state": "single", "value": "10.3.0.30"}),
                (store("glibc-2.40"), other, {"state": "none", "value": None})):
            with self.subTest(path=path, reference=reference), tempfile.TemporaryDirectory() as directory:
                export = Path(directory) / "closure.json"
                export.write_text(json.dumps({path: {"references": [reference], "narSize": 1}}))
                receipt = inspect_closure_paths(str(export), root=Path(directory))
                self.assertEqual(receipt["store_name_versions"]["tensorrt"], expected)

    def test_receipt_carries_versions_for_both_formats_and_none_on_refusal(self):
        paths = [store("cuda_cudart-12.6.68"), store("tensorrt-10.3.0.30", "b")]
        with tempfile.TemporaryDirectory() as directory:
            listing = Path(directory) / "closure.txt"
            listing.write_text("\n".join(paths) + "\n")
            export = Path(directory) / "closure.json"
            export.write_text(json.dumps({path: {"references": [], "narSize": 1} for path in paths}))
            bad = Path(directory) / "bad.txt"
            bad.write_text("not a store path\n")
            for supplied in (listing, export):
                receipt = inspect_closure_paths(str(supplied), root=Path(directory))
                self.assertEqual(receipt["store_name_versions"]["cuda"]["value"], "12.6.68", supplied.name)
                self.assertNotIn("cuda_cudart", json.dumps(receipt))
            self.assertIsNone(inspect_closure_paths(str(bad), root=Path(directory))["store_name_versions"])


class StackLayerTests(unittest.TestCase):
    def layers(self, facts):
        with tempfile.TemporaryDirectory() as directory:
            return collect_stack_evidence(facts, {}, root=Path(directory))["layers"]

    def test_unknown_layer_takes_the_declared_store_name_version(self):
        layers = self.layers({"cuda": unknown(), "tensorrt": unknown(),
                              "nix": nix_fact({"cuda": {"state": "single", "value": "12.6.68"},
                                               "tensorrt": {"state": "conflicting", "value": None}})})
        self.assertEqual(layers["cuda"], {"value": "12.6.68", "evidence": "declared", "basis": "nix-store-name",
                                          "source": "store names in the supplied Nix closure", "reason": None})
        self.assertIsNone(layers["tensorrt"]["value"])
        self.assertEqual(layers["tensorrt"]["evidence"], "none")

    def test_a_denied_or_conflicting_source_is_not_replaced(self):
        supplied = nix_fact({"cuda": {"state": "single", "value": "12.6.68"}})
        for reason in (ABSENT, f"{ABSENT}; several different versions were found",
                       f"{ABSENT}; permission to read the opkg status file was denied",
                       "no installed version or multiple installed versions",
                       "package query failed, timed out or was truncated", None):
            with self.subTest(reason=reason):
                layer = self.layers({"cuda": unknown(reason), "nix": supplied})["cuda"]
                self.assertEqual((layer["value"], layer["evidence"]), (None, "none"))

    def test_a_short_store_name_version_is_partial(self):
        for value, partial in (("10.3", True), ("11.5.0", True), ("10.3.0.30", False)):
            layer = self.layers({"tensorrt": unknown(),
                                 "nix": nix_fact({"tensorrt": {"state": "single", "value": value}})})["tensorrt"]
            self.assertEqual((layer["value"], layer.get("partial", False)), (value, partial))

    def test_a_known_layer_is_never_replaced(self):
        known = {"value": "12.2", "source": "dpkg-query cuda-cudart-*", "status": "observed", "reason": None}
        layers = self.layers({"cuda": known, "nix": nix_fact({"cuda": {"state": "single", "value": "12.6.68"}})})
        self.assertEqual((layers["cuda"]["value"], layers["cuda"]["basis"]), ("12.2", "package-database"))

    def test_malformed_or_absent_nix_facts_change_nothing(self):
        for nix in (None, {}, {"value": None}, {"value": {"closure": None}}, nix_fact(None),
                    nix_fact({"cuda": {"state": "single", "value": 12}}), nix_fact({"cuda": {"value": "12.6"}}),
                    nix_fact({"jetpack": {"state": "single", "value": "6.2"}})):
            with self.subTest(nix=nix):
                layers = self.layers({"cuda": unknown(), "jetpack": unknown(), "nix": nix})
                self.assertIsNone(layers["cuda"]["value"])
                self.assertIsNone(layers["jetpack"]["value"])


if __name__ == "__main__":
    unittest.main()
