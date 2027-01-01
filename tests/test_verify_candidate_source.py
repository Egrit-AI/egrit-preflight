"""Local exact-commit inputs for the offline wheel replay, without a wheel build."""
import contextlib
import importlib.util
import io
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/verify_candidate_wheel.py"
SPEC = importlib.util.spec_from_file_location("verify_candidate_wheel", SCRIPT)
replay = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(replay)


class BuildReached(Exception):
    pass


class WheelReplaySource(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name)
        self.git("init", "-q")
        (self.repo / ".github").mkdir()
        (self.repo / ".github/release-constraints.txt").write_text("setuptools==synthetic\n")
        (self.repo / "payload.txt").write_text("original\n")
        self.original = self.commit("original")
        self.tree = self.git("rev-parse", f"{self.original}^{{tree}}")
        (self.repo / "payload.txt").write_text("other\n")
        self.other = self.commit("other")
        self.other_tree = self.git("rev-parse", f"{self.other}^{{tree}}")

    def git(self, *args):
        return subprocess.check_output(["git", "-C", self.repo, "-c", "user.email=fixture@example.invalid",
                                        "-c", "user.name=fixture", "-c", "commit.gpgsign=false", *args],
                                       text=True).strip()

    def commit(self, message):
        self.git("add", ".")
        self.git("commit", "-qm", message)
        return self.git("rev-parse", "HEAD")

    def run_replay(self, tree, status):
        command = ["verify_candidate_wheel.py", "--commit", self.original, "--tree", tree, "--epoch", "123",
                   "--sha256", "a" * 64, "--out", str(self.repo / "result")]
        run = subprocess.run

        def observe(args, **kwargs):
            if args[1:3] == ["-m", "build"]:
                self.assertEqual((kwargs["cwd"] / "payload.txt").read_text(), "original\n")
                raise BuildReached
            return run(args, **kwargs)

        stderr = io.StringIO()
        with patch.object(replay, "__file__", str(self.repo / "scripts/verify_candidate_wheel.py")), \
                patch.object(replay.sys, "argv", command), patch.object(replay.sys, "version_info", (3, 12)), \
                patch.object(replay.importlib.metadata, "version",
                             side_effect=lambda name: {"build": "1.2.2", "setuptools": "synthetic"}[name]), \
                patch.object(replay.subprocess, "run", side_effect=observe), contextlib.redirect_stderr(stderr):
            if status == 2:
                with self.assertRaises(SystemExit) as refused:
                    replay.main()
                self.assertEqual(refused.exception.code, 2)
                self.assertIn("not the recorded", stderr.getvalue())
            else:
                with self.assertRaises(BuildReached):
                    replay.main()
        self.assertFalse((self.repo / "result").exists())

    def test_pristine_archive_reaches_build(self):
        self.run_replay(self.tree, 0)

    def test_replacement_ref_does_not_change_exact_commit(self):
        self.git("replace", self.original, self.other)
        self.run_replay(self.tree, 0)

    def test_replacement_tree_is_not_the_recorded_commit_tree(self):
        self.git("replace", self.original, self.other)
        self.run_replay(self.other_tree, 2)


if __name__ == "__main__":
    unittest.main()
