import json
import unittest

from scripts.check_public_cli import BaselineError, baseline


VERSION = "0.5.2"
CATALOGUE = {"format": "egrit-preflight.target-list/1", "records": [{"id": "sample", "status": "declared"}]}


class PublicCliBaselineTests(unittest.TestCase):
    def invoke(self, *args):
        return {
            ("--version",): "egrit-preflight 0.5.2\n",
            ("--help",): "usage: egrit-preflight [-h] {target}\n",
            ("target", "--list", "--json"): self.catalogue,
        }[args]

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

    def test_different_bytes_on_repeat_are_rejected(self):
        responses = iter((self.catalogue, self.catalogue + "\n"))

        def changing(*args):
            return next(responses) if args == ("target", "--list", "--json") else self.invoke(*args)

        with self.assertRaisesRegex(BaselineError, "changed"):
            baseline(VERSION, VERSION, changing)
