import hashlib
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from scripts import check_public_cli as checker
from scripts.check_public_cli import BaselineError, baseline


VERSION = "0.8.1"
CATALOGUE = {"format": "egrit-preflight.target-list/1", "records": [{"id": "sample", "status": "declared"}]}


class PublicCliBaselineTests(unittest.TestCase):
    def invoke(self, *args):
        return {
            ("--version",): "egrit-preflight 0.8.1\n",
            ("--help",): "usage: egrit-preflight [-h] {target}\n",
            ("target", "--list", "--json"): self.catalogue,
        }[args].encode("utf-8")

    def setUp(self):
        self.catalogue = json.dumps(CATALOGUE)

    def test_declared_catalogue_and_exact_version(self):
        result = baseline(VERSION, VERSION, self.invoke)
        self.assertEqual(result["installed_version"], VERSION)
        self.assertEqual(result["catalogue_records"], 1)
        self.assertRegex(result["catalogue_sha256"], "^[0-9a-f]{64}$")

    def test_distribution_and_console_versions_checked_separately(self):
        with self.assertRaisesRegex(BaselineError, "installed distribution"):
            baseline(VERSION, "0.5.1", self.invoke)
        with self.assertRaisesRegex(BaselineError, "console version"):
            baseline("0.5.1", "0.5.1", self.invoke)

    def test_catalogue_rejects_wrong_format_duplicate_or_observed_rows(self):
        for value in (
            "not JSON", json.dumps({"format": "another", "records": []}),
            json.dumps({**CATALOGUE, "records": CATALOGUE["records"] * 2}),
            json.dumps({**CATALOGUE, "records": [{"id": "sample", "status": "observed"}]}),
        ):
            with self.subTest(catalogue=value), self.assertRaises(BaselineError):
                self.catalogue = value
                baseline(VERSION, VERSION, self.invoke)

    def test_rejects_duplicate_json_members_at_any_depth(self):
        for text in (
            '{"format":"wrong","format":"egrit-preflight.target-list/1",'
            '"records":[{"id":"sample","status":"declared"}]}',
            '{"format":"egrit-preflight.target-list/1","records":'
            '[{"id":"sample","status":"declared","meta":{"x":1,"x":2}}]}',
        ):
            with self.subTest(catalogue=text), self.assertRaisesRegex(BaselineError, "duplicate JSON"):
                self.catalogue = text
                baseline(VERSION, VERSION, self.invoke)

    def test_rejects_nonfinite_json_numbers(self):
        for value in ("NaN", "Infinity", "-Infinity", "1e999"):
            self.catalogue = json.dumps(CATALOGUE)[:-1] + ',"meta":{"value":' + value + "}}"
            with self.subTest(value=value), self.assertRaisesRegex(BaselineError, "nonfinite"):
                baseline(VERSION, VERSION, self.invoke)

    def test_rejects_blank_catalogue_ids(self):
        for value in ("", "  ", "\t\n"):
            self.catalogue = json.dumps({**CATALOGUE, "records": [{"id": value, "status": "declared"}]})
            with self.subTest(value=value), self.assertRaisesRegex(BaselineError, "nonblank"):
                baseline(VERSION, VERSION, self.invoke)

    def test_hardware_flag_if_supplied_must_be_literal_false(self):
        for value in (True, 0, None, "false"):
            self.catalogue = json.dumps({**CATALOGUE, "hardware_verified": value})
            with self.subTest(value=value), self.assertRaisesRegex(BaselineError, "hardware verification"):
                baseline(VERSION, VERSION, self.invoke)
        self.catalogue = json.dumps({**CATALOGUE, "records": [
            {"id": "sample", "status": "declared", "meta": {"hardware_verified": True}},
        ]})
        with self.assertRaisesRegex(BaselineError, "hardware verification"):
            baseline(VERSION, VERSION, self.invoke)
        self.catalogue = json.dumps({**CATALOGUE, "hardware_verified": False})
        self.assertEqual(baseline(VERSION, VERSION, self.invoke)["catalogue_records"], 1)

    def test_catalogue_requires_utf8_bytes(self):
        def invalid(*args):
            return b"\xff" if args == ("target", "--list", "--json") else self.invoke(*args)

        with self.assertRaisesRegex(BaselineError, "catalogue output is not JSON"):
            baseline(VERSION, VERSION, invalid)

    def test_different_bytes_on_repeat_are_rejected(self):
        responses = iter((self.catalogue.encode("utf-8"), (self.catalogue + "\n").encode("utf-8")))

        def changing(*args):
            return next(responses) if args == ("target", "--list", "--json") else self.invoke(*args)

        with self.assertRaisesRegex(BaselineError, "changed"):
            baseline(VERSION, VERSION, changing)


class InstalledCatalogueBytesTests(unittest.TestCase):
    def run_fixture(self, *, change_on_repeat=False):
        raw = json.dumps(CATALOGUE)
        with tempfile.TemporaryDirectory() as tmp:
            prefix = Path(tmp)
            scripts = prefix / "bin"
            scripts.mkdir()
            cli = scripts / "egrit-preflight"
            lines = [
                "#!/bin/sh",
                'case "$1" in',
                "  --version) printf 'egrit-preflight 0.8.1\\n';;",
                "  --help) printf 'usage: egrit-preflight target\\n';;",
                "  target)",
            ]
            if change_on_repeat:
                lines.extend([
                    '    if [ -e "$HOME/listed" ]; then',
                    "      printf '%s\\n' '" + raw + "'",
                    "      exit 0",
                    "    fi",
                    '    : > "$HOME/listed"',
                ])
            lines.extend(["    printf '%s\\r\\n' '" + raw + "';;", "esac"])
            cli.write_text("\n".join(lines) + "\n", encoding="utf-8")
            cli.chmod(0o755)
            dist = SimpleNamespace(version=VERSION, locate_file=lambda _path: prefix)
            with patch.object(checker.sys, "prefix", str(prefix)), \
                    patch.object(checker.sysconfig, "get_path", return_value=str(scripts)), \
                    patch.object(checker.metadata, "distribution", return_value=dist):
                return checker.check_installed(VERSION), raw.encode("utf-8")

    def test_catalogue_digest_hashes_actual_crlf_stdout(self):
        result, raw = self.run_fixture()
        self.assertEqual(result["catalogue_sha256"], hashlib.sha256(raw + b"\r\n").hexdigest())

    def test_alternating_crlf_and_lf_are_distinct_output(self):
        with self.assertRaisesRegex(BaselineError, "changed"):
            self.run_fixture(change_on_repeat=True)
