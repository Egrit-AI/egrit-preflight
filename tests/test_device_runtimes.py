"""device --json carries CUDA and TensorRT (#123), from a scripted runner. Not hardware verification."""

import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from egrit_preflight import cli
from egrit_preflight.device import inspect_device
from egrit_preflight.image import inspect_image
from tests.fakes import DIGEST, FakeRunner, bad, image_inspect, ok

JETPACK = (("dpkg-query", "-W", "-f=${Status}\t${Version}", "nvidia-jetpack"), ok("install ok installed\t6.2.1-b1"))
CUDA = (("dpkg-query", "-W", "-f=${Status}\t${Version}\n", "cuda-cudart-*"),
        ok("install ok installed\t12.6.68-1\n"))
TENSORRT = (("dpkg-query", "-W", "-f=${Status}\t${Version}\n", "libnvinfer[0-9]*"),
            ok("install ok installed\t10.3.0.30-1+cuda12.5\n"))


def device_record(rules, release="# R36 (release), REVISION: 4.7, GCID: 1, BOARD: generic, EABI: aarch64\n"):
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "nv_tegra_release"
        path.write_text(release)
        return inspect_device(FakeRunner(list(rules)), path)


class DeviceRuntimeTests(unittest.TestCase):
    def test_device_record_carries_runtimes_with_their_sources(self):
        record = device_record([JETPACK, CUDA, TENSORRT])
        self.assertEqual(record["software"], {"jetpack": "6.2.1", "jetson_linux": "36.4.7"})
        self.assertEqual(record["runtimes"], {"cuda": "12.6.68", "tensorrt": "10.3.0.30"})
        self.assertEqual(record["runtime_sources"]["cuda"],
                         {"source": "dpkg-query cuda-cudart-*", "status": "observed", "reason": None})
        self.assertEqual(record["status"], "declared")

    def test_unrecognised_installed_cuda_version_prevents_a_single_version_claim(self):
        query, installed = CUDA
        for status, expected in (("hold ok installed", None), ("deinstall ok config-files", "12.6.68")):
            for reverse in (False, True):
                with self.subTest(status=status, reverse=reverse):
                    rows = [installed.stdout.strip(), f"{status}\t13.0~rc1-1"]
                    output = "\n".join(reversed(rows) if reverse else rows)
                    record = device_record([JETPACK, (query, ok(output)), TENSORRT])
                    self.assertEqual(record["runtimes"]["cuda"], expected)
                    fact = record["runtime_sources"]["cuda"]
                    self.assertEqual(fact["status"], "unknown" if expected is None else "observed")
                    self.assertEqual(record["runtimes"]["tensorrt"], "10.3.0.30")

    def test_unread_runtimes_are_null_with_a_reason(self):
        record = device_record([JETPACK])
        self.assertEqual(record["runtimes"], {"cuda": None, "tensorrt": None})
        self.assertEqual(record["runtime_sources"]["tensorrt"]["status"], "unknown")
        self.assertTrue(record["runtime_sources"]["tensorrt"]["reason"])

    def test_cli_device_json_includes_runtimes(self):
        record = device_record([JETPACK, CUDA, TENSORRT])
        out = io.StringIO()
        with patch.object(cli, "inspect_device", return_value=record):
            self.assertEqual(cli.main(["device", "--json"], out=out), 0)
        self.assertEqual(json.loads(out.getvalue())["runtimes"], {"cuda": "12.6.68", "tensorrt": "10.3.0.30"})

    def test_image_target_compares_the_device_record_runtimes(self):
        record = device_record([JETPACK, CUDA, TENSORRT])
        record["architecture"] = "aarch64"  # the record is read on this test host; the board is aarch64
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "board.json"
            path.write_text(json.dumps(record))
            agree = FakeRunner([(("docker", "image", "inspect"),
                                 ok(image_inspect("arm64", ["CUDA_VERSION=12.6.10", "TENSORRT_VERSION=10.3.0"])))])
            differ = FakeRunner([(("docker", "image", "inspect"),
                                  ok(image_inspect("arm64", ["CUDA_VERSION=11.4.1", "TENSORRT_VERSION=8.5.2"])))])
            same = {c["id"]: c for c in inspect_image(f"ubuntu@{DIGEST}", str(path), runner=agree)["checks"]}
            other = {c["id"]: c for c in inspect_image(f"ubuntu@{DIGEST}", str(path), runner=differ)["checks"]}
        # 12.6.10 (toolkit release) and 12.6.68 (cudart build) agree: the comparison is at major version only.
        self.assertEqual(same["runtime.cuda"]["outcome"], "REQUIRES_HARDWARE")
        self.assertEqual(same["runtime.tensorrt"]["outcome"], "REQUIRES_HARDWARE")
        self.assertEqual(other["runtime.cuda"]["outcome"], "FAIL")
        self.assertEqual(other["runtime.tensorrt"]["outcome"], "FAIL")

    def test_every_bundled_record_has_a_comparable_cuda_major(self):
        from importlib.resources import files
        from egrit_preflight.image import version_tuple
        bundled = [p for p in files("egrit_preflight").joinpath("targets").iterdir() if p.name.startswith("jetpack-")]
        self.assertTrue(bundled)
        for path in bundled:
            record = json.loads(path.read_text())
            cuda = version_tuple(record["runtimes"]["cuda"])
            self.assertGreaterEqual(len(cuda), 2, path.name)
            # A device's cudart build (12.6.68) and a release page's toolkit number (12.6.10) share major.minor.
            self.assertEqual(version_tuple("12.6.68")[:1], version_tuple("12.6.10")[:1])


if __name__ == "__main__":
    unittest.main()
