"""Scope and environment identity (#131), from planted roots and scripted runners. Not hardware verification."""

import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from egrit_preflight import cli, contract, envid
from egrit_preflight.inventory import collect_inventory
from tests.fakes import DIGEST, FakeRunner, image_inspect, ok
from tests.jsonschema_lite import validate
from tests.test_observe import FILES, JETPACK, planted
from tests.test_observe_mounts import CASES

ROOT = Path(__file__).resolve().parent.parent
SCHEMA = json.loads((ROOT / "schema/report.schema.json").read_text())
BOOT = "0f6c3a52-8f0e-4a8b-9b1e-6a1c2d3e4f50\n"
STAT = "1 (init) S 0 1 1 0 -1 4194560 100 0 0 0 0 0 0 0 20 0 1 0 {ticks} 1000 10 18446744073709551615\n"
PROC_STAT = "cpu  1 2 3 4\nbtime 1796380000\n"


def proc(ticks=5000, boot=BOOT):
    return {"proc/1/stat": STAT.format(ticks=ticks), "proc/stat": PROC_STAT,
            "proc/sys/kernel/random/boot_id": boot}


def root_with(directory, files, container=False):
    return planted(directory, files, extra=(".dockerenv",) if container else ())


class EnvironmentIdTests(unittest.TestCase):
    def test_one_environment_gives_one_id_and_another_gives_another(self):
        with tempfile.TemporaryDirectory() as d:
            same = root_with(Path(d) / "a", proc(), container=True)
            first = envid.environment(same, hostname="c0ffee")
            second = envid.environment(same, hostname="c0ffee")
            later = envid.environment(root_with(Path(d) / "b", proc(ticks=9000), container=True), hostname="c0ffee")
            reboot = envid.environment(root_with(Path(d) / "c", proc(boot="1" * 36 + "\n"), container=True),
                                       hostname="c0ffee")
        self.assertEqual(first, second)
        self.assertRegex(first["id"], r"^sha256:[0-9a-f]{64}$")
        self.assertEqual(first["started_at"], "2026-12-04T10:27:30Z")
        self.assertEqual(first["kind"], "container")
        self.assertEqual(len({first["id"], later["id"], reboot["id"]}), 3)

    def test_the_id_names_its_inputs_and_contains_none_of_them(self):
        with tempfile.TemporaryDirectory() as d:
            env = envid.environment(root_with(Path(d), proc()), hostname="jetson-lab-bench-7")
        text = json.dumps(env)
        for secret in ("jetson-lab-bench-7", BOOT.strip(), "bench"):
            self.assertNotIn(secret, text)
        self.assertEqual(env["id_inputs"], ["hostname", "boot_id", "started_at"])
        self.assertEqual(env["kind"], "host")
        self.assertIn("does not authenticate", env["note"])

    def test_malformed_start_receipts_do_not_supply_an_environment_time(self):
        cases = (
            ("btime  ", 5000, 100),
            ("btime 1796380000 extra", 5000, 100),
            ("btime 1796380000\nbtime 1796380001", 5000, 100),
            ("btime 1796380000\nbtime 1796380000", 5000, 100),
            ("btime -1", 5000, 100),
            ("btime 99999999999999999999999", 5000, 100),
            ("btime 1796380000", -5000, 100),
            ("btime 1796380000", "+5000", 100),
            ("btime 1796380000", "99999999999999999999999", 100),
            ("btime 1796380000", 5000, 0),
        )
        for boot_row, ticks, clock_ticks in cases:
            with self.subTest(boot_row=boot_row, ticks=ticks, clock_ticks=clock_ticks), \
                    tempfile.TemporaryDirectory() as d:
                files = proc(ticks=ticks)
                files["proc/stat"] = "cpu  1 2 3 4\n" + boot_row + "\n"
                env = envid.environment(root_with(Path(d), files), hostname="synthetic", clock_ticks=clock_ticks)
                self.assertIsNone(env["started_at"])
                self.assertIsNone(env["started_at_source"])
                self.assertEqual(env["id_inputs"], ["hostname", "boot_id"])

    def test_large_proc_stat_is_read_whole_or_not_used(self):
        prefix = "cpu  1 2 3 4\n"
        # Place the number across the old 4 KiB read boundary.
        padding = "x" * (4090 - len(prefix)) + "\n"
        data = prefix + padding + "btime 1796380000\n"
        for stat_text, expected in ((data, "2026-12-04T10:27:30Z"),
                                    ("btime 1796380000\n" + "x" * (1024 * 1024), None)):
            with self.subTest(expected=expected), tempfile.TemporaryDirectory() as d:
                files = proc()
                files["proc/stat"] = stat_text
                env = envid.environment(root_with(Path(d), files), hostname="synthetic", clock_ticks=100)
                self.assertEqual(env["started_at"], expected)

    def test_nonintegral_ticks_are_rounded_down_without_claiming_extra_precision(self):
        with tempfile.TemporaryDirectory() as d:
            env = envid.environment(root_with(Path(d), proc(ticks=5099)), hostname="synthetic", clock_ticks=100)
        self.assertEqual(env["started_at"], "2026-12-04T10:27:30Z")

    def test_alternate_root_identity_receipts_never_cross_inspected_root(self):
        for field in proc():
            for kind in ("contained_leaf", "contained_parent", "escape_leaf", "escape_relative",
                         "escape_parent", "escape_dangling", "absent"):
                with self.subTest(field=field, kind=kind), tempfile.TemporaryDirectory() as directory:
                    base = Path(directory)
                    root = root_with(base / "inside", proc(), container=True)
                    complete = envid.environment(root, hostname="fixture", clock_ticks=100)
                    receipt = root / field
                    contained = kind.startswith("contained")
                    target = (root if contained else base) / "receipt"
                    if kind.endswith("parent"):
                        receipt.parent.rename(target)
                        receipt.parent.symlink_to(target)
                    else:
                        value = receipt.read_bytes()
                        receipt.unlink()
                        if kind != "absent":
                            if kind != "escape_dangling":
                                target.write_bytes(value)
                            receipt.symlink_to(os.path.relpath(target, receipt.parent)
                                               if kind == "escape_relative" else target)
                    captures = []
                    read = envid.safe.read_small_file
                    def trace(path, *args, **kwargs):
                        captures.append(Path(path).resolve())
                        return read(path, *args, **kwargs)
                    with patch.object(envid.safe, "read_small_file", side_effect=trace):
                        env = envid.environment(root, hostname="fixture", clock_ticks=100)
                    self.assertEqual(env["kind"], "container")
                    if contained:
                        self.assertEqual(env, complete)
                    elif kind == "absent":
                        missing = "boot_id" if field.endswith("boot_id") else "started_at"
                        self.assertEqual(env["id_inputs"], [name for name in complete["id_inputs"] if name != missing])
                        self.assertIsNotNone(env["id"])
                        self.assertNotEqual(env["id"], complete["id"])
                        self.assertEqual(env["started_at"], complete["started_at"] if missing == "boot_id" else None)
                    else:
                        self.assertIsNone(env["id"])
                        self.assertEqual(env["id_inputs"], [])
                        self.assertEqual(env["started_at"], complete["started_at"] if field.endswith("boot_id") else None)
                        self.assertEqual(env["started_at_source"], complete["started_at_source"]
                                         if env["started_at"] else None)
                        self.assertFalse(any(path == target or target in path.parents for path in captures))
                        self.assertIn("withheld", env["note"])
                    self.assertNotIn(BOOT.strip(), json.dumps(env))
                    self.assertNotIn(str(base), json.dumps(env))

    def test_environment_identity_refusal_reaches_inventory_without_a_comparison_id(self):
        for field in proc():
            with self.subTest(field=field), tempfile.TemporaryDirectory() as directory:
                base = Path(directory)
                root = root_with(base / "inside", proc(), container=True)
                receipt = root / field
                target = base / "foreign"
                receipt.rename(target)
                receipt.symlink_to(target)
                with patch.object(envid.os, "sysconf", return_value=100):
                    result = inventory(root)["environment"]
                self.assertEqual((result["id"], result["id_inputs"]), (None, []))
                self.assertEqual(result["started_at"], "2026-12-04T10:27:30Z" if field.endswith("boot_id") else None)
                self.assertEqual(result["kind"], "container")

    def test_live_root_identity_uses_original_bounded_receipts(self):
        files = proc()
        with patch.object(envid.safe, "read_small_file",
                          side_effect=lambda path, limit: files[str(path).lstrip("/")].encode()) as read, \
                patch.object(envid.safe, "read_inside", side_effect=AssertionError("unexpected alternate reader")), \
                patch.object(envid, "container_markers", return_value=([], True)):
            env = envid.environment(Path("/"), hostname="fixture", clock_ticks=100)
        self.assertEqual(env["id_inputs"], ["hostname", "boot_id", "started_at"])
        self.assertEqual(env["started_at"], "2026-12-04T10:27:30Z")
        self.assertEqual([(entry.args[0], entry.kwargs["limit"]) for entry in read.call_args_list],
                         [(Path("/proc/1/stat"), 4096), (Path("/proc/stat"), envid.safe.MAX_FILE_BYTES),
                          (Path("/proc/sys/kernel/random/boot_id"), 4096)])

    def test_nothing_readable_gives_no_id(self):
        with tempfile.TemporaryDirectory() as d:
            env = envid.environment(Path(d), hostname="")
        self.assertEqual((env["id"], env["id_inputs"], env["started_at"]), (None, [], None))


