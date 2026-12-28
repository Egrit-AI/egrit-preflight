import unittest

from egrit_preflight.runner import CmdResult
from egrit_preflight.gpu_probe import probe
from egrit_preflight.smoke import build_run_argv, run_smoke
from tests.fakes import DIGEST, FakeRunner, bad, inspect_rule, ok

PINNED = f"ubuntu@{DIGEST}"


def by_id(r, cid):
    return next(c for c in r["checks"] if c["id"] == cid)


def runner(run_result):
    return FakeRunner([(("docker", "info"), ok("27.0.1")), (("docker", "run"), run_result), (("docker", "rm"), ok()),
                       (("docker", "pull"), ok()), inspect_rule()])


class Smoke(unittest.TestCase):
    def test_pass(self):
        r = run_smoke(PINNED, runner=runner(ok("aarch64\n")), name="n")
        self.assertEqual(by_id(r, "smoke.arch")["outcome"], "PASS")
        self.assertEqual(by_id(r, "jetson.gpu")["outcome"], "REQUIRES_HARDWARE")
        self.assertTrue(r["executed"])

    def test_daemon_gate_refuses_malformed_or_empty_receipt_before_image_operations(self):
        invalid = [{"returncode": False}, {"returncode": 0.0}, {"not_found": True},
                   {"not_found": 0}, {"not_found": None}, {"timed_out": True},
                   {"timed_out": 0}, {"timed_out": None}, {"truncated": True},
                   {"truncated": 0}, {"truncated": None}, {"stdout": None},
                   {"stdout": b"27.0.1"}, {"stderr": None}, {"argv": None},
                   {"stdout": ""}, {"stdout": " "}, {"stdout": "27.0.1\nother"},
                   {"stdout": " 27.0.1"}, {"stdout": "<no value>"}, {"stdout": "27.0.1\x00"},
                   {"argv": []}, {"argv": ["docker", "--version"]},
                   {"returncode": 127, "not_found": True}]
        for changes in invalid:
            for route in ("smoke", "linux/arm64", "linux/amd64"):
                with self.subTest(changes=changes, route=route):
                    calls = []
                    def scripted(argv, timeout):
                        calls.append(list(argv))
                        if argv[:2] == ["docker", "info"]:
                            return CmdResult(**{"argv": list(argv), "returncode": 0,
                                                "stdout": "27.0.1", **changes})
                        return bad("must not reach image operations")
                    if route == "smoke":
                        result = run_smoke(PINNED, pull=True, runner=scripted)
                        check = by_id(result, "docker.daemon.unreachable")
                        self.assertEqual(check["outcome"], "UNKNOWN")
                        self.assertNotIn("availability", check)
                        self.assertFalse(result["executed"])
                    else:
                        result = probe(PINNED, platform=route, consent=True, pull=True, runner=scripted)
                        self.assertEqual(result["outcome"], "UNKNOWN")
                        self.assertEqual(result["cause"], "docker.daemon.unreachable")
                        self.assertNotIn("availability", result)
                        self.assertFalse(result["command_attempted"])
                        self.assertFalse(result["probe_reported"])
                    self.assertEqual(calls, [["docker", "info", "--format", "{{.ServerVersion}}"]])

    def test_daemon_gate_preserves_bound_genuine_failure_and_tuple_receipt(self):
        for route in ("smoke", "linux/arm64", "linux/amd64"):
            for code, flags, message, cause in (
                    (127, {"not_found": True}, "docker: command not found", "docker.cli.missing"),
                    (124, {"timed_out": True}, "", "docker.daemon.timeout"),
                    (1, {}, "permission denied", "docker.daemon.permission")):
                with self.subTest(route=route, cause=cause):
                    calls = []
                    def scripted(argv, timeout):
                        calls.append(list(argv))
                        return CmdResult(tuple(argv), code, stderr=message, **flags)
                    if route == "smoke":
                        result = run_smoke(PINNED, pull=True, runner=scripted)
                        check = by_id(result, cause)
                        self.assertEqual(check["outcome"], "UNKNOWN")
                        receipt = check
                    else:
                        result = probe(PINNED, platform=route, consent=True, pull=True, runner=scripted)
                        self.assertEqual(result["cause"], cause)
                        self.assertEqual(result["outcome"], "UNKNOWN")
                        receipt = result
                    self.assertEqual("availability" in receipt, cause == "docker.cli.missing")
                    self.assertEqual(calls, [["docker", "info", "--format", "{{.ServerVersion}}"]])

    def test_daemon_gate_accepts_complete_version_then_reaches_scripted_image_gate(self):
        for version in ("27", "27.0.1", "27.0.1-ce\n", "28.1.0+vendor.2\r\n"):
            for route in ("smoke", "linux/arm64", "linux/amd64"):
                with self.subTest(version=version, route=route):
                    fake = FakeRunner([(("docker", "info", "--format", "{{.DefaultRuntime}}"), ok("runc")),
                                       (("docker", "info"), ok(version)),
                                       (("docker", "image", "inspect"), bad("No such image"))])
                    if route == "smoke":
                        result = run_smoke(PINNED, runner=fake)
                        self.assertFalse(result["executed"])
                    else:
                        result = probe(PINNED, platform=route, consent=True, runner=fake)
                        self.assertFalse(result["command_attempted"])
                        self.assertNotIn("cause", result)
                    self.assertEqual([c[:3] for c in fake.calls[-2:]],
                                     [["docker", "image", "inspect"]] * 2)
                    self.assertEqual(len(fake.calls), 4 if route == "linux/amd64" else 3)

    def test_os_release_requires_one_real_id_assignment(self):
        unacceptable = (
            'VERSION_ID="22.04"\n', 'BUILD_ID=123\n', 'IMAGE_ID=ubuntu\n',
            '# ID=ubuntu\n', 'PRETTY_NAME="Example ID=ubuntu"\n',
            'XID=ubuntu\n', 'ID=\n', 'ID=""\n', "ID=''\n",
            'ID="unfinished\n', 'ID=Ubuntu\n', 'ID=ubuntu desktop\n',
            'ID=ubuntu # not a value\n', 'ID=ubuntu\nID=debian\n',
            'ID=ubuntu\nID=ubuntu\n', 'ID=ubuntu\nID=\n',
            'ID=ubuntu\n ID=debian\n', 'ID=ubuntu\n\tID=debian\n',
            'ID=ubuntu\nID = debian\n',
            'PREFIX=x\u2028ID=ubuntu\n', 'ID=ubuntu\x00\n',
            'PRETTY_NAME="Example\nID=ubuntu\nexample"\n',
            "NAME='Example\nID=ubuntu\nexample'\n",
            'PRETTY_NAME=Example\\\nID=ubuntu\n',
            'NAME="x"\\\nID=ubuntu\n', 'ID=ubuntu\nID\u000b=debian\n',
        )
        for output in unacceptable:
            with self.subTest(output=output):
                res = run_smoke(PINNED, test="os-release", runner=runner(ok(output)), name="n")
                self.assertEqual(by_id(res, "smoke.os-release")["outcome"], "FAIL")
                self.assertTrue(res["executed"])
                self.assertEqual(by_id(res, "jetson.gpu")["outcome"], "REQUIRES_HARDWARE")

    def test_os_release_valid_ids_keep_cpu_only_pass(self):
        accepted = (
            'ID=ubuntu\nVERSION_ID="22.04"\n', 'PRETTY_NAME="Debian GNU/Linux"\nID=debian',
            'ID="alpine"\n', "ID='nixos'\r\n", 'ID=rocky-linux_9.2\n',
            '# ID=other\nID=ubuntu\nID_LIKE=debian\n', '  ID=ubuntu\t\n',
            'PRETTY_NAME="Example \\"quoted\\" OS"\nID=ubuntu\n',
            "NAME='User friendly OS'\nID=ubuntu\n",
            '# unmatched " quote in comment\nID=ubuntu\n',
        )
        for output in accepted:
            with self.subTest(output=output):
                res = run_smoke(PINNED, test="os-release", runner=runner(ok(output)), name="n")
                self.assertEqual(by_id(res, "smoke.os-release")["outcome"], "PASS")
                self.assertEqual(by_id(res, "jetson.gpu")["outcome"], "REQUIRES_HARDWARE")

    def test_malformed_run_receipt_is_unknown_and_cleanup_attempted(self):
        for changes in ({"returncode": False}, {"returncode": 0.0},
                        {"not_found": True}, {"not_found": None}, {"not_found": 0},
                        {"timed_out": True}, {"timed_out": None}, {"timed_out": 0},
                        {"truncated": None}, {"truncated": 0},
                        {"stdout": None}, {"stdout": b"aarch64"},
                        {"stderr": None}, {"stderr": b""}, {"argv": None}):
            with self.subTest(changes=changes):
                calls = []
                def scripted(argv, timeout):
                    calls.append(list(argv))
                    if argv[:2] == ["docker", "info"]:
                        return CmdResult(list(argv), 0, "27.0.1")
                    if argv[:3] == ["docker", "image", "inspect"]:
                        return CmdResult(list(argv), 0, "null")
                    if argv[:2] == ["docker", "run"]:
                        return CmdResult(**{"argv": list(argv), "returncode": 0, "stdout": "aarch64\n", **changes})
                    if argv[:2] == ["docker", "rm"]:
                        return CmdResult(list(argv), 0)
                    self.fail("unexpected request")
                result = run_smoke(PINNED, runner=scripted, name="n")
                self.assertEqual(by_id(result, "smoke.arch")["outcome"], "UNKNOWN")
                self.assertFalse(result["executed"])
                self.assertIn(["docker", "rm", "-f", "n"], calls)
                self.assertNotIn("command", result)

    def test_run_receipt_requires_exact_immutable_request_identity(self):
        for variant in ("empty", "unrelated", "name", "platform", "image", "mutation",
                        "nonzero", "timeout", "absent_stdout"):
            with self.subTest(variant=variant):
                calls = []
                def scripted(argv, timeout):
                    calls.append(list(argv))
                    if argv[:2] == ["docker", "info"]:
                        return CmdResult(list(argv), 0, "27.0.1")
                    if argv[:3] == ["docker", "image", "inspect"]:
                        return CmdResult(list(argv), 0, "null")
                    if argv[:2] == ["docker", "rm"]:
                        return CmdResult(list(argv), 0)
                    self.assertEqual(argv[:2], ["docker", "run"])
                    observed = list(argv)
                    if variant == "empty":
                        observed = []
                    elif variant == "unrelated":
                        observed = ["docker", "version"]
                    elif variant == "name":
                        observed[observed.index("n")] = "other"
                    elif variant == "platform":
                        observed[observed.index("linux/arm64")] = "linux/amd64"
                    elif variant == "image":
                        observed[observed.index(PINNED)] = "other@sha256:" + "b" * 64
                    elif variant == "mutation":
                        argv[:] = ["docker", "run", "other"]
                        observed = argv
                    elif variant == "nonzero":
                        return CmdResult(["docker", "version"], 1, stderr="failure")
                    elif variant == "timeout":
                        return CmdResult(["docker", "version"], 124, timed_out=True)
                    elif variant == "absent_stdout":
                        return CmdResult(observed, 127, "aarch64", not_found=True)
                    return CmdResult(observed, 0, "aarch64")
                result = run_smoke(PINNED, runner=scripted, name="n")
                self.assertEqual(by_id(result, "smoke.arch")["outcome"], "UNKNOWN")
                self.assertFalse(result["executed"])
                self.assertNotIn("command", result)
                self.assertIn(["docker", "rm", "-f", "n"], calls)

    def test_run_receipt_accepts_exact_tuple_and_list(self):
        for sequence in (tuple, list):
            with self.subTest(sequence=sequence):
                def scripted(argv, timeout):
                    if argv[:2] == ["docker", "info"]:
                        return CmdResult(sequence(argv), 0, "27.0.1")
                    if argv[:3] == ["docker", "image", "inspect"]:
                        return CmdResult(sequence(argv), 0, "null")
                    self.assertEqual(argv[:2], ["docker", "run"])
                    return CmdResult(sequence(argv), 0, "aarch64")
                result = run_smoke(PINNED, runner=scripted, name="n")
                self.assertEqual(by_id(result, "smoke.arch")["outcome"], "PASS")
                self.assertTrue(result["executed"])

    def test_truncated_success_is_unknown_not_pass(self):
        calls = []
        def scripted(argv, timeout):
            calls.append(list(argv))
            if argv[:2] == ["docker", "info"]:
                return CmdResult(list(argv), 0, "27.0.1")
            if argv[:3] == ["docker", "image", "inspect"]:
                return CmdResult(list(argv), 0, "null")
            if argv[:2] == ["docker", "run"]:
                return CmdResult(list(argv), 0, "aarch64\n", truncated=True)
            self.fail("unexpected request")
        result = run_smoke(PINNED, runner=scripted, name="n")
        check = by_id(result, "smoke.arch")
        self.assertEqual(check["outcome"], "UNKNOWN")
        self.assertTrue(result["executed"])
        self.assertTrue(result["command"]["output_truncated"])
        self.assertEqual(by_id(result, "jetson.gpu")["outcome"], "REQUIRES_HARDWARE")

    def test_wrong_output_fails(self):
        r = run_smoke(PINNED, runner=runner(ok("x86_64\n")), name="n")
        self.assertEqual(by_id(r, "smoke.arch")["outcome"], "FAIL")

    def test_incorrect_exit_status_fails(self):
        r = run_smoke(PINNED, runner=runner(bad("boom", 3)), name="n")
        c = by_id(r, "smoke.arch")
        self.assertEqual(c["outcome"], "FAIL")
        self.assertIn("status 3", c["summary"])

    def test_timeout_fails_and_removes_container(self):
        fake = runner(CmdResult([], 124, "", "", timed_out=True))
        r = run_smoke(PINNED, timeout=1, runner=fake, name="egrit-x")
        self.assertEqual(by_id(r, "smoke.arch")["outcome"], "FAIL")
        self.assertIn("Timed out", by_id(r, "smoke.arch")["summary"])
        self.assertIn(["docker", "rm", "-f", "egrit-x"], fake.calls)

    def test_exec_format_error_points_to_doctor(self):
        r = run_smoke(PINNED, runner=runner(bad("exec /usr/bin/uname: exec format error", 255)), name="n")
        c = by_id(r, "smoke.arch")
        self.assertEqual(c["outcome"], "FAIL")
        self.assertIn("doctor", c["remediation"])

    def test_no_docker_daemon(self):
        r = run_smoke(PINNED, runner=runner(bad("Cannot connect to the Docker daemon at unix:///x", 1)), name="n")
        c = by_id(r, "smoke.arch")
        self.assertEqual(c["outcome"], "FAIL")
        self.assertIn("doctor", c["remediation"])

    def test_missing_image_is_unknown_not_run(self):
        r = run_smoke(PINNED, runner=runner(bad("Unable to find image 'x' locally", 125)), name="n")
        self.assertEqual(by_id(r, "smoke.arch")["outcome"], "UNKNOWN")

    def test_mutable_tag_refused_unless_allowed(self):
        fake = runner(ok("aarch64\n"))
        r = run_smoke("ubuntu:24.04", runner=fake)
        self.assertEqual(by_id(r, "reference.pinned")["outcome"], "FAIL")
        self.assertFalse(r["executed"])
        self.assertEqual(fake.calls, [])
        r = run_smoke("ubuntu:24.04", allow_mutable=True, runner=runner(ok("aarch64\n")), name="n")
        self.assertEqual(by_id(r, "smoke.arch")["outcome"], "PASS")
        self.assertEqual(r["digest"], DIGEST, "digest is recorded after the run")

    def test_mutable_digest_receipt_requires_typed_bound_single_same_repo_digest(self):
        ref = "ubuntu:24.04"
        requested = ["docker", "image", "inspect", "--format", "{{index .RepoDigests 0}}", ref]
        positive = "ubuntu@" + DIGEST
        invalid = (
            {"stdout": "ubuntu@sha256:bad"}, {"stdout": "ubuntu@" + DIGEST + " trailing"},
            {"stdout": "ubuntu@" + DIGEST + "\nother@" + DIGEST},
            {"stdout": "other@" + DIGEST}, {"stdout": "ubuntu:tag@" + DIGEST},
            {"stdout": "ubuntu@other@" + DIGEST}, {"stdout": " " + positive},
            {"stdout": positive + "\n\n"}, {"stdout": positive + "\r"}, {"stdout": None}, {"stdout": positive.encode()},
            {"returncode": False}, {"returncode": 0.0}, {"returncode": 1},
            {"not_found": True}, {"not_found": None}, {"timed_out": True},
            {"timed_out": 0}, {"truncated": True}, {"truncated": None},
            {"stderr": None}, {"argv": []}, {"argv": ["docker", "info"]},
        )
        for changes in invalid:
            with self.subTest(changes=changes):
                fake = runner(ok("aarch64\n"))
                def scripted(argv, timeout):
                    if argv == requested:
                        fake.calls.append(list(argv))
                        return CmdResult(**{"argv": list(argv), "returncode": 0,
                                            "stdout": positive, **changes})
                    return fake(argv, timeout)
                result = run_smoke(ref, allow_mutable=True, runner=scripted, name="n")
                self.assertIsNone(result["digest"])
                self.assertEqual(by_id(result, "reference.pinned")["outcome"], "UNKNOWN")
                self.assertEqual(by_id(result, "smoke.arch")["outcome"], "PASS")
                self.assertEqual(by_id(result, "jetson.gpu")["outcome"], "REQUIRES_HARDWARE")

    def test_mutable_digest_receipt_rejects_invalid_reported_repository_syntax(self):
        for repository in ("docker.io/library//ubuntu", "registry.example:/team/image",
                           "ubuntu//", "registry.example/team/image/", "registry.example:bad/team/image",
                           "registry.example:0/team/image", "registry.example:65536/team/image",
                           "registry..example/team/image", "registry-.example/team/image",
                           "team/UpperCase", "team/.image", "team/image--",
                           "team/image___name"):
            ref = repository + ":tag"
            request = ["docker", "image", "inspect", "--format", "{{index .RepoDigests 0}}", ref]
            with self.subTest(repository=repository):
                fake = runner(ok("aarch64\n"))
                def scripted(argv, timeout):
                    if argv == request:
                        fake.calls.append(list(argv))
                        return CmdResult(list(argv), 0, repository + "@" + DIGEST)
                    return fake(argv, timeout)
                result = run_smoke(ref, allow_mutable=True, runner=scripted, name="n")
                self.assertIsNone(result["digest"])
                self.assertEqual(by_id(result, "reference.pinned")["outcome"], "UNKNOWN")
                self.assertEqual(by_id(result, "smoke.arch")["outcome"], "PASS")

    def test_mutable_digest_receipt_accepts_familiar_and_exact_registry_names(self):
        for ref, repo in (("ubuntu:24.04", "ubuntu"), ("ubuntu", "docker.io/library/ubuntu"),
                          ("library/ubuntu:24.04", "index.docker.io/library/ubuntu"),
                          ("docker.io/team/image:tag", "team/image"),
                          ("localhost:5000/org/image:tag", "localhost:5000/org/image"),
                          ("nvcr.io/nvidia/l4t:tag", "nvcr.io/nvidia/l4t"),
                          ("registry.example:443/team/image__name.test-abc--def:tag",
                           "registry.example:443/team/image__name.test-abc--def")):
            for ending in ("", "\n", "\r\n"):
                with self.subTest(ref=ref, repo=repo, ending=ending):
                    fake = runner(ok("aarch64\n"))
                    request = ["docker", "image", "inspect", "--format", "{{index .RepoDigests 0}}", ref]
                    def scripted(argv, timeout):
                        if argv == request:
                            fake.calls.append(list(argv))
                            return CmdResult(tuple(argv), 0, repo + "@" + DIGEST + ending)
                        return fake(argv, timeout)
                    result = run_smoke(ref, allow_mutable=True, runner=scripted, name="n")
                    self.assertEqual(result["digest"], DIGEST)
                    self.assertEqual(by_id(result, "reference.pinned")["outcome"], "UNKNOWN")
                    self.assertEqual(by_id(result, "smoke.arch")["outcome"], "PASS")

    def test_invalid_reference_and_unknown_test(self):
        fake = runner(ok())
        self.assertEqual(run_smoke("--privileged", runner=fake)["checks"][0]["outcome"], "FAIL")
        self.assertEqual(run_smoke(PINNED, test="rm-rf", runner=fake)["checks"][0]["outcome"], "FAIL")
        self.assertEqual(fake.calls, [])

    def test_direct_smoke_api_requires_actual_opt_in_booleans_before_queries(self):
        for option in ("pull", "allow_mutable"):
            for value in (None, 0, 1, "false", "true", "", [], {}):
                for ref in (PINNED, "ubuntu:24.04"):
                    with self.subTest(option=option, value=value, ref=ref):
                        fake = runner(ok("aarch64\n"))
                        # A genuine mutable opt-in for the pull cases ensures an
                        # invalid pull flag is itself refused, not a tag issue.
                        options = {"allow_mutable": True, option: value}
                        result = run_smoke(ref, runner=fake, name="n", **options)
                        self.assertEqual(fake.calls, [])
                        self.assertFalse(result["executed"])
                        self.assertEqual(by_id(result, "smoke.consent")["outcome"], "FAIL")

    def test_direct_smoke_api_retains_explicit_boolean_opt_ins(self):
        fake = runner(ok("aarch64\n"))
        result = run_smoke(PINNED, pull=False, allow_mutable=False, runner=fake, name="n")
        self.assertEqual(by_id(result, "smoke.arch")["outcome"], "PASS")
        self.assertFalse(any(c[:2] == ["docker", "pull"] for c in fake.calls))

        fake = runner(ok("aarch64\n"))
        result = run_smoke("ubuntu:24.04", pull=True, allow_mutable=True, runner=fake, name="n")
        self.assertEqual(by_id(result, "reference.pinned")["outcome"], "UNKNOWN")
        self.assertEqual(by_id(result, "smoke.arch")["outcome"], "PASS")
        self.assertIn(["docker", "pull", "--platform", "linux/arm64", "ubuntu:24.04"], fake.calls)

    def test_pull_only_when_asked(self):
        fake = runner(ok("aarch64\n"))
        run_smoke(PINNED, runner=fake, name="n")
        self.assertFalse(any(c[:2] == ["docker", "pull"] for c in fake.calls))
        fake = runner(ok("aarch64\n"))
        run_smoke(PINNED, pull=True, runner=fake, name="n")
        self.assertIn(["docker", "pull", "--platform", "linux/arm64", PINNED], fake.calls)

    def test_explicit_pull_refuses_malformed_receipts_before_inspect_or_run(self):
        invalid = (
            {"returncode": False}, {"returncode": 0.0}, {"not_found": True},
            {"not_found": 0}, {"not_found": None}, {"timed_out": True},
            {"timed_out": 0}, {"timed_out": None}, {"truncated": True},
            {"truncated": 0}, {"truncated": None}, {"stdout": None},
            {"stdout": b"pulled"}, {"stderr": None}, {"argv": None},
            {"argv": []}, {"argv": ["docker", "info"]},
            {"returncode": 127, "not_found": True},
        )
        for changes in invalid:
            for route in ("smoke", "linux/arm64", "linux/amd64"):
                with self.subTest(changes=changes, route=route):
                    fake = runner(ok("aarch64\n"))
                    def scripted(argv, timeout):
                        if argv[:2] == ["docker", "pull"]:
                            fake.calls.append(list(argv))
                            return CmdResult(**{"argv": list(argv), "returncode": 0,
                                                "stdout": "pulled", **changes})
                        return fake(argv, timeout)
                    if route == "smoke":
                        result = run_smoke(PINNED, pull=True, runner=scripted)
                        check = by_id(result, "image.pull")
                        self.assertEqual(check["outcome"], "UNKNOWN")
                        self.assertNotIn("command", check)
                        self.assertNotIn("availability", check)
                        self.assertFalse(result["executed"])
                    else:
                        result = probe(PINNED, platform=route, consent=True, pull=True, runner=scripted)
                        self.assertEqual(result["outcome"], "UNKNOWN")
                        self.assertNotIn("command", result)
                        self.assertFalse(result["command_attempted"])
                        self.assertFalse(result["probe_reported"])
                    self.assertEqual(fake.calls[-1][:2], ["docker", "pull"])
                    self.assertFalse(any(call[:2] in (["docker", "image"], ["docker", "run"])
                                         for call in fake.calls))

    def test_explicit_pull_preserves_complete_success_and_failure_receipts(self):
        for route in ("smoke", "linux/arm64", "linux/amd64"):
            for code, flags in ((0, {}), (1, {}), (124, {"timed_out": True}),
                                (127, {"not_found": True})):
                with self.subTest(route=route, code=code):
                    fake = FakeRunner([(("docker", "info"), ok("27.0.1")),
                                       (("docker", "image", "inspect"), bad("No such image"))])
                    def scripted(argv, timeout):
                        if argv[:2] == ["docker", "pull"]:
                            fake.calls.append(list(argv))
                            return CmdResult(tuple(argv), code, **flags)
                        return fake(argv, timeout)
                    if route == "smoke":
                        result = run_smoke(PINNED, pull=True, runner=scripted)
                        self.assertFalse(result["executed"])
                        if code:
                            self.assertEqual(by_id(result, "image.pull")["outcome"],
                                             "UNKNOWN" if code == 127 else "FAIL")
                    else:
                        result = probe(PINNED, platform=route, consent=True, pull=True, runner=scripted)
                        self.assertFalse(result["command_attempted"])
                        self.assertEqual(result["outcome"], "UNKNOWN")
                        self.assertEqual("command" in result, bool(code))
                    self.assertEqual(any(call[:3] == ["docker", "image", "inspect"]
                                         for call in fake.calls), code == 0)

    def test_direct_container_timeouts_refuse_unbounded_and_non_numeric_values(self):
        values = (None, "60", True, False, [], {}, float("nan"), float("inf"),
                  -float("inf"), 0, 0.99, -1, 3600.01, 3601, 10**400, 1+1j)
        for value in values:
            for route in ("smoke", "linux/arm64", "linux/amd64"):
                with self.subTest(value=value, route=route):
                    fake = FakeRunner([(("docker", "info"), bad("permission denied"))])
                    if route == "smoke":
                        result = run_smoke(PINNED, timeout=value, runner=fake)
                        self.assertEqual(fake.calls, [])
                        self.assertFalse(result["executed"])
                        self.assertEqual(by_id(result, "smoke.timeout")["outcome"], "FAIL")
                    else:
                        result = probe(PINNED, consent=True, platform=route, timeout=value, runner=fake)
                        self.assertEqual(fake.calls, [])
                        self.assertFalse(result["command_attempted"])
                        self.assertFalse(result["hardware_verified"])
                        self.assertEqual(result["outcome"], "FAIL")

    def test_direct_container_timeouts_preserve_numeric_boundary_semantics(self):
        for value in (1, 1.25, 3600):
            for route in ("smoke", "linux/arm64", "linux/amd64"):
                with self.subTest(value=value, route=route):
                    fake = FakeRunner([(("docker", "info"), bad("permission denied"))])
                    if route == "smoke":
                        result = run_smoke(PINNED, timeout=value, runner=fake)
                        self.assertEqual(by_id(result, "docker.daemon.permission")["outcome"], "UNKNOWN")
                    else:
                        result = probe(PINNED, consent=True, platform=route, timeout=value, runner=fake)
                        self.assertEqual(result["outcome"], "UNKNOWN")
                        self.assertEqual(result["cause"], "docker.daemon.permission")
                    self.assertEqual(len(fake.calls), 1)
                    self.assertEqual(fake.calls[0][:2], ["docker", "info"])

    def test_run_argv_is_locked_down(self):
        argv = build_run_argv(PINNED, "arch", "n")
        joined = " ".join(argv)
        for needed in ("--platform linux/arm64", "--pull never", "--network none", "--read-only", "--cap-drop ALL",
                       "no-new-privileges", "--memory 512m", "--cpus 1", "--pids-limit", "--user 65534:65534",
                       "--entrypoint uname"):
            self.assertIn(needed, joined)
        for forbidden in ("--privileged", "--device", "-v ", "--volume", "--mount", "--gpus", "--runtime nvidia",
                          "--network host", "--pid host", "--pid=", "--ipc", "--cap-add"):
            self.assertNotIn(forbidden, joined)
        self.assertEqual(argv[-2:], [PINNED, "-m"])


