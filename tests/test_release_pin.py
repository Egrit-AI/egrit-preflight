"""The Release workflow requires a qualified build epoch, wheel digest and board-kit digest."""
import re
import unittest
from pathlib import Path

import egrit_preflight

ROOT = Path(__file__).resolve().parent.parent
EPOCH = r"^- Build epoch: `([1-9][0-9]*)`$"
WHEEL = r"^- Wheel SHA-256: `([0-9a-f]{64})`$"
KIT = r"^- Kit SHA-256: `([0-9a-f]{64})`$"


def pinned(text):
    epoch = re.findall(EPOCH, text, re.M)
    wheel = re.findall(WHEEL, text, re.M)
    kit = re.findall(KIT, text, re.M)
    if len(epoch) != 1 or len(wheel) != 1 or len(kit) != 1:
        return None
    return int(epoch[0]), wheel[0], kit[0]


class ReleasePin(unittest.TestCase):
    def test_the_workflow_reads_the_same_three_lines_this_test_reads(self):
        workflow = (ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")
        self.assertIn(EPOCH, workflow)
        self.assertIn(WHEEL, workflow)
        self.assertIn(KIT, workflow)
        self.assertIn("SOURCE_DATE_EPOCH: ${{ steps.pinned.outputs.epoch }}", workflow)
        self.assertIn("sha256sum --check --strict", workflow)

    def test_the_workflow_refuses_a_kit_that_is_not_the_qualified_one(self):
        workflow = (ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")
        self.assertIn("if len(kit) != 1:", workflow)
        self.assertIn('scripts/build_kit.py --wheel "$1" --epoch "$SOURCE_DATE_EPOCH"', workflow)
        self.assertIn('echo "$KIT_SHA256  release/$kit" | sha256sum --check --strict', workflow)
        # The kit is published with the GitHub release and never copied to the PyPI upload.
        self.assertIn("release/*.whl release/*.tar.gz release/*.tar --repo", workflow)
        self.assertIn("cp release/*.whl release/*.tar.gz dist/", workflow)
        self.assertNotIn("release/*.tar dist/", workflow)

    def test_the_current_version_names_one_epoch_one_wheel_and_one_kit(self):
        notes = ROOT / "docs/releases" / f"v{egrit_preflight.__version__}.md"
        self.assertIsNotNone(pinned(notes.read_text(encoding="utf-8")), f"{notes} lacks the three qualified-build lines")

    def test_notes_without_the_lines_or_with_two_of_one_are_refused(self):
        line_e, line_w = "- Build epoch: `1796001683`", "- Wheel SHA-256: `" + "a" * 64 + "`"
        line_k = "- Kit SHA-256: `" + "b" * 64 + "`"
        valid = f"{line_e}\n{line_w}\n{line_k}\n"
        self.assertEqual(pinned(valid), (1796001683, "a" * 64, "b" * 64))
        for field in (line_e, line_w, line_k):
            for replacement in ("", f"{field}\n{field}", f"  {field}"):
                with self.subTest(field=field, replacement=replacement):
                    self.assertIsNone(pinned(valid.replace(field, replacement, 1)))
        for field, malformed in (
            (line_e, "- Build epoch: `0`"),
            (line_w, "- Wheel SHA-256: `ABC`"),
            (line_k, "- Kit SHA-256: `" + "B" * 64 + "`"),
        ):
            with self.subTest(field=field, malformed=malformed):
                self.assertIsNone(pinned(valid.replace(field, malformed, 1)))


if __name__ == "__main__":
    unittest.main()
