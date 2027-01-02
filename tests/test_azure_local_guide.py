"""The Azure Local Thor guide: present, linked, dated, and naming only commands that exist."""

import json
import re
import unittest
from pathlib import Path

from tests.test_docs_commands import fenced_lines

ROOT = Path(__file__).resolve().parent.parent
GUIDE = ROOT / "docs" / "azure-local-thor.md"
LINK = "https://github.com/Egrit-AI/egrit-preflight/blob/main/docs/azure-local-thor.md"
RECORD = ROOT / "examples" / "target-azure-local-2610-agx-thor.json"


class AzureLocalGuideTests(unittest.TestCase):
    def test_the_page_exists_and_the_readme_links_it_absolutely(self):
        self.assertTrue(GUIDE.is_file())
        self.assertIn(f"]({LINK})", (ROOT / "README.md").read_text(encoding="utf-8"))

    def test_its_sources_are_dated_and_it_says_it_has_not_run_on_a_device(self):
        text = GUIDE.read_text(encoding="utf-8")
        self.assertIn("Retrieved 2026-12-04", text)
        self.assertIn("Nothing on this page has yet been run on such a device", text)
        self.assertIn("learn.microsoft.com", text)

    def test_the_gaps_it_names_match_the_record(self):
        record = json.loads(RECORD.read_text(encoding="utf-8"))
        self.assertIsNone(record["software"]["jetson_linux"])
        self.assertIsNone(record["runtimes"]["cuda"])
        self.assertIsNone(record["runtimes"]["tensorrt"])
        self.assertIn(RECORD.name, GUIDE.read_text(encoding="utf-8"))

    def test_every_command_it_names_exists(self):
        from egrit_preflight import cli
        commands = set(cli.build_parser()._subparsers._group_actions[0].choices)
        text = GUIDE.read_text(encoding="utf-8")
        named = set(re.findall(r"egrit-preflight ([a-z-]+)", text))
        examples = set()
        for line in fenced_lines(text):
            match = re.match(r"egrit-preflight ([a-z-]+)(?:\s|$)", line.strip())
            if match:
                examples.add(match.group(1))
        missing = {"doctor", "report", "device", "gpu-probe"} - examples
        self.assertFalse(missing, f"Azure Local guide needs fenced examples for: {', '.join(sorted(missing))}")
        for name in sorted(named):
            self.assertIn(name, commands)


if __name__ == "__main__":
    unittest.main()