class PythonImport(unittest.TestCase):
    def test_pass_names_module_and_not_gpu(self):
        r = run_smoke(PINNED, "python-import", module="numpy", runner=runner(ok("imported numpy\n")), name="n")
        c = by_id(r, "smoke.python-import")
        self.assertEqual(c["outcome"], "PASS")
        self.assertIn("numpy", c["summary"])
        for word in ("CUDA", "TensorRT", "GPU", "Jetson"):
            self.assertNotIn(word, c["summary"])
        self.assertEqual(by_id(r, "jetson.gpu")["outcome"], "REQUIRES_HARDWARE")
        self.assertEqual(r["module"], "numpy")

    def test_import_error_fails_with_stderr_tail(self):
        err = ("Traceback (most recent call last):\n  File \"<string>\", line 1, in <module>\n"
               "    import importlib,sys; importlib.import_module(sys.argv[1])\n"
               "                          ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^\n"
               "ModuleNotFoundError: No module named 'torch'\n")
        r = run_smoke(PINNED, "python-import", module="torch", runner=runner(bad(err, 1)), name="n")
        c = by_id(r, "smoke.python-import")
        self.assertEqual(c["outcome"], "FAIL")
        self.assertIn("No module named 'torch'", c["detail"])
        self.assertNotIn("^^^^", c["detail"])

    def test_missing_python_fails(self):
        err = 'docker: Error response: exec: "python3": executable file not found in $PATH'
        r = run_smoke(PINNED, "python-import", module="os", runner=runner(bad(err, 127)), name="n")
        c = by_id(r, "smoke.python-import")
        self.assertEqual(c["outcome"], "FAIL")
        self.assertIn("python3", c["summary"])

    def test_unexpected_output_fails(self):
        r = run_smoke(PINNED, "python-import", module="os", runner=runner(ok("imported something_else\n")), name="n")
        self.assertEqual(by_id(r, "smoke.python-import")["outcome"], "FAIL")

    def test_invalid_module_names_rejected_before_any_docker_call(self):
        for bad_name in (None, "", "os; rm -rf /", "-c", "a..b", ".os", "os.", "1abc", "a b", "x" * 101, "os\nimport"):
            fake = runner(ok("imported x\n"))
            r = run_smoke(PINNED, "python-import", module=bad_name, runner=fake, name="n")
            self.assertEqual(by_id(r, "smoke.module")["outcome"], "FAIL", repr(bad_name))
            self.assertEqual(fake.calls, [], repr(bad_name))
            self.assertFalse(r["executed"])

    def test_valid_dotted_names_accepted(self):
        for good in ("os", "os.path", "_private", "a1.b_2.c3"):
            r = run_smoke(PINNED, "python-import", module=good, runner=runner(ok(f"imported {good}\n")), name="n")
            self.assertEqual(by_id(r, "smoke.python-import")["outcome"], "PASS", good)

    def test_module_is_an_argument_never_spliced_into_code(self):
        argv = build_run_argv(PINNED, "python-import", "n", "numpy")
        self.assertEqual(argv[argv.index("--entrypoint") + 1], "python3")
        tail = argv[argv.index(PINNED) + 1:]
        self.assertEqual(tail[:3], ["-I", "-B", "-c"])
        self.assertNotIn("numpy", tail[3])
        self.assertEqual(tail[4], "numpy")

    def test_still_locked_down(self):
        joined = " ".join(build_run_argv(PINNED, "python-import", "n", "numpy"))
        for needed in ("--network none", "--read-only", "--cap-drop ALL", "--pull never", "--user 65534:65534"):
            self.assertIn(needed, joined)
        for forbidden in ("--privileged", "--device", "--gpus", "-v ", "--volume", "--mount", "--cap-add"):
            self.assertNotIn(forbidden, joined)


if __name__ == "__main__":
    unittest.main()
