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

    def test_release_comparison_accepts_one_prefix_only(self):
        for declared in ("36.4", "r36.4", "R36.4"):
            with self.subTest(declared=declared):
                result = report.build_report(doctor(release="36.4.7"), image(release=declared))
                self.assertIn("matches declared target", by_id(result, "board.jetson_linux")["summary"])
        for declared in ("rr36.4", "RR36.4", "rR36.4", "r 36.4", "36..4", "３６.４"):
            with self.subTest(declared=declared):
                result = report.build_report(doctor(release="36.4.7"), image(release=declared))
                check = by_id(result, "board.jetson_linux")
                self.assertIn("not compared", check["summary"])
                self.assertNotIn("matches declared target", check["summary"])
                self.assertEqual(check["evidence"], o.OBSERVED)

    def test_malformed_observed_release_is_not_compared(self):
        for observed in ("rr36.4.7", "not-a-version"):
            with self.subTest(observed=observed):
                result = report.build_report(doctor(release=observed), image(release="36.4"))
                check = by_id(result, "board.jetson_linux")
                self.assertIn("not compared", check["summary"])
                self.assertIn("observed release was not numeric", check["summary"])

    def test_missing_or_malformed_doctor_environment_does_not_crash_scope(self):
        environment = {"kind": "unknown", "id": None, "id_inputs": [], "note": "test"}
        for visible in (None, [], "not a mapping", 7, {}):
            with self.subTest(visible=visible):
                data = doctor()
                data["environment"] = visible
                result = report.build_report(data, environment=environment)
                release = by_id(result, "board.jetson_linux")
                self.assertEqual(release["outcome"], o.REQUIRES_HARDWARE)
                self.assertEqual(release["scope"], "unknown")
                self.assertFalse(result["hardware_verified"])

    def test_unknown_container_status_never_promotes_the_release_to_device(self):
        for value in (None, "false", 0):
            with self.subTest(value=value):
                data = doctor(release="36.4.7", container=value)
                result = report.build_report(data, image(release="36.4"), environment={"kind": "unknown"})
                release = by_id(result, "board.jetson_linux")
                self.assertEqual(release["scope"], "unknown")
                self.assertIn("container status is unknown", release["summary"])
        result = report.build_report(doctor(release="36.4.7"), image(release="36.4"),
                                     environment={"kind": "host"})
        self.assertEqual(by_id(result, "board.jetson_linux")["scope"], "device")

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
