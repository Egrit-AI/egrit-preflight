"""Container isolation and process handling: volumes, runtime, output flooding, cleanup, what image output may decide."""

import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from egrit_preflight.runner import MAX_CAPTURE, CmdResult, run
from egrit_preflight.smoke import MAX_VOLUMES, _remove, build_run_argv, declared_volumes, run_smoke
from tests.fakes import DIGEST, FakeRunner, bad, inspect_rule, ok

DAEMON = (("docker", "info"), ok("27.0.1"))
PINNED = f"ubuntu@{DIGEST}"


def by_id(r, cid):
    return next(c for c in r["checks"] if c["id"] == cid)


def smoke_runner(run_result, volumes="null", extra=()):
    return FakeRunner([DAEMON, (("docker", "run"), run_result), (("docker", "rm"), ok()), inspect_rule(volumes=volumes), *extra])


class Runner(unittest.TestCase):
    def test_run_and_stream_release_owned_pipes(self):
        processes = []
        real_popen = subprocess.Popen

        def record_process(*args, **kwargs):
            proc = real_popen(*args, **kwargs)
            processes.append(proc)
            self.addCleanup(proc.stdout.close)
            self.addCleanup(proc.stderr.close)
            return proc

        with mock.patch("egrit_preflight.runner.subprocess.Popen", side_effect=record_process):
            ok = run([sys.executable, "-c", "print('ok')"], 10)
            timeout = run([sys.executable, "-c", "import time; time.sleep(10)"], 0.1)
            result, value = run.stream(
                [sys.executable, "-c", "import sys; print('data'); print('diagnostic', file=sys.stderr)"],
                lambda stdout: stdout.read(), timeout=10)
        self.assertEqual((ok.stdout, ok.returncode), ("ok\n", 0))
        self.assertEqual((timeout.timed_out, timeout.returncode), (True, 124))
        self.assertEqual((result.stderr, result.returncode, value), ("diagnostic\n", 0, b"data\n"))
        self.assertEqual(len(processes), 3)
        for proc in processes:
            self.assertTrue(proc.stdout.closed)
            self.assertTrue(proc.stderr.closed)

    def test_a_flooding_process_is_cut_off_and_memory_stays_small(self):
        flood = "import sys\nwhile True: sys.stdout.write('x'*100000); sys.stderr.write('y'*100000)"
        t = time.monotonic()
        r = run([sys.executable, "-c", flood], 2, limit=4096)
        self.assertTrue(r.timed_out)
        self.assertEqual(r.returncode, 124)
        self.assertLessEqual(len(r.stdout), 4096)
        self.assertLessEqual(len(r.stderr), 4096)
        self.assertTrue(r.truncated)
        self.assertLess(time.monotonic() - t, 10)

    def test_large_finite_output_is_truncated_but_the_exit_status_is_kept(self):
        r = run([sys.executable, "-c", "import sys; sys.stdout.write('z'*3000000); sys.exit(7)"], 20, limit=1000)
        self.assertEqual((r.returncode, len(r.stdout), r.truncated, r.timed_out), (7, 1000, True, False))
        self.assertTrue(r.record()["output_truncated"])

    def test_normal_output_is_not_marked_truncated(self):
        r = run([sys.executable, "-c", "print('hi'); import sys; print('err', file=sys.stderr)"], 20)
        self.assertEqual((r.stdout, r.stderr, r.returncode, r.truncated), ("hi\n", "err\n", 0, False))
        self.assertNotIn("output_truncated", r.record())
        self.assertEqual(MAX_CAPTURE, 1024 * 1024)

    def test_stdin_is_closed_so_a_command_cannot_wait_for_input(self):
        r = run([sys.executable, "-c", "import sys; print(repr(sys.stdin.read()))"], 10)
        self.assertEqual(r.stdout.strip(), "''")

    def test_missing_and_non_executable_commands_are_results_not_crashes(self):
        r = run(["/no/such/command-xyz"], 5)
        self.assertEqual((r.returncode, r.not_found), (127, True))
        f = Path(tempfile.mkdtemp()) / "notexec"
        f.write_text("#!/bin/sh\n")
        os.chmod(f, 0o644)
        if os.geteuid() != 0:  # root can execute anything with an interpreter line
            r = run([str(f)], 5)
            self.assertEqual(r.returncode, 126)

    def test_binary_output_is_decoded_not_fatal(self):
        r = run([sys.executable, "-c", "import sys; sys.stdout.buffer.write(b'\\xff\\xfeok')"], 10)
        self.assertIn("ok", r.stdout)


