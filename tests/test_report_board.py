"""Board observations retained by report (#213). Planted data only, not hardware evidence."""

import unittest

from egrit_preflight import outcomes as o
from egrit_preflight import report


def doctor(board=None, release=None, container=False):
    return {
        "checks": [o.check("jetson.gpu", o.REQUIRES_HARDWARE, "GPU not checked.")],
        "host": {"os": "linux", "architecture": "arm64"},
        "arm64_execution_mode": "linux-arm64-native",
        "binfmt_qemu_aarch64": None,
        "docker": {"cli_version": None, "daemon_version": None, "buildx_version": None},
        "environment": {"board": board, "jetson_linux": release, "container": container},
    }


def image(module_id=None, release=None):
    return {"checks": [], "target": {"module_id": module_id, "jetson_linux": release}}


def by_id(result, check_id):
    return next(check for check in result["checks"] if check["id"] == check_id)


class BoardReportTests(unittest.TestCase):
    def test_observed_board_and_release_match_declared_target(self):
        result = report.build_report(
            doctor("NVIDIA Jetson Orin Nano 8GB Developer Kit", "36.4.3"),
            image("jetson-orin-nano-8gb-devkit", "36.4"),
        )
        self.assertEqual(by_id(result, "board.module")["outcome"], o.PASS)
        self.assertEqual(by_id(result, "board.jetson_linux")["outcome"], o.PASS)
        self.assertEqual(by_id(result, "board.module")["evidence"], o.OBSERVED)
        self.assertEqual(result["overall"], o.PASS)

    def test_observed_board_and_release_refuse_a_different_target(self):
        result = report.build_report(
            doctor("NVIDIA Jetson AGX Thor Developer Kit", "39.2"),
            image("jetson-orin-nano-8gb-devkit", "36.4.3"),
        )
        self.assertEqual(by_id(result, "board.module")["outcome"], o.FAIL)
        self.assertEqual(by_id(result, "board.jetson_linux")["outcome"], o.FAIL)
        self.assertEqual(result["overall"], o.FAIL)

    def test_unmapped_model_is_observed_but_not_guessed(self):
        result = report.build_report(
            doctor("NVIDIA Jetson Orin Nano Developer Kit", "36.4.7"),
            image("jetson-orin-nano-8gb-devkit", "36.4.7"),
        )
        check = by_id(result, "board.module")
        self.assertEqual((check["outcome"], check["evidence"]), (o.PASS, o.OBSERVED))
        self.assertIn("not in the unambiguous module mapping", check["summary"])

    def test_unreadable_facts_need_hardware_without_downgrading_overall(self):
        result = report.build_report(doctor(), image("jetson-orin-nano-8gb-devkit", "36.4.3"))
        for check_id in ("board.module", "board.jetson_linux"):
            check = by_id(result, check_id)
            self.assertEqual(check["outcome"], o.REQUIRES_HARDWARE)
            self.assertEqual(check["availability"], o.NOT_AVAILABLE_HERE)
        self.assertEqual(result["overall"], o.PASS)

    def test_container_release_is_scoped_to_environment(self):
        environment = {"kind": "container", "id": None, "id_inputs": [], "note": "test"}
        result = report.build_report(
            doctor("NVIDIA Jetson AGX Thor Developer Kit", "39.2", container=True),
            image("jetson-agx-thor-devkit", "39.2"),
            environment=environment,
        )
        self.assertEqual(by_id(result, "board.module")["scope"], "device")
        release = by_id(result, "board.jetson_linux")
        self.assertEqual(release["scope"], "environment")
        self.assertIn("may describe the container", release["summary"])


if __name__ == "__main__":
    unittest.main()
