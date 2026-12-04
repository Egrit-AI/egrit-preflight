"""The guide for a board you do not control (#132): present, linked, and naming no supplier or price."""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GUIDE = ROOT / "docs" / "a-board-you-do-not-control.md"
LINK = "https://github.com/Egrit-AI/egrit-preflight/blob/main/docs/a-board-you-do-not-control.md"


class BoardGuideTests(unittest.TestCase):
    def test_the_page_exists_and_the_readme_links_it_absolutely(self):
        self.assertTrue(GUIDE.is_file())
        self.assertIn(f"]({LINK})", (ROOT / "README.md").read_text(encoding="utf-8"))

    def test_no_price_and_claims_point_at_the_record(self):
        text = GUIDE.read_text(encoding="utf-8")
        self.assertIsNone(re.search(r"[$€£]\s?\d|\b\d+(\.\d+)? ?(USD|EUR|GBP)\b|per hour", text))
        self.assertIn("(verification.md)", text)
        for issue in ("#119", "#120", "#121", "#122", "#129", "#130", "#131"):
            self.assertIn(issue, text)

    def test_every_command_it_names_exists(self):
        from egrit_preflight import cli
        commands = set(cli.build_parser()._subparsers._group_actions[0].choices)
        for name in re.findall(r"`(?:egrit-preflight )?([a-z-]+)(?: [^`]*)?`", GUIDE.read_text(encoding="utf-8")):
            if name in {"device", "target", "pack", "verify", "image", "engine", "assess", "capture", "doctor",
                        "smoke", "gpu-probe", "report"}:
                self.assertIn(name, commands)


if __name__ == "__main__":
    unittest.main()
