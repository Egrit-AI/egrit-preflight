"""EDGX boards as a report's target: `target --board`. Declared from the vendor's page. Not hardware verification."""

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

from egrit_preflight import catalogue, cli
from egrit_preflight.assessment_v2 import load_reference
from egrit_preflight.contract import load_report
from tests.fakes import INFO_ARM, FakeRunner, docker_ok, image_inspect, inspect_rule, ok

IMAGE = "registry.example/app:r36.4.3@sha256:" + "5" * 64
BOARDS = ("edgx-morus", "edgx-sterna")


def never(*args, **kwargs):
    raise AssertionError("no process may run")


def run(argv, runner=never):
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(argv, out=out, err=err, runner=runner)
    return code, out.getvalue(), err.getvalue()


class BoardTargetTests(unittest.TestCase):
    def report(self, board, model=None):
        """The two commands a developer types, against a scripted Docker. `model` stands in for the device tree."""
        env = ["CUDA_VERSION=12.6.10", "TENSORRT_VERSION=10.3.0"]
        fake = FakeRunner([inspect_rule(ok(image_inspect("arm64", env)))] + docker_ok(INFO_ARM))
        doctor = cli.run_doctor

        def with_model(**kw):
            doc = doctor(**kw)
            doc["environment"] = dict(doc["environment"], board=model)
            return doc
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "board.json"
            path.write_text(run(["target", "--board", board])[1])
            with mock.patch.object(cli, "run_doctor", with_model):
                _, out, _ = run(["report", "--image", IMAGE, "--target", str(path), "--json"], fake)
        doc, problems = load_report(out.encode())
        self.assertEqual(problems, [])
        return doc

    def test_record_repeats_the_reference_and_states_no_version(self):
        self.assertEqual(set(BOARDS), {t for t in cli.assessment_v2.DEFAULT_CONFIGURATION if t.startswith("edgx-")})
        for board in BOARDS:
            with self.subTest(board):
                code, out, err = run(["target", "--board", board])
                record, (reference, _) = json.loads(out), load_reference(board)
                self.assertEqual((code, err), (0, ""))
                self.assertEqual((record["module_id"], record["status"]), (board, "declared"))
                stated = set(record["software"].values()) | set(record["runtimes"].values())
                self.assertEqual(stated, {"not established"})
                self.assertNotIn("architecture", record)  # the vendor's page does not state one
                self.assertEqual(record["to_confirm"], reference["unknown"])
                (source,) = record["sources"]
                self.assertEqual((source["url"], source["retrieved"]),
                                 (reference["source"]["url"], reference["source"]["retrieved"]))
                for fact in reference["vendor_facts"].values():
                    self.assertIn(fact, source["what"])

    def test_report_names_the_board_and_leaves_its_software_unknown(self):
        for board in BOARDS:
            with self.subTest(board):
                doc = self.report(board)
                self.assertEqual(doc["target"]["record"]["module_id"], board)
                self.assertEqual(doc["target"]["record"]["status"], "declared")
                outcomes = {c["id"]: c["outcome"] for c in doc["checks"]}
                for check in ("target.jetpack", "target.l4t", "runtime.cuda", "runtime.tensorrt"):
                    self.assertEqual(outcomes[check], "UNKNOWN", check)
                self.assertEqual(outcomes["jetson.gpu"], "REQUIRES_HARDWARE")
                self.assertEqual(doc["overall"], "UNKNOWN")

    def test_a_developer_kit_is_not_the_board(self):
        doc = self.report("edgx-morus", "NVIDIA Jetson AGX Thor Developer Kit")
        check = next(c for c in doc["checks"] if c["id"] == "board.module")
        self.assertEqual(check["outcome"], "FAIL")
        self.assertIn("differs from declared target module edgx-morus", check["summary"])

    def test_list_shows_boards_apart_from_the_jetpack_records(self):
        listed = json.loads(run(["target", "--list", "--json"])[1])
        self.assertEqual({r["jetpack"] for r in listed["records"]}, set(cli.JETPACK_TEMPLATES))
        self.assertEqual([b["id"] for b in listed["boards"]], list(BOARDS))
        text = run(["target", "--list"])[1]
        for board in listed["boards"]:
            self.assertEqual(board["status"], "declared")
            self.assertIn(f"{board['id']}: {board['name']}", text)
            self.assertIn(f"(retrieved {board['sources'][0]['retrieved']})", text)

    def test_other_boards_and_mixed_choices_are_usage_errors(self):
        for argv in (["--board", "edgx-other"], ["--board", "kp-labs-serval-nano"],
                     ["--board", "edgx-sterna", "--jetpack", "6.2"]):
            with self.subTest(argv), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as exc:
                run(["target", *argv])
            self.assertEqual(exc.exception.code, 2)

    def test_boards_are_never_offered_as_a_neighbour(self):
        self.assertFalse([r for r in catalogue.listing() if r["id"] in BOARDS])


if __name__ == "__main__":
    unittest.main()
