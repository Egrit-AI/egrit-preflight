"""capture (#129): the bundle, its hash line, the paste-safe form and the footprint. Planted files and a scripted
runner; not hardware verification."""

import hashlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path

from egrit_preflight import capture, cli
from tests.fakes import DIGEST, FakeRunner, image_inspect, ok
from tests.test_observe import FILES, JETPACK, NOW, planted

KIT = Path(__file__).resolve().parent.parent / "examples" / "kit"


def snapshot(*folders):
    seen = {}
    for folder in folders:
        for path in Path(folder).rglob("*"):
            seen[str(path)] = path.read_bytes() if path.is_file() else None
    return seen


class Session:
    """A planted root, an empty home and an empty working directory."""

    def __enter__(self):
        self.scratch = tempfile.TemporaryDirectory()
        base = Path(self.scratch.name)
        self.root = planted(base / "root", {**FILES, ".dockerenv": ""})
        self.home, self.work = base / "home", base / "work"
        self.home.mkdir()
        self.work.mkdir()
        self.runner = FakeRunner([JETPACK, (("docker", "image", "inspect"), ok(image_inspect("arm64")))])
        self.cwd = os.getcwd()
        os.chdir(self.work)
        return self

    def __exit__(self, *exc):
        os.chdir(self.cwd)
        self.scratch.cleanup()

    def run(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        code = cli.main(["capture", *argv], out=out, err=err, runner=self.runner, root=self.root, now=NOW,
                        home=self.home)
        return code, out.getvalue(), err.getvalue()


class CaptureTests(unittest.TestCase):
    def test_bundle_manifest_and_a_hash_line_rebuilt_from_the_bundle(self):
        with Session() as s:
            code, out, err = s.run()
            self.assertEqual(code, 0, err)
            bundle = s.work / "preflight-capture-20261201T120000Z"
            first = out.splitlines()[0]
            self.assertRegex(first, r"^capture sha256:[0-9a-f]{64} preflight-capture-20261201T120000Z$")
            sums = (bundle / "SHA256SUMS").read_bytes()
            self.assertEqual(first.split()[1], "sha256:" + hashlib.sha256(sums).hexdigest())
            self.assertEqual(capture.bundle_hash(bundle), first.split()[1])
            for line in sums.decode().splitlines():
                digest, name = line.split("  ")
                self.assertEqual(hashlib.sha256((bundle / name).read_bytes()).hexdigest(), digest)
            manifest = json.loads((bundle / "manifest.json").read_text())
        self.assertEqual(manifest["format"], capture.FORMAT)
        self.assertEqual(manifest["environment"]["kind"], "container")
        self.assertIn("does not authenticate", manifest["environment"]["note"])
        self.assertTrue(manifest["steps"]["device-inventory"]["ran"])
        self.assertTrue(manifest["steps"]["device-container-readiness"]["ran"])

    def test_bundle_hash_rejects_checksum_rows_that_restore_rejects(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            rows = []
            for name, data in (("manifest.json", b"{}"), ("inventory.json", b"[]")):
                (root / name).write_bytes(data)
                rows.append(f"{hashlib.sha256(data).hexdigest()}  {name}".encode("ascii"))
            sums = root / capture.SUMS
            malformed = (
                b"\n".join(rows + [rows[0]]) + b"\n",
                b"\v".join(rows) + b"\n",
                b"\f".join(rows) + b"\n",
                b"\x1c".join(rows) + b"\n",
            )
            for data in malformed:
                with self.subTest(data=data):
                    sums.write_bytes(data)
                    with self.assertRaises(ValueError):
                        capture.bundle_hash(root)
                    with self.assertRaises(ValueError):
                        capture.paste_lines(root)

    def test_bundle_checksum_normal_line_endings_remain_round_trippable(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            rows = []
            for name, data in (("manifest.json", b"{}"), ("inventory.json", b"[]")):
                (root / name).write_bytes(data)
                rows.append(f"{hashlib.sha256(data).hexdigest()}  {name}".encode("ascii"))
            for data in (b"\n".join(rows) + b"\n", b"\r\n".join(rows) + b"\r\n", b"\n".join(rows)):
                with self.subTest(data=data):
                    (root / capture.SUMS).write_bytes(data)
                    expected = "sha256:" + hashlib.sha256(data).hexdigest()
                    self.assertEqual(capture.bundle_hash(root), expected)
                    digest, rebuilt = capture.decode_paste("\n".join(capture.paste_lines(root)))
                    self.assertEqual(digest, expected)
                    self.assertEqual(rebuilt, {p.name: p.read_bytes() for p in root.iterdir()})

    def test_steps_that_did_not_run_are_recorded_with_the_reason_never_as_a_result(self):
        with Session() as s:
            code, out, _ = s.run("-d", "b", "--image", "ubuntu:24.04", "--engine", "missing.engine",
                                 "--build-record", "b.json", "--engine-target", "t.json")
            self.assertEqual(code, 0)
            manifest = json.loads((s.work / "b/manifest.json").read_text())
            names = sorted(p.name for p in (s.work / "b").iterdir())
        for step in ("image", "engine", "assess"):
            self.assertEqual(manifest["steps"][step]["ran"], False, step)
            self.assertTrue(manifest["steps"][step]["reason"], step)
            self.assertIsNone(manifest["steps"][step]["file"])
            self.assertNotIn(f"{step}.json", names)
        self.assertIn("not pinned by digest", manifest["steps"]["image"]["reason"])
        self.assertIn("File not found", manifest["steps"]["engine"]["reason"])
        self.assertIn("image: not run: the image reference is not pinned by digest", out)

    def test_requested_steps_run_from_local_inputs_only(self):
        with Session() as s:
            code, _, err = s.run("-d", "b", "--image", f"ubuntu:24.04@{DIGEST}", "--workload",
                                 str(KIT / "workload.json"), "--assess-target", "kp-labs-serval-nano")
            self.assertEqual(code, 0, err)
            manifest = json.loads((s.work / "b/manifest.json").read_text())
            calls = s.runner.calls
        self.assertTrue(manifest["steps"]["image"]["ran"])
        self.assertTrue(manifest["steps"]["assess"]["ran"])
        for argv in calls:
            self.assertNotIn("sudo", argv)
            self.assertNotIn("pull", argv)
            self.assertFalse(argv[:2] == ["docker", "buildx"] or "manifest" in argv, argv)

    def test_paste_restores_byte_identical(self):
        with Session() as s:
            code, out, _ = s.run("-d", "b", "--paste")
            self.assertEqual(code, 0)
            block = out[out.index(capture.PASTE_HEADER):]
            for line in block.splitlines():
                self.assertLess(len(line), 80)
            console = "user@board:~$ egrit-preflight capture --paste\n" + out + "user@board:~$ \n"
            (s.work / "paste.txt").write_text(console)
            code, restored, err = s.run("--restore", "paste.txt", "-d", "again")
            self.assertEqual(code, 0, err)
            self.assertEqual({Path(k).name: v for k, v in snapshot(s.work / "b").items()},
                             {Path(k).name: v for k, v in snapshot(s.work / "again").items()})
            self.assertIn(out.split()[1], restored)

    def test_capture_preserves_carrier_evidence_on_configured_and_generic_hosts(self):
        cases = (
            ({"proc/device-tree/compatible": "antmicro,jetson-orin-baseboard\0"}, "declared"),
            ({}, "unknown"),
        )
        for files, expected in cases:
            with self.subTest(expected=expected), Session() as s:
                s.root = planted(s.work.parent / "target", {".dockerenv": "", **files})
                s.runner = FakeRunner([])
                code, out, err = s.run("-d", "original", "--paste")
                self.assertEqual(code, 0, err)
                (s.work / "paste.txt").write_text(out)
                code, _, err = s.run("--restore", "paste.txt", "-d", "restored")
                self.assertEqual(code, 0, err)
                bundle = s.work / "restored"
                manifest = bundle / "manifest.json"
                validation = io.StringIO()
                self.assertEqual(cli.main(["validate", str(manifest), "--json"], out=validation), 0)
                self.assertTrue(json.loads(validation.getvalue())["valid"])
                inventory = json.loads((bundle / "device-inventory.json").read_bytes())
                carrier = inventory["carrier"]
                self.assertEqual(carrier["scope"], "container")
                self.assertEqual(carrier["carrier"]["status"], expected)
                self.assertEqual(carrier["enumeration"]["video"]["status"], "unknown")

    def test_a_damaged_paste_fails_and_names_the_line(self):
        with Session() as s:
            _, out, _ = s.run("-d", "b", "--paste")
            lines = out[out.index(capture.PASTE_HEADER):].splitlines()
            offset = out[:out.index(capture.PASTE_HEADER)].count("\n")
            target = 6  # paste line 0005 (after the header and the sha256 line)
            number, chunk, check = lines[target].split(" ")
            dropped = lines[:target] + [f"{number} {chunk[:10] + chunk[11:]} {check}"] + lines[target + 1:]
            wrapped = lines[:target] + [f"{number} {chunk[:30]}", f"{chunk[30:]} {check}"] + lines[target + 1:]
            missing = lines[:target] + lines[target + 1:]
            cases = {"dropped": (dropped, "paste line 0005): its checksum does not agree"),
                     "wrapped": (wrapped, "not a paste line; it may have been wrapped"),
                     "missing": (missing, "paste line 0006 found where 0005 was expected"),
                     "no end": (lines[:-1], "no end line found"),
                     "hash line": (lines[:1] + ["sha256 " + "0" * 63] + lines[2:], "sha256 line after the header")}
            for name, (damaged, message) in cases.items():
                with self.subTest(name):
                    text = "\n" * offset + "\n".join(damaged) + "\n"
                    with self.assertRaises(capture.Damaged) as caught:
                        capture.restore(text, s.work / f"r-{name.replace(' ', '-')}")
                    self.assertIn(message, str(caught.exception))
                    if name in ("dropped", "wrapped", "missing"):
                        self.assertIn(f"text line {offset + target + 1}", str(caught.exception))
                    self.assertFalse((s.work / f"r-{name.replace(' ', '-')}").exists())
            (s.work / "bad.txt").write_text("\n".join(dropped))
            code, _, err = s.run("--restore", "bad.txt", "-d", "r")
            self.assertEqual(code, 1)
            self.assertIn("nothing was written", err)

    def test_footprint_lists_every_path_and_nothing_else_changes(self):
        with Session() as s:
            (s.work / "mine.txt").write_text("keep")
            before = snapshot(s.work, s.home)
            code, out, _ = s.run("-d", "b")
            after = snapshot(s.work, s.home)
            added = sorted(set(after) - set(before))
            self.assertEqual(code, 0)
            self.assertEqual({k: v for k, v in after.items() if k in before}, before)
            listed = [line.strip() for line in out[out.index("Footprint:"):].splitlines()[1:]
                      if line.startswith("  ")]
            self.assertEqual(sorted(str(s.work / p) for p in listed), added)
            self.assertIn("installed nothing", out)

    def test_a_docker_folder_the_client_created_is_named_not_claimed(self):
        with Session() as s:
            def info(argv):
                (s.home / ".docker").mkdir(exist_ok=True)
                return ok("{}")
            s.runner.rules.insert(0, (("docker",), info))
            code, out, _ = s.run("-d", "b")
        self.assertEqual(code, 0)
        self.assertIn(".docker (created by the Docker client during the run, not by capture)", out)

    def test_existing_paths_and_bad_usage_are_refused(self):
        with Session() as s:
            (s.work / "b").mkdir()
            self.assertEqual(s.run("-d", "b")[0], 2)
            self.assertEqual(s.run("-d", "c", "--engine", "e")[0], 2)
            self.assertEqual(s.run("-d", "c", "--workload", "w.json")[0], 2)
            self.assertEqual(s.run("--restore", "x.txt")[0], 2)
            self.assertFalse((s.work / "c").exists())


if __name__ == "__main__":
    unittest.main()
