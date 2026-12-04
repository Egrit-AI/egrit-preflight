"""Check that users can verify the wheel named in the current release notes."""
import re
import unittest
from pathlib import Path

from egrit_preflight import __version__


ROOT = Path(__file__).resolve().parents[1]


class WheelInstructionsTests(unittest.TestCase):
    def test_qualified_wheel_instructions(self):
        notes = (ROOT / "docs" / "releases" / f"v{__version__}.md").read_text()
        readme = (ROOT / "README.md").read_text()
        install = readme.split("## Install\n", 1)[1].split("\n## ", 1)[0]
        digest = re.search(r"^- Wheel SHA-256: `([0-9a-f]{64})`$", notes, re.M).group(1)
        wheel = f"egrit_preflight-{__version__}-py3-none-any.whl"
        for section in (install, notes):
            with self.subTest(section=section[:40]):
                self.assertIn(f"pip download --no-deps --only-binary=:all: egrit-preflight=={__version__}", section)
                self.assertIn(f"'{digest}' '{wheel}' | sha256sum --check -", section)
                self.assertIn(f"python3 -m zipfile -e {wheel} unpacked", section)
                self.assertIn("PYTHONPATH=unpacked python3 -m egrit_preflight device --inventory", section)

    def test_first_quickstart_command(self):
        quickstart = (ROOT / "README.md").read_text().split("## Quickstart\n", 1)[1]
        first = quickstart.split("```sh\n", 1)[1].splitlines()[0]
        self.assertEqual(first.partition("#")[0].strip(), "egrit-preflight device --inventory")
