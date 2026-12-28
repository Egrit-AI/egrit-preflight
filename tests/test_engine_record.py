"""engine --record (#127): the build record written on the building machine, from planted files and a scripted
runner. Not hardware verification."""

import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from egrit_preflight import carrier, cli, engine, report, safe
from egrit_preflight.device import inspect_device
from egrit_preflight.doctor import environment
from egrit_preflight.observe import Refused, observe_device
from egrit_preflight.inventory import collect_inventory
from egrit_preflight.runner import CmdResult
from tests.fakes import FakeRunner
from tests.test_observe import FILES, JETPACK, NOW, planted
from tests.test_observe_mounts import RELEASE_BIND_RO, OVERLAY_ROOT

TENSORRT = (("dpkg-query", "-W", "-f=${Status}\t${Version}\n", "libnvinfer[0-9]*"),
            CmdResult([], 0, "install ok installed\t10.3.0.30-1+cuda12.5\n", ""))
ENGINE = b"synthetic engine bytes"


def runner(*extra):
    return FakeRunner([JETPACK, TENSORRT, *extra])


class Recorded:
    def __init__(self, files=FILES, rules=None):
        self.files, self.rules = files, rules

    def __enter__(self):
        self.scratch = tempfile.TemporaryDirectory()
        base = Path(self.scratch.name)
        self.root = planted(base / "root", self.files)
        self.engine = base / "model.engine"
        self.engine.write_bytes(ENGINE)
        self.runner = self.rules if self.rules is not None else runner()
        self.record = engine.record(self.engine, runner=self.runner, root=self.root, now=NOW)
        return self

    def __exit__(self, *exc):
        self.scratch.cleanup()


