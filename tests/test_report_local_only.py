import contextlib
import io
import json
import stat
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from egrit_preflight import runner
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

    def test_transport_rejects_unexpected_docker_commands(self):
        for cmd in (["docker", "buildx", "version"], ["docker", "image", "save", REF],
                    ["docker", "--context", "remote", "image", "inspect", REF],
                    ["docker", "image", "inspect", "--context"], ["docker", "run", REF]):
            with self.subTest(cmd=cmd), self.assertRaises(runner.LocalDockerUnavailable):
                runner._local_docker_argv(cmd, CONFIG)
