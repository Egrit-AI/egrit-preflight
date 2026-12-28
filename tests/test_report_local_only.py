import contextlib
import io
import json
import stat
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from dataclasses import FrozenInstanceError

from egrit_preflight import doctor, image, runner
from egrit_preflight.cli import main
from tests.fakes import DIGEST, INFO_ARM, bad, local_linux_image_inspect, ok

REF = f"offline-test.invalid/app@{DIGEST}"
CONFIG = "/tmp/private-test-docker-config"


def endpoint(path):
    mode = stat.S_IFDIR | 0o755 if path == "/run" else stat.S_IFSOCK | 0o660
    return SimpleNamespace(st_uid=0, st_mode=mode)


class LocalReport(unittest.TestCase):
    def test_untrusted_selection_refused_before_any_process_or_output(self):
        cases = [(key, {key: "remote.example"}, endpoint) for key in runner.DOCKER_SELECTORS]
        cases += [
            ("symlink", {}, lambda path: endpoint(path) if path == "/run" else
             SimpleNamespace(st_uid=0, st_mode=stat.S_IFLNK | 0o777)),
            ("non-root", {}, lambda path: endpoint(path) if path == "/run" else
             SimpleNamespace(st_uid=500, st_mode=stat.S_IFSOCK | 0o660)),
            ("unsafe-parent", {}, lambda path: endpoint(path) if path != "/run" else
             SimpleNamespace(st_uid=0, st_mode=stat.S_IFDIR | 0o777)),
            ("regular-file", {}, lambda path: endpoint(path) if path == "/run" else
             SimpleNamespace(st_uid=0, st_mode=stat.S_IFREG | 0o660)),
            ("world-writable socket", {}, lambda path: endpoint(path) if path == "/run" else
             SimpleNamespace(st_uid=0, st_mode=stat.S_IFSOCK | 0o666)),
        ]
        for name, env, stub in cases:
            with self.subTest(name=name), patch.object(runner, "sys", SimpleNamespace(platform="linux")), \
                 patch.object(runner, "os", SimpleNamespace(environ=env, lstat=stub)), \
                 patch.object(runner, "run") as process, patch.object(runner, "tempfile") as scratch:
                out, err = io.StringIO(), io.StringIO()
                self.assertEqual(main(["report", "--local-only", "--image", REF], out, err), 2)
                self.assertFalse(out.getvalue())
                self.assertIn("--local-only", err.getvalue())
                process.assert_not_called()
                scratch.TemporaryDirectory.assert_not_called()

    def test_non_linux_is_refused_before_inspecting_the_socket(self):
        with patch.object(runner, "sys", SimpleNamespace(platform="darwin")), \
             patch.object(runner, "os") as os_stub, patch.object(runner, "run") as process, \
             patch.object(runner, "tempfile") as scratch:
            out, err = io.StringIO(), io.StringIO()
            self.assertEqual(main(["report", "--local-only", "--image", REF], out, err), 2)
            self.assertFalse(out.getvalue())
            self.assertIn("needs a Linux system Docker socket", err.getvalue())
            os_stub.lstat.assert_not_called()
            scratch.TemporaryDirectory.assert_not_called()
            process.assert_not_called()

    def test_illegal_flags_are_refused_before_docker_scope(self):
        for options in ([], ["--image", "scratch:latest"], ["--image", REF, "--pull"],
                        ["--image", REF, "--smoke", "--yes"], ["--image", REF, "--allow-mutable"]):
            with self.subTest(options=options), patch("egrit_preflight.cli.local_docker") as scope:
                out, err = io.StringIO(), io.StringIO()
                self.assertEqual(main(["report", "--local-only", *options], out, err), 2)
                scope.assert_not_called()
                self.assertFalse(out.getvalue())

    def test_declared_client_is_pinned_on_hit_retry_and_miss(self):
        for kind in ("hit", "retry", "miss"):
            calls = []
            def subprocess_stub(argv, timeout, env):
                calls.append((argv, env))
                self.assertEqual(argv[:5], ["/usr/bin/docker", "--config", CONFIG, "--host", "unix:///run/docker.sock"])
                self.assertEqual(env, {"HOME": CONFIG, "PATH": "/usr/bin:/bin", "LC_ALL": "C"})
                cmd = argv[5:]
                if cmd == ["--version"]:
                    result = ok("Docker version 27.0.1")
                elif cmd == ["info", "--format", "{{json .}}"]:
                    result = ok(INFO_ARM)
                elif cmd[:2] == ["image", "inspect"]:
                    result = ok(local_linux_image_inspect("arm64", ["CUDA_VERSION=12.6"])) if (
                        kind == "hit" or (kind == "retry" and "--platform" in cmd)) else bad("missing")
                else:
                    self.fail(cmd)
                result.argv = argv
                return result
            with self.subTest(kind=kind), patch.object(runner, "sys", SimpleNamespace(platform="linux")), \
                 patch.object(runner, "os", SimpleNamespace(environ={"HTTP_PROXY": "fixture.invalid"}, lstat=endpoint)), \
                 patch.object(runner, "tempfile", SimpleNamespace(TemporaryDirectory=lambda **_: contextlib.nullcontext(CONFIG))), \
                 patch.object(runner, "run", side_effect=subprocess_stub):
                out, err = io.StringIO(), io.StringIO()
                self.assertEqual(main(["report", "--json", "--local-only", "--image", REF, "--strict"], out, err), 3,
                                 err.getvalue())
                report = json.loads(out.getvalue())
                checks = {c["id"]: c["outcome"] for c in report["checks"]}
                self.assertEqual(checks["image.manifest"], "UNKNOWN" if kind == "miss" else "PASS")
                self.assertEqual(checks["image.provenance"], "UNKNOWN")
                self.assertEqual(checks["docker.buildx"], "UNKNOWN")
                self.assertEqual(checks["jetson.gpu"], "REQUIRES_HARDWARE")
                self.assertFalse(report["hardware_verified"])
                self.assertNotIn(CONFIG, out.getvalue())
                self.assertIn("unix:///run/docker.sock", out.getvalue())
                self.assertEqual(len(calls), 3 if kind == "hit" else 4)


    def test_validated_local_receipt_is_immutable_bound_and_redacts_config(self):
        logical = ["docker", "--version"]
        def subprocess_stub(argv, timeout, env):
            return runner.CmdResult(list(argv), 0, "Docker version 27.0.1, build " + CONFIG,
                                    "private " + CONFIG)
        with patch.object(runner, "sys", SimpleNamespace(platform="linux")), \
             patch.object(runner, "os", SimpleNamespace(environ={}, lstat=endpoint)), \
             patch.object(runner, "tempfile", SimpleNamespace(TemporaryDirectory=lambda **_: contextlib.nullcontext(CONFIG))), \
             patch.object(runner, "run", side_effect=subprocess_stub), runner.local_docker() as call:
            receipt = call(logical)
        logical[-1] = "other"
        requested = ("docker", "--version")
        self.assertEqual(receipt.logical_argv, requested)
        self.assertTrue(runner.bound_docker_request(receipt, requested, local_only=True))
        self.assertFalse(runner.bound_docker_request(receipt, requested))
        self.assertFalse(runner.bound_docker_request(receipt, ("docker", "info"), local_only=True))
        with self.assertRaises(FrozenInstanceError):
            receipt.logical_argv = ("docker", "other")
        bound = doctor._bound_result(receipt, requested, local_only=True)
        self.assertIs(bound, receipt)
        self.assertIn(CONFIG, receipt.stdout)
        self.assertNotIn(CONFIG, str(bound.record()))
        self.assertEqual(bound.record()["argv"], ["/usr/bin/docker", "--host", "unix:///run/docker.sock", "--version"])

    def test_untrusted_or_mutated_physical_receipts_are_not_relabelled(self):
        logical = ["docker", "image", "inspect", REF]
        for variant in ("empty", "wrong_prefix", "wrong_endpoint", "wrong_config", "wrong_reference",
                        "mutated_request", "nontext_argv", "bool_code", "nontext_stdout",
                        "nontext_stderr", "nonbool_flag", "none_result"):
            with self.subTest(variant=variant):
                def subprocess_stub(argv, timeout, env):
                    receipt = runner.CmdResult(list(argv), 0, local_linux_image_inspect("arm64"))
                    if variant == "empty":
                        receipt.argv = []
                    elif variant == "wrong_prefix":
                        receipt.argv[0] = "other"
                    elif variant == "wrong_endpoint":
                        receipt.argv[4] = "tcp://other.invalid"
                    elif variant == "wrong_config":
                        receipt.argv[2] = "other"
                    elif variant == "wrong_reference":
                        receipt.argv[-1] = "other"
                    elif variant == "mutated_request":
                        argv[-1] = "other"
                        receipt.argv = argv
                    elif variant == "nontext_argv":
                        receipt.argv[-1] = None
                    elif variant == "bool_code":
                        receipt.returncode = False
                    elif variant == "nontext_stdout":
                        receipt.stdout = b"synthetic"
                    elif variant == "nontext_stderr":
                        receipt.stderr = None
                    elif variant == "nonbool_flag":
                        receipt.timed_out = 0
                    elif variant == "none_result":
                        return None
                    return receipt
                with patch.object(runner, "sys", SimpleNamespace(platform="linux")), \
                     patch.object(runner, "os", SimpleNamespace(environ={}, lstat=endpoint)), \
                     patch.object(runner, "tempfile", SimpleNamespace(TemporaryDirectory=lambda **_: contextlib.nullcontext(CONFIG))), \
                     patch.object(runner, "run", side_effect=subprocess_stub), runner.local_docker() as call:
                    self.assertIsNone(call(logical))

    def test_plain_lookalike_receipts_do_not_gain_scoped_provenance(self):
        requested = ("docker", "image", "inspect", REF)
        for prefix in (("/usr/bin/docker", "--host", "unix:///run/docker.sock"),
                       ("/usr/bin/docker", "--host", "tcp://other.invalid"),
                       ("docker", "--host", "unix:///run/docker.sock")):
            with self.subTest(prefix=prefix):
                receipt = runner.CmdResult(list(prefix + requested[1:]), 0, local_linux_image_inspect("arm64"))
                self.assertFalse(runner.bound_docker_request(receipt, requested, local_only=True))
                self.assertFalse(image._local_inspect_receipt(receipt, requested, local_only=True))
                self.assertIsNone(doctor._bound_result(receipt, requested, local_only=True))
        for sequence in (list, tuple):
            receipt = runner.CmdResult(sequence(requested), 0, local_linux_image_inspect("arm64"))
            self.assertTrue(image._local_inspect_receipt(receipt, requested, local_only=True))
            self.assertTrue(image._local_inspect_receipt(receipt, requested))


    def _local_report_with_metadata(self, daemon_info, image_info):
        def subprocess_stub(argv, timeout, env):
            cmd = argv[5:]
            if cmd == ["--version"]:
                stdout = "Docker version 27.0.1, build " + CONFIG
            elif cmd == ["info", "--format", "{{json .}}"]:
                stdout = json.dumps(daemon_info).replace("/", "\\/")
            elif cmd[:2] == ["image", "inspect"]:
                stdout = json.dumps(image_info).replace("/", "\\/")
            else:
                self.fail(cmd)
            return runner.CmdResult(list(argv), 0, stdout)
        with patch.object(runner, "sys", SimpleNamespace(platform="linux")), \
             patch.object(runner, "os", SimpleNamespace(environ={}, lstat=endpoint)), \
             patch.object(runner, "tempfile", SimpleNamespace(TemporaryDirectory=lambda **_: contextlib.nullcontext(CONFIG))), \
             patch.object(runner, "run", side_effect=subprocess_stub):
            out, err = io.StringIO(), io.StringIO()
            self.assertEqual(main(["report", "--json", "--local-only", "--image", REF, "--strict"], out, err), 3)
            self.assertNotIn(CONFIG, out.getvalue())
            self.assertNotIn(CONFIG, err.getvalue())
            return json.loads(out.getvalue())

    def test_private_config_path_cannot_be_a_daemon_identity(self):
        for field in ("ServerVersion", "Architecture", "OSType"):
            with self.subTest(field=field):
                info = json.loads(INFO_ARM)
                info[field] = CONFIG
                report = self._local_report_with_metadata(info, json.loads(local_linux_image_inspect("arm64")))
                checks = {c["id"]: c for c in report["checks"]}
                self.assertEqual(checks["docker.daemon"]["outcome"], "UNKNOWN")
                self.assertEqual(checks["arm64.execution"]["outcome"], "UNKNOWN")
                self.assertTrue(checks["docker.daemon"]["command"]["output_omitted"])
                self.assertNotIn("stdout", checks["docker.daemon"]["command"])
                self.assertNotIn("stderr", checks["docker.daemon"]["command"])
                self.assertIn("unix:///run/docker.sock", checks["docker.daemon"]["command"]["argv"])

    def test_private_config_path_cannot_be_projected_from_local_image_labels(self):
        for labels in ({"org.opencontainers.image.version": CONFIG},
                       {CONFIG + "/cuda": "synthetic"},
                       {"org.opencontainers.image.version": "x" * 90 + CONFIG}):
            with self.subTest(labels=labels):
                data = json.loads(local_linux_image_inspect("arm64"))
                data[0]["Config"]["Labels"] = labels
                report = self._local_report_with_metadata(json.loads(INFO_ARM), data)
                checks = {c["id"]: c for c in report["checks"]}
                self.assertEqual(checks["docker.daemon"]["outcome"], "PASS")
                self.assertEqual(checks["image.manifest"]["outcome"], "UNKNOWN")
                self.assertEqual(checks["image.architecture"]["outcome"], "UNKNOWN")
                self.assertIn("unix:///run/docker.sock", checks["image.manifest"]["command"]["argv"])

    def test_unrelated_or_ordinary_metadata_keeps_existing_semantics(self):
        info = json.loads(INFO_ARM)
        info["OperatingSystem"] = CONFIG  # not projected as raw text
        data = json.loads(local_linux_image_inspect("arm64"))
        data[0]["Config"]["Labels"] = {"unrelated.label": CONFIG, "org.opencontainers.image.version": "12.6"}
        report = self._local_report_with_metadata(info, data)
        checks = {c["id"]: c for c in report["checks"]}
        self.assertEqual(checks["docker.daemon"]["outcome"], "PASS")
        self.assertEqual(checks["image.manifest"]["outcome"], "PASS")

        # A similarly spelled value in an ordinary receipt has no scoped private-path provenance.
        data[0]["Config"]["Labels"] = {"org.opencontainers.image.version": CONFIG}
        def fake(argv, timeout):
            return runner.CmdResult(list(argv), 0, json.dumps(data))
        with patch.object(image.hostmod, "jetson_release_readable", return_value=False):
            ordinary = image.inspect_image(REF, runner=fake, local_only=True)
        self.assertEqual(ordinary["declared_dependencies"]["labels"]["org.opencontainers.image.version"], CONFIG)

    def test_transport_rejects_unexpected_docker_commands(self):
        for cmd in (["docker", "buildx", "version"], ["docker", "image", "save", REF],
                    ["docker", "--context", "remote", "image", "inspect", REF],
                    ["docker", "image", "inspect", "--context"], ["docker", "run", REF]):
            with self.subTest(cmd=cmd), self.assertRaises(runner.LocalDockerUnavailable):
                runner._local_docker_argv(cmd, CONFIG)