class EngineRecordTests(unittest.TestCase):
    def test_record_passes_engine_against_an_inventory_from_the_same_machine(self):
        with Recorded() as r:
            base = r.engine.parent
            (base / "build.json").write_text(json.dumps(r.record))
            inventory = collect_inventory(runner(), r.root, workspace=base)
            (base / "inventory.json").write_text(json.dumps(inventory))
            checks = engine.compare(r.engine, base / "build.json", base / "inventory.json")
        outcomes = {c["id"]: c["outcome"] for c in checks}
        self.assertEqual(outcomes, {"engine.digest": "PASS", "engine.module": "PASS", "engine.jetpack": "PASS",
                                    "engine.l4t": "PASS", "engine.tensorrt": "PASS",
                                    "engine.inference": "REQUIRES_HARDWARE"})

    def test_fields_and_sources(self):
        with Recorded() as r:
            record = r.record
        self.assertEqual(record["format"], engine.RECORD_FORMAT)
        self.assertEqual(record["engine_sha256"], "sha256:" + hashlib.sha256(ENGINE).hexdigest())
        self.assertEqual((record["module"], record["jetpack"], record["l4t"], record["tensorrt"]),
                         ("NVIDIA Jetson Orin Nano Engineering Reference Developer Kit Super", "6.2.3", "36.5.2",
                          "10.3.0.30"))
        self.assertEqual(record["recorded_at"], "2026-12-01T12:00:00Z")
        for name, fact in record["facts"].items():
            self.assertEqual(tuple(fact), ("value", "source", "status", "reason"), name)
            self.assertEqual(fact["status"], "observed")

    def test_a_missing_fact_is_null_with_a_reason_and_compares_unknown(self):
        files = {k: v for k, v in FILES.items() if k != "proc/device-tree/model"}
        with Recorded(files, FakeRunner([TENSORRT])) as r:
            record = r.record
            base = r.engine.parent
            (base / "build.json").write_text(json.dumps(record))
            (base / "inventory.json").write_text(json.dumps(collect_inventory(runner(), planted(base / "full"),
                                                                              workspace=base)))
            checks = {c["id"]: c["outcome"] for c in engine.compare(r.engine, base / "build.json",
                                                                    base / "inventory.json")}
        for name in ("module", "jetpack"):
            self.assertIsNone(record[name])
            self.assertEqual(record["facts"][name]["status"], "unknown")
            self.assertTrue(record["facts"][name]["reason"])
            self.assertEqual(checks["engine." + name], "UNKNOWN")
        self.assertEqual(checks["engine.l4t"], "PASS")

    def test_identity_consumers_require_a_complete_bounded_model_receipt(self):
        model = FILES["proc/device-tree/model"].rstrip("\0")
        valid = model.encode()
        cases = (
            ("bare", valid, model),
            ("nul", valid + b"\0", model),
            ("lf", valid + b"\n", model),
            ("crlf", valid + b"\r\n", model),
            ("space", b"  " + valid + b"  \0", model),
            ("utf8", "Modèle fictif\0".encode(), "Modèle fictif"),
            ("at_limit", b"x" * 200 + b"\0", "x" * 200),
            ("overlong", b"x" * 201 + b"\0", None),
            ("oversized", b"x" * 65537, None),
            ("double_nul", valid + b"\0\0", None),
            ("leading_nul", b"\0" + valid + b"\0", None),
            ("concatenated", valid + b"\0Another brand\0", None),
            ("nul_lf", valid + b"\0\n", None),
            ("lf_nul", valid + b"\n\0", None),
            ("double_lf", valid + b"\n\n", None),
            ("bare_cr", valid + b"\r", None),
            ("multiline", valid + b"\nAnother brand", None),
            ("tab", valid + b"\t", None),
            ("invalid_utf8", valid + b"\xff", None),
            ("escape", valid + b"\x1b", None),
            ("empty", b"", None),
            ("spaces_only", b"   \0", None),
        )
        for label, raw, expected in cases:
            with self.subTest(label=label), tempfile.TemporaryDirectory() as d:
                base = Path(d)
                root = planted(base / "root")
                (root / "proc/device-tree/model").write_bytes(raw)
                display = carrier._read_model(root, "/proc/device-tree/model", limit=65536)
                display_expected = {"space": "  " + model + "  ", "overlong": "x" * 201,
                                    "spaces_only": "   "}.get(label, expected)
                self.assertEqual(display, display_expected)  # Prior carrier/inventory parser unchanged.
                artifact = base / "fixture.engine"
                artifact.write_bytes(ENGINE)
                build = engine.record(artifact, runner=runner(), root=root, now=NOW)
                diagnostic = environment(root, path_env="/fixture/bin",
                                         opener=lambda path: self.fail("unexpected device open"))
                checks = report._board_checks({"environment": diagnostic}, None)
                try:
                    observed = observe_device(runner(), root, lambda: "aarch64", NOW)
                except Refused:
                    observed = None
                self.assertEqual(build["module"], expected)
                self.assertEqual(build["facts"]["module"]["status"], "observed" if expected else "unknown")
                self.assertEqual(diagnostic["board"], expected)
                self.assertEqual(checks[0]["outcome"], "PASS" if expected else "REQUIRES_HARDWARE")
                self.assertEqual(build["jetpack"], "6.2.3")
                self.assertEqual(build["l4t"], "36.5.2")
                self.assertEqual(diagnostic["jetson_linux"], "36.5.2")
                self.assertEqual(build["engine_sha256"], "sha256:" + hashlib.sha256(ENGINE).hexdigest())
                if expected is None:
                    self.assertIsNone(observed)
                else:
                    self.assertEqual(observed["observation"]["model"], expected)
                    self.assertEqual(observed["observation"]["sources"][-1]["sha256"],
                                     "sha256:" + hashlib.sha256(raw).hexdigest())

    def test_model_receipts_stay_inside_the_inspected_root(self):
        for case, expected in (
            ("ordinary", "Local fixture"),
            ("contained-relative", "Local fixture"),
            ("contained-absolute", "Local fixture"),
            ("contained-parent", "Local fixture"),
            ("escaping-absolute", None),
            ("escaping-relative", None),
            ("escaping-parent", None),
            ("escaping-missing", None),
            ("missing", None),
            ("alias-only", None),
        ):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as directory:
                base = Path(directory)
                root = planted(base / "inspected")
                primary = root / "proc/device-tree/model"
                primary.unlink()
                local = root / "local"
                local.mkdir()
                inside = local / "model"
                inside.write_bytes(b"Local fixture\0")
                outside = base / "sibling"
                outside.mkdir()
                external = outside / "model"
                external.write_bytes(b"External fixture\0")
                if case == "ordinary":
                    primary.write_bytes(inside.read_bytes())
                elif case == "contained-relative":
                    primary.symlink_to("../../local/model")
                elif case == "contained-absolute":
                    primary.symlink_to(inside)
                elif case == "contained-parent":
                    primary.parent.rmdir()
                    primary.parent.symlink_to(local, target_is_directory=True)
                elif case == "escaping-absolute":
                    primary.symlink_to(external)
                elif case == "escaping-relative":
                    primary.symlink_to("../../../sibling/model")
                elif case == "escaping-parent":
                    primary.parent.rmdir()
                    primary.parent.symlink_to(outside, target_is_directory=True)
                elif case == "escaping-missing":
                    primary.symlink_to(outside / "missing")
                alias = root / "sys/firmware/devicetree/base/model"
                alias.parent.mkdir(parents=True)
                alias.symlink_to(inside if case == "alias-only" else external)
                artifact = base / "fixture.engine"
                artifact.write_bytes(ENGINE)
                with patch.object(safe, "read_small_file", wraps=safe.read_small_file) as reader:
                    display = carrier._read_model(root, "/proc/device-tree/model", limit=65536)
                    alternate = carrier._read_model(root, "/sys/firmware/devicetree/base/model")
                    inventory = collect_inventory(runner(), root, workspace=root)["inventory"]["facts"]["model"]
                    build = engine.record(artifact, runner=runner(), root=root, now=NOW)
                    diagnostic = environment(root, path_env="/fixture/bin",
                                             opener=lambda path: self.fail("unexpected device open"))
                    try:
                        observed = observe_device(runner(), root, lambda: "aarch64", NOW)
                    except Refused:
                        observed = None
                self.assertEqual(display, expected)
                self.assertEqual(alternate, "Local fixture" if case == "alias-only" else None)
                self.assertEqual(inventory["value"], expected)
                self.assertEqual(inventory["status"], "observed" if expected else "unknown")
                self.assertEqual(build["module"], expected)
                self.assertEqual(build["facts"]["module"]["status"], "observed" if expected else "unknown")
                self.assertEqual(diagnostic["board"], expected)
                self.assertEqual(build["l4t"], "36.5.2")
                self.assertEqual(build["jetpack"], "6.2.3")
                self.assertEqual(diagnostic["jetson_linux"], "36.5.2")
                self.assertEqual(build["engine_sha256"], "sha256:" + hashlib.sha256(ENGINE).hexdigest())
                self.assertFalse(any(Path(call.args[0]).resolve() in (external, outside / "missing")
                                     for call in reader.call_args_list))
                if expected is None:
                    self.assertIsNone(observed)
                else:
                    self.assertEqual(observed["observation"]["model"], expected)
                    self.assertEqual(observed["observation"]["sources"][-1]["sha256"],
                                     "sha256:" + hashlib.sha256(b"Local fixture\0").hexdigest())

    def test_l4t_receipts_stay_inside_the_inspected_root(self):
        for case, expected, container in (
            ("ordinary", "36.5.2", False),
            ("contained-relative", "36.5.2", False),
            ("contained-absolute", "36.5.2", False),
            ("contained-parent", "36.5.2", False),
            ("escaping-absolute", None, False),
            ("escaping-relative", None, False),
            ("escaping-parent", None, False),
            ("escaping-missing", None, False),
            ("missing", None, False),
            ("contained-partial", "36.5.2", True),
            ("escaping-partial", None, True),
        ):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as directory:
                base = Path(directory)
                root = planted(base / "inspected")
                release = root / "etc/nv_tegra_release"
                raw = release.read_bytes()
                release.unlink()
                inside_dir = root / "local"
                inside_dir.mkdir()
                inside = inside_dir / "nv_tegra_release"
                inside.write_bytes(raw)
                outside_dir = base / "sibling"
                outside_dir.mkdir()
                external = outside_dir / "nv_tegra_release"
                external.write_bytes(raw)
                if case == "ordinary":
                    release.write_bytes(raw)
                elif case in ("contained-relative", "contained-partial"):
                    release.symlink_to("../local/nv_tegra_release")
                elif case == "contained-absolute":
                    release.symlink_to(inside)
                elif case == "contained-parent":
                    release.parent.rmdir()
                    release.parent.symlink_to(inside_dir, target_is_directory=True)
                elif case in ("escaping-absolute", "escaping-partial"):
                    release.symlink_to(external)
                elif case == "escaping-relative":
                    release.symlink_to("../../sibling/nv_tegra_release")
                elif case == "escaping-parent":
                    release.parent.rmdir()
                    release.parent.symlink_to(outside_dir, target_is_directory=True)
                elif case == "escaping-missing":
                    release.symlink_to(outside_dir / "missing")
                if container:
                    (root / ".dockerenv").touch()
                    mountinfo = root / "proc/self/mountinfo"
                    mountinfo.parent.mkdir(parents=True, exist_ok=True)
                    mountinfo.write_text(OVERLAY_ROOT + RELEASE_BIND_RO)
                artifact = base / "fixture.engine"
                artifact.write_bytes(ENGINE)
                with patch.object(safe, "read_small_file", wraps=safe.read_small_file) as reader:
                    facts = collect_inventory(runner(), root, workspace=root)["inventory"]["facts"]
                    build = engine.record(artifact, runner=runner(), root=root, now=NOW)
                    diagnostic = environment(root, path_env="/fixture/bin",
                                             opener=lambda path: self.fail("unexpected device open"))
                    try:
                        observed = observe_device(runner(), root, lambda: "aarch64", NOW)
                    except Refused:
                        observed = None
                self.assertEqual(facts["jetson_linux"]["value"], expected)
                self.assertEqual(facts["jetson_linux"]["status"], "observed" if expected else "unknown")
                self.assertEqual(build["l4t"], expected)
                self.assertEqual(build["facts"]["l4t"]["status"], "observed" if expected else "unknown")
                self.assertEqual(diagnostic["jetson_linux"], expected)
                self.assertEqual(diagnostic["release_file_readable"], expected is not None)
                self.assertEqual(build["jetpack"], "6.2.3")
                self.assertEqual(build["engine_sha256"], "sha256:" + hashlib.sha256(ENGINE).hexdigest())
                self.assertEqual(diagnostic["board"], FILES["proc/device-tree/model"].rstrip("\0"))
                self.assertFalse(any(Path(call.args[0]).resolve() in (external, outside_dir / "missing")
                                     for call in reader.call_args_list))
                if expected is None:
                    self.assertIsNone(observed)
                else:
                    self.assertEqual(observed["software"]["jetson_linux"], expected)
                    self.assertEqual(observed["observation"].get("partial", False), container)
                    self.assertEqual(observed["observation"]["sources"][0]["sha256"],
                                     "sha256:" + hashlib.sha256(raw).hexdigest())
                # A caller explicitly supplying a fixture file outside the
                # inspected root has not asked to attribute it to that root.
                standalone = inspect_device(runner(), external, runtime_facts={})
                self.assertEqual(standalone["software"]["jetson_linux"], "36.5.2")

    def test_the_record_states_its_limits(self):
        with Recorded() as r:
            scope = r.record["scope"]
        self.assertIn("do not prove that the engine was built on this machine", scope)
        self.assertIn("only hashed", scope)

    def test_nothing_runs_but_the_package_queries(self):
        with Recorded() as r:
            calls = r.runner.calls
        self.assertTrue(calls)
        for argv in calls:
            self.assertEqual(argv[0], "dpkg-query")
            self.assertNotIn(str(r.engine), argv)

    def test_cli_writes_a_new_file_and_never_overwrites(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            root = planted(base / "root")
            artifact = base / "model.engine"
            artifact.write_bytes(ENGINE)
            target = base / "build.json"
            out, err = io.StringIO(), io.StringIO()
            code = cli.main(["engine", "--record", str(artifact), "-o", str(target)], out=out, err=err,
                            runner=runner(), root=root, now=NOW)
            self.assertEqual(code, 0, err.getvalue())
            self.assertIn("Build record written to", out.getvalue())
            self.assertIn("tensorrt: 10.3.0.30  [dpkg-query libnvinfer[0-9]*]", out.getvalue())
            first = target.read_text()
            self.assertEqual(json.loads(first)["l4t"], "36.5.2")
            code = cli.main(["engine", "--record", str(artifact), "-o", str(target)], out=io.StringIO(), err=err,
                            runner=runner(), root=root, now=NOW)
            self.assertEqual(code, 2)
            self.assertIn("already exists", err.getvalue())
            self.assertEqual(target.read_text(), first)

    def test_cli_stdout_strict_and_usage(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            artifact = base / "model.engine"
            artifact.write_bytes(ENGINE)
            out = io.StringIO()
            code = cli.main(["engine", "--record", str(artifact), "--strict"], out=out, err=io.StringIO(),
                            runner=FakeRunner([]), root=base / "empty", now=NOW)
            self.assertEqual(code, 3)
            self.assertIsNone(json.loads(out.getvalue())["l4t"])
            for argv in (["engine", "--record", str(artifact), "--target", "x.json"],
                         ["engine", "--engine", str(artifact)], ["engine", "-o", "x.json"]):
                err = io.StringIO()
                self.assertEqual(cli.main(argv, out=io.StringIO(), err=err), 2, argv)
            missing = io.StringIO()
            self.assertEqual(cli.main(["engine", "--record", str(base / "nope.engine")], out=io.StringIO(),
                                      err=missing), 2)
            self.assertIn("File not found", missing.getvalue())


if __name__ == "__main__":
    unittest.main()
