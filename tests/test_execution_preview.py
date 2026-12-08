"""Report previews against the actual CLI, with execution boundaries denied."""

from contextlib import ExitStack, contextmanager
import io
import json
import os
import unittest
from unittest.mock import patch

from egrit_preflight import cli


PINNED = "ubuntu:24.04@sha256:" + "1" * 64


def run(*args, **kwargs):
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(list(args), out=out, err=err, **kwargs)
    return code, out.getvalue(), err.getvalue()


class PreviewTests(unittest.TestCase):
    def setUp(self):
        guard = ExitStack()
        self.addCleanup(guard.close)
        for target in (
            "egrit_preflight.cli.run_doctor", "egrit_preflight.cli.inspect_image",
            "egrit_preflight.cli.run_smoke", "egrit_preflight.cli.local_docker",
            "egrit_preflight.cli._environment", "egrit_preflight.report.build_report",
            "egrit_preflight.report.timestamp", "egrit_preflight.safe.read_small_file",
            "egrit_preflight.safe.output_path_problem", "egrit_preflight.safe.write_private",
            "builtins.open", "pathlib.Path.open", "pathlib.Path.mkdir", "socket.socket",
            "socket.getaddrinfo", "subprocess.Popen",
        ):
            guard.enter_context(patch(target, side_effect=AssertionError(target)))
        guard.enter_context(patch.dict(os.environ, {"EGRIT_PREFLIGHT_DEBUG": "1", "SOURCE_DATE_EPOCH": "invalid"}))

    def preview(self, *args):
        code, out, err = run("report", "--dry-run", "--json", *args)
        self.assertEqual((code, err), (0, ""))
        result = json.loads(out)
        self.assertEqual(result["format"], "egrit-preflight.report-plan/1")
        self.assertIs(result["executed"], False)
        self.assertNotIn("checks", result)
        return result

    def test_doctor_only_and_no_pull_without_smoke(self):
        result = self.preview("--pull", "--target", "not-opened.json")
        self.assertEqual([step["id"] for step in result["steps"]], ["doctor"])
        self.assertEqual(result["docker_endpoint"], "configured")
        self.assertIn("remote", result["docker_note"])
        self.assertIs(result["target_input_requested"], True)
        self.assertEqual(result["output"], {"file": None, "file_checked": False, "stdout": "json"})
        self.assertIn("--pull has no effect without --smoke.", result["notes"])

    def test_local_only_preview_is_metadata_only_and_does_not_check_output(self):
        result = self.preview("--local-only", "--image", PINNED, "-o", "unprobed/report.json")
        self.assertEqual(result["docker_endpoint"], "system-unix-socket")
        self.assertIn("temporary client", result["docker_note"])
        self.assertEqual([step["id"] for step in result["steps"]], ["doctor", "image"])
        image = result["steps"][1]
        self.assertEqual((image["registry_metadata"], image["pull"], image["container_run"]),
                         ("disabled", "disabled", "disabled"))
        self.assertEqual(result["output"], {"file": "unprobed/report.json", "file_checked": False, "stdout": "json"})

    def test_smoke_preview_preserves_order_and_only_smoke_can_pull(self):
        for pull in ([], ["--pull"]):
            with self.subTest(pull=pull):
                result = self.preview("--image", PINNED, "--smoke", "--yes", "--timeout", "12", *pull)
                self.assertEqual([step["id"] for step in result["steps"]], ["doctor", "image", "smoke"])
                image, smoke = result["steps"][1:]
                self.assertEqual((image["registry_metadata"], image["pull"]), ("conditional", "disabled"))
                self.assertEqual(smoke["pull"], "conditional" if pull else "disabled")
                self.assertEqual((smoke["container_run"], smoke["cleanup"]), ("conditional", "conditional"))
                self.assertEqual(smoke["timeout_seconds"], 12.0)

    def test_preview_disables_smoke_actions_on_known_argument_refusals(self):
        cases = (
            ("bad reference", [], "reference.valid"),
            (PINNED, ["--test", "python-import"], "smoke.module"),
            (PINNED, ["--test", "python-import", "--module", "not a module"], "smoke.module"),
            ("ubuntu:24.04", [], "reference.pinned"),
        )
        for image, extra, reason in cases:
            with self.subTest(image=image, extra=extra):
                smoke = self.preview("--image", image, "--smoke", "--yes", "--pull", *extra)["steps"][-1]
                self.assertEqual(smoke["blocked_reason"], reason)
                self.assertEqual((smoke["pull"], smoke["container_run"], smoke["cleanup"]),
                                 ("disabled", "disabled", "disabled"))

    def test_preview_allows_mutable_opt_in_and_valid_module_conditionally(self):
        smoke = self.preview("--image", "ubuntu:24.04", "--smoke", "--yes", "--allow-mutable",
                             "--pull", "--test", "python-import", "--module", "os.path")["steps"][-1]
        self.assertIsNone(smoke["blocked_reason"])
        self.assertEqual((smoke["pull"], smoke["container_run"], smoke["cleanup"]),
                         ("conditional", "conditional", "conditional"))

    def test_invalid_report_usage_never_starts_a_plan_or_checks(self):
        for args, message in (
            (["--smoke", "--image", PINNED], "needs --image and --yes"),
            (["--local-only", "--image", "ubuntu:24.04"], "needs a digest-pinned"),
            (["--local-only", "--image", PINNED, "--pull"], "forbids --smoke, --pull"),
            (["--local-only", "--image", PINNED, "--smoke", "--yes"], "forbids --smoke, --pull"),
        ):
            with self.subTest(args=args):
                code, out, err = run("report", "--dry-run", "--json", *args)
                self.assertEqual((code, out), (2, ""))
                self.assertIn(message, err)

    def test_human_preview_labels_conditional_cleanup_and_unchecked_output(self):
        code, out, err = run("report", "--dry-run", "--image", PINNED, "--smoke", "--yes", "-o", "new.json")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("Report plan only", out)
        self.assertIn("container cleanup: conditional", out)
        self.assertIn("new.json (path not checked)", out)
        self.assertLess(out.index("doctor:"), out.index("image:"))
        self.assertLess(out.index("image:"), out.index("smoke:"))


