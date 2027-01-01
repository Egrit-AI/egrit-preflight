from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from egrit_preflight.cli import main
from scripts.render_cli_capabilities import describe, render


class CliCapabilitiesTests(unittest.TestCase):
    def test_checked_in_reference_matches_parser(self):
        path = Path(__file__).resolve().parents[1] / "docs" / "cli-capabilities.json"
        self.assertEqual(path.read_bytes(), render().encode("utf-8"))

    def test_check_reports_unreadable_references_without_a_traceback(self):
        script = Path(__file__).resolve().parents[1] / "scripts" / "render_cli_capabilities.py"
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            for path in (folder / "missing.json", folder):
                with self.subTest(path=path.name):
                    result = subprocess.run(
                        [sys.executable, script, "--check", path],
                        capture_output=True, text=True, check=False,
                    )
                    self.assertEqual(result.returncode, 1)
                    self.assertEqual(result.stdout, "")
                    self.assertEqual(result.stderr, "Cannot read the CLI capability reference.\n")
            self.assertEqual(list(folder.iterdir()), [])

    def test_check_accepts_exact_bytes_and_refuses_stale_bytes(self):
        script = Path(__file__).resolve().parents[1] / "scripts" / "render_cli_capabilities.py"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "reference.json"
            content = render().encode("utf-8")
            for supplied, status, message in (
                (content, 0, ""),
                (content + b" ", 1, "CLI capability reference is stale"),
            ):
                with self.subTest(status=status):
                    path.write_bytes(supplied)
                    result = subprocess.run(
                        [sys.executable, script, "--check", path],
                        capture_output=True, text=True, check=False,
                    )
                    self.assertEqual(result.returncode, status)
                    self.assertEqual(result.stdout, "")
                    self.assertTrue(result.stderr.startswith(message))
                    if status == 0:
                        self.assertEqual(result.stderr, "")
                    self.assertEqual(path.read_bytes(), supplied)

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
