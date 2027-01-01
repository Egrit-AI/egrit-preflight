from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import unittest

from egrit_preflight.cli import main
from scripts.render_cli_capabilities import describe, render


class CliCapabilitiesTests(unittest.TestCase):
    def test_checked_in_reference_matches_parser(self):
        path = Path(__file__).resolve().parents[1] / "docs" / "cli-capabilities.json"
        self.assertEqual(path.read_bytes(), render().encode("utf-8"))

    def test_report_capture_validate_match_real_help(self):
        commands = describe()["commands"]
        for name, flags in (
            ("report", ("--dry-run", "--smoke", "--yes", "--output", "-o")),
            ("capture", ("--dry-run", "--restore", "--json", "--directory", "-d", "--flake-lock", "--nix-closure")),
            ("device", ("--inventory", "--flake-lock", "--nix-closure")),
            ("validate", ("--reference-sha256", "--json")),
        ):
            with self.subTest(command=name):
                output = StringIO()
                with self.assertRaises(SystemExit) as exc, redirect_stdout(output):
                    main([name, "--help"])
                self.assertEqual(exc.exception.code, 0)
                inventory = {flag for option in commands[name]["options"] for flag in option["flags"]}
                for flag in flags:
                    self.assertIn(flag, inventory)
                    self.assertIn(flag, output.getvalue())
        self.assertEqual(commands["validate"]["positionals"], [
            {"name": "file", "arity": 1, "required_by_parser": True},
        ])

    def test_registry_and_parser_requirements(self):
        reference = describe()
        self.assertTrue(reference["subcommand_required_by_parser"])
        self.assertIn("assess", reference["commands"])
        self.assertEqual(reference["commands"]["target"]["mutually_exclusive"], [{
            "members": ["--jetpack", "--board", "--list", "--nearest", "--from-profile"], "required_by_parser": True,
        }])
        options = reference["commands"]["report"]["options"]
        by_flag = {flag: item for item in options for flag in item["flags"]}
        self.assertEqual(by_flag["--dry-run"]["arity"], 0)
        self.assertFalse(by_flag["--yes"]["required_by_parser"])
        self.assertEqual(by_flag["--image"]["arity"], 1)
        self.assertNotIn("default", by_flag["--test"])


class HelpListsEveryCommand(unittest.TestCase):
    def test_metavar_names_every_subcommand(self):
        import argparse
        from egrit_preflight.cli import build_parser
        sub = next(a for a in build_parser()._actions if isinstance(a, argparse._SubParsersAction))
        listed = set(sub.metavar.strip("{}").split(","))
        self.assertEqual(listed, set(sub.choices), "the help's command list must name every command")
