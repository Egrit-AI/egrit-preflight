"""Scripted Docker responses only; no GPU or daemon is used."""
import copy
import io
import json
import unittest
from contextlib import ExitStack
from unittest.mock import patch

from egrit_preflight.cli import main
from egrit_preflight.evidence_validation import validate_evidence
from egrit_preflight.gpu_probe import build_probe_argv, probe
from egrit_preflight.runner import CmdResult
from tests.fakes import DIGEST, FakeRunner, bad, ok, inspect_rule

REF = "example/probe@" + DIGEST
SUCCESS = '{"init":0,"query":0,"device_count":1}'
NO_LIBRARY = '{"error":"library-load"}'
PLATFORM = "linux/amd64"
VOLUMES = '"linux" "amd64" {"/data":{}}'


def run_calls(fake):
    return [call for call in fake.calls if call[:2] == ["docker", "run"]]


def scripted(*, runtime="nvidia", volume=VOLUMES, control=None, cleanup=True):
    def launch(argv):
        if control is not None:
            override = control(argv)
            if override is not None:
                return override
        if "NVIDIA_VISIBLE_DEVICES=void" in argv and "--device" not in argv:
            return bad(code=2, stdout=NO_LIBRARY)
        return ok(SUCCESS)

    return FakeRunner([
        (("docker", "info", "--format", "{{.DefaultRuntime}}"), ok(runtime)),
        (("docker", "info"), ok("27")),
        (("docker", "pull"), ok()),
        (("docker", "image", "inspect"), ok(volume)),
        (("docker", "run"), launch),
        (("docker", "rm"), ok() if cleanup else bad("denied")),
    ])


