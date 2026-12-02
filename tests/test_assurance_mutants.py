"""Keep headline assurance checks tied to the guards, not physical source lines."""

import ast
from pathlib import Path
import runpy
import unittest


ROOT = Path(__file__).resolve().parents[1]
MUTANTS = runpy.run_path(str(ROOT / "assurance" / "preflight" / "mutants.py"))


def headline_expressions(filename, source):
    """Exercise the same AST site selection as the mutation runner."""
    sites = list(MUTANTS["mutation_sites"](filename, ast.parse(source)))
    positions = MUTANTS["headline_sites"](filename, sites)
    return sorted(
        ast.dump(expr) for node, expr in sites if (node.lineno, node.col_offset) in positions
    )


class HeadlineMutations(unittest.TestCase):
    def test_moving_lines_does_not_change_which_mutations_are_headline(self):
        for filename, expected in (("contract.py", 11), ("outcomes.py", 4)):
            with self.subTest(filename=filename):
                source = (MUTANTS["SRC"] / filename).read_text()
                headline = headline_expressions(filename, source)
                self.assertEqual(len(headline), expected)
                self.assertEqual(headline_expressions(filename, "# shifted\n\n" + source), headline)

    def test_changed_guard_is_not_silently_dropped(self):
        source = (MUTANTS["SRC"] / "contract.py").read_text()
        changed = source.replace('doc.get("hardware_verified") is False', 'doc.get("hardware_verified") is True')
        self.assertNotEqual(changed, source)
        with self.assertRaisesRegex(SystemExit, "hardware_verified.+found 0"):
            headline_expressions("contract.py", changed)
