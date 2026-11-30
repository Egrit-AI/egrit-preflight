"""The Release workflow builds at the epoch the release notes record and refuses any other wheel."""
import re
import unittest
from pathlib import Path

import egrit_preflight

ROOT = Path(__file__).resolve().parent.parent
EPOCH = r"^- Build epoch: `([1-9][0-9]*)`$"
WHEEL = r"^- Wheel SHA-256: `([0-9a-f]{64})`$"


def pinned(text):
    epoch = re.findall(EPOCH, text, re.M)
    wheel = re.findall(WHEEL, text, re.M)
    if len(epoch) != 1 or len(wheel) != 1:
        return None
    return int(epoch[0]), wheel[0]


class ReleasePin(unittest.TestCase):
    def test_the_workflow_reads_the_same_two_lines_this_test_reads(self):
        workflow = (ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")
        self.assertIn(EPOCH, workflow)
        self.assertIn(WHEEL, workflow)
        self.assertIn("SOURCE_DATE_EPOCH: ${{ steps.pinned.outputs.epoch }}", workflow)
        self.assertIn("sha256sum --check --strict", workflow)

    def test_the_current_versions_notes_name_one_epoch_and_one_wheel(self):
        notes = ROOT / "docs/releases" / f"v{egrit_preflight.__version__}.md"
        self.assertIsNotNone(pinned(notes.read_text(encoding="utf-8")), f"{notes} lacks the two qualified-build lines")

    def test_notes_without_the_lines_or_with_two_of_one_are_refused(self):
        line_e, line_w = "- Build epoch: `1796001683`", "- Wheel SHA-256: `" + "a" * 64 + "`"
        self.assertEqual(pinned(f"{line_e}\n{line_w}\n"), (1796001683, "a" * 64))
        for text in ("", line_e, line_w, f"{line_e}\n{line_e}\n{line_w}", f"{line_e}\n- Wheel SHA-256: `ABC`",
                     f"- Build epoch: `0`\n{line_w}", f"  {line_e}\n{line_w}"):
            self.assertIsNone(pinned(text), text)


if __name__ == "__main__":
    unittest.main()