class Amd64ProbeTests(unittest.TestCase):
    def setUp(self):
        guard = ExitStack()
        self.addCleanup(guard.close)
        for target in ("socket.socket", "socket.getaddrinfo", "subprocess.Popen"):
            guard.enter_context(patch(target, side_effect=AssertionError(target)))

    def valid(self, record):
        self.assertEqual(validate_evidence(json.dumps(record)),
                         {"valid": True, "kind": "gpu-probe", "version": "2", "code": None})

    def test_amd64_positive_and_two_controls_explicit_platform_all_calls(self):
        fake = scripted()
        result = probe(REF, consent=True, platform=PLATFORM, pull=True, runner=fake)
        self.assertEqual(result["schema_version"], "gpu-probe/2")
        self.assertEqual(result["platform"], PLATFORM)
        self.assertEqual(result["outcome"], "PASS")
        self.assertFalse(result["hardware_verified"])
        self.assertIn("not Jetson evidence", result["scope"])
        self.assertEqual(result["default_runtime"], "nvidia")
        self.assertEqual({k: v["observation"] for k, v in result["isolation_controls"].items()},
                         {"runc": "NO_DRIVER_RESPONSE", "nvidia-void": "NO_DRIVER_RESPONSE", "default": "UNKNOWN"})
        runc, void, positive = run_calls(fake)
        self.assertEqual(runc[runc.index("--runtime") + 1], "runc")
        self.assertEqual(void[void.index("--runtime") + 1], "nvidia")
        for argv in (runc, void, positive):
            self.assertEqual(argv[argv.index("--platform") + 1], PLATFORM)
            self.assertEqual(argv[argv.index("--network") + 1], "none")
            self.assertEqual(argv[argv.index("--pull") + 1], "never")
            self.assertIn("--read-only", argv)
            self.assertIn("/data:rw,noexec,nosuid,size=16m", argv)
            self.assertNotIn("--gpus", argv)
            self.assertNotIn("--privileged", argv)
        for argv in (runc, void):
            self.assertIn("NVIDIA_VISIBLE_DEVICES=void", argv)
            self.assertNotIn("--device", argv)
        self.assertIn("NVIDIA_VISIBLE_DEVICES=0", positive)
        for argv in fake.calls:
            if argv[:2] == ["docker", "pull"] or argv[:3] == ["docker", "image", "inspect"]:
                self.assertEqual(argv[argv.index("--platform") + 1], PLATFORM)
        self.valid(result)

    def test_amd64_cdi_and_separate_default_consent(self):
        fake = scripted()
        out = io.StringIO()
        self.assertEqual(main(["gpu-probe", "--image", REF, "--yes", "--json", "--platform", PLATFORM,
                               "--access", "cdi", "--check-default-runtime"], out=out, runner=fake), 0)
        record = json.loads(out.getvalue())
        self.assertEqual(record["isolation_controls"]["default"]["observation"], "DRIVER_VISIBLE")
        self.assertTrue(record["default_runtime_consent"])
        _, _, default, positive = run_calls(fake)
        self.assertNotIn("--runtime", default)
        self.assertNotIn("--gpus", default)
        self.assertNotIn("--device", default)
        self.assertIn("NVIDIA_VISIBLE_DEVICES=0", default)
        self.assertEqual(positive[positive.index("--runtime") + 1], "runc")
        self.assertIn("nvidia.com/gpu=0", positive)
        self.valid(record)

    def test_unknown_default_never_launches_unreviewed_runtime(self):
        fake = scripted(runtime="custom-runtime")
        r = probe(REF, consent=True, platform=PLATFORM, check_default_runtime=True, runner=fake)
        self.assertIsNone(r["default_runtime"])
        self.assertEqual(r["isolation_controls"]["default"]["observation"], "UNKNOWN")
        self.assertEqual(len(run_calls(fake)), 3)
        self.valid(r)

    def test_incomplete_or_malformed_default_runtime_never_enables_optional_route(self):
        invalid = [CmdResult([], 0, text) for text in
                   (" nvidia", "nvidia ", "nvidia\n\n", "nvidia\r", "\nrunc", "runc\t", "nvidia\v",
                    None, b"nvidia")]
        invalid.extend([CmdResult([], False, "nvidia"), CmdResult([], 0.0, "runc"),
                        CmdResult([], 0, "nvidia", timed_out=True), CmdResult([], 0, "runc", truncated=True),
                        CmdResult([], 0, "runc", not_found=True), CmdResult([], 0, "nvidia", not_found=0),
                        CmdResult([], 0, "nvidia", timed_out=None), CmdResult([], 1, "nvidia")])
        for receipt in invalid:
            with self.subTest(receipt=receipt):
                fake = scripted()
                def runner(argv, timeout=30.0):
                    observed = fake(argv, timeout)
                    if tuple(argv) == fake.rules[0][0]:
                        observed = copy.copy(receipt)
                        observed.argv = list(argv)
                    return observed

                record = probe(REF, consent=True, platform=PLATFORM, check_default_runtime=True, runner=runner)
                self.assertIsNone(record["default_runtime"])
                self.assertEqual(record["isolation_controls"]["default"]["observation"], "UNKNOWN")
                self.assertEqual(len(run_calls(fake)), 3)
                self.assertEqual(record["outcome"], "PASS")
                self.valid(record)

    def test_default_runtime_receipt_identity_and_complete_shape(self):
        from types import SimpleNamespace
        requested = ("docker", "info", "--format", "{{.DefaultRuntime}}")
        mutations = ("other-command", "other-format", "empty-argv", "text-argv",
                     "nontext-argv", "mutated-request", "missing-argv", "missing-receipt",
                     "missing-status", "missing-flags", "missing-stderr", "bytes-stderr",
                     "no-record", "contradictory-failure")
        for consent in (False, True):
            for mutation in mutations:
                with self.subTest(consent=consent, mutation=mutation):
                    fake = scripted()
                    def runner(argv, timeout=30.0):
                        observed = fake(argv, timeout)
                        if tuple(argv) != requested:
                            return observed
                        if mutation == "missing-receipt":
                            return None
                        if mutation == "missing-status":
                            return SimpleNamespace(argv=list(argv), stdout="nvidia")
                        if mutation == "missing-flags":
                            return SimpleNamespace(argv=list(argv), returncode=0, stdout="nvidia", stderr="")
                        if mutation == "other-command":
                            observed.argv = ["other", "info", "--format", "{{.DefaultRuntime}}"]
                        elif mutation == "other-format":
                            observed.argv[-1] = "{{.ServerVersion}}"
                        elif mutation == "empty-argv":
                            observed.argv = []
                        elif mutation == "text-argv":
                            observed.argv = " ".join(argv)
                        elif mutation == "nontext-argv":
                            observed.argv[-1] = None
                        elif mutation == "mutated-request":
                            argv[-1] = "{{.ServerVersion}}"
                            observed.argv = list(argv)
                        elif mutation == "missing-argv":
                            del observed.argv
                        elif mutation == "missing-stderr":
                            observed.stderr = None
                        elif mutation == "bytes-stderr":
                            observed.stderr = b"bad"
                        elif mutation == "no-record":
                            observed.record = None
                        elif mutation == "contradictory-failure":
                            observed.not_found = True
                        return observed
                    record = probe(REF, consent=True, platform=PLATFORM,
                                   check_default_runtime=consent, runner=runner)
                    self.assertIsNone(record["default_runtime"])
                    self.assertIs(record["default_runtime_consent"], consent)
                    self.assertEqual(record["isolation_controls"]["default"]["observation"], "UNKNOWN")
                    self.assertEqual(len(run_calls(fake)), 3)
                    self.assertEqual(record["outcome"], "PASS")
                    self.valid(record)

    def test_explicit_default_runtime_receipt_known_and_exact_list_or_tuple(self):
        requested = ("docker", "info", "--format", "{{.DefaultRuntime}}")
        for runtime in ("runc", "nvidia"):
            for sequence in (list, tuple):
                for consent in (False, True):
                    with self.subTest(runtime=runtime, sequence=sequence, consent=consent):
                        fake = scripted(runtime=runtime)
                        def runner(argv, timeout=30.0):
                            observed = fake(argv, timeout)
                            if tuple(argv) == requested:
                                observed.argv = sequence(argv)
                            return observed
                        record = probe(REF, consent=True, platform=PLATFORM,
                                       check_default_runtime=consent, runner=runner)
                        self.assertEqual(record["default_runtime"], runtime)
                        self.assertEqual(len(run_calls(fake)), 4 if consent else 3)
                        self.assertEqual(record["isolation_controls"]["default"]["observation"],
                                         "DRIVER_VISIBLE" if consent else "UNKNOWN")
                        self.assertEqual(record["outcome"], "PASS")
                        self.valid(record)

    def test_known_complete_default_runtime_and_separate_consent_preserved(self):
        for runtime in ("runc", "nvidia"):
            for tail in ("", "\n", "\r\n"):
                with self.subTest(runtime=runtime, tail=tail):
                    fake = scripted(runtime=runtime + tail)
                    record = probe(REF, consent=True, platform=PLATFORM,
                                   check_default_runtime=True, runner=fake)
                    self.assertEqual(record["default_runtime"], runtime)
                    self.assertEqual(len(run_calls(fake)), 4)
                    self.assertEqual(record["isolation_controls"]["default"]["observation"], "DRIVER_VISIBLE")
                    self.valid(record)

    def test_malformed_run_receipts_stop_every_probe_route(self):
        # Bypass FakeRunner's normal sanitisation to exercise the direct
        # result boundary on ARM64 positive, AMD64 controls and positive.
        invalid = (
            {"argv": ["docker", "run", "unrelated"]},
            {"argv": "docker run"},
            {"argv": [None]},
            {"returncode": False},
            {"returncode": 0.0},
            {"not_found": None},
            {"not_found": 0},
            {"not_found": True},
            {"timed_out": 0},
            {"timed_out": True},
            {"truncated": 0},
            {"truncated": True},
            {"stdout": None},
            {"stderr": b"not text"},
            {"record": None},
            {"returncode": 2, "not_found": True},
            {"returncode": 2, "timed_out": True},
            None,  # absent receipt
        )
        for platform, stop in (("linux/arm64", 1), (PLATFORM, 1), (PLATFORM, 2),
                               (PLATFORM, 3), (PLATFORM, 4)):
            for mutate in invalid:
                with self.subTest(platform=platform, stop=stop, mutate=mutate):
                    fake = scripted(volume=VOLUMES if platform == PLATFORM else "null")
                    def runner(argv, timeout=30.0):
                        observed = fake(argv, timeout)
                        if argv[:2] == ["docker", "run"] and len(run_calls(fake)) == stop:
                            if mutate is None:
                                return None
                            observed = CmdResult(list(argv), 0, SUCCESS)
                            for key, value in mutate.items():
                                setattr(observed, key, value)
                        return observed
                    result = probe(REF, consent=True, platform=platform, runner=runner,
                                   check_default_runtime=(platform == PLATFORM))
                    self.assertEqual(result["outcome"], "UNKNOWN")
                    self.assertFalse(result["probe_reported"])
                    self.assertFalse(result["command_attempted"])
                    self.assertFalse(result["hardware_verified"])
                    self.assertNotIn("command", result)
                    self.assertIn("receipt", result["reason"])
                    runs = run_calls(fake)
                    self.assertEqual(len(runs), stop)
                    launch = runs[-1]
                    name = launch[launch.index("--name") + 1]
                    self.assertEqual(fake.calls[-1], ["docker", "rm", "-f", name])
                    self.assertIn("Cleanup reported removal", result["reason"])
                    self.assertTrue(validate_evidence(json.dumps(result))["valid"])
                    if platform == PLATFORM and stop < 4:
                        route = ("runc", "nvidia-void", "default")[stop - 1]
                        row = result["isolation_controls"][route]
                        self.assertEqual(row["observation"], "UNKNOWN")
                        self.assertNotIn("command", row)

    def test_runner_mutation_cannot_rebind_the_expected_gpu_command(self):
        fake = scripted(volume="null")
        def runner(argv, timeout=30.0):
            observed = fake(argv, timeout)
            if argv[:2] == ["docker", "run"]:
                argv.append("unrelated")
                observed.argv = list(argv)
            return observed
        result = probe(REF, consent=True, platform="linux/arm64", runner=runner)
        self.assertEqual(result["outcome"], "UNKNOWN")
        self.assertNotIn("command", result)
        self.assertTrue(validate_evidence(json.dumps(result))["valid"])

    def test_unresolved_cleanup_from_malformed_gpu_receipt_is_reported(self):
        fake = scripted(cleanup=False)
        def runner(argv, timeout=30.0):
            observed = fake(argv, timeout)
            if argv[:2] == ["docker", "run"]:
                observed.argv = ["unrelated"]
            return observed
        result = probe(REF, consent=True, platform=PLATFORM, runner=runner)
        name = run_calls(fake)[0][run_calls(fake)[0].index("--name") + 1]
        self.assertEqual(result["outcome"], "UNKNOWN")
        self.assertEqual(len(run_calls(fake)), 1)
        self.assertIn("Cleanup is unresolved", result["reason"])
        self.assertIn(name, result["reason"])
        self.valid(result)

    def test_malformed_gpu_run_requires_owned_cleanup_receipt_or_retry(self):
        for platform, stop in (("linux/arm64", 1), (PLATFORM, 1), (PLATFORM, 2),
                               (PLATFORM, 3), (PLATFORM, 4)):
            for variant in ("unrelated-success", "unrelated-absence", "mutated-request",
                            "bound-success", "bound-absence", "retry-bound", "retry-unbound"):
                with self.subTest(platform=platform, stop=stop, variant=variant):
                    fake = scripted(volume=VOLUMES if platform == PLATFORM else "null")
                    cleanup = []
                    def runner(argv, timeout=30.0):
                        observed = fake(argv, timeout)
                        if argv[:2] == ["docker", "run"] and len(run_calls(fake)) == stop:
                            return None
                        if (argv[:2] == ["docker", "rm"] and len(run_calls(fake)) == stop):
                            cleanup.append(list(argv))
                            if variant == "bound-absence":
                                return CmdResult(list(argv), 1, stderr="No such container: " + argv[-1])
                            if variant == "bound-success" or (variant == "retry-bound" and len(cleanup) == 2):
                                return CmdResult(tuple(argv), 0)
                            if variant == "unrelated-absence":
                                return CmdResult(["docker", "rm", "-f", "other"], 1,
                                                 stderr="No such container: " + argv[-1])
                            if variant == "mutated-request":
                                argv[-1] = "other"
                                return CmdResult(list(argv), 0)
                            return CmdResult(["docker", "rm", "-f", "other"], 0)
                        return observed
                    result = probe(REF, consent=True, runner=runner, platform=platform,
                                   check_default_runtime=(platform == PLATFORM))
                    name = run_calls(fake)[-1][run_calls(fake)[-1].index("--name") + 1]
                    removed = variant in ("bound-success", "bound-absence", "retry-bound")
                    self.assertEqual(len(run_calls(fake)), stop)
                    self.assertEqual(result["outcome"], "UNKNOWN")
                    self.assertFalse(result["command_attempted"])
                    self.assertIn("Cleanup reported removal" if removed else
                                  "Cleanup is unresolved: docker rm -f " + name, result["reason"])
                    self.assertEqual(cleanup, [["docker", "rm", "-f", name]] *
                                     (1 if variant in ("bound-success", "bound-absence") else 2))
                    self.assertTrue(validate_evidence(json.dumps(result))["valid"])

    def test_unknown_platform_and_missing_consent_refuse_before_any_call(self):
        fake = FakeRunner([])
        for kwargs in ({"platform": "linux/386", "consent": True},
                       {"platform": PLATFORM},
                       {"platform": "linux/arm64", "check_default_runtime": True, "consent": True}):
            self.assertEqual(probe(REF, runner=fake, **kwargs)["outcome"], "FAIL")
        self.assertEqual(probe("example:latest", consent=True, platform=PLATFORM, runner=fake)["outcome"], "FAIL")
        with self.assertRaises(SystemExit), patch("sys.stderr", io.StringIO()):
            main(["gpu-probe", "--image", REF, "--platform", "linux/386", "--yes"], runner=fake)
        self.assertEqual(fake.calls, [])

    def test_non_boolean_consent_refused_before_any_runner_call(self):
        for platform in ("linux/arm64", PLATFORM):
            for invalid in ("false", "true", "", 0, 1, None, [], {}, [True]):
                for field in ("consent", "check_default_runtime"):
                    with self.subTest(platform=platform, field=field, invalid=invalid):
                        fake = scripted()
                        kwargs = {"consent": True, "check_default_runtime": False}
                        kwargs[field] = invalid
                        record = probe(REF, platform=platform, pull=True, runner=fake, **kwargs)
                        self.assertEqual(fake.calls, [])
                        self.assertEqual(record["outcome"], "FAIL")
                        self.assertFalse(record["command_attempted"])
                        self.assertFalse(record["hardware_verified"])
                        if platform == PLATFORM:
                            self.assertIs(record["default_runtime_consent"], False)
                            self.valid(record)

    def test_non_boolean_pull_refused_before_any_runner_call(self):
        for platform in ("linux/arm64", PLATFORM):
            for invalid in ("false", "true", "", 0, 1, None, [], {}, [True]):
                with self.subTest(platform=platform, invalid=invalid):
                    fake = scripted()
                    record = probe(REF, platform=platform, consent=True, pull=invalid, runner=fake)
                    self.assertEqual(fake.calls, [])
                    self.assertEqual(record["outcome"], "FAIL")
                    self.assertIn("boolean", record["reason"])
                    self.assertFalse(record["command_attempted"])
                    self.assertFalse(record["hardware_verified"])
                    self.assertTrue(validate_evidence(json.dumps(record))["valid"])

    def test_arm64_default_argv_and_record_remain_unchanged(self):
        old = build_probe_argv(REF, "test", "nvidia", [])
        explicit = build_probe_argv(REF, "test", "nvidia", [], platform="linux/arm64")
        self.assertEqual(old, explicit)
        self.assertEqual(old[old.index("--platform") + 1], "linux/arm64")
        fake = FakeRunner([(("docker", "info"), ok("27")), inspect_rule(), (("docker", "run"), ok(SUCCESS))])
        record = probe(REF, consent=True, runner=fake)
        self.assertEqual(record["schema_version"], "gpu-probe/1")
        self.assertNotIn("isolation_controls", record)
        self.assertEqual(len(run_calls(fake)), 1)
        self.assertTrue(validate_evidence(json.dumps(record))["valid"])

    def test_unbound_volume_inspection_blocks_all_container_runs(self):
        from egrit_preflight.smoke import run_smoke
        for route in ("smoke", "arm64", "amd64"):
            for fallback in (False, True):
                with self.subTest(route=route, fallback=fallback):
                    fake = scripted(volume=VOLUMES if route == "amd64" else "null")
                    inspections = []
                    def runner(argv, timeout=30.0):
                        observed = fake(argv, timeout)
                        if argv[:3] == ["docker", "image", "inspect"]:
                            inspections.append(list(argv))
                            if fallback and len(inspections) == 1:
                                return CmdResult(list(argv), 1, stderr="unknown flag: --platform")
                            observed.argv[-1] = "unrelated:latest"
                        return observed
                    if route == "smoke":
                        result = run_smoke(REF, runner=runner, name="egrit-test")
                        self.assertEqual(next(c for c in result["checks"] if c["id"] == "smoke.volumes")["outcome"],
                                         "UNKNOWN")
                        self.assertFalse(result["executed"])
                    else:
                        result = probe(REF, consent=True, platform="linux/" + route, runner=runner,
                                       check_default_runtime=(route == "amd64"))
                        self.assertEqual(result["outcome"], "UNKNOWN")
                        self.assertFalse(result["command_attempted"])
                        self.assertTrue(validate_evidence(json.dumps(result))["valid"])
                    self.assertFalse(run_calls(fake))
                    self.assertEqual(len(inspections), 2 if fallback else 1)

    def test_unqualified_arm64_inspect_requires_platform_before_smoke_or_gpu(self):
        from egrit_preflight.smoke import run_smoke
        for route in ("smoke", "gpu"):
            for payload in ("null", '{"/data":{}}', '"linux" "amd64" null',
                            '"windows" "arm64" null'):
                with self.subTest(route=route, payload=payload):
                    fake = scripted(volume=payload)
                    fake.rules.insert(2, (("docker", "image", "inspect", "--platform"),
                                          bad("unknown flag: --platform")))
                    if route == "smoke":
                        result = run_smoke(REF, runner=fake, name="egrit-test")
                        self.assertEqual(next(c for c in result["checks"] if c["id"] == "smoke.volumes")["outcome"],
                                         "UNKNOWN")
                        self.assertFalse(result["executed"])
                    else:
                        result = probe(REF, consent=True, runner=fake)
                        self.assertEqual(result["outcome"], "UNKNOWN")
                        self.assertFalse(result["command_attempted"])
                        self.assertTrue(validate_evidence(json.dumps(result))["valid"])
                    self.assertFalse(run_calls(fake))

    def test_matching_unqualified_arm64_volume_receipt_keeps_scripted_run(self):
        from egrit_preflight.smoke import run_smoke
        for route in ("smoke", "gpu"):
            with self.subTest(route=route):
                fake = scripted(volume='"linux" "arm64" {"/data":{}}')
                fake.rules.insert(2, (("docker", "image", "inspect", "--platform"),
                                      bad("unknown flag: --platform")))
                if route == "smoke":
                    fake.rules.insert(0, (("docker", "run"), ok("aarch64\n")))
                    result = run_smoke(REF, runner=fake, name="egrit-test")
                    self.assertTrue(result["executed"])
                    self.assertEqual(next(c for c in result["checks"] if c["id"] == "smoke.arch")["outcome"],
                                     "PASS")
                else:
                    result = probe(REF, consent=True, runner=fake)
                    self.assertEqual(result["outcome"], "PASS")
                    self.assertFalse(result["hardware_verified"])
                    self.assertTrue(validate_evidence(json.dumps(result))["valid"])
                self.assertEqual(len(run_calls(fake)), 1)
                self.assertIn("/data:rw,noexec,nosuid,size=16m", run_calls(fake)[0])

    def test_would_not_inspect_arm64_volumes_for_amd64(self):
        for volume in ('"linux" "arm64" null', 'null', '"linux" "amd64"', '"linux" "amd64" []'):
            fake = scripted(volume=volume)
            record = probe(REF, consent=True, platform=PLATFORM, runner=fake)
            self.assertEqual(record["outcome"], "UNKNOWN")
            self.assertEqual(run_calls(fake), [])
            self.valid(record)

    def test_older_docker_fallback_requires_explicit_matching_image_platform(self):
        for platform, expected in (("amd64", "PASS"), ("arm64", "UNKNOWN")):
            fake = scripted()
            fake.rules.insert(2, (("docker", "image", "inspect", "--platform"), bad("unknown flag")))
            fake.rules.insert(3, (("docker", "image", "inspect"), ok('"linux" "' + platform + '" null')))
            r = probe(REF, consent=True, platform=PLATFORM, runner=fake)
            self.assertEqual(r["outcome"], expected)
            self.valid(r)

    def test_negative_command_launch_error_is_unknown_not_no_device(self):
        fake = scripted(control=lambda argv: bad(code=125, stdout=NO_LIBRARY)
                        if argv[argv.index("--runtime") + 1] == "runc" else None)
        r = probe(REF, consent=True, platform=PLATFORM, runner=fake)
        self.assertEqual(r["isolation_controls"]["runc"]["observation"], "UNKNOWN")
        self.assertEqual(r["outcome"], "PASS")
        self.valid(r)

    def test_unexpected_visible_control_stops_before_other_runs(self):
        fake = scripted(control=lambda argv: ok(SUCCESS))
        r = probe(REF, consent=True, platform=PLATFORM, runner=fake)
        self.assertEqual(r["outcome"], "FAIL")
        self.assertFalse(r["command_attempted"])
        self.assertEqual(len(run_calls(fake)), 1)
        self.assertEqual(r["isolation_controls"]["runc"]["observation"], "DRIVER_VISIBLE")
        self.valid(r)
        passed = probe(REF, consent=True, platform=PLATFORM, runner=scripted())
        r.update(outcome="PASS", command_attempted=True, probe_reported=True,
                 command=passed["command"], probe=passed["probe"])
        self.assertFalse(validate_evidence(json.dumps(r))["valid"])

    def test_timeout_cleanup_failure_stops_and_keeps_owned_name(self):
        fake = scripted(control=lambda argv: CmdResult([], 124, timed_out=True), cleanup=False)
        r = probe(REF, consent=True, platform=PLATFORM, runner=fake)
        self.assertEqual(r["outcome"], "FAIL")
        self.assertEqual(len(run_calls(fake)), 1)
        self.assertEqual(r["isolation_controls"]["runc"]["observation"], "UNKNOWN")
        self.assertFalse(r["cleanup_succeeded"])
        self.assertEqual(r["container_name"], run_calls(fake)[0][run_calls(fake)[0].index("--name") + 1])
        self.valid(r)

    def test_validator_refuses_cross_version_or_inconsistent_controls(self):
        r = probe(REF, consent=True, platform=PLATFORM, runner=scripted())
        mutations = [
            lambda d: d.update(schema_version="gpu-probe/1"),
            lambda d: d.update(platform="linux/arm64"),
            lambda d: d.update(hardware_verified=True),
            lambda d: d["isolation_controls"]["runc"].update(observation="DRIVER_VISIBLE"),
            lambda d: d["isolation_controls"].pop("nvidia-void"),
            lambda d: d["isolation_controls"]["runc"].update(command={}),
            lambda d: d["isolation_controls"]["runc"]["command"]["argv"].append("--gpus"),
            lambda d: d["isolation_controls"].update(runc={"observation": "UNKNOWN", "reason": "Not run."}),
            lambda d: d["isolation_controls"]["default"].update(d["isolation_controls"]["runc"]),
        ]
        for mutate in mutations:
            bad_record = copy.deepcopy(r)
            mutate(bad_record)
            self.assertFalse(validate_evidence(json.dumps(bad_record))["valid"])

    def test_duplicate_positive_json_refused(self):
        fake = scripted(control=lambda argv: ok('{"init":1,"init":0,"query":0,"device_count":1}')
                        if "NVIDIA_VISIBLE_DEVICES=0" in argv else None)
        r = probe(REF, consent=True, platform=PLATFORM, runner=fake)
        self.assertEqual(r["outcome"], "FAIL")
        self.valid(r)
