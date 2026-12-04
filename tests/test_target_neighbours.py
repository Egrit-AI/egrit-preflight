"""Explicit-literal bundled reference navigation, offline only."""
import io
import json
import tempfile
import unittest
from copy import deepcopy
from importlib.resources import files
from pathlib import Path
from unittest.mock import patch

from egrit_preflight import cli, image
from egrit_preflight.target_neighbours import NAVIGATION_FORMAT, catalogue, nearest


# Independent of CLI parser or device wrappers; these are the shipped curated records.
_IDS = ("5.1.8", "6.1", "6.2", "6.2.1", "6.2.3", "7.2")


def _bundled():
    folder = files("egrit_preflight").joinpath("targets")
    return {key: json.loads(folder.joinpath(f"jetpack-{key}.json").read_text(encoding="utf-8")) for key in _IDS}


class NearestBundledTests(unittest.TestCase):
    def test_404_gap_uses_real_frozen_bundled_records_without_promotion(self):
        records = _bundled()
        before = deepcopy(records)
        result = nearest("36.4.7", records)
        self.assertEqual(result["range_position"], "between_bundled_labels")
        self.assertEqual(result["equal_label"], [])
        self.assertEqual([(r["jetson_linux"], r["jetpack"]) for r in result["below"]], [("36.4.4", "6.2.1")])
        self.assertEqual([(r["jetson_linux"], r["jetpack"]) for r in result["above"]], [("36.5.2", "6.2.3")])
        relations = result["declared_neighbour_fields"]
        self.assertEqual([relations[key]["relation"] for key in ("jetson_linux", "jetpack", "cuda", "tensorrt")],
                         ["different", "different", "same", "same"])
        for row in result["below"] + result["above"]:
            self.assertEqual(row["evidence"], "declared")
            self.assertTrue(all(source.get("url") and source.get("retrieved") for source in row["sources"]))
        self.assertNotIn("software", result)  # Not consumable as one selected target.
        self.assertNotIn("runtimes", result)
        self.assertNotIn("architecture", result)
        self.assertNotIn("match", json.dumps(result).lower())
        self.assertEqual(records, before)

    def test_navigation_is_refused_as_a_target_input(self):
        records = _bundled()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "target.json"
            for result in (catalogue(records), nearest("36.4.7", records)):
                with self.subTest(position=result.get("range_position")):
                    path.write_text(json.dumps(result), encoding="utf-8")
                    detail = image.load_target_detail(path)
                    self.assertIsNone(detail["record"])
                    self.assertIn("not a target record", detail["error"])
            path.write_text(json.dumps(records["6.2.1"]), encoding="utf-8")
            self.assertEqual(image.load_target_detail(path)["record"], records["6.2.1"])

    def test_outside_range_names_one_nearest_end(self):
        records = _bundled()
        before = nearest("34.1", records)
        self.assertEqual(before["range_position"], "before_first_bundled_label")
        self.assertEqual(before["below"], [])
        self.assertEqual([r["jetson_linux"] for r in before["above"]], ["35.7.0"])
        after = nearest("40.0.0", records)
        self.assertEqual(after["range_position"], "after_last_bundled_label")
        self.assertEqual([r["jetson_linux"] for r in after["below"]], ["39.2"])
        self.assertEqual(after["above"], [])

    def test_shorter_published_label_is_not_filled_in(self):
        records = _bundled()
        exact = nearest("36.4", records)
        self.assertEqual([r["jetson_linux"] for r in exact["equal_label"]], ["36.4"])
        explicit = nearest("36.4.0", records)
        self.assertEqual(explicit["range_position"], "between_bundled_labels")
        self.assertEqual(explicit["equal_label"], [])
        self.assertEqual([r["jetson_linux"] for r in explicit["below"]], ["36.4"])

    def test_order_is_numeric_and_duplicate_candidates_are_deterministic(self):
        records = _bundled()
        earlier = deepcopy(records["6.2.1"])
        earlier["software"]["jetson_linux"] = "36.4.9"
        later = deepcopy(records["6.2.3"])
        later["software"]["jetson_linux"] = "36.4.11"
        records = {"earlier-z": earlier, "later": later, "earlier-a": deepcopy(earlier)}
        result = nearest("36.4.10", records)
        self.assertEqual([r["bundled_jetpack_id"] for r in result["below"]], ["earlier-a", "earlier-z"])
        self.assertEqual([r["jetson_linux"] for r in result["above"]], ["36.4.11"])
        self.assertEqual(result, nearest("36.4.10", dict(reversed(list(records.items())))))

    def test_unstated_or_conflicting_values_do_not_create_agreement(self):
        records = _bundled()
        records["6.2.1"]["runtimes"].pop("cuda")
        result = nearest("36.4.7", records)
        self.assertEqual(result["declared_neighbour_fields"]["cuda"],
                         {"below_declared": [None], "above_declared": ["12.6.10"], "relation": "not_established"})
        records["extra"] = deepcopy(records["6.2.1"])
        records["extra"]["runtimes"]["cuda"] = "99.1"
        self.assertEqual(nearest("36.4.7", records)["declared_neighbour_fields"]["cuda"]["relation"],
                         "not_established")

    def test_inputs_must_be_literal_and_records_declared(self):
        for value in ("r36.4.7", "36.4.7-rc", "36.4.7\n", "36.4.007", "36", "36.4.7.0", "", None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                nearest(value, {})
        records = _bundled()
        records["6.2.1"]["status"] = "observed"
        with self.assertRaises(ValueError):
            nearest("36.4.7", records)


class TargetNavigationCliTests(unittest.TestCase):
    def invoke(self, argv):
        out, err = io.StringIO(), io.StringIO()

        def forbidden(*args, **kwargs):
            raise AssertionError("reference navigation may not inspect a device, Docker or a registry")

        with patch.object(cli, "inspect_device", side_effect=forbidden), \
                patch.object(cli, "collect_inventory", side_effect=forbidden), \
                patch.object(cli, "inspect_image", side_effect=forbidden):
            status = cli.main(argv, out=out, err=err, runner=forbidden)
        return status, out.getvalue(), err.getvalue()

    def test_bare_target_still_prints_short_help(self):
        status, out, err = self.invoke(["target"])
        self.assertEqual((status, out), (2, ""))
        self.assertIn("usage: egrit-preflight target --jetpack VERSION", err)
        self.assertIn("Releases: " + ", ".join(_IDS), err)

    def test_legacy_selector_keeps_frozen_bytes_in_both_forms(self):
        raw = files("egrit_preflight").joinpath("targets").joinpath("jetpack-6.2.1.json").read_text(encoding="utf-8")
        for flags in ([], ["--json"]):
            self.assertEqual(self.invoke(["target", "--jetpack", "6.2.1"] + flags), (0, raw, ""))

    def test_list_outputs_six_declared_references_with_sources_and_dates(self):
        status, out, err = self.invoke(["target", "--list", "--json"])
        self.assertEqual((status, err), (0, ""))
        data = json.loads(out)
        self.assertEqual(data["format"], NAVIGATION_FORMAT)
        self.assertNotIn("software", data)
        self.assertNotIn("runtimes", data)
        self.assertNotIn("architecture", data)
        rows = data["bundled_references"]
        self.assertEqual([row["bundled_jetpack_id"] for row in rows], list(_IDS))
        self.assertTrue(all(row["evidence"] == "declared" and row["sources"] for row in rows))
        status, text, err = self.invoke(["target", "--list"])
        self.assertEqual((status, err), (0, ""))
        for row in rows:
            for source in row["sources"]:
                self.assertIn(source["url"], text)
                self.assertIn(source["retrieved"], text)

    def test_nearest_text_and_json_never_select_a_target(self):
        args = ["target", "--nearest", "--l4t", "36.4.7"]
        status, text, err = self.invoke(args)
        self.assertEqual((status, err), (0, ""))
        self.assertIn("Below: Jetson Linux 36.4.4; JetPack 6.2.1", text)
        self.assertIn("Above: Jetson Linux 36.5.2; JetPack 6.2.3", text)
        self.assertNotIn("match", text.lower())
        status, out, err = self.invoke(args + ["--json"])
        self.assertEqual((status, err), (0, ""))
        data = json.loads(out)
        self.assertEqual(data["format"], NAVIGATION_FORMAT)
        self.assertEqual(data["equal_label"], [])
        self.assertNotIn("software", data)
        self.assertNotIn("runtimes", data)
        self.assertNotIn("architecture", data)
        self.assertNotIn("match", out.lower())

    def test_nearest_outside_range_names_only_the_applicable_endpoint(self):
        for value, upper in (("34.0", False), ("40.0", True)):
            with self.subTest(value=value):
                status, text, err = self.invoke(["target", "--nearest", "--l4t", value])
                self.assertEqual((status, err), (0, ""))
                self.assertIn("After the bundled range" if upper else "Before the bundled range", text)
                self.assertIn("Below: Jetson Linux 39.2" if upper else "Above: Jetson Linux 35.7.0", text)
                self.assertNotIn("Above:" if upper else "Below:", text)

    def test_missing_or_invalid_explicit_label_is_an_error(self):
        cases = [
            (["target", "--nearest", "--json"], "requires an explicit --l4t"),
            (["target", "--list", "--l4t", "36.4.7"], "--l4t is only accepted"),
            (["target", "--jetpack", "6.2.1", "--l4t", "36.4.7"], "--l4t is only accepted"),
            (["target", "--nearest", "--l4t", "r36.4.7"], "Use an explicit Jetson Linux release"),
        ]
        for argv, message in cases:
            with self.subTest(argv=argv):
                status, out, err = self.invoke(argv)
                self.assertEqual((status, out), (2, ""))
                self.assertIn(message, err)
