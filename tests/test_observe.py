import hashlib
import io
import json
import tempfile
import unittest
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from egrit_preflight import carrier, cli, context, envid
from egrit_preflight.image import load_target_detail
from egrit_preflight.observe import Refused, observe_device
from egrit_preflight.device import inspect_device
from egrit_preflight.doctor import environment
from egrit_preflight.runner import CmdResult
from tests.fakes import DIGEST, INFO_ARM, FakeRunner, bad, docker_ok, image_inspect, inspect_rule, ok

JETPACK = (("dpkg-query", "-W", "-f=${Status}\t${Version}", "nvidia-jetpack"), ok("install ok installed\t6.2.3-b1"))
FILES = {"etc/nv_tegra_release": "# R36 (release), REVISION: 5.2, GCID: 1, BOARD: generic, EABI: aarch64\n",
         "proc/device-tree/model": "NVIDIA Jetson Orin Nano Engineering Reference Developer Kit Super\0"}
NOW = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)


def planted(directory, files=FILES, extra=()):
    root = Path(directory)
    for name, data in {**files, **dict.fromkeys(extra, "")}.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(data)
    return root


class ObserveTests(unittest.TestCase):
    def observe(self, root, rules=(JETPACK,), machine="aarch64"):
        return observe_device(FakeRunner(list(rules)), root, lambda: machine, NOW)

    def test_a_planted_jetson_gives_an_observed_record_with_hashed_sources(self):
        # Prevents an observed record whose facts cannot be traced to the bytes they were read from.
        with tempfile.TemporaryDirectory() as d:
            root = planted(d)
            record = self.observe(root)
            exact_sources = [(root / "etc/nv_tegra_release").read_bytes(), JETPACK[1].stdout.encode("utf-8"),
                             (root / "proc/device-tree/model").read_bytes()]
        self.assertEqual(record["status"], "observed")
        self.assertEqual(record["software"], {"jetpack": "6.2.3", "jetson_linux": "36.5.2"})
        self.assertEqual(record["architecture"], "aarch64")
        obs = record["observation"]
        self.assertEqual(obs["collected_at"], "2026-12-01T12:00:00Z")
        self.assertEqual([s["source"] for s in obs["sources"]],
                         ["/etc/nv_tegra_release", "dpkg-query -W -f=${Status}\t${Version} nvidia-jetpack",
                          "/proc/device-tree/model"])
        self.assertEqual([s["sha256"] for s in obs["sources"]],
                         ["sha256:" + hashlib.sha256(raw).hexdigest() for raw in exact_sources])
        self.assertIn("not authenticated", obs["scope"])

    def test_l4t_receipt_grammar_is_shared_by_device_doctor_and_observer(self):
        valid = b"# R36 (release), REVISION: 5.2, BOARD: fixture"
        cases = (
            ("EOF", valid, "36.5.2"),
            ("LF", valid + b"\n", "36.5.2"),
            ("CRLF", valid + b"\r\n", "36.5.2"),
            ("later_metadata", valid + b"\nSECOND-LINE=fixture\n", "36.5.2"),
            ("tabs", b"#\tR36\t(release),\tREVISION: 5.2, BOARD: fixture", "36.5.2"),
            ("exact_bound", valid + b"x" * (1024 - len(valid)) + b"\n", "36.5.2"),
            ("oversized_header", valid + b"x" * (1025 - len(valid)) + b"\n", None),
            ("oversized_file", valid + b"\n" + b"x" * 65536, None),
            ("vertical_tab", valid.replace(b" R", b"\vR"), None),
            ("form_feed", valid.replace(b"REVISION: ", b"REVISION:\f"), None),
            ("embedded_cr", valid.replace(b" R", b"\rR"), None),
            ("bare_cr", valid + b"\r", None),
            ("nul_tail", valid + b"\x00\n", None),
            ("binary_tail", valid + b"\xff\n", None),
            ("line_separator", valid.replace(b" BOARD", b"\xe2\x80\xa8BOARD"), None),
            ("unicode_digit", valid.replace(b"36", "３６".encode()), None),
            ("duplicate_revision", valid + b", REVISION: 8.1\n", None),
            ("duplicate_revision_space", valid + b", REVISION : 8.1\n", None),
            ("duplicate_revision_tab", valid + b", REVISION\t: 8.1\n", None),
            ("first_field_space", valid.replace(b"REVISION:", b"REVISION :"), None),
            ("first_field_tab", valid.replace(b"REVISION:", b"REVISION\t:"), None),
            ("unrelated_metadata", valid + b", FIRMWARE_REVISION: fixture, NOTE: REVISION: fixture", "36.5.2"),
            ("contradictory_revision", b"# R36 (release), REVISION: 5.2.other, BOARD: fixture", None),
            ("second_header", b"garbage\n" + valid, None),
            ("empty", b"", None),
        )
        for label, raw, expected in cases:
            with self.subTest(label=label), tempfile.TemporaryDirectory() as d:
                root = planted(d)
                (root / "etc/nv_tegra_release").write_bytes(raw)
                runner = FakeRunner([JETPACK])
                with patch("egrit_preflight.device.platform.machine", return_value="aarch64"):
                    declared = inspect_device(runner, root / "etc/nv_tegra_release", runtime_facts={})
                diagnostic = environment(root, path_env="/fixture/bin",
                                         opener=lambda path: self.fail("unexpected device open"))
                try:
                    observed = self.observe(root)
                except Refused:
                    observed = None
                self.assertEqual(declared["software"], {"jetpack": "6.2.3", "jetson_linux": expected})
                self.assertEqual(diagnostic["jetson_linux"], expected)
                self.assertEqual(diagnostic["release_file_readable"], len(raw) <= 65536)
                self.assertEqual(diagnostic["board"], FILES["proc/device-tree/model"].rstrip("\0"))
                if expected is None:
                    self.assertIsNone(observed)
                else:
                    self.assertEqual(observed["status"], "observed")
                    self.assertEqual(observed["software"], {"jetpack": "6.2.3", "jetson_linux": expected})
                    self.assertEqual(observed["observation"]["sources"][0]["sha256"],
                                     "sha256:" + hashlib.sha256(raw).hexdigest())

    def test_every_missing_fact_refuses_and_names_its_reason(self):
        # Prevents a partial record graded observed when a fact was not read.
        cases = {
            "nv_tegra_release": ({"proc/device-tree/model": FILES["proc/device-tree/model"]}, (JETPACK,), "aarch64"),
            "Jetson Linux release": ({**FILES, "etc/nv_tegra_release": "garbage\n"}, (JETPACK,), "aarch64"),
            "nvidia-jetpack package query": (FILES, ((JETPACK[0], bad()),), "aarch64"),
            "no installed nvidia-jetpack": (FILES, ((JETPACK[0], ok("deinstall ok config-files\t6.2.3-b1")),), "aarch64"),
            "device-tree/model could not": ({"etc/nv_tegra_release": FILES["etc/nv_tegra_release"]}, (JETPACK,), "aarch64"),
            "not aarch64": (FILES, (JETPACK,), "x86_64"),
        }
        for needle, (files, rules, machine) in cases.items():
            with self.subTest(needle), tempfile.TemporaryDirectory() as d:
                with self.assertRaises(Refused) as caught:
                    self.observe(planted(d, files), rules, machine)
                self.assertTrue(any(needle in r for r in caught.exception.reasons), caught.exception.reasons)

    def test_only_healthy_installed_jetpack_is_observed(self):
        cases = (
            ("install ok installed", True),
            ("hold ok installed", True),
            ("install reinstreq installed", False),
            ("hold reinstreq installed", False),
        )
        for status, expected in cases:
            with self.subTest(status=status), tempfile.TemporaryDirectory() as d:
                root = planted(d)
                output = status + "\t1:6.2.3-b1"
                rules = ((JETPACK[0], ok(output)),)
                if expected:
                    record = self.observe(root, rules)
                    self.assertEqual(record["software"]["jetpack"], "6.2.3")
                    self.assertEqual(record["observation"]["sources"][1]["sha256"],
                                     "sha256:" + hashlib.sha256(output.encode("utf-8")).hexdigest())
                else:
                    with self.assertRaisesRegex(Refused, "no installed nvidia-jetpack"):
                        self.observe(root, rules)

    def test_malformed_jetpack_package_receipts_never_supply_a_version(self):
        valid = "install ok installed\t6.2.3-b1"
        invalid = [CmdResult([], 0, value) for value in (
            "bogus ok installed\t6.2.3-b1", "install ok installed\t６.２.３-b1",
            "install ok installed\t6.2.3-bé", " " + valid, valid + " ",
            valid + "\n\n", valid + "\r", "\n" + valid, valid + "\v",
            "install ok installed\t6.2.3-b:1", "install ok installed\t6.2.3-+abc-",
            None, valid.encode("ascii"))]
        invalid.extend([
            CmdResult([], False, valid), CmdResult([], 0.0, valid),
            CmdResult([], 0, valid, not_found=True), CmdResult([], 0, valid, truncated=True),
            CmdResult([], 0, valid, timed_out=True), CmdResult([], 0, valid, timed_out=None),
            CmdResult([], 0, valid, not_found=0), CmdResult([], 1, valid)])
        with tempfile.TemporaryDirectory() as d:
            root = planted(d)
            for receipt in invalid:
                def runner(argv, timeout):
                    self.assertEqual(tuple(argv), JETPACK[0])
                    self.assertEqual(timeout, 5)
                    return replace(receipt, argv=list(argv))
                with self.subTest(receipt=receipt, consumer="inventory"):
                    self.assertIsNone(inspect_device(runner, root / "etc/nv_tegra_release",
                                                     runtime_facts={})["software"]["jetpack"])
                with self.subTest(receipt=receipt, consumer="observe"):
                    with self.assertRaises(Refused):
                        observe_device(runner, root, lambda: "aarch64", NOW)

    def test_complete_exact_jetpack_package_receipts_keep_their_projection(self):
        with tempfile.TemporaryDirectory() as d:
            root = planted(d)
            for status in ("install", "hold", "unknown", "deinstall", "purge"):
                for ending in ("", "\n", "\r\n"):
                    value = status + " ok installed\t1:6.2.3-b1" + ending
                    def runner(argv, timeout):
                        self.assertEqual(tuple(argv), JETPACK[0])
                        return CmdResult(list(argv), 0, value)
                    with self.subTest(status=status, ending=ending):
                        inv = inspect_device(runner, root / "etc/nv_tegra_release", runtime_facts={})
                        self.assertEqual(inv["software"]["jetpack"], "6.2.3")
                        record = observe_device(runner, root, lambda: "aarch64", NOW)
                        self.assertEqual(record["software"]["jetpack"], "6.2.3")
                        self.assertEqual(record["observation"]["sources"][1]["sha256"],
                                         "sha256:" + hashlib.sha256(value.encode()).hexdigest())


    def test_inventory_and_observer_require_the_same_bound_jetpack_receipt(self):
        valid = "install ok installed\t6.2.3-b1"
        with tempfile.TemporaryDirectory() as d:
            root = planted(d)
            for variant in ("empty", "wrong_command", "wrong_format", "wrong_package", "mutated",
                            "nontext_argv", "bytes_stdout", "nontext_stderr", "none_result"):
                with self.subTest(variant=variant):
                    def runner(argv, timeout):
                        self.assertEqual(tuple(argv), JETPACK[0])
                        self.assertEqual(timeout, 5)
                        receipt = CmdResult(list(argv), 0, valid)
                        if variant == "empty":
                            receipt.argv = []
                        elif variant == "wrong_command":
                            receipt.argv[0] = "other-query"
                        elif variant == "wrong_format":
                            receipt.argv[2] = "-f=other"
                        elif variant == "wrong_package":
                            receipt.argv[-1] = "other-package"
                        elif variant == "mutated":
                            argv[-1] = "other-package"
                            receipt.argv = argv
                        elif variant == "nontext_argv":
                            receipt.argv[-1] = None
                        elif variant == "bytes_stdout":
                            receipt.stdout = valid.encode()
                        elif variant == "nontext_stderr":
                            receipt.stderr = None
                        elif variant == "none_result":
                            return None
                        return receipt
                    inv = inspect_device(runner, root / "etc/nv_tegra_release", runtime_facts={})
                    self.assertIsNone(inv["software"]["jetpack"])
                    self.assertEqual(inv["software"]["jetson_linux"], "36.5.2")
                    with self.assertRaisesRegex(Refused, "package query returned a malformed or unrelated receipt"):
                        observe_device(runner, root, lambda: "aarch64", NOW)
            for sequence in (list, tuple):
                with self.subTest(sequence=sequence):
                    def runner(argv, timeout):
                        return CmdResult(sequence(argv), 0, valid)
                    inv = inspect_device(runner, root / "etc/nv_tegra_release", runtime_facts={})
                    record = observe_device(runner, root, lambda: "aarch64", NOW)
                    self.assertEqual(inv["software"]["jetpack"], "6.2.3")
                    self.assertEqual(record["software"]["jetpack"], "6.2.3")
                    self.assertEqual(record["observation"]["sources"][1]["source"], " ".join(JETPACK[0]))
                    self.assertEqual(record["observation"]["sources"][1]["sha256"],
                                     "sha256:" + hashlib.sha256(valid.encode()).hexdigest())

    def test_unbound_jetpack_receipt_keeps_only_partial_container_release_evidence(self):
        from tests.test_observe_mounts import CASES, container_root
        with tempfile.TemporaryDirectory() as d:
            root = container_root(d, CASES["read-only bind from a block device"])
            valid = "install ok installed\t6.2.3-b1"
            baseline = observe_device(lambda argv, timeout: CmdResult(list(argv), 0, valid),
                                      root, lambda: "aarch64", NOW)
            for argv in ([], ["other-query"]):
                with self.subTest(argv=argv):
                    record = observe_device(lambda requested, timeout: CmdResult(argv, 0, valid),
                                            root, lambda: "aarch64", NOW)
                    self.assertEqual(record, baseline)
                    self.assertEqual(record["software"], {"jetpack": None, "jetson_linux": "36.5.2"})
                    self.assertEqual(len(record["observation"]["sources"]), 1)
                    self.assertNotIn("dpkg-query", record["observation"]["sources"][0]["source"])

    def test_malformed_board_names_are_not_reported_as_observed(self):
        for raw in (b"Jetson\xff\0", b"NVIDIA\0Jetson\0", b"\0NVIDIA Jetson\0",
                    b"NVIDIA\nJetson\0", b"x" * 201 + b"\0"):
            with self.subTest(raw=raw), tempfile.TemporaryDirectory() as d:
                root = planted(d)
                (root / "proc/device-tree/model").write_bytes(raw)
                with self.assertRaisesRegex(Refused, "not a valid printable model name"):
                    self.observe(root)

    def test_a_container_refuses_even_with_every_fact(self):
        # Prevents a container's copied files from passing as the device's own.
        for marker in (".dockerenv", "run/.containerenv"):
            with self.subTest(marker), tempfile.TemporaryDirectory() as d:
                with self.assertRaises(Refused) as caught:
                    self.observe(planted(d, extra=(marker,)))
                self.assertTrue(any("container marker" in r for r in caught.exception.reasons))

    def test_alternate_root_container_marker_paths_control_evidence_scope(self):
        for case in ("no_marker", "contained", "foreign", "missing_foreign", "foreign_parent", "mixed"):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as d:
                base = Path(d)
                root = planted(base / "root")
                (root / "usr/bin").mkdir(parents=True)
                sudo = root / "usr/bin/sudo"
                sudo.write_text("")
                sudo.chmod(0o755)
                outside = base / "marker"
                if case != "missing_foreign":
                    outside.touch()
                if case == "contained":
                    (root / "receipt").touch()
                    (root / ".dockerenv").symlink_to("receipt")
                elif case in ("foreign", "missing_foreign", "mixed"):
                    (root / ".dockerenv").symlink_to(outside)
                    if case == "mixed":
                        (root / "run").mkdir()
                        (root / "run/.containerenv").touch()
                elif case == "foreign_parent":
                    (base / ".containerenv").touch()
                    (root / "run").symlink_to(base)

                positive = case in ("contained", "mixed")
                complete = case in ("no_marker", "contained")
                expected_markers = {"contained": [".dockerenv"], "mixed": ["run/.containerenv"]}.get(case, [])
                markers = context.container_markers(root)
                self.assertEqual(markers, (expected_markers, complete))
                visible = environment(root, path_env="/usr/bin")
                self.assertIs(visible["container"], True if positive else False if complete else None)
                self.assertIs(visible["sudo_may_work"], case == "no_marker")
                identity = envid.environment(root, hostname="fixture", clock_ticks=100)
                self.assertEqual(identity["kind"], "container" if positive else "host" if complete else "unknown")
                carrier_scope = carrier.collect_carrier_discovery(root)["scope"]
                self.assertEqual(carrier_scope, "container" if positive else "host-or-unestablished")
                if case == "no_marker":
                    self.assertEqual(self.observe(root)["status"], "observed")
                else:
                    expected = "marker .* is present" if positive else "could not be fully checked"
                    with self.assertRaisesRegex(Refused, expected):
                        self.observe(root)

    def test_image_target_reads_the_record_and_the_cli_refuses_plainly(self):
        # Prevents an observed record that image --target cannot read, or a refusal that exits 0.
        with tempfile.TemporaryDirectory() as d:
            record = self.observe(planted(d))
            path = Path(d) / "target.json"
            path.write_text(json.dumps(record))
            detail = load_target_detail(path)
        self.assertIsNone(detail["error"])
        self.assertEqual(detail["record"]["status"], "observed")
        out = io.StringIO()
        with patch.object(cli, "observe_device", side_effect=Refused(["the architecture is x86_64, not aarch64"])):
            code = cli.main(["device", "--observe", "--json"], out=out)
        self.assertEqual(code, 3)
        self.assertEqual(json.loads(out.getvalue()), {"observed": False,
                                                     "reasons": ["the architecture is x86_64, not aarch64"],
                                                     # #135: each reason also carries its outcome word.
                                                     "missing": [{"reason": "the architecture is x86_64, not aarch64",
                                                                  "outcome": "REQUIRES_HARDWARE"}]})
        out = io.StringIO()
        with patch.object(cli, "observe_device", return_value=record):
            self.assertEqual(cli.main(["device", "--observe", "--json"], out=out), 0)
        self.assertEqual(json.loads(out.getvalue())["status"], "observed")
        self.assertEqual(cli.main(["device", "--observe", "--inventory"], out=io.StringIO(), err=io.StringIO()), 2)

    def test_observed_export_does_not_promote_image_or_report_target_comparisons(self):
        # The record's status and the evidence grade of comparisons are distinct.
        with tempfile.TemporaryDirectory() as d:
            root = planted(Path(d) / "planted")
            target = Path(d) / "target.json"
            out, err = io.StringIO(), io.StringIO()

            def observe_from_fixture(**kwargs):
                return observe_device(root=root, machine=lambda: "aarch64", now=NOW, **kwargs)

            with patch.object(cli, "observe_device", side_effect=observe_from_fixture):
                self.assertEqual(cli.main(["device", "--observe", "--json"], out=out, err=err,
                                          runner=FakeRunner([JETPACK])), 0)
            exported = out.getvalue().encode("utf-8")
            target.write_bytes(exported)

            for command in ("image", "report"):
                with self.subTest(command=command):
                    out = io.StringIO()
                    image = image_inspect("arm64", ["L4T_VERSION=36.5.2"])
                    runner = FakeRunner([inspect_rule(ok(image)), *docker_ok(INFO_ARM)])
                    ref = "example/model@" + DIGEST
                    code = cli.main([command, "--image", ref, "--target", str(target), "--json"],
                                    out=out, err=io.StringIO(), runner=runner)
                    self.assertEqual(code, 0)
                    result = json.loads(out.getvalue())
                    self.assertEqual(result["target"]["record"]["status"], "observed")
                    self.assertEqual(result["provenance"]["inputs"]["target_record_sha256"],
                                     "sha256:" + hashlib.sha256(exported).hexdigest())
                    checks = {c["id"]: c for c in result["checks"]}
                    for check in ("target.architecture", "target.jetpack", "target.l4t"):
                        self.assertEqual((checks[check]["outcome"], checks[check]["evidence"]),
                                         ("PASS", "declared"), check)
                    self.assertEqual(checks["jetson.gpu"]["outcome"], "REQUIRES_HARDWARE")
                    self.assertFalse(result["hardware_verified"])
                    self.assertFalse(result["provenance"]["smoke_executed"])
                    self.assertFalse(any(call[:2] == ["docker", "run"] for call in runner.calls))

    @unittest.skipIf(Path("/etc/nv_tegra_release").exists(), "this host is a Jetson; the planted cases cover it")
    def test_off_a_jetson_the_default_path_refuses(self):
        # Prevents the default path from writing observed on a machine with no Jetson release file.
        with self.assertRaises(Refused):
            observe_device()


if __name__ == "__main__":
    unittest.main()
