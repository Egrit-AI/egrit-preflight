"""Check retained GPU probe records using the writer and the offline validation CLI."""

from contextlib import ExitStack
import copy
import io
import json
import unittest
from unittest.mock import patch

from egrit_preflight import cli, gpu_probe, host
from egrit_preflight.evidence_validation import MAX_EVIDENCE_BYTES, validate_evidence
from egrit_preflight.profile import DOCUMENT
from egrit_preflight.runner import CmdResult
from tests.fakes import DIGEST, FakeRunner, bad, ok


REF = f"example.invalid/trusted@{DIGEST}"
SUCCESS = '{"init":0,"query":0,"device_count":2}'
ACCEPT = {"valid": True, "kind": "gpu-probe", "version": "1", "code": None}


def run(*args, **hooks):
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(list(args), out=out, err=err, **hooks)
    return code, out.getvalue(), err.getvalue()


class GpuEvidenceValidation(unittest.TestCase):
    def setUp(self):
        guard = ExitStack()
        self.addCleanup(guard.close)
        for name in ("socket.socket", "socket.getaddrinfo", "subprocess.Popen", "builtins.open",
                     "pathlib.Path.open", "pathlib.Path.mkdir", "egrit_preflight.safe.write_private"):
            guard.enter_context(patch(name, side_effect=AssertionError(name)))

    def produce(self, ref=REF, *, info=None, pull=None, volume=None, driver=None, cleanup=None,
                access="nvidia"):
        # Every response comes from the fake runner. No probe child or driver is invoked.
        rules = [(("docker", "info"), info if info is not None else ok("28")),
                 (("docker", "image", "inspect"), volume if volume is not None else ok("null")),
                 (("docker", "run"), driver if driver is not None else ok(SUCCESS)),
                 (("docker", "rm"), cleanup if cleanup is not None else ok())]
        if pull is not None:
            rules.append((("docker", "pull"), pull))
        runner = FakeRunner(rules)
        args = ["gpu-probe", "--yes", "--json", "--image", ref, "--access", access]
        if pull is not None:
            args.append("--pull")
        code, out, err = run(*args, runner=runner)
        self.assertEqual(err, "")
        doc = json.loads(out)
        self.assertEqual(doc["schema_version"], "gpu-probe/1")
        self.assertEqual(code, 0 if doc["outcome"] == "PASS" else 1)
        return doc, runner.calls

    def validate_cli(self, doc, code=0, *options):
        raw = json.dumps(doc).encode()
        with patch.object(cli.safe, "read_small_file", return_value=raw) as read:
            status, out, err = run("validate", "record.json", "--json", *options)
        read.assert_called_once_with("record.json", limit=MAX_EVIDENCE_BYTES)
        self.assertEqual((status, err), (code, ""))
        result = json.loads(out)
        self.assertEqual(set(result), set(ACCEPT))
        return result

    def test_actual_writer_success_on_both_routes_is_not_hardware_verification(self):
        for access in ("nvidia", "cdi"):
            with self.subTest(access=access):
                doc, _ = self.produce(access=access)
                self.assertEqual(doc["outcome"], "PASS")
                self.assertIs(doc["hardware_verified"], False)
                self.assertEqual(doc["probe"], {"init": 0, "query": 0, "device_count": 2})
                self.assertEqual(validate_evidence(json.dumps(doc)), ACCEPT)
                self.assertEqual(self.validate_cli(doc), ACCEPT)

    def test_preselection_invalid_reference_and_direct_consent_refusal(self):
        code, out, err = run("gpu-probe", "--image", REF, "--json", runner=self.fail)
        self.assertEqual((code, out), (2, ""))
        self.assertIn("--yes", err)
        refused = gpu_probe.probe(REF, runner=self.fail)
        self.assertIsNone(refused["digest"])
        self.assertEqual(self.validate_cli(refused), ACCEPT)
        for ref in ("", "mutable:latest", "invalid-reference@sha256:tiny", "two words with spaces"):
            with self.subTest(ref=ref):
                doc, calls = self.produce(ref)
                self.assertEqual(calls, [])
                self.assertEqual(doc["outcome"], "FAIL")
                self.assertIsNone(doc["digest"])
                self.assertEqual(self.validate_cli(doc), ACCEPT)
        invalid_timeout = gpu_probe.probe(REF, consent=True, timeout=0, runner=self.fail)
        self.assertEqual(self.validate_cli(invalid_timeout), ACCEPT)

    def test_daemon_pull_and_volume_refusals_remain_valid_evidence(self):
        for options, optional in (
            ({"info": CmdResult([], 127, not_found=True)}, {"cause", "availability", "available_when"}),
            ({"info": CmdResult([], 1, timed_out=True)}, {"cause"}),
            ({"info": bad("permission denied")}, {"cause"}),
            ({"info": bad("daemon unreachable")}, {"cause", "availability", "available_when"}),
            ({"pull": bad("registry unavailable")}, {"command"}),
            ({"pull": CmdResult([], 124, timed_out=True)}, {"command"}),
            ({"volume": bad("No such image")}, set()),
            ({"volume": ok("not a map")}, set()),
        ):
            with self.subTest(options=options), patch.object(host, "no_daemon_socket", return_value=True):
                doc, calls = self.produce(**options)
                self.assertEqual(doc["outcome"], "UNKNOWN")
                self.assertEqual(doc["digest"], DIGEST)
                self.assertIs(doc["command_attempted"], False)
                self.assertFalse(any(argv[:2] == ["docker", "run"] for argv in calls))
                self.assertTrue(optional.issubset(doc))
                self.assertEqual(self.validate_cli(doc), ACCEPT)

    def test_timeout_failed_launch_driver_errors_and_malformed_probes_stay_valid(self):
        for response, cleanup_present in (
            (CmdResult([], 124, timed_out=True), True),
            (CmdResult([], 127, not_found=True), True),
            (bad("container failure"), True),
            (CmdResult([], 2, '{"error":"library-load"}'), True),
            (CmdResult([], 1, '{"init":0,"query":0,"device_count":0}'), True),
            (ok('{"init":false,"query":0,"device_count":2}'), False),
            (ok("not JSON"), False),
        ):
            with self.subTest(response=response):
                doc, _ = self.produce(driver=response, cleanup=bad("not removed"))
                self.assertEqual(doc["outcome"], "FAIL")
                self.assertIs(doc["probe_reported"], False)
                self.assertEqual("cleanup_succeeded" in doc, cleanup_present)
                self.assertEqual(self.validate_cli(doc), ACCEPT)

    def test_success_mutations_are_refused_and_hardware_claim_never_promoted(self):
        good, _ = self.produce()
        mutations = (
            {"hardware_verified": True}, {"hardware_verified": 0}, {"command_attempted": 1},
            {"command_attempted": False}, {"probe_reported": True, "outcome": "UNKNOWN"},
            {"probe_reported": 1}, {"probe": {"init": False, "query": 0, "device_count": 2}},
            {"probe": {"init": 0, "query": False, "device_count": 2}},
            {"probe": {"init": 0, "query": 0, "device_count": True}},
            {"probe": {"init": 0, "query": 0, "device_count": 1.0}},
            {"probe": {"init": 0, "query": 1, "device_count": 2}},
            {"probe": {"init": 0, "query": 0, "device_count": 0}},
            {"probe": {"init": 0, "query": 0, "device_count": 2, "qualified": True}},
            {"digest": "sha256:" + "b" * 64}, {"digest": None}, {"reference": "mutable:latest"},
            {"access": "unknown"}, {"platform": "linux/amd64"}, {"command": []},
            {"signature": "not-verified"}, {"hardware_identity": "not-verified"},
        )
        for update in mutations:
            with self.subTest(update=update):
                result = self.validate_cli(dict(good, **update), 1)
                self.assertEqual(result, {"valid": False, "kind": "gpu-probe", "version": "1",
                                          "code": "invalid_evidence"})

    def test_impossible_failure_and_refusal_shapes_do_not_validate(self):
        fail, _ = self.produce(driver=bad("driver failed"))
        daemon, _ = self.produce(info=CmdResult([], 127, not_found=True))
        before_start = gpu_probe.probe(REF, runner=self.fail)
        no_cleanup_name = dict(fail)
        no_cleanup_name.pop("container_name")
        for record in (
            no_cleanup_name, dict(fail, cleanup_succeeded=0), dict(fail, probe={"device_count": 2}),
            dict(daemon, command_attempted=True), dict(daemon, command={}), dict(daemon, available_when=None),
            dict(before_start, command={}), dict(before_start, outcome="UNKNOWN"),
        ):
            with self.subTest(outcome=record["outcome"]):
                self.assertEqual(self.validate_cli(record, 1)["code"], "invalid_evidence")

    def test_output_does_not_echo_or_trust_child_command_metadata(self):
        good, _ = self.produce()
        doc = dict(good, command={"argv": ["/private/customer/path"], "stdout": "SENSITIVE_CHILD_TEXT",
                                  "returncode": "opaque", "timed_out": True})
        with patch.object(cli.safe, "read_small_file", return_value=json.dumps(doc).encode()):
            code, out, err = run("validate", "record.json", "--json")
        self.assertEqual((code, err, json.loads(out)), (0, "", ACCEPT))
        self.assertNotIn("SENSITIVE_CHILD_TEXT", out)
        self.assertNotIn("/private/customer/path", out)
        self.assertNotIn(REF, out)

    def test_versions_and_ambiguous_discriminators_fail_closed(self):
        doc, _ = self.produce()
        unknown_version = dict(doc, schema_version="gpu-probe/private-version")
        self.assertEqual(self.validate_cli(unknown_version, 1),
                         {"valid": False, "kind": "gpu-probe", "version": None, "code": "unsupported_version"})
        for extra in ({"format": "unrelated/1"}, {"document": DOCUMENT}, {"tool": {"name": "egrit-preflight"}}):
            with self.subTest(extra=extra):
                combo = copy.deepcopy(doc)
                combo.update(extra)
                self.assertEqual(self.validate_cli(combo, 1)["code"], "ambiguous_format")
        self.assertEqual(self.validate_cli(dict(doc, schema_version="runc-gpu/1"), 1)["code"], "unsupported_format")
        self.assertEqual(self.validate_cli(doc, 1, "--reference-sha256", DIGEST)["code"], "unexpected_reference_pin")