class Volumes(unittest.TestCase):
    def vols(self, text, **kw):
        fake = FakeRunner([inspect_rule(volumes=text)])
        return declared_volumes(PINNED, fake), fake

    def test_explicit_null_and_empty_map_mean_no_volumes(self):
        for text in ("null", "{}"):
            (v, why), _ = self.vols(text)
            self.assertEqual((v, why), ([], None), text)

    def test_volume_inspect_requires_complete_typed_receipts(self):
        for platform in ("linux/arm64", "linux/amd64"):
            prefix = '"linux" "amd64" ' if platform == "linux/amd64" else ""
            output = prefix + '{"/data":{}}'
            for changes in ({}, {"returncode": False}, {"returncode": 0.0},
                            {"not_found": True}, {"not_found": None}, {"not_found": 0},
                            {"timed_out": True}, {"timed_out": None}, {"timed_out": 0},
                            {"truncated": True}, {"truncated": None}, {"truncated": 0},
                            {"stdout": None}, {"stdout": output.encode()}, {"stderr": None},
                            {"stderr": b"bad"}, {"stdout": prefix}, {"stdout": prefix + "  "}):
                with self.subTest(platform=platform, changes=changes):
                    result = CmdResult([], **{"returncode": 0, "stdout": output, **changes})
                    calls = []
                    def runner(argv, timeout):
                        calls.append(list(argv))
                        result.argv = list(argv)
                        return result
                    expected = (None, "unreadable") if changes else (["/data"], None)
                    self.assertEqual(declared_volumes(PINNED, runner, platform=platform), expected)
                    self.assertEqual(len(calls), 1)

    def test_volume_inspection_command_identity_before_parse_or_fallback(self):
        for platform in ("linux/arm64", "linux/amd64"):
            output = ('"linux" "amd64" ' if platform == "linux/amd64" else "") + '{"/data":{}}'
            for prior_failure in (False, True):
                for kind in ("other-reference", "other-format", "other-platform",
                             "unqualified", "empty", "text", "nontext", "mutated", "no-record",
                             "unbound-failure"):
                    with self.subTest(platform=platform, prior_failure=prior_failure, kind=kind):
                        calls = []
                        def runner(argv, timeout):
                            calls.append(list(argv))
                            if prior_failure and len(calls) == 1:
                                return CmdResult(tuple(argv), 1, stderr="unknown flag: --platform")
                            observed = CmdResult(list(argv), 0, output)
                            if kind == "other-reference":
                                observed.argv[-1] = "other:latest"
                            elif kind == "other-format":
                                observed.argv[argv.index("--format") + 1] = "{{.RepoTags}}"
                            elif kind == "other-platform":
                                if "--platform" in argv:
                                    observed.argv[argv.index("--platform") + 1] = "linux/other"
                                else:
                                    observed.argv[3:3] = ["--platform", "linux/other"]
                            elif kind == "unqualified":
                                observed.argv = (argv[:3] + argv[5:] if "--platform" in argv else
                                                 argv[:3] + ["--platform", platform] + argv[3:])
                            elif kind == "empty":
                                observed.argv = []
                            elif kind == "text":
                                observed.argv = " ".join(argv)
                            elif kind == "nontext":
                                observed.argv[-1] = None
                            elif kind == "mutated":
                                argv[-1] = "other:latest"
                                observed.argv = list(argv)
                            elif kind == "no-record":
                                observed.record = None
                            else:
                                observed.argv[-1] = "other:latest"
                                observed.returncode = 1
                                observed.stderr = "No such image"
                            return observed
                        self.assertEqual(declared_volumes(PINNED, runner, platform=platform),
                                         (None, "unreadable"))
                        self.assertEqual(len(calls), 2 if prior_failure else 1)

    def test_exact_volume_inspection_receipts_preserve_valid_map_and_fallback(self):
        for platform in ("linux/arm64", "linux/amd64"):
            prefix = '"linux" "amd64" ' if platform == "linux/amd64" else ""
            for payload, expected in (("null", []), ("{}", []), ('{"/data":{}}', ["/data"])):
                for fallback in (False, True):
                    with self.subTest(platform=platform, payload=payload, fallback=fallback):
                        calls = []
                        def runner(argv, timeout):
                            calls.append(list(argv))
                            if fallback and len(calls) == 1:
                                return CmdResult(tuple(argv), 1, stderr="unknown flag: --platform")
                            returned = '"linux" "arm64" ' if fallback and platform == "linux/arm64" else prefix
                            return CmdResult(tuple(argv), 0, returned + payload)
                        self.assertEqual(declared_volumes(PINNED, runner, platform=platform), (expected, None))
                        self.assertEqual(len(calls), 2 if fallback else 1)

    def test_volume_unsupported_platform_refuses_without_runner(self):
        for platform in (None, [], False, "linux/386", "windows/arm64"):
            with self.subTest(platform=platform):
                self.assertEqual(declared_volumes(PINNED, lambda *_: self.fail("unexpected request"),
                                                  platform=platform), (None, "unreadable"))

    def test_arm64_fallback_requires_returned_linux_arm64_identity(self):
        invalid = ("null", "{}", '{"/data":{}}', '"linux" "amd64" null',
                   '"windows" "arm64" null', '"linux" "aarch64" null',
                   '"linux" "ARM64" null', '"linux" null', '"arm64" null',
                   'null "arm64" null', '"linux" null null', '"linux" "arm64"',
                   '"linux" "arm64" ', '"linux" "arm64" null extra')
        for payload in invalid:
            with self.subTest(payload=payload):
                calls = []
                def runner(argv, timeout):
                    calls.append(list(argv))
                    if len(calls) == 1:
                        return CmdResult(list(argv), 1, stderr="unknown flag: --platform")
                    return CmdResult(list(argv), 0, payload)
                self.assertEqual(declared_volumes(PINNED, runner), (None, "unreadable"))
                self.assertEqual(len(calls), 2)

    def test_arm64_bound_fallback_with_matching_platform_keeps_volume_map(self):
        for payload, volumes in (("null", []), ("{}", []), ('{"/data":{}}', ["/data"])):
            with self.subTest(payload=payload):
                calls = []
                def runner(argv, timeout):
                    calls.append(list(argv))
                    if len(calls) == 1:
                        return CmdResult(list(argv), 1, stderr="unknown flag: --platform")
                    return CmdResult(tuple(argv), 0, '"linux" "arm64" ' + payload + "\n")
                self.assertEqual(declared_volumes(PINNED, runner), (volumes, None))
                self.assertEqual(calls[0], ["docker", "image", "inspect", "--platform", "linux/arm64",
                                            "--format", "{{json .Config.Volumes}}", PINNED])
                self.assertEqual(calls[1], ["docker", "image", "inspect", "--format",
                                            "{{json .Os}} {{json .Architecture}} {{json .Config.Volumes}}", PINNED])

    def test_arm64_smoke_refuses_incomplete_volume_receipt_before_run(self):
        for result in (CmdResult([], 0, "null", truncated=True),
                       CmdResult([], 0, "null", timed_out=True),
                       CmdResult([], 0, "null", not_found=True),
                       CmdResult([], False, "null"), ok("")):
            with self.subTest(result=result):
                calls = []
                def runner(argv, timeout):
                    calls.append(list(argv))
                    if argv[:2] == ["docker", "info"]:
                        return CmdResult(list(argv), 0, "27.0.1")
                    if argv[:3] == ["docker", "image", "inspect"]:
                        result.argv = list(argv)
                        return result
                    return ok("aarch64")
                r = run_smoke(PINNED, runner=runner, name="n")
                self.assertEqual(by_id(r, "smoke.volumes")["outcome"], "UNKNOWN")
                self.assertFalse(r["executed"])
                self.assertFalse(any(c[:2] == ["docker", "run"] for c in calls))

    def test_declared_paths_are_returned_sorted_and_normalised(self):
        (v, why), _ = self.vols('{"/var/cache/x/":{},"/data":{},"/data/":{}}')
        self.assertEqual((v, why), (["/data", "/var/cache/x"], None))

    def test_tmp_is_already_a_tmpfs_so_it_is_skipped(self):
        (v, _), _ = self.vols('{"/tmp":{},"/data":{}}')
        self.assertEqual(v, ["/data"])

    def test_paths_that_are_not_understood_are_refused(self):
        too_many = "{" + ",".join(f'"/v{i}":{{}}' for i in range(MAX_VOLUMES + 1)) + "}"
        for text in ('{"/a/../b":{}}', '{"relative":{}}', '{"/x;rm":{}}', '{"/":{}}', '{"/a b":{}}', '{"":{}}',
                     "[]", '"x"', "not json", too_many, '{"/\\u001b[2J":{}}', '{"/' + "a" * 300 + '":{}}'):
            (v, why), _ = self.vols(text)
            self.assertEqual((v, why), (None, "unreadable"), text[:40])

    def test_platform_flag_is_tried_first_then_dropped_for_older_docker(self):
        calls = []

        def answer(argv):
            calls.append(list(argv))
            return bad("unknown flag: --platform") if "--platform" in argv else ok('"linux" "arm64" {"/data":{}}')

        fake = FakeRunner([(("docker", "image", "inspect"), answer)])
        self.assertEqual(declared_volumes(PINNED, fake), (["/data"], None))
        self.assertIn("--platform", calls[0])
        self.assertNotIn("--platform", calls[1])

    def test_run_argv_overlays_each_volume_with_a_small_tmpfs(self):
        argv = build_run_argv(PINNED, "arch", "n", volumes=["/data", "/var/cache/x"])
        pairs = [(argv[i], argv[i + 1]) for i in range(len(argv) - 1) if argv[i] == "--tmpfs"]
        self.assertEqual([p[1] for p in pairs], ["/tmp:rw,noexec,nosuid,size=16m", "/data:rw,noexec,nosuid,size=16m",
                                                 "/var/cache/x:rw,noexec,nosuid,size=16m"])
        self.assertLess(argv.index("--tmpfs"), argv.index(PINNED))

    def test_a_declared_volume_is_overlaid_in_the_real_run_call(self):
        fake = smoke_runner(ok("aarch64\n"), volumes='{"/data":{}}')
        r = run_smoke(PINNED, runner=fake, name="n")
        run_call = next(c for c in fake.calls if c[:2] == ["docker", "run"])
        self.assertIn("/data:rw,noexec,nosuid,size=16m", run_call)
        self.assertEqual(r["volumes_replaced_by_tmpfs"], ["/data"])
        self.assertEqual(by_id(r, "smoke.arch")["outcome"], "PASS")

    def test_unreadable_volumes_mean_nothing_is_run(self):
        fake = smoke_runner(ok("aarch64\n"), volumes="not json")
        r = run_smoke(PINNED, runner=fake, name="n")
        self.assertEqual(by_id(r, "smoke.volumes")["outcome"], "UNKNOWN")
        self.assertFalse(r["executed"])
        self.assertFalse(any(c[:2] == ["docker", "run"] for c in fake.calls))

    def test_missing_image_is_unknown_with_a_pull_hint_and_nothing_is_run(self):
        fake = FakeRunner([DAEMON, (("docker", "image", "inspect"), bad("Error: No such image: x")), (("docker", "run"), ok())])
        r = run_smoke(PINNED, runner=fake, name="n")
        c = by_id(r, "smoke.arch")
        self.assertEqual(c["outcome"], "UNKNOWN")
        self.assertIn("docker pull", c["remediation"])
        self.assertFalse(any(c_[:2] == ["docker", "run"] for c_ in fake.calls))

    def test_a_failing_inspect_for_another_reason_also_blocks_the_run(self):
        fake = FakeRunner([DAEMON, (("docker", "image", "inspect"), bad("permission denied")), (("docker", "run"), ok())])
        r = run_smoke(PINNED, runner=fake, name="n")
        self.assertEqual(by_id(r, "smoke.volumes")["outcome"], "UNKNOWN")
        self.assertFalse(any(c_[:2] == ["docker", "run"] for c_ in fake.calls))


