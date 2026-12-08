import importlib.util
import json
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("matrix_renderer", ROOT / "scripts" / "render_verification_matrix.py")
renderer = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(renderer)


class VerificationMatrixTests(unittest.TestCase):
    def setUp(self):
        self.document = json.loads(renderer.SOURCE.read_text(encoding="utf-8"))

    def test_committed_view_is_current(self):
        self.assertEqual(renderer.render(self.document), renderer.DEST.read_text(encoding="utf-8"))

    def test_duplicate_id_rejected(self):
        self.document["entries"].append(self.document["entries"][0])
        with self.assertRaises(ValueError):
            renderer.render(self.document)

    def test_unexecuted_pass_rejected(self):
        entry = next(e for e in self.document["entries"] if e["provenance"] == "not-run")
        entry["result"] = "PASS"
        with self.assertRaises(ValueError):
            renderer.render(self.document)

    def test_unknown_version_rejected(self):
        self.document["schema_version"] = "999"
        with self.assertRaises(ValueError):
            renderer.render(self.document)
