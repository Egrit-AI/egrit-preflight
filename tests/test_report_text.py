"""What a report file can carry to a terminal."""

import unittest

from egrit_preflight import report
from egrit_preflight.doctor import run_doctor
from egrit_preflight.image import inspect_image
from egrit_preflight.report import dumps
from tests.fakes import DIGEST, INFO_ARM, FakeRunner, docker_ok, local_linux_image_inspect, ok


class ReportText(unittest.TestCase):
    def test_report_json_is_ascii_so_cat_cannot_drive_the_terminal(self):
        # Prevents C1 controls and bidi overrides, which JSON does not escape by default, reaching a terminal.
        text = dumps({"image": {"note": "\x9b31m\u202eEVIL\x1b]0;t\x07 caf\u00e9"}})
        self.assertTrue(text.isascii())
        self.assertIn("\\u009b", text)
        self.assertIn("\\u202e", text)


    def test_built_report_does_not_share_mutable_evidence(self):
        def build_inputs():
            doc = run_doctor(FakeRunner(docker_ok(INFO_ARM)), "Linux", "aarch64")
            inspected = ok(local_linux_image_inspect("arm64", ["CUDA_VERSION=12.6"]))
            runner = FakeRunner([(("docker", "image", "inspect"), inspected)])
            image = inspect_image(f"offline-test.invalid/app@{DIGEST}", runner=runner, local_only=True)
            return doc, image

        def mutate_command(doc, _image, _sibling):
            next(c["command"] for c in doc["checks"] if "command" in c)["argv"].append("later")

        for name, mutate in (
            ("daemon", lambda doc, _, __: doc["docker"].update(daemon_version="later")),
            ("image", lambda _, image, __: image["declared_dependencies"]["env"].update(CUDA_VERSION="13.0")),
            ("command", mutate_command),
            ("sibling", lambda _, __, sibling: sibling["limitations"].append("later")),
        ):
            with self.subTest(evidence=name):
                doc, image = build_inputs()
                env = {"SOURCE_DATE_EPOCH": "0"}
                first = report.build_report(doc, image, env=env)
                sibling = report.build_report(doc, image, env=env)
                before = dumps(first)
                original_limits = list(report.STANDING_LIMITS)
                try:
                    mutate(doc, image, sibling)
                    self.assertEqual(dumps(first), before)
                finally:
                    report.STANDING_LIMITS[:] = original_limits


if __name__ == "__main__":
    unittest.main()