class RuntimeAndGpu(unittest.TestCase):
    def test_plain_runc_and_no_visible_nvidia_devices(self):
        argv = build_run_argv(PINNED, "arch", "n")
        self.assertEqual(argv[argv.index("--runtime") + 1], "runc")
        self.assertEqual(argv[argv.index("-e") + 1], "NVIDIA_VISIBLE_DEVICES=void")
        self.assertLess(argv.index("--runtime"), argv.index(PINNED))
        joined = " ".join(argv)
        for forbidden in ("--gpus", "--device", "--runtime nvidia", "--privileged", "NVIDIA_VISIBLE_DEVICES=all"):
            self.assertNotIn(forbidden, joined)


class Cleanup(unittest.TestCase):
    def test_cleanup_refuses_incomplete_or_unbound_receipts(self):
        target = "egrit-x"
        base = dict(returncode=0, stdout=target + "\n", stderr="", not_found=False,
                    timed_out=False, truncated=False)
        for change in ({"argv": []}, {"argv": ["docker", "rm", "-f", "another"]},
                       {"argv": "docker rm -f egrit-x"}, {"argv": [None]},
                       {"argv": ["docker", "rm", "-f", "another"], "returncode": 1,
                        "stderr": "No such container: egrit-x"},
                       {"returncode": False}, {"returncode": 0.0},
                       {"not_found": True}, {"not_found": None}, {"not_found": 0},
                       {"timed_out": True}, {"timed_out": None}, {"timed_out": 0},
                       {"truncated": True}, {"truncated": None}, {"truncated": 0},
                       {"stdout": None}, {"stdout": b"egrit-x"},
                       {"stderr": None}, {"stderr": b"bad"},
                       {"returncode": 1, "stderr": "Error: No such container: another"},
                       {"returncode": 1, "stderr": "Error: No such container: Egrit-x"},
                       {"returncode": 1, "stderr": "Error: No such container: egrit-x\nmore diagnostics"},
                       {"returncode": 1, "stderr": "prefix No such container: egrit-x"},
                       {"returncode": 1, "stderr": "No such container"},
                       {"returncode": -9, "stderr": "Error: No such container: egrit-x"},
                       {"returncode": 1, "stderr": "Error: No such container: egrit-x", "timed_out": True},
                       {"returncode": 1, "stderr": "Error: No such container: egrit-x", "truncated": True}):
            with self.subTest(change=change):
                calls = []
                result = CmdResult(**{"argv": ["docker", "rm", "-f", target], **base, **change})
                def runner(argv, timeout):
                    calls.append((argv, timeout))
                    return result
                self.assertFalse(_remove(runner, target))
                self.assertEqual(calls, [(["docker", "rm", "-f", target], 30)] * 2)

    def test_cleanup_complete_bound_receipt_or_successful_retry(self):
        target = "egrit-x"
        for result in (ok(target + "\n"), ok(),
                       bad("No such container: egrit-x"),
                       bad("Error: No such container: egrit-x\n"),
                       bad("Error response from daemon: No such container: egrit-x")):
            with self.subTest(result=result):
                calls = []
                def runner(argv, timeout):
                    calls.append(argv)
                    result.argv = tuple(argv)
                    return result
                self.assertTrue(_remove(runner, target))
                self.assertEqual(calls, [["docker", "rm", "-f", target]])
        receipts = iter([CmdResult(["docker", "rm", "-f", "another"], 0),
                         CmdResult(["docker", "rm", "-f", target], 0, target)])
        self.assertTrue(_remove(lambda argv, timeout: next(receipts), target))
        with self.assertRaises(StopIteration):
            next(receipts)

    def test_ctrl_c_during_the_run_removes_the_container_and_propagates(self):
        def interrupt(argv):
            raise KeyboardInterrupt

        fake = FakeRunner([DAEMON, (("docker", "run"), interrupt), (("docker", "rm"), ok()), inspect_rule()])
        with self.assertRaises(KeyboardInterrupt):
            run_smoke(PINNED, runner=fake, name="egrit-x")
        self.assertIn(["docker", "rm", "-f", "egrit-x"], fake.calls)

    def test_an_internal_error_during_the_run_also_removes_the_container(self):
        def explode(argv):
            raise RuntimeError("boom")

        fake = FakeRunner([DAEMON, (("docker", "run"), explode), (("docker", "rm"), ok()), inspect_rule()])
        with self.assertRaises(RuntimeError):
            run_smoke(PINNED, runner=fake, name="egrit-x")
        self.assertIn(["docker", "rm", "-f", "egrit-x"], fake.calls)

    def test_a_failed_removal_after_a_timeout_is_retried_and_then_reported(self):
        fake = smoke_runner(CmdResult([], 124, "", "", timed_out=True))
        fake.rules.insert(0, (("docker", "rm"), bad("Error response from daemon: busy")))
        r = run_smoke(PINNED, timeout=1, runner=fake, name="egrit-x")
        c = by_id(r, "smoke.arch")
        self.assertEqual(c["outcome"], "FAIL")
        self.assertIn("may still be running", c["summary"])
        self.assertIn("docker rm -f egrit-x", c["summary"])
        self.assertEqual(sum(1 for x in fake.calls if x[:3] == ["docker", "rm", "-f"]), 2)

    def test_no_such_container_counts_as_removed(self):
        fake = smoke_runner(CmdResult([], 124, "", "", timed_out=True))
        fake.rules.insert(0, (("docker", "rm"), bad("Error: No such container: egrit-x")))
        r = run_smoke(PINNED, timeout=1, runner=fake, name="egrit-x")
        self.assertIn("container removed", by_id(r, "smoke.arch")["summary"])


class WhatImageOutputMayDecide(unittest.TestCase):
    def test_a_successful_run_is_not_reclassified_by_words_in_its_stderr(self):
        hostile = "exec format error\nUnable to find image\nCannot connect to the Docker daemon docker.sock\nNo such file or directory"
        r = run_smoke(PINNED, runner=smoke_runner(CmdResult([], 0, "aarch64\n", hostile)), name="n")
        self.assertEqual(by_id(r, "smoke.arch")["outcome"], "PASS")

    def test_a_failed_run_is_still_classified(self):
        r = run_smoke(PINNED, runner=smoke_runner(bad("exec /bin/uname: exec format error", 255)), name="n")
        self.assertIn("doctor", by_id(r, "smoke.arch")["remediation"])

    def test_the_pass_says_the_result_comes_from_the_image(self):
        r = run_smoke(PINNED, runner=smoke_runner(ok("aarch64\n")), name="n")
        self.assertIn("image's own binaries", by_id(r, "smoke.arch")["detail"])


if __name__ == "__main__":
    unittest.main()
