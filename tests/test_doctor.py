import json
import tempfile
import unittest
from pathlib import Path

from egrit_preflight import host
from egrit_preflight.doctor import run_doctor
from tests.fakes import FakeRunner, INFO_ARM, INFO_X86, bad, docker_ok, ok
from egrit_preflight.runner import CmdResult


def by_id(result, cid):
    return next(c for c in result["checks"] if c["id"] == cid)


def binfmt_file(text):
    d = tempfile.mkdtemp()
    p = Path(d) / "qemu-aarch64"
    p.write_text(text)
    return p


class Doctor(unittest.TestCase):
    def test_linux_x86_with_qemu(self):
        r = run_doctor(FakeRunner(docker_ok()), "Linux", "x86_64", binfmt_file("enabled\ninterpreter /usr/bin/q\n"))
        self.assertEqual(r["arm64_execution_mode"], "linux-x86_64-qemu")
        self.assertEqual(by_id(r, "arm64.execution")["outcome"], "PASS")
        self.assertEqual(by_id(r, "docker.buildx")["outcome"], "PASS")

    def test_linux_x86_missing_binfmt_is_fail_with_manual_recipe_and_nothing_run(self):
        fake = FakeRunner(docker_ok())
        r = run_doctor(fake, "Linux", "x86_64", Path("/nonexistent/qemu-aarch64"))
        c = by_id(r, "arm64.execution")
        self.assertEqual(c["outcome"], "FAIL")
        self.assertIn("--privileged", c["remediation"])
        self.assertFalse(any("run" in call[:2] for call in fake.calls), "doctor must never docker run")

    def test_linux_x86_disabled_binfmt(self):
        r = run_doctor(FakeRunner(docker_ok()), "Linux", "x86_64", binfmt_file("disabled\n"))
        self.assertEqual(by_id(r, "arm64.execution")["outcome"], "FAIL")

    def test_native_arm64(self):
        r = run_doctor(FakeRunner(docker_ok(INFO_ARM)), "Linux", "aarch64", Path("/nonexistent"))
        self.assertEqual(r["arm64_execution_mode"], "linux-arm64-native")
        self.assertEqual(by_id(r, "arm64.execution")["outcome"], "PASS")

    def test_apple_silicon(self):
        r = run_doctor(FakeRunner(docker_ok(INFO_ARM)), "Darwin", "arm64")
        self.assertEqual(r["arm64_execution_mode"], "macos-apple-silicon-vm")
        self.assertEqual(by_id(r, "arm64.execution")["outcome"], "PASS")

    def test_jetson_gpu_detail_fits_hosts_with_no_emulation(self):
        hosts = (("Darwin", "arm64"), ("Linux", "aarch64"))
        for system, machine in hosts:
            with self.subTest(system=system):
                r = run_doctor(FakeRunner(docker_ok(INFO_ARM)), system, machine, Path("/nonexistent"))
                c = by_id(r, "jetson.gpu")
                self.assertEqual(c["outcome"], "REQUIRES_HARDWARE")
                self.assertIn("native ARM64 run", c["detail"])

    def test_intel_mac_is_unknown_until_smoke(self):
        r = run_doctor(FakeRunner(docker_ok(INFO_X86)), "Darwin", "x86_64")
        self.assertEqual(r["arm64_execution_mode"], "macos-intel-docker-desktop-emulation")
        self.assertEqual(by_id(r, "arm64.execution")["outcome"], "UNKNOWN")

    def test_explicit_non_linux_daemon_cannot_establish_linux_arm64_execution(self):
        for system, machine, info in (("Linux", "aarch64", INFO_ARM),
                                      ("Darwin", "arm64", INFO_ARM),
                                      ("Linux", "x86_64", INFO_X86)):
            with self.subTest(system=system, machine=machine):
                reported = json.loads(info)
                reported["OSType"] = "Windows"
                r = run_doctor(FakeRunner(docker_ok(json.dumps(reported))), system, machine,
                               binfmt_file("enabled\n"))
                self.assertEqual(by_id(r, "docker.daemon")["outcome"], "PASS")
                c = by_id(r, "arm64.execution")
                self.assertEqual(c["outcome"], "UNKNOWN")
                self.assertIn("does not report Linux", c["summary"])
                self.assertEqual(by_id(r, "jetson.gpu")["outcome"], "REQUIRES_HARDWARE")

    def test_absent_daemon_os_keeps_existing_native_inference(self):
        reported = json.loads(INFO_ARM)
        del reported["OSType"]
        r = run_doctor(FakeRunner(docker_ok(json.dumps(reported))), "Linux", "aarch64")
        self.assertEqual(by_id(r, "arm64.execution")["outcome"], "PASS")

    def test_missing_docker_cli(self):
        fake = FakeRunner([(("docker",), CmdResult(["docker"], 127, "", "not found", not_found=True))])
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "usr/bin").mkdir(parents=True)
            sudo = Path(d) / "usr/bin/sudo"
            sudo.write_text("#!/bin/sh\n")
            sudo.chmod(0o755)
            r = run_doctor(fake, "Linux", "x86_64", root=d, env_hooks={"path_env": "/usr/bin"})
        self.assertEqual(by_id(r, "docker.cli")["outcome"], "UNKNOWN")
        self.assertEqual(by_id(r, "docker.daemon")["outcome"], "UNKNOWN")
        self.assertIn("docs.docker.com", by_id(r, "docker.cli")["remediation"])

    def test_daemon_not_running(self):
        rules = [(("docker", "info"), bad("Cannot connect to the Docker daemon at unix:///var/run/docker.sock"))]
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "var/run").mkdir(parents=True)
            (Path(d) / "var/run/docker.sock").write_text("")
            r = run_doctor(FakeRunner(rules + docker_ok()), "Linux", "x86_64", Path("/nonexistent"), root=d)
        c = by_id(r, "docker.daemon")
        self.assertEqual(c["outcome"], "FAIL")
        self.assertIn("Cannot connect", c["detail"])
        self.assertEqual(by_id(r, "arm64.execution")["outcome"], "UNKNOWN")

    def test_missing_buildx_is_unknown_not_fail(self):
        rules = [(("docker", "buildx"), bad("unknown command"))]
        r = run_doctor(FakeRunner(rules + docker_ok()), "Linux", "x86_64", binfmt_file("enabled\n"))
        self.assertEqual(by_id(r, "docker.buildx")["outcome"], "UNKNOWN")

    def test_gpu_always_requires_hardware(self):
        r = run_doctor(FakeRunner(docker_ok(INFO_ARM)), "Linux", "aarch64")
        self.assertEqual(by_id(r, "jetson.gpu")["outcome"], "REQUIRES_HARDWARE")

    def test_normalise_arch(self):
        self.assertEqual(host.normalise_arch("AMD64"), "x86_64")
        self.assertEqual(host.normalise_arch("arm64"), "arm64")
        self.assertEqual(host.normalise_arch("aarch64"), "arm64")


    def test_unbound_or_untyped_doctor_receipts_are_unknown_and_not_echoed(self):
        cases = (
            ("argv", ["unrelated", "secret-marker"]),
            ("argv", None),
            ("argv", "docker"),
            ("returncode", False),
            ("returncode", "0"),
            ("stdout", None),
            ("stdout", b"synthetic"),
            ("stderr", None),
            ("stderr", b"synthetic"),
            ("not_found", 0),
            ("timed_out", 0),
            ("truncated", 0),
            ("not_found", True),
        )
        for target, check_id, field in (
                ("--version", "docker.cli", "cli_version"),
                ("info", "docker.daemon", "daemon_version"),
                ("buildx", "docker.buildx", "buildx_version")):
            for attr, value in cases:
                with self.subTest(target=target, attr=attr, value=value):
                    fake = FakeRunner(docker_ok(INFO_ARM))

                    def runner(argv, timeout):
                        receipt = fake(argv, timeout)
                        if argv[1] == target:
                            setattr(receipt, attr, value)
                        return receipt

                    with tempfile.TemporaryDirectory() as root:
                        result = run_doctor(runner, "Darwin", "arm64", root=root,
                                            env_hooks={"path_env": ""})
                    check = by_id(result, check_id)
                    self.assertEqual(check["outcome"], "UNKNOWN")
                    self.assertEqual(check["evidence"], "none")
                    self.assertNotIn("command", check)
                    self.assertIsNone(result["docker"][field])
                    if target == "--version":
                        self.assertEqual(fake.calls, [["docker", "--version"]])
                    if target != "buildx":
                        self.assertEqual(by_id(result, "arm64.execution")["outcome"], "UNKNOWN")

    def test_bound_doctor_receipt_tuple_and_daemon_privacy(self):
        fake = FakeRunner(docker_ok(INFO_ARM))

        def runner(argv, timeout):
            receipt = fake(argv, timeout)
            receipt.argv = tuple(receipt.argv)
            return receipt

        with tempfile.TemporaryDirectory() as root:
            result = run_doctor(runner, "Darwin", "arm64", root=root, env_hooks={"path_env": ""})
        for check_id in ("docker.cli", "docker.daemon", "docker.buildx", "arm64.execution"):
            self.assertEqual(by_id(result, check_id)["outcome"], "PASS")
        command = by_id(result, "docker.daemon")["command"]
        self.assertTrue(command["output_omitted"])
        self.assertNotIn("stdout", command)
        self.assertNotIn("stderr", command)


    def test_absent_and_mutated_request_receipts_cannot_establish_readiness(self):
        for target, check_id in (("--version", "docker.cli"), ("info", "docker.daemon"),
                                 ("buildx", "docker.buildx")):
            for mode in ("absent", "mutated"):
                with self.subTest(target=target, mode=mode):
                    fake = FakeRunner(docker_ok(INFO_ARM))

                    def runner(argv, timeout):
                        receipt = fake(argv, timeout)
                        if argv[1] == target:
                            if mode == "absent":
                                return None
                            argv[:] = ["unrelated", "secret-marker"]
                            receipt.argv = argv
                        return receipt

                    with tempfile.TemporaryDirectory() as root:
                        result = run_doctor(runner, "Darwin", "arm64", root=root,
                                            env_hooks={"path_env": ""})
                    check = by_id(result, check_id)
                    self.assertEqual(check["outcome"], "UNKNOWN")
                    self.assertNotIn("command", check)

    def test_bound_doctor_failures_and_incomplete_receipts_keep_distinct_diagnostics(self):
        scenarios = (
            ("--version", CmdResult([], 127, "", "missing", not_found=True), "docker.cli", "UNKNOWN", "not found"),
            ("info", bad("permission denied"), "docker.daemon", "FAIL", "permission denied"),
            ("buildx", bad("unknown command"), "docker.buildx", "UNKNOWN", "not found"),
            ("--version", CmdResult([], 124, "", "timeout", timed_out=True), "docker.cli", "UNKNOWN", "could not be read"),
            ("info", CmdResult([], 1, "", "permission denied", truncated=True), "docker.daemon", "UNKNOWN", "incomplete"),
            ("buildx", CmdResult([], 124, "", "timeout", timed_out=True), "docker.buildx", "UNKNOWN", "could not be read"),
        )
        for target, replacement, check_id, outcome, summary in scenarios:
            with self.subTest(target=target, replacement=replacement):
                fake = FakeRunner(docker_ok(INFO_ARM))

                def runner(argv, timeout):
                    receipt = fake(argv, timeout)
                    if argv[1] == target:
                        replacement.argv = list(argv)
                        return replacement
                    return receipt

                with tempfile.TemporaryDirectory() as root:
                    result = run_doctor(runner, "Darwin", "arm64", root=root, env_hooks={"path_env": ""})
                check = by_id(result, check_id)
                self.assertEqual(check["outcome"], outcome)
                self.assertIn(summary, check["summary"])
                self.assertIn("command", check)
                if target == "info":
                    self.assertTrue(check["command"]["output_omitted"])
                    self.assertNotIn("stdout", check["command"])
                    self.assertNotIn("stderr", check["command"])

    def test_not_found_with_successful_stdout_is_contradictory(self):
        for target, check_id in (("--version", "docker.cli"), ("info", "docker.daemon"),
                                 ("buildx", "docker.buildx")):
            with self.subTest(target=target):
                fake = FakeRunner(docker_ok(INFO_ARM))

                def runner(argv, timeout):
                    receipt = fake(argv, timeout)
                    if argv[1] == target:
                        receipt.returncode = 127
                        receipt.not_found = True
                    return receipt

                with tempfile.TemporaryDirectory() as root:
                    result = run_doctor(runner, "Darwin", "arm64", root=root, env_hooks={"path_env": ""})
                check = by_id(result, check_id)
                self.assertEqual(check["outcome"], "UNKNOWN")
                self.assertNotIn("command", check)
                self.assertNotIn("not found", check["summary"])
                if target == "--version":
                    self.assertEqual(fake.calls, [["docker", "--version"]])
                if target != "buildx":
                    self.assertEqual(by_id(result, "arm64.execution")["outcome"], "UNKNOWN")


if __name__ == "__main__":
    unittest.main()
