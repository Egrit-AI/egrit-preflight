import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import mock_open, patch

from egrit_preflight import cli
from egrit_preflight import observe
from egrit_preflight.device import inspect_device, package_version
from egrit_preflight.runner import CmdResult
from tests.fakes import FakeRunner, ok


class DeviceTests(unittest.TestCase):
    def read(self, release=None, package=""):
        runner = FakeRunner([(("dpkg-query",), ok(package))])
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "nv_tegra_release"
            if release is not None:
                path.write_text(release)
            return inspect_device(runner, path)

    def test_reads_independent_sources(self):
        record = self.read("# R36 (release), REVISION: 5.2, BOARD: generic", "install ok installed\t6.2.3-b1")
        self.assertEqual(record["software"], {"jetson_linux": "36.5.2", "jetpack": "6.2.3"})

    def test_partial_install(self):
        record = self.read("# R36 (release), REVISION: 5.2,", "deinstall ok config-files\t6.2.3-b1")
        self.assertEqual(record["software"], {"jetson_linux": "36.5.2", "jetpack": None})

    def test_jetpack_requires_a_complete_healthy_package_record(self):
        release = "# R36 (release), REVISION: 5.2,"
        for output, options, expected in (
            ("hold ok installed\t1:6.2.3-b1", {}, "6.2.3"),
            ("install ok installed\t6.2.3-b1", {}, "6.2.3"),
            ("install reinstreq installed\t6.2.3-b1", {}, None),
            ("install ok installed\t6.2.3-b1", {"timed_out": True}, None),
            ("install ok installed\t6.2.3-b1", {"truncated": True}, None),
        ):
            with self.subTest(output=output, options=options):
                def runner(argv, timeout):
                    self.assertEqual(timeout, 5)
                    if argv[-1] != "nvidia-jetpack":
                        return CmdResult(argv, 1, "")
                    return CmdResult(argv, 0, output, **options)
                with patch.object(Path, "open", mock_open(read_data=release)):
                    record = inspect_device(runner)
                self.assertEqual(record["software"], {"jetson_linux": "36.5.2", "jetpack": expected})
                self.assertEqual(record["status"], "declared")

    def test_reads_a_jetpack_version_with_a_plus_build_suffix(self):
        # JetPack 6 packages carry the build number in a "+bNN" suffix, e.g. 6.2+b77.
        for output, expected in (
            ("install ok installed\t6.2+b77", "6.2"),
            ("install ok installed\t6.2.1+b38", "6.2.1"),
            ("install ok installed\t1:6.2+b77", "6.2"),
            ("install ok installed\t6.2~rc1+b3", "6.2"),
        ):
            with self.subTest(output=output):
                record = self.read("# R36 (release), REVISION: 5.2,", output)
                self.assertEqual(record["software"], {"jetson_linux": "36.5.2", "jetpack": expected})

    def test_a_plus_build_suffix_keeps_the_runtime_versions_readable(self):
        fact = package_version(FakeRunner([(("dpkg-query",), ok("install ok installed\t12.6.68+b1"))]), "cuda-cudart-*")
        self.assertEqual(fact["value"], "12.6.68")
        self.assertEqual(fact["status"], "observed")

    def test_the_observe_pattern_reads_a_plus_build_suffix(self):
        match = observe.JETPACK.fullmatch("install ok installed\t6.2+b77")
        self.assertIsNotNone(match)
        self.assertEqual(match.group(1), "6.2")

    def test_no_sources(self):
        for release in (None, "# R36 (release), REVISION: 5.invalid,"):
            record = self.read(release)
            with patch.object(cli, "inspect_device", return_value=record):
                out = io.StringIO()
                self.assertEqual(cli.main(["device", "--json", "--strict"], out=out), 3)
                self.assertEqual(json.loads(out.getvalue())["software"], {"jetson_linux": None, "jetpack": None})
