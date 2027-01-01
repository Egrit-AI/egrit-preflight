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

    def test_invalid_observation_date_rejected(self):
        entry = next(e for e in self.document["entries"] if e["date"])
        entry["date"] = "2026-13-40"
        with self.assertRaises(ValueError):
            renderer.render(self.document)

    def test_observation_date_has_one_portable_calendar_spelling(self):
        entry = next(e for e in self.document["entries"] if e["date"])
        for invalid in ("20261208", "2026-W50-2", "2024-W09-4"):
            with self.subTest(date=invalid):
                entry["date"] = invalid
                with self.assertRaisesRegex(ValueError, "invalid observation date"):
                    renderer.render(self.document)
        entry["date"] = "2024-02-29"
        self.assertIn("| 2024-02-29 |", renderer.render(self.document))

    def test_cpu_observation_on_jetson_is_not_a_gpu_claim(self):
        entry = next(e for e in self.document["entries"] if e["provenance"] == "rehearsed")
        entry.update(hardware="Orin Nano", provenance="observed", observation_scope="cpu",
                     result="PASS")
        renderer.render(self.document)

    def test_cpu_rehearsal_pass_is_retained(self):
        entry = next(e for e in self.document["entries"] if e["provenance"] == "rehearsed")
        entry.update(observation_scope="cpu", result="PASS")
        renderer.render(self.document)

    def test_not_observed_scope_cannot_carry_an_outcome(self):
        entry = next(e for e in self.document["entries"] if e["provenance"] == "rehearsed")
        entry.update(hardware="Thor", observation_scope="not-observed", result="PASS")
        with self.assertRaises(ValueError):
            renderer.render(self.document)

    def test_measured_gpu_scope_requires_observed_evidence(self):
        entry = next(e for e in self.document["entries"] if e["provenance"] == "rehearsed")
        entry["observation_scope"] = "measured-gpu"
        with self.assertRaises(ValueError):
            renderer.render(self.document)
