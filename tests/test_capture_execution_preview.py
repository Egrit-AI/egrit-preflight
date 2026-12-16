"""Capture previews at the real CLI boundary, without a Docker or host run."""

from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
import hashlib
import io
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from egrit_preflight import capture, cli

PINNED = "ubuntu:24.04@sha256:" + "1" * 64
IMAGE = ["--image", PINNED]
ENGINE = ["--engine", "model.engine", "--build-record", "build.json", "--engine-target", "target.json"]
WORKLOAD = ["--workload", "workload.json", "--assess-target", "kp-labs-serval-nano"]
ORDER = ["device-inventory", "device-container-readiness", "image", "engine", "assess"]


def run(*args, **hooks):
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(["capture", *args], out=out, err=err, **hooks)
    return code, out.getvalue(), err.getvalue()


class PreviewTests(unittest.TestCase):
    def setUp(self):
        guard = ExitStack()
        self.addCleanup(guard.close)
        for target in (
            "egrit_preflight.cli.collect_inventory", "egrit_preflight.cli.inspect_readiness",
            "egrit_preflight.cli.inspect_image", "egrit_preflight.cli.local_docker",
            "egrit_preflight.cli._environment", "egrit_preflight.cli._capture_restore",
            "egrit_preflight.cli.engine.compare", "egrit_preflight.cli.assessment_v2.assess",
            "egrit_preflight.capture.default_directory", "egrit_preflight.capture.datetime",
            "egrit_preflight.capture.footprint", "egrit_preflight.capture.write_bundle",
            "egrit_preflight.capture.paste_lines", "egrit_preflight.safe.read_small_file",
            "builtins.open", "pathlib.Path.open", "pathlib.Path.exists", "pathlib.Path.mkdir",
            "os.path.lexists", "os.path.expanduser", "socket.socket", "socket.getaddrinfo", "subprocess.Popen",
        ):
            guard.enter_context(patch(target, side_effect=AssertionError(target)))

    def preview(self, *args):
        code, out, err = run("--dry-run", "--json", *args)
        self.assertEqual((code, err), (0, ""))
        data = json.loads(out)
        self.assertEqual(data["format"], "egrit-preflight.capture-plan/1")
        self.assertIs(data["executed"], False)
        self.assertNotIn("environment", data)
        self.assertNotIn("files", data)
        self.assertEqual([row["id"] for row in data["steps"]], ORDER)
        return data

    def test_default_marks_missing_optionals_and_uses_literal_time_template(self):
        data = self.preview()
        self.assertEqual([row["selection"] for row in data["steps"]], ["selected"] * 2 + ["skipped"] * 3)
        self.assertEqual(data["output"], {"directory": "preflight-capture-<UTC time>",
                                         "directory_is_template": True, "directory_checked": False, "paste": False})
        self.assertIsNone(data["image_reference"])
        self.assertEqual(data["actions"]["local_docker_client_cleanup"], "disabled")

    def test_pinned_selection_displays_distinct_docker_endpoints_and_intents(self):
        data = self.preview(*IMAGE, *ENGINE, *WORKLOAD, "-d", "unprobed/bundle", "--paste")
        self.assertTrue(all(row["selection"] == "selected" for row in data["steps"]))
        self.assertEqual([row["docker_endpoint"] for row in data["steps"]],
                         ["configured", "configured", "system-unix-socket", None, None])
        self.assertEqual(data["image_reference"], PINNED)
        self.assertIn("unknown until execution", data["notes"][1])
        self.assertEqual(data["actions"], {"registry_metadata": "disabled", "local_image_stream": "disabled",
                                           "pull": "disabled", "container_run": "disabled",
                                           "local_docker_client_cleanup": "conditional"})
        self.assertEqual(data["output"], {"directory": "unprobed/bundle", "directory_is_template": False,
                                         "directory_checked": False, "paste": True})

    def test_supplied_nix_inputs_are_previewed_without_reading_or_sharing_paths(self):
        data = self.preview("--flake-lock", "/private/site/flake.lock",
                            "--nix-closure", "/private/site/closure.txt")
        self.assertIn("flake.lock", data["steps"][0]["intent"])
        self.assertIn("Nix store paths", data["steps"][0]["intent"])
        self.assertNotIn("/private/site", json.dumps(data))

    def test_unpinned_or_malformed_image_stays_skipped(self):
        for image in ("ubuntu:latest", "bad reference@sha256:" + "1" * 64, "ubuntu:24.04@sha256:short"):
            with self.subTest(image=image):
                data = self.preview("--image", image, *WORKLOAD)
                row = data["steps"][2]
                self.assertEqual(row["selection"], "skipped")
                self.assertIn("not pinned by digest", row["intent"])
                self.assertIsNone(row["docker_endpoint"])
                self.assertIsNone(data["image_reference"])
                self.assertEqual(data["actions"]["local_docker_client_cleanup"], "disabled")

    def test_human_preview_includes_directory_and_paste_intent_without_bundle(self):
        code, out, err = run("--dry-run", "--paste", *IMAGE)
        self.assertEqual((code, err), (0, ""))
        self.assertIn("preflight-capture-<UTC time> (path not checked)", out)
        self.assertIn("print paste-safe bundle lines if capture writes a bundle", out)
        self.assertIn("Linux system Docker socket", out)
        self.assertIn("may use a remote configured Docker endpoint", out)
        self.assertNotIn(capture.PASTE_HEADER, out)

    def test_invalid_static_combinations_are_refused_before_execution_or_io(self):
        for args, message in (
            (["--dry-run", "--restore", "-"], "--dry-run does not support --restore"),
            (["--dry-run", "--restore", "source.txt", "-d", "new"], "--dry-run does not support --restore"),
            (["--dry-run", "--restore", ""], "--dry-run does not support --restore"),
            (["--json"], "--json needs --dry-run"),
            (["--json", "--restore", "-"], "--json needs --dry-run"),
            (["--dry-run", "--engine", "engine"], "--engine needs"),
            (["--dry-run", "--build-record", "build"], "--engine needs"),
            (["--dry-run", "--workload", "w"], "--workload needs"),
            (["--dry-run", "--assess-target", "kp-labs-serval-nano"], "--workload needs"),
        ):
            with self.subTest(args=args):
                code, out, err = run(*args)
                self.assertEqual((code, out), (2, ""))
                self.assertIn(message, err)