def inventory(root):
    return collect_inventory(FakeRunner([JETPACK]), root, workspace=root)


class ScopeTests(unittest.TestCase):
    def test_host_shell_container_mount_and_overlay(self):
        cases = {
            "host shell": (False, None, "device", None),
            "read-only host mount": (True, CASES["read-only bind from a block device"], "device",
                                     "read-only host file from /dev/mmcblk0p1, seen from inside a container"),
            "overlay": (True, CASES["release file in the overlay"], "environment",
                        "the container's own file; it may not describe the device"),
            "unreadable mount table": (True, None, "unknown",
                                       "inside a container, and the mount table could not be read"),
        }
        for name, (container, mountinfo, scope, reason) in cases.items():
            with self.subTest(name), tempfile.TemporaryDirectory() as d:
                files = dict(FILES, **proc())
                if mountinfo:
                    files["proc/self/mountinfo"] = mountinfo
                record = inventory(root_with(Path(d), files, container))
            facts = record["inventory"]["facts"]
            self.assertEqual((facts["jetson_linux"]["scope"], facts["jetson_linux"]["scope_reason"]), (scope, reason))
            self.assertEqual(facts["model"]["scope"], "device")
            self.assertEqual(facts["jetpack"]["scope"], "environment")
            self.assertEqual(record["environment"]["kind"], "container" if container else "host")

    def test_a_fact_that_was_not_read_carries_no_scope(self):
        with tempfile.TemporaryDirectory() as d:
            facts = inventory(Path(d))["inventory"]["facts"]
        unread = [f for f in facts.values() if f["status"] != "observed"]
        self.assertTrue(unread)
        for fact in unread:
            self.assertNotIn("scope", fact)
            self.assertNotIn("scope_reason", fact)
        for fact in facts.values():
            if "scope" in fact:
                self.assertIn(fact["scope"], envid.SCOPES)

    def test_report_checks_carry_scope_and_the_report_validates(self):
        env = {"kind": "host", "kind_source": "test", "started_at": None, "started_at_source": None,
               "id": "sha256:" + "1" * 64, "id_inputs": ["hostname"], "note": envid.NOTE}
        with tempfile.TemporaryDirectory() as d:
            target = Path(d) / "t.json"
            target.write_text((ROOT / "examples/targets/jetpack-6.2.json").read_text())
            runner = FakeRunner([(("docker", "image", "inspect"), ok(image_inspect("arm64")))])
            out = io.StringIO()
            cli.main(["report", "--json", "--image", f"nvcr.io/nvidia/l4t-base:r36.4.0@{DIGEST}", "--target",
                      str(target)], out=out, err=io.StringIO(), runner=runner, environment=env)
        report = json.loads(out.getvalue())
        self.assertEqual(report["environment"], env)
        scopes = {c["id"]: c["scope"] for c in report["checks"]}
        self.assertEqual(scopes["target.jetpack"], "declared-target")
        self.assertEqual({s for cid, s in scopes.items() if cid.startswith("image.")}, {"image"})
        self.assertIn("environment", {s for cid, s in scopes.items() if cid.startswith("docker.")})
        self.assertEqual(validate(report, SCHEMA), [])
        self.assertEqual(contract.check_report(report), [])

    def test_text_output_shows_the_environment_line_once(self):
        env = {"kind": "container", "started_at": "2026-12-04T10:00:00Z", "id": "sha256:" + "ab" * 32,
               "id_inputs": ["boot_id"], "note": envid.NOTE}
        out = io.StringIO()
        cli.main(["device"], out=out, err=io.StringIO(), runner=FakeRunner([]), environment=env)
        self.assertEqual(out.getvalue().count("Environment: container, started 2026-12-04T10:00:00Z, id "
                                              "sha256:abababababab"), 1)


if __name__ == "__main__":
    unittest.main()
