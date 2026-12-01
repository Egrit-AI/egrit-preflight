import io
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from egrit_preflight import cli
from egrit_preflight.image import load_target_detail
from egrit_preflight.observe import Refused, observe_device
from tests.fakes import FakeRunner, bad, ok

JETPACK = (("dpkg-query", "-W", "-f=${Status}\t${Version}", "nvidia-jetpack"), ok("install ok installed\t6.2.3-b1"))
FILES = {"etc/nv_tegra_release": "# R36 (release), REVISION: 5.2, GCID: 1, BOARD: generic, EABI: aarch64\n",
         "proc/device-tree/model": "NVIDIA Jetson Orin Nano Engineering Reference Developer Kit Super\0"}
NOW = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)


def planted(directory, files=FILES, extra=()):
    root = Path(directory)
    for name, data in {**files, **dict.fromkeys(extra, "")}.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(data)
    return root


class ObserveTests(unittest.TestCase):
    def observe(self, root, rules=(JETPACK,), machine="aarch64"):
        return observe_device(FakeRunner(list(rules)), root, lambda: machine, NOW)

    def test_a_planted_jetson_gives_an_observed_record_with_hashed_sources(self):
        # Prevents an observed record whose facts cannot be traced to the bytes they were read from.
        with tempfile.TemporaryDirectory() as d:
            record = self.observe(planted(d))
        self.assertEqual(record["status"], "observed")
        self.assertEqual(record["software"], {"jetpack": "6.2.3", "jetson_linux": "36.5.2"})
        self.assertEqual(record["architecture"], "aarch64")
        obs = record["observation"]
        self.assertEqual(obs["collected_at"], "2026-12-01T12:00:00Z")
        self.assertEqual([s["source"] for s in obs["sources"]],
                         ["/etc/nv_tegra_release", "dpkg-query -W -f=${Status}\t${Version} nvidia-jetpack",
                          "/proc/device-tree/model"])
        self.assertTrue(all(s["sha256"].startswith("sha256:") and len(s["sha256"]) == 71 for s in obs["sources"]))
        self.assertIn("not authenticated", obs["scope"])

    def test_every_missing_fact_refuses_and_names_its_reason(self):
        # Prevents a partial record graded observed when a fact was not read.
        cases = {
            "nv_tegra_release": ({"proc/device-tree/model": FILES["proc/device-tree/model"]}, (JETPACK,), "aarch64"),
            "Jetson Linux release": ({**FILES, "etc/nv_tegra_release": "garbage\n"}, (JETPACK,), "aarch64"),
            "nvidia-jetpack package query": (FILES, ((JETPACK[0], bad()),), "aarch64"),
            "no installed nvidia-jetpack": (FILES, ((JETPACK[0], ok("deinstall ok config-files\t6.2.3-b1")),), "aarch64"),
            "device-tree/model could not": ({"etc/nv_tegra_release": FILES["etc/nv_tegra_release"]}, (JETPACK,), "aarch64"),
            "not aarch64": (FILES, (JETPACK,), "x86_64"),
        }
        for needle, (files, rules, machine) in cases.items():
            with self.subTest(needle), tempfile.TemporaryDirectory() as d:
                with self.assertRaises(Refused) as caught:
                    self.observe(planted(d, files), rules, machine)
                self.assertTrue(any(needle in r for r in caught.exception.reasons), caught.exception.reasons)

    def test_a_container_refuses_even_with_every_fact(self):
        # Prevents a container's copied files from passing as the device's own.
        for marker in (".dockerenv", "run/.containerenv"):
            with self.subTest(marker), tempfile.TemporaryDirectory() as d:
                with self.assertRaises(Refused) as caught:
                    self.observe(planted(d, extra=(marker,)))
                self.assertTrue(any("container marker" in r for r in caught.exception.reasons))

    def test_image_target_reads_the_record_and_the_cli_refuses_plainly(self):
        # Prevents an observed record that image --target cannot read, or a refusal that exits 0.
        with tempfile.TemporaryDirectory() as d:
            record = self.observe(planted(d))
            path = Path(d) / "target.json"
            path.write_text(json.dumps(record))
            detail = load_target_detail(path)
        self.assertIsNone(detail["error"])
        self.assertEqual(detail["record"]["status"], "observed")
        out = io.StringIO()
        with patch.object(cli, "observe_device", side_effect=Refused(["the architecture is x86_64, not aarch64"])):
            code = cli.main(["device", "--observe", "--json"], out=out)
        self.assertEqual(code, 3)
        self.assertEqual(json.loads(out.getvalue()), {"observed": False,
                                                     "reasons": ["the architecture is x86_64, not aarch64"]})
        out = io.StringIO()
        with patch.object(cli, "observe_device", return_value=record):
            self.assertEqual(cli.main(["device", "--observe", "--json"], out=out), 0)
        self.assertEqual(json.loads(out.getvalue())["status"], "observed")
        self.assertEqual(cli.main(["device", "--observe", "--inventory"], out=io.StringIO(), err=io.StringIO()), 2)

    @unittest.skipIf(Path("/etc/nv_tegra_release").exists(), "this host is a Jetson; the planted cases cover it")
    def test_off_a_jetson_the_default_path_refuses(self):
        # Prevents the default path from writing observed on a machine with no Jetson release file.
        with self.assertRaises(Refused):
            observe_device()


if __name__ == "__main__":
    unittest.main()