class PreviewLiveAgreementTests(unittest.TestCase):
    def test_live_steps_follow_the_same_order_and_preserve_output(self):
        cases = (
            ([], [], ["doctor"]),
            (["--image", PINNED, "--pull"], [], ["doctor", "image"]),
            (["--image", PINNED, "--smoke", "--yes", "--pull"], [], ["doctor", "image", "smoke"]),
            (["--image", PINNED, "--local-only"], ["enter", "exit"], ["doctor", "image"]),
        )
        for args, context, expected in cases:
            with self.subTest(args=args):
                calls = []
                incoming_runner, local_runner = object(), object()
                local_only = bool(context)

                def effect(step):
                    def call(*_args, **kw):
                        calls.append(step)
                        self.assertIs(kw.get("runner"), local_runner if local_only else incoming_runner)
                        self.assertEqual(kw.get("local_only"), True if local_only else None)
                        return {"step": step}
                    return call

                @contextmanager
                def docker():
                    calls.append("enter")
                    yield local_runner
                    calls.append("exit")

                def build(doctor, image, smoke, target, environment):
                    calls.append("assemble")
                    self.assertEqual([part["step"] for part in (doctor, image, smoke) if part], expected)
                    return {"checks": [], "opaque_report": 123}

                with patch.object(cli, "run_doctor", side_effect=effect("doctor")), \
                     patch.object(cli, "inspect_image", side_effect=effect("image")), \
                     patch.object(cli, "run_smoke", side_effect=effect("smoke")), \
                     patch.object(cli, "local_docker", docker), \
                     patch.object(cli.reportmod, "build_report", side_effect=build):
                    preview_code, preview_out, _ = run("report", "--dry-run", "--json", *args)
                    self.assertEqual(preview_code, 0)
                    self.assertEqual(calls, [])
                    self.assertEqual([row["id"] for row in json.loads(preview_out)["steps"]], expected)
                    code, out, err = run("report", "--json", *args, runner=incoming_runner, environment={})
                self.assertEqual((code, err), (0, ""))
                self.assertEqual(json.loads(out), {"checks": [], "opaque_report": 123})
                wanted = ([context[0], *expected, context[1]] if local_only else expected) + ["assemble"]
                self.assertEqual(calls, wanted)

    def test_live_report_checks_output_path_before_checks_and_writes_once(self):
        calls = []

        def effect(label, value):
            def record(*_args, **_kw):
                calls.append(label)
                return value
            return record

        with patch.object(cli.safe, "output_path_problem", side_effect=effect("path", None)) as path, \
             patch.object(cli, "run_doctor", side_effect=effect("doctor", {"checks": []})), \
             patch.object(cli.reportmod, "build_report", side_effect=effect("assemble", {"checks": []})), \
             patch.object(cli.safe, "write_private", side_effect=effect("write", None)) as write:
            code, preview, err = run("report", "--dry-run", "--json", "-o", "intent.json")
            self.assertEqual((code, err), (0, ""))
            self.assertEqual(calls, [])
            self.assertIs(json.loads(preview)["output"]["file_checked"], False)
            code, report, err = run("report", "--json", "-o", "intent.json", environment={})
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(calls, ["path", "doctor", "assemble", "write"])
        path.assert_called_once_with("intent.json")
        write.assert_called_once_with("intent.json", report)

    def test_earlier_report_failures_do_not_gate_smoke(self):
        failed = {"checks": [{"id": "test", "outcome": "FAIL"}]}
        with patch.object(cli, "run_doctor", return_value=failed), \
             patch.object(cli, "inspect_image", return_value=failed), \
             patch.object(cli, "run_smoke", return_value={"checks": []}) as smoke, \
             patch.object(cli.reportmod, "build_report", return_value=failed):
            code, out, _ = run("report", "--json", "--image", PINNED, "--smoke", "--yes", environment={})
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out), failed)
        smoke.assert_called_once()