class LiveParityTests(unittest.TestCase):
    def test_live_order_and_actual_writer_keep_capture_contract(self):
        calls, files = [], {}
        local_runner = object()
        env = {"kind": "fixture"}
        now = datetime(2026, 12, 8, 1, 2, 3, tzinfo=timezone.utc)

        def effect(label, value):
            def record(*args, **kwargs):
                calls.append(label)
                return value
            return record

        @contextmanager
        def docker():
            calls.append("enter-local-docker")
            yield local_runner
            calls.append("exit-local-docker")

        @contextmanager
        def write(path, mode):
            self.assertEqual((path.parent, mode), (Path("bundle"), "xb"))
            self.assertNotIn(path.name, files)
            buf = io.BytesIO()
            yield buf
            files[path.name] = buf.getvalue()

        with ExitStack() as stack:
            stack.enter_context(patch("os.path.lexists", side_effect=effect("path", False)))
            stack.enter_context(patch.object(Path, "exists", return_value=False))
            stack.enter_context(patch.object(Path, "mkdir", side_effect=effect("directory", None)))
            stack.enter_context(patch.object(capture, "open", write, create=True))
            stack.enter_context(patch.object(cli, "collect_inventory", side_effect=effect(ORDER[0], {})))
            stack.enter_context(patch.object(cli, "inspect_readiness", side_effect=effect(ORDER[1], {})))
            stack.enter_context(patch.object(cli, "local_docker", docker))
            image = stack.enter_context(patch.object(cli, "inspect_image", side_effect=effect("image", {})))
            compare = stack.enter_context(patch.object(cli.engine, "compare", side_effect=effect("engine", [])))
            read = stack.enter_context(patch.object(cli.safe, "read_small_file",
                                                   side_effect=effect("workload-read", b'{"format": "fixture"}')))
            assess = stack.enter_context(patch.object(cli.assessment_v2, "assess", side_effect=effect("assess", {})))
            stack.enter_context(patch.object(cli, "_environment", side_effect=effect("environment", env)))
            paste = stack.enter_context(patch.object(capture, "paste_lines", side_effect=effect("paste", ["paste"])))
            args = [*IMAGE, *ENGINE, *WORKLOAD, "-d", "bundle", "--paste"]
            hooks = {"home": "home", "now": now}
            code, out, err = run("--dry-run", "--json", *args, **hooks)
            self.assertEqual((code, err, calls), (0, "", []))
            self.assertEqual([row["id"] for row in json.loads(out)["steps"]], ORDER)
            code, out, err = run(*args, **hooks)
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(calls, ["path", *ORDER[:2], "enter-local-docker", "image", "exit-local-docker",
                                 "engine", "workload-read", "assess", "environment", "directory", "paste"])
        image.assert_called_once_with(PINNED, None, True, runner=local_runner, local_only=True)
        compare.assert_called_once_with("model.engine", "build.json", "target.json")
        read.assert_called_once_with("workload.json")
        assess.assert_called_once_with({"format": "fixture"}, "kp-labs-serval-nano")
        paste.assert_called_once_with(Path("bundle"))
        manifest = json.loads(files[capture.MANIFEST])
        self.assertEqual((manifest["format"], manifest["created_at"], manifest["environment"]),
                         (capture.FORMAT, "2026-12-08T01:02:03Z", env))
        for step in ORDER:
            self.assertEqual(manifest["steps"][step], {"ran": True, "reason": None, "file": step + ".json"})
        self.assertTrue(out.startswith(f"capture sha256:{hashlib.sha256(files[capture.SUMS]).hexdigest()} bundle\n"))
        self.assertTrue(out.endswith("paste\n"))

    def test_live_skip_reasons_and_precheck_match_existing_capture(self):
        with patch("os.path.lexists", side_effect=[True, False]), patch.object(Path, "exists", return_value=False), \
             patch.object(cli, "collect_inventory", return_value={}) as inventory, \
             patch.object(cli, "inspect_readiness", return_value={}), patch.object(cli, "inspect_image") as image, \
             patch.object(cli.engine, "compare", side_effect=ValueError("invalid fixture")), \
             patch.object(capture, "write_bundle", return_value=("sha256:fixture", [Path("bundle")])) as writer:
            args = ["-d", "bundle", "--image", "ubuntu:24.04", *ENGINE]
            code, out, err = run(*args, home="home", environment={})
            self.assertEqual((code, out), (2, ""))
            self.assertIn("already exists", err)
            inventory.assert_not_called()
            writer.assert_not_called()
            code, out, err = run(*args, home="home", environment={})
        self.assertEqual((code, err), (0, ""))
        image.assert_not_called()
        skipped = writer.call_args.args[2]
        self.assertIn("the image reference is not pinned by digest", skipped["image"]["reason"])
        self.assertEqual(skipped["engine"], capture.not_run("an input could not be read: invalid fixture"))
        self.assertEqual(skipped["assess"], capture.not_run("not requested: give --workload and --assess-target"))
        self.assertNotIn("capture-plan", out)

    def test_ordinary_restore_keeps_its_dispatch_and_output(self):
        with patch.object(cli.safe, "read_small_file", return_value=b"fixture") as read, \
             patch.object(capture, "restore", return_value="sha256:fixture") as restore:
            code, out, err = run("--restore", "copy.txt", "-d", "restored")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("restored; every file agrees with SHA256SUMS", out)
        read.assert_called_once_with("copy.txt", limit=4 * capture.MAX_RESTORE_BYTES)
        restore.assert_called_once_with("fixture", "restored")
