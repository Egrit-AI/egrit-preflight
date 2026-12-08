"""Stable runtime package diagnostics from real readers, without Docker or registry access."""

from contextlib import ExitStack, contextmanager
from functools import partial
import io
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from egrit_preflight import cli, contract, packages
from egrit_preflight.runner import CmdResult
from tests.fakes import (_tar, DIGEST, FakeRunner, bad, docker_ok, dpkg_status, image_archive, image_inspect,
                         layer, local_linux_image_inspect, ok, save_rule)


REF = f"registry.example/l4t-jetpack:r36.4.0@{DIGEST}"
TARGET = Path(__file__).resolve().parents[1] / "examples" / "target-orin-nano-jetpack-6.2.json"
STATUS = "var/lib/dpkg/status"


def export(archive, result=None):
    rule = save_rule(archive) if result is None else (("docker", "image", "save"), result)
    return FakeRunner([rule])


class PackageDiagnostics(unittest.TestCase):
    def setUp(self):
        guard = ExitStack()
        self.addCleanup(guard.close)
        for boundary in ("socket.socket", "socket.getaddrinfo", "subprocess.Popen"):
            guard.enter_context(patch(boundary, side_effect=AssertionError(boundary)))

    def codes(self, runner, architecture="arm64"):
        entries = packages.read_image_packages(REF, runner, architecture)
        for entry in entries.values():
            self.assertIsNone(entry["value"])
            self.assertIsInstance(entry["reason"], str)
        return {key: entry["reason_code"] for key, entry in entries.items()}

    def test_archive_reasons_consider_only_known_failure_classes(self):
        manifest = ("manifest.json", json.dumps([{"Layers": ["a/layer.tar"]}]).encode())
        for archive, expected in (
            (b"not a tar", "archive_unreadable"),
            (_tar([("data", b"text")]), "manifest_unusable"),
            (_tar([manifest]), "layer_unavailable"),
            (_tar([manifest, ("a/layer.tar", b"\x28\xb5\x2f\xfd" + b"\0" * 2000)]), "layer_unreadable"),
            (image_archive([layer({STATUS: None})]), "database_unreadable"),
            (image_archive([layer({"var/lib/dpkg": b"not a directory"})]), "database_unreadable"),
            (image_archive([layer({})]), "database_absent"),
        ):
            with self.subTest(expected=expected):
                value, paths, reason = packages.read_archive(io.BytesIO(archive))
                self.assertIsNone(value)
                self.assertEqual(paths, [])
                self.assertIsInstance(reason, str)
                self.assertEqual(set(self.codes(export(archive)).values()), {expected})

    def test_archive_clock_timeout_stays_a_human_reason_and_bounded_code(self):
        archive = image_archive([layer({})])
        with patch.object(packages.time, "monotonic", side_effect=[0, packages.SAVE_TIMEOUT + 1]):
            self.assertEqual(set(self.codes(export(archive)).values()), {"export_timeout"})

    def test_transport_failure_is_not_inferred_from_stderr_and_retry_is_unchanged(self):
        message = "permission denied for /private/run/example"
        failed = export(None, bad(message))
        codes = self.codes(failed)
        self.assertEqual(set(codes.values()), {"export_failed"})
        self.assertEqual(len(failed.calls), 2)
        self.assertNotIn(message, json.dumps(codes))
        timed = export(None, CmdResult([], 137, b"", message, timed_out=True))
        self.assertEqual(set(self.codes(timed).values()), {"export_timeout"})
        self.assertEqual(len(timed.calls), 1)
        unavailable = lambda *args, **kwargs: self.fail("an export was not available")
        self.assertEqual(set(self.codes(unavailable).values()), {"stream_unavailable"})
        self.assertEqual(set(self.codes(unavailable, architecture=None).values()), {"architecture_unknown"})

    def test_limit_refusal_does_not_restart_export(self):
        data = dpkg_status(("cuda-cudart-12-6", "12.6.68-1"))
        archive = image_archive([layer({"var/lib/dpkg/status.d/a": data, "var/lib/dpkg/status.d/b": data})])
        runner = export(None, bad("producer stopped", code=-9, stdout=archive))
        with patch.object(packages, "MAX_STATUS_D_FILES", 1):
            self.assertEqual(set(self.codes(runner).values()), {"archive_limit"})
        self.assertEqual(len(runner.calls), 1)

    def test_packages_are_not_guessed_from_unusable_or_absent_candidates(self):
        for db, reason in (
            (dpkg_status(("cuda-runtime-12-6", "12.6.68-1")), "package_absent"),
            (dpkg_status(("cuda-cudart-12-6", "11.4.0-1")), "package_version_inconsistent"),
            (dpkg_status(("cuda-cudart-12-6", "12.6.68-1"), ("cuda-cudart-11-4", "11.4.298-1")),
             "package_versions_ambiguous"),
        ):
            with self.subTest(reason=reason):
                self.assertEqual(self.codes(export(image_archive([layer({STATUS: db})])))["cuda"], reason)

    def report(self, runner, *extra):
        out, err = io.StringIO(), io.StringIO()
        doctor = partial(cli.run_doctor, system="Linux", machine="aarch64")
        with patch.object(cli, "run_doctor", doctor):
            code = cli.main(["report", "--json", "--image", REF, "--target", str(TARGET), *extra],
                            out=out, err=err, runner=runner, environment=None)
        self.assertEqual((code, err.getvalue()), (0, ""))
        report, problems = contract.load_report(out.getvalue())
        self.assertEqual(problems, [])
        self.assertEqual(report["schema_version"], "1")
        self.assertFalse(report["hardware_verified"])
        self.assertFalse(report["provenance"]["smoke_executed"])
        return report

    def test_real_cli_reports_additive_missing_detail_without_raw_output_in_code(self):
        message = "permission denied: /private/run/example"
        runner = FakeRunner(docker_ok() + [(("docker", "image", "inspect"), ok(image_inspect("arm64"))),
                                           (("docker", "image", "save"), bad(message))])
        report = self.report(runner)
        checks = {c["id"]: c for c in report["checks"]}
        view = contract.allowlisted_view(report)
        self.assertNotIn("not_established_codes", json.dumps(view))
        for name in ("runtime.cuda", "runtime.tensorrt"):
            c = checks[name]
            self.assertEqual((c["outcome"], c["evidence"]), ("UNKNOWN", "none"))
            self.assertIsNone(c["detail"]["observed_in_image"])
            self.assertIn(message, c["detail"]["not_established"]["observed_in_image"])
            self.assertEqual(c["detail"]["not_established_codes"], {"observed_in_image": "export_failed"})

    def test_ordinary_database_and_package_absence_keep_legacy_report_detail(self):
        for members in ({}, {STATUS: dpkg_status(("unrelated", "1.0-1"))}):
            runner = FakeRunner(docker_ok() + [(("docker", "image", "inspect"), ok(image_inspect("arm64"))),
                                               save_rule(image_archive([layer(members)]))])
            report = self.report(runner)
            checks = {c["id"]: c for c in report["checks"]}
            detail = checks["runtime.cuda"]["detail"]
            self.assertIn("observed_in_image", detail["not_established"])
            self.assertNotIn("not_established_codes", detail)

    def test_selected_whiteout_and_opaque_layers_report_actual_database_removal(self):
        lower = layer({STATUS: dpkg_status(("cuda-cudart-12-6", "12.6.68-1"))})
        for kind, upper in (("whiteout", layer({}, whiteouts=[STATUS])),
                            ("opaque", layer({}, opaque=["var/lib/dpkg"]))):
            with self.subTest(kind=kind):
                archive = image_archive([lower, upper])
                self.assertEqual(set(self.codes(export(archive)).values()), {"database_removed_by_whiteout"})
                runner = FakeRunner(docker_ok() + [(("docker", "image", "inspect"), ok(image_inspect("arm64"))),
                                                   save_rule(archive)])
                report = self.report(runner)
                runtime = next(c for c in report["checks"] if c["id"] == "runtime.cuda")
                self.assertEqual((runtime["outcome"], runtime["evidence"]), ("UNKNOWN", "none"))
                self.assertIsNone(runtime["detail"]["observed_in_image"])
                self.assertIn("removed a retained database entry", runtime["detail"]["not_established"]["observed_in_image"])
                self.assertEqual(runtime["detail"]["not_established_codes"],
                                 {"observed_in_image": "database_removed_by_whiteout"})

    def test_marker_without_retained_paths_does_not_imply_removal(self):
        for kind, marker in (("whiteout", layer({}, whiteouts=[STATUS])),
                             ("opaque", layer({}, opaque=["var/lib/dpkg"]))):
            with self.subTest(kind=kind):
                archive = image_archive([layer({}), marker])
                self.assertEqual(set(self.codes(export(archive)).values()), {"database_absent"})
                runner = FakeRunner(docker_ok() + [(("docker", "image", "inspect"), ok(image_inspect("arm64"))),
                                                   save_rule(archive)])
                report = self.report(runner)
                runtime = next(c for c in report["checks"] if c["id"] == "runtime.cuda")
                self.assertNotIn("not_established_codes", runtime["detail"])

    def test_remaining_or_restored_database_takes_precedence_over_removal(self):
        cuda = dpkg_status(("cuda-cudart-12-6", "12.6.68-1"))
        old = dpkg_status(("cuda-cudart-11-4", "11.4.298-1"))
        status_part = "var/lib/dpkg/status.d/runtime"
        removed = layer({}, whiteouts=[STATUS])
        for case, layers in (
            ("split database remains", [layer({STATUS: old, status_part: cuda}), removed]),
            ("later restoration", [layer({STATUS: old}), removed, layer({STATUS: cuda})]),
            ("same-layer replacement", [layer({STATUS: old}), layer({STATUS: cuda}, whiteouts=[STATUS])]),
        ):
            with self.subTest(case=case):
                archive = image_archive(layers)
                found = packages.read_image_packages(REF, export(archive), "arm64")
                self.assertEqual(found["cuda"]["value"], "12.6.68")
                self.assertNotIn("reason_code", found["cuda"])
                self.assertEqual(found["tensorrt"]["reason_code"], "package_absent")

    def test_local_only_and_nonlocal_image_never_imply_package_processing(self):
        local = FakeRunner(docker_ok() + [(("docker", "image", "inspect"), ok(local_linux_image_inspect(
            "arm64", ["CUDA_VERSION=12.6"])))])
        remote = FakeRunner(docker_ok() + [(("docker", "image", "inspect"), bad("not present"))])

        @contextmanager
        def local_client():
            yield local

        with patch.object(cli, "local_docker", local_client):
            local_report = self.report(None, "--local-only")
        for report, runner in ((local_report, local), (self.report(remote), remote)):
            for cmd in ("save", "run", "pull"):
                self.assertFalse(any(cmd in argv for argv in runner.calls))
            detail = next(c for c in report["checks"] if c["id"] == "runtime.cuda").get("detail")
            self.assertNotIn("not_established_codes", detail or {})
        self.assertFalse(any(argv[:3] == ["docker", "buildx", "imagetools"] for argv in local.calls))
