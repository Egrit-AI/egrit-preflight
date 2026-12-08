"""Use the real CLI and bounded evidence reader with no runtime or network."""

from contextlib import ExitStack, contextmanager, redirect_stderr
import datetime
import io
import json
import ntpath
import os
from pathlib import Path
import stat
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from egrit_preflight import capture, cli, pack
from egrit_preflight.evidence_validation import MAX_EVIDENCE_BYTES


FIXTURES = Path(__file__).parent / "fixtures"
REPORT = FIXTURES / "reports/valid/doctor-only.json"
PROFILE = FIXTURES / "profiles/valid/complete-declared.json"
V1 = FIXTURES / "serval/eurosat-cpu.assessment.json"
V2 = FIXTURES / "serval-v2/eurosat-cpu.assessment.json"
REFERENCE_SHA256 = "sha256:fa65fc47e3a6336d43f7dc3122490ceb00a8b9da30b31fb51685360c3d09d8b5"
PACK = FIXTURES.parents[1] / "examples" / "kit" / "sample-pack.json"
UNREADABLE = {"valid": False, "kind": None, "version": None, "code": "unreadable_input"}


def run(*argv):
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(["validate", *map(str, argv)], out=out, err=err)
    return code, out.getvalue(), err.getvalue()


@contextmanager
def descriptor(data, *, name="synthetic.json", mode=stat.S_IFREG):
    """Exercise the real safe reader with a fake OS descriptor for deterministic bytes."""
    with ExitStack() as stack:
        opened = stack.enter_context(patch("os.open", return_value=73))
        status = stack.enter_context(patch("os.fstat", return_value=SimpleNamespace(st_mode=mode)))
        data = io.BytesIO(data)
        reads = stack.enter_context(patch("os.read", side_effect=lambda fd, limit: data.read(limit)))
        close = stack.enter_context(patch("os.close"))
        yield reads
        opened.assert_called_once_with(name, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
        status.assert_called_once_with(73)
        close.assert_called_once_with(73)


class ValidationCliTests(unittest.TestCase):
    def setUp(self):
        guards = ExitStack()
        self.addCleanup(guards.close)
        for target in ("socket.socket", "socket.getaddrinfo", "subprocess.Popen", "pathlib.Path.mkdir",
                       "egrit_preflight.cli.local_docker", "egrit_preflight.cli._environment",
                       "egrit_preflight.cli.run_doctor", "egrit_preflight.safe.write_private",
                       "egrit_preflight.capture.write_bundle", "egrit_preflight.capture.restore", "sys.stdin.read"):
            guards.enter_context(patch(target, side_effect=AssertionError(target)))
        file_open = io.open

        def read_only(*args, **kwargs):
            mode = args[1] if len(args) > 1 else kwargs.get("mode", "r")
            self.assertNotRegex(mode, r"[wa+x]")
            return file_open(*args, **kwargs)

        guards.enter_context(patch("io.open", side_effect=read_only))
        guards.enter_context(patch("builtins.open", side_effect=read_only))
        os_open = os.open

        def read_only_fd(path, flags, *args, **kwargs):
            self.assertFalse(flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_TRUNC))
            return os_open(path, flags, *args, **kwargs)

        guards.enter_context(patch("os.open", side_effect=read_only_fd))

    def outcome(self, expected_exit, path, *args):
        code, out, err = run(path, "--json", *args)
        self.assertEqual((code, err), (expected_exit, ""))
        data = json.loads(out)
        self.assertEqual(set(data), {"valid", "kind", "version", "code"})
        return data

    def test_valid_retained_evidence_families(self):
        for path, kind, version, options in (
            (REPORT, "report", "1", ()),
            (PROFILE, "vendor-profile", "1", ()),
            (V1, "target-assessment", "1", ()),
            (V2, "target-assessment", "2", ("--reference-sha256", REFERENCE_SHA256)),
        ):
            with self.subTest(path=path):
                self.assertEqual(self.outcome(0, path, *options),
                                 {"valid": True, "kind": kind, "version": version, "code": None})

    def test_target_pack_with_scoped_clock(self):
        class Clock(datetime.datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime.datetime(2026, 12, 15, tzinfo=tz)

        with patch.object(pack, "datetime", SimpleNamespace(datetime=Clock, timezone=datetime.timezone,
                                                            timedelta=datetime.timedelta)):
            self.assertEqual(self.outcome(0, PACK),
                             {"valid": True, "kind": "target-pack", "version": "1", "code": None})

    def test_capture_manifest_does_not_open_a_listed_result(self):
        manifest = {
            "format": capture.FORMAT, "created_at": "2026-12-08T00:00:00Z", "tool_version": "fixture",
            "environment": None, "scope": "fixture",
            "steps": {"image": {"ran": True, "reason": None, "file": "image.json"}},
            "files": {"image.json": "sha256:" + "1" * 64},
        }
        # Only this one fake descriptor can be opened, not any listed result or checksum.
        with descriptor(json.dumps(manifest).encode()):
            self.assertEqual(self.outcome(0, "synthetic.json"),
                             {"valid": True, "kind": "capture-manifest", "version": "1", "code": None})

    def test_reference_pin_is_explicit_and_used_only_by_assessment_v2(self):
        for path, options, expected in (
            (V2, (), "reference_required"),
            (V2, ("--reference-sha256", "invalid"), "invalid_reference_pin"),
            (V2, ("--reference-sha256", "sha256:" + "0" * 64), "reference_mismatch"),
            (V1, ("--reference-sha256", REFERENCE_SHA256), "unexpected_reference_pin"),
            (REPORT, ("--reference-sha256", REFERENCE_SHA256), "unexpected_reference_pin"),
        ):
            with self.subTest(path=path, options=options):
                self.assertEqual(self.outcome(1, path, *options)["code"], expected)

    def test_malformed_unknown_and_ambiguous_evidence_never_echoes_payload(self):
        for data, expected in (
            (b"private-content with no JSON", "invalid_json"),
            (b'{"format":"private-content/0"}', "unsupported_format"),
            (b'{"format":"egrit-preflight.capture/private-content"}', "unsupported_version"),
            (b'{"format":"x","format":"private-content"}', "invalid_json"),
            (b'{"format":"private-content","tool":{"name":"egrit-preflight"},"schema_version":"1"}',
             "ambiguous_format"),
        ):
            with self.subTest(expected=expected), descriptor(data):
                code, out, err = run("synthetic.json", "--json")
                self.assertEqual((code, err), (1, ""))
                self.assertNotIn("private-content", out)
                self.assertEqual(json.loads(out)["code"], expected)

    def test_cap_uses_the_library_limit_and_refuses_over_bound_before_parsing(self):
        with descriptor(b"{}" + b" " * (MAX_EVIDENCE_BYTES - 2)) as reads:
            self.assertEqual(self.outcome(1, "synthetic.json")["code"], "unsupported_format")
            self.assertEqual(reads.call_args_list[0].args, (73, MAX_EVIDENCE_BYTES + 1))
        with descriptor(b"{}" + b" " * (MAX_EVIDENCE_BYTES - 1)) as reads:
            self.assertEqual(self.outcome(2, "synthetic.json"), UNREADABLE)
            reads.assert_called_once_with(73, MAX_EVIDENCE_BYTES + 1)

    def test_path_refusals_do_not_touch_stdin_uri_or_unc(self):
        for path in ("-", "https://private-host/data.json", "file:/private-path", r"\\private-host\item",
                     "//private-host/item", ""):
            with self.subTest(path=path), patch.object(cli.safe, "read_small_file") as reader:
                self.assertEqual(self.outcome(2, path), UNREADABLE)
                reader.assert_not_called()

    def test_mixed_unc_and_single_letter_uri_refused_with_posix_and_windows_drives(self):
        refused = (r"/\private-host\share\input.json", r"\/private-host/share/input.json",
                   "z://private-host/share/input.json")
        for splitdrive in (os.path.splitdrive, ntpath.splitdrive):
            with patch.object(cli.os.path, "splitdrive", splitdrive):
                for path in refused:
                    with self.subTest(path=path, splitdrive=splitdrive), \
                         patch.object(cli.safe, "read_small_file") as reader:
                        self.assertEqual(self.outcome(2, path), UNREADABLE)
                        reader.assert_not_called()
        # A conventional local Windows drive mapping is not mistaken for a URI.
        windows_path = r"Z:\fixtures\record.json"
        with patch.object(cli.os.path, "splitdrive", ntpath.splitdrive), descriptor(b"{}", name=windows_path):
            self.assertEqual(self.outcome(1, windows_path)["code"], "unsupported_format")

    def test_directory_missing_special_and_os_errors_are_generic(self):
        for path in (FIXTURES, FIXTURES / "private-missing-path.json", "private-null\0path"):
            with self.subTest(path=path):
                self.assertEqual(self.outcome(2, path), UNREADABLE)
        with descriptor(b"", mode=stat.S_IFIFO) as reads:
            self.assertEqual(self.outcome(2, "synthetic.json"), UNREADABLE)
            reads.assert_not_called()
        with patch("os.open", side_effect=PermissionError("private-denied-path")):
            code, out, err = run("private-denied-path")
        self.assertEqual((code, out), (2, ""))
        self.assertIn("unreadable_input", err)
        self.assertNotIn("private-denied-path", err)

    def test_human_summary_and_missing_operand(self):
        code, out, err = run(REPORT)
        self.assertEqual((code, err), (0, ""))
        self.assertIn("report version 1", out)
        self.assertIn("not proof of authenticity or hardware execution", out)
        self.assertNotIn(str(REPORT), out)
        with descriptor(b"no JSON"):
            code, out, err = run("synthetic.json")
        self.assertEqual((code, out, err), (1, "Invalid evidence: invalid_json.\n", ""))
        with redirect_stderr(io.StringIO()) as output, self.assertRaises(SystemExit) as exc:
            run("--json")
        self.assertEqual(exc.exception.code, 2)
        self.assertIn("FILE", output.getvalue())
