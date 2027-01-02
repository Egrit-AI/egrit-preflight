"""target --list and target --nearest (#130): bundled records and their neighbours. Not hardware verification."""

import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from egrit_preflight import catalogue, cli
from egrit_preflight.device import inspect_device
from egrit_preflight.image import load_target_detail
from tests.fakes import FakeRunner


def run(argv, **hooks):
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(argv, out=out, err=err, **hooks)
    return code, out.getvalue(), err.getvalue()


def never(*args, **kwargs):
    raise AssertionError("no process may run")


class ListTests(unittest.TestCase):
    def test_every_bundled_record_with_source_and_date_in_text_and_json(self):
        code, text, _ = run(["target", "--list"], runner=never)
        self.assertEqual(code, 0)
        code, out, _ = run(["target", "--list", "--json"], runner=never)
        self.assertEqual(code, 0)
        records = json.loads(out)["records"]
        self.assertEqual({r["jetpack"] for r in records}, set(cli.JETPACK_TEMPLATES))
        self.assertEqual(len(records), len(cli.JETPACK_TEMPLATES))
        release_headings = [line.strip().partition(",")[0] for line in text.splitlines()
                            if line.startswith("  JetPack ")]
        self.assertEqual(release_headings, [
            f"JetPack {r['jetpack']}: Jetson Linux {r['jetson_linux']}" for r in records
        ])
        for r in records:
            self.assertEqual(r["status"], "declared")
            self.assertTrue(r["sources"] and all(s["url"] and s["retrieved"] for s in r["sources"]))
            self.assertIn(f"JetPack {r['jetpack']}: Jetson Linux {r['jetson_linux']}", text)
            for s in r["sources"]:
                self.assertIn(f"{s['url']} (retrieved {s['retrieved']})", text)
        versions = [catalogue.parse_l4t(r["jetson_linux"]) for r in records]
        self.assertEqual(versions, sorted(versions))


class NearestTests(unittest.TestCase):
    def test_36_4_7_names_36_4_4_and_36_5_2_with_differences(self):
        code, out, _ = run(["target", "--nearest", "--l4t", "36.4.7", "--json"], runner=never)
        self.assertEqual(code, 0)
        result = json.loads(out)
        self.assertEqual(result["same_release"], [])
        self.assertEqual((result["below"]["jetson_linux"], result["above"]["jetson_linux"]), ("36.4.4", "36.5.2"))
        self.assertEqual(result["below"]["differences"]["jetson_linux"],
                         {"record": "36.4.4", "device": "36.4.7", "state": "differs"})
        self.assertIsNone(result["device"]["jetpack"])
        self.assertIsNone(result["outside_bundled_range"])
        code, text, _ = run(["target", "--nearest", "--l4t", "36.4.7"], runner=never)
        self.assertIn("JetPack stays UNKNOWN", text)
        self.assertIn("below: JetPack 6.2.1 (Jetson Linux 36.4.4)", text)
        self.assertIn("above: JetPack 6.2.3 (Jetson Linux 36.5.2)", text)
        self.assertIn("jetson_linux: record 36.5.2, device 36.4.7 (differs)", text)

    def test_never_says_match_for_a_neighbour(self):
        for version in ("36.4.7", "36.4", "30.1", "40.0", "36.5.2"):
            for extra in ([], ["--json"]):
                with self.subTest(version=version, json=bool(extra)):
                    _, out, _ = run(["target", "--nearest", "--l4t", version, *extra], runner=never)
                    self.assertNotIn("match", out.lower())

    def test_an_identical_release_is_named_as_that_release(self):
        result = catalogue.nearest({"jetson_linux": "36.4.0"}, "test")
        self.assertEqual(result["same_release"], ["jetpack-6.1"])
        self.assertIsNone(result["outside_bundled_range"])

    def test_outside_the_bundled_range_names_the_nearest_end(self):
        for version, edge, end in (("30.1", "below", "5.1.8"), ("40.0", "above", "7.2")):
            with self.subTest(version):
                code, out, _ = run(["target", "--nearest", "--l4t", version])
                self.assertEqual(code, 0)
                self.assertIn(f"This release is {edge} every bundled record; the nearest end is JetPack {end}", out)
                self.assertIn("none", out)

    def test_from_this_device_uses_what_device_reads(self):
        found = {"software": {"jetpack": None, "jetson_linux": "36.4.7"},
                 "runtimes": {"cuda": "12.6.68", "tensorrt": "10.3.0.30"}}
        with patch.object(cli, "inspect_device", return_value=found):
            code, out, _ = run(["target", "--nearest", "--json"])
        result = json.loads(out)
        self.assertEqual(code, 0)
        self.assertEqual(result["device"], {"jetpack": None, "jetson_linux": "36.4.7", "cuda": "12.6.68",
                                            "tensorrt": "10.3.0.30"})
        self.assertEqual(result["below"]["differences"]["cuda"]["state"], "differs")
        self.assertIn("/etc/nv_tegra_release", result["device_source"])

    def test_no_version_is_a_usage_error_not_a_guess(self):
        with patch.object(cli, "inspect_device", return_value={"software": {"jetpack": None, "jetson_linux": None},
                                                               "runtimes": {}}):
            code, out, err = run(["target", "--nearest"])
        self.assertEqual((code, out), (2, ""))
        self.assertIn("give --l4t", err)
        code, _, err = run(["target", "--nearest", "--l4t", "thirty-six"])
        self.assertEqual(code, 2)
        self.assertIn("is not a version", err)
        code, _, err = run(["target", "--list", "--l4t", "36.4.7"])
        self.assertEqual(code, 2)

    def test_list_or_nearest_output_is_refused_as_a_target(self):
        for argv in (["target", "--list", "--json"], ["target", "--nearest", "--l4t", "36.4.7", "--json"]):
            with self.subTest(argv[1]), tempfile.TemporaryDirectory() as d:
                _, out, _ = run(argv)
                path = Path(d) / "t.json"
                path.write_text(out)
                detail = load_target_detail(path)
                self.assertEqual(detail["outcome"], "FAIL")
                self.assertIn("not a target record", detail["error"])

    def test_device_still_reports_jetpack_unknown_for_an_unlisted_release(self):
        with tempfile.TemporaryDirectory() as d:
            release = Path(d) / "nv_tegra_release"
            release.write_text("# R36 (release), REVISION: 4.7, GCID: 1, BOARD: generic, EABI: aarch64\n")
            record = inspect_device(FakeRunner([]), release)
        self.assertEqual(record["software"], {"jetpack": None, "jetson_linux": "36.4.7"})


if __name__ == "__main__":
    unittest.main()
