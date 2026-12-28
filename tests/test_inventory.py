import io
import json
import tempfile
from dataclasses import replace
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from egrit_preflight import cli, safe
from egrit_preflight.context import summary
from egrit_preflight.runner import CmdResult
from egrit_preflight.inventory import collect_inventory, _os_display_name
from egrit_preflight.nix import read_os_release
from tests.fakes import FakeRunner, ok, bad


class InventoryTests(unittest.TestCase):
    def collect(self, runtime="install ok installed\t12.6.10-1\n", power="NV Power Mode: 15W\n0\n",
                memory="MemTotal: 8192 kB\nMemAvailable: 4096 kB\n"):
        runner = FakeRunner([
            (("dpkg-query", "-W", "-f=${Status}\t${Version}", "nvidia-jetpack"),
             ok("install ok installed\t6.2.3-b1")),
            (("dpkg-query", "-W", "-f=${Status}\t${Version}\n", "cuda-cudart-*"), ok(runtime)),
            (("dpkg-query", "-W", "-f=${Status}\t${Version}\n", "libnvinfer[0-9]*"),
             ok("install ok installed\t10.3.0-1\n")),
            (("nvpmodel", "-q"), ok(power)),
        ])
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, data in {
                "etc/nv_tegra_release": "# R36 (release), REVISION: 5.2,",
                "etc/os-release": 'PRETTY_NAME="Ubuntu 22.04"\n',
                "proc/device-tree/model": "NVIDIA Jetson Orin Nano\0",
                "proc/meminfo": memory,
                ".dockerenv": "",
            }.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(data)
            return collect_inventory(runner, root, disk_usage=lambda p: SimpleNamespace(free=1234))

    def test_sources_units_and_target_export(self):
        record = self.collect()
        self.assertEqual(record["runtimes"], {"cuda": "12.6.10", "tensorrt": "10.3.0"})
        facts = record["inventory"]["facts"]
        self.assertEqual(facts["ram_total_bytes"]["value"], 8192 * 1024)
        self.assertEqual(facts["power_mode"]["value"]["id"], 0)
        self.assertEqual(record["inventory"]["context"], "container")
        self.assertEqual(record["status"], "declared")
        self.assertTrue(all(f["source"] for f in facts.values()))

    def test_vendor_os_identity_and_name_use_the_same_release_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            vendor = root / "usr/lib/os-release"
            vendor.parent.mkdir(parents=True)
            vendor.write_text('ID=nixos\nPRETTY_NAME="NixOS fixture"\n')
            override = root / "etc/os-release"
            override.parent.mkdir()
            for content, name, source, nixos in (
                (None, "NixOS fixture", "/usr/lib/os-release", True),
                ('ID=ubuntu\nPRETTY_NAME="Ubuntu fixture"\n', "Ubuntu fixture", "/etc/os-release", False),
                ("ID=ubuntu\n", None, "/etc/os-release", False),
                ("ID=nixos\nPRETTY_NAME='NixOS fixture'\n", "NixOS fixture", "/etc/os-release", True),
                ('ID=nixos\nPRETTY_NAME=""\n', None, "/etc/os-release", True),
                ("ID=nixos\nPRETTY_NAME=''\n", None, "/etc/os-release", True),
                ('ID=nixos\nPRETTY_NAME="unfinished\n', None, "/etc/os-release", None),
                ('ID=nixos\nPRETTY_NAME="NixOS \\"Lab\\""\n', 'NixOS "Lab"', "/etc/os-release", True),
                ('ID=nixos\nPRETTY_NAME="NixOS fixture"\nPRETTY_NAME="Other fixture"\n', None, "/etc/os-release", True),
                ('ID=nixos\nPRETTY_NAME="NixOS fixture"\nPRETTY_NAME="NixOS fixture"\n', None, "/etc/os-release", True),
                ('ID=nixos\nPRETTY_NAME="NixOS fixture"\nPRETTY_NAME="unfinished\n', None, "/etc/os-release", None),
                ('ID=nixos\nPRETTY_NAME="NixOS fixture"\n PRETTY_NAME="Other"\n', None, "/etc/os-release", True),
                ('ID=nixos\nPRETTY_NAME="NixOS fixture"\nPRETTY_NAME \t="Other"\n', None, "/etc/os-release", None),
                ('ID=nixos\nNAME="prefix\nPRETTY_NAME=decoy\n', None, "/etc/os-release", None),
                ('ID=nixos\r\nPRETTY_NAME="NixOS fixture"\r\nPRETTY_NAME=\r\n', None, "/etc/os-release", True),
                ('ID=nixos\r\nPRETTY_NAME="NixOS fixture"\r\n', "NixOS fixture", "/etc/os-release", True),
                ('ID=nixos\n# PRETTY_NAME="ignored"\nPRETTY_NAME="NixOS fixture"\n', "NixOS fixture", "/etc/os-release", True),
            ):
                with self.subTest(content=content):
                    if content is not None:
                        override.write_text(content)
                    facts = collect_inventory(FakeRunner([]), root)["inventory"]["facts"]
                    self.assertEqual((facts["os"]["value"], facts["os"]["source"]), (name, source))
                    self.assertEqual(facts["os"]["status"], "observed" if name else "unknown")
                    self.assertIs(facts["nix"]["value"]["nixos"]["detected"], nixos)

    def test_release_source_containment_and_precedence(self):
        for case, source, expected, error, nixos in (
            ("plain", "/etc/os-release", "Local fixture", None, False),
            ("vendor", "/usr/lib/os-release", "Vendor fixture", None, True),
            ("contained-relative", "/etc/os-release", "Vendor fixture", None, True),
            ("contained-absolute", "/etc/os-release", "Vendor fixture", None, True),
            ("contained-parent", "/etc/os-release", "Vendor fixture", None, True),
            ("escape-preferred", "/etc/os-release", None, "error", None),
            ("escape-preferred-relative", "/etc/os-release", None, "error", None),
            ("escape-missing", "/etc/os-release", None, "error", None),
            ("escape-vendor", "/usr/lib/os-release", None, "error", None),
            ("escape-parent", "/etc/os-release", None, "error", None),
            ("escape-vendor-parent", "/usr/lib/os-release", None, "error", None),
            ("dangling-contained", "/usr/lib/os-release", "Vendor fixture", None, True),
            ("empty-preferred", "/etc/os-release", None, None, None),
            ("malformed-preferred", "/etc/os-release", None, "error", None),
        ):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as directory:
                fixture = Path(directory)
                root = fixture / "inspected"
                external = fixture / "sibling"
                external.mkdir()
                external_release = external / "os-release"
                external_release.write_text('ID=nixos\nPRETTY_NAME="External fixture"\n')
                config = root / "etc/os-release"
                vendor = root / "usr/lib/os-release"
                config.parent.mkdir(parents=True)
                vendor.parent.mkdir(parents=True)
                vendor.write_text('ID=nixos\nPRETTY_NAME="Vendor fixture"\n')
                if case == "plain":
                    config.write_text('ID=debian\nPRETTY_NAME="Local fixture"\n')
                elif case == "contained-relative":
                    config.symlink_to("../usr/lib/os-release")
                elif case == "contained-absolute":
                    config.symlink_to(vendor)
                elif case == "contained-parent":
                    config.parent.rmdir()
                    config.parent.symlink_to("usr/lib", target_is_directory=True)
                elif case == "escape-preferred":
                    config.symlink_to(external_release)
                elif case == "escape-preferred-relative":
                    config.symlink_to("../../sibling/os-release")
                elif case == "escape-missing":
                    config.symlink_to(external / "missing")
                elif case == "escape-vendor":
                    vendor.unlink()
                    vendor.symlink_to(external_release)
                elif case == "escape-parent":
                    config.parent.rmdir()
                    config.parent.symlink_to(external, target_is_directory=True)
                elif case == "escape-vendor-parent":
                    vendor.unlink()
                    vendor.parent.rmdir()
                    vendor.parent.symlink_to(external, target_is_directory=True)
                elif case == "dangling-contained":
                    config.symlink_to("../missing")
                elif case == "empty-preferred":
                    config.touch()
                elif case == "malformed-preferred":
                    config.write_bytes(b"\xff")

                with patch.object(safe, "read_small_file", wraps=safe.read_small_file) as read_file:
                    release, state, path = read_os_release(root)
                    facts = collect_inventory(FakeRunner([]), root, workspace=root,
                                              disk_usage=lambda _: SimpleNamespace(free=1234))["inventory"]["facts"]
                # A refused release source must not be read then discarded.
                # Other inventory file sources are outside this receipt's scope.
                self.assertFalse(any(
                    Path(call.args[0]).resolve() in (external_release.resolve(), (external / "missing").resolve())
                    for call in read_file.call_args_list
                ))
                self.assertEqual((state, path), (error, source))
                self.assertEqual((facts["os"]["value"], facts["os"]["source"]), (expected, source))
                self.assertEqual(facts["os"]["status"], "observed" if expected else "unknown")
                self.assertIs(facts["nix"]["value"]["nixos"]["detected"], nixos)
                self.assertNotIn("External fixture", release or "")

    def test_meminfo_source_stays_inside_the_inspected_root(self):
        complete = b"MemTotal: 8192 kB\nMemAvailable: 4096 kB\nSwapTotal: 0 kB\n"
        for case, values in (
            ("ordinary", (8192 * 1024, 4096 * 1024, 0)),
            ("contained-relative", (8192 * 1024, 4096 * 1024, 0)),
            ("contained-absolute", (8192 * 1024, 4096 * 1024, 0)),
            ("contained-parent", (8192 * 1024, 4096 * 1024, 0)),
            ("escaping-absolute", (None, None, None)),
            ("escaping-relative", (None, None, None)),
            ("escaping-parent", (None, None, None)),
            ("escaping-missing", (None, None, None)),
            ("missing", (None, None, None)),
            ("partial", (None, 4096 * 1024, 0)),
            ("inconsistent", (1 * 1024, None, 0)),
            ("malformed", (None, None, None)),
        ):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as directory:
                base = Path(directory)
                root = base / "inspected"
                meminfo = root / "proc/meminfo"
                meminfo.parent.mkdir(parents=True)
                local_dir = root / "local"
                local_dir.mkdir()
                inside = local_dir / "meminfo"
                inside.write_bytes(complete)
                outside = base / "sibling"
                outside.mkdir()
                external = outside / "meminfo"
                external.write_bytes(complete)
                (root / ".dockerenv").touch()
                release = root / "etc/os-release"
                release.parent.mkdir()
                release.write_text('ID=fixture\nPRETTY_NAME="Local fixture"\n')
                if case == "ordinary":
                    meminfo.write_bytes(complete)
                elif case == "contained-relative":
                    meminfo.symlink_to("../local/meminfo")
                elif case == "contained-absolute":
                    meminfo.symlink_to(inside)
                elif case == "contained-parent":
                    meminfo.parent.rmdir()
                    meminfo.parent.symlink_to(local_dir, target_is_directory=True)
                elif case == "escaping-absolute":
                    meminfo.symlink_to(external)
                elif case == "escaping-relative":
                    meminfo.symlink_to("../../sibling/meminfo")
                elif case == "escaping-parent":
                    meminfo.parent.rmdir()
                    meminfo.parent.symlink_to(outside, target_is_directory=True)
                elif case == "escaping-missing":
                    meminfo.symlink_to(outside / "missing")
                elif case == "partial":
                    meminfo.write_bytes(b"MemTotal: broken\nMemAvailable: 4096 kB\nSwapTotal: 0 kB\n")
                elif case == "inconsistent":
                    meminfo.write_bytes(b"MemTotal: 1 kB\nMemAvailable: 2 kB\nSwapTotal: 0 kB\n")
                elif case == "malformed":
                    meminfo.write_bytes(b"MemTotal: unknown\nMemAvailable: unknown\nSwapTotal: unknown\n")
                with patch.object(safe, "read_small_file", wraps=safe.read_small_file) as reader:
                    facts = collect_inventory(FakeRunner([]), root, workspace=root,
                                              disk_usage=lambda _: SimpleNamespace(free=1234),
                                              context_hooks={"path_env": "/nonexistent",
                                                             "opener": lambda _: self.fail("unexpected device open"),
                                                             "connect": lambda _: self.fail("unexpected socket")})["inventory"]["facts"]
                for field, label, value in zip(("ram_total_bytes", "ram_available_bytes", "swap_total_bytes"),
                                               ("MemTotal", "MemAvailable", "SwapTotal"), values):
                    fact = facts[field]
                    self.assertEqual(fact["value"], value)
                    self.assertEqual(fact["source"], "/proc/meminfo " + label)
                    self.assertEqual(fact["status"], "observed" if value is not None else "unknown")
                    if value is None:
                        self.assertNotIn("scope", fact)
                    else:
                        self.assertEqual(fact["scope"], "device")
                self.assertEqual(facts["os"]["value"], "Local fixture")
                self.assertEqual(facts["workspace_free_bytes"]["value"], 1234)
                self.assertEqual(facts["container"]["value"], True)
                self.assertFalse(any(Path(call.args[0]).resolve() in (external, outside / "missing")
                                     for call in reader.call_args_list))

    def test_os_display_name_requires_a_static_unambiguous_record(self):
        for release, expected in (
            ('PRETTY_NAME="Fixture"\n PRETTY_NAME="Other"\n', None),
            ('PRETTY_NAME="Fixture"\nPRETTY_NAME \t="Other"\n', None),
            ('PRETTY_NAME="Fixture"\rNAME="Other"\n', None),
            ('NAME="prefix\nPRETTY_NAME=decoy\nSUFFIX="end"\n', None),
            ('NAME=prefix\\\nPRETTY_NAME=decoy\n', None),
            ('ID=fixture\nPRETTY_NAME=two words\n', None),
            ('PRETTY_NAME=fixture;echo\n', None),
            ('PRETTY_NAME=$(echo fixture)\n', None),
            ('PRETTY_NAME="literal $VARIABLE"\n', None),
            ('PRETTY_NAME="Ordinary"\nNAME=\x00\n', None),
            ('PRETTY_NAME="Ordinary"\u2028NAME=fixture\n', None),
            ('PRETTY_NAME="   "\n', None),
            ('PRETTY_NAME="Modèle fictif"\r\n', 'Modèle fictif'),
            ('# comment\r\n  PRETTY_NAME="Fixture" \r\n', 'Fixture'),
            ('PRETTY_NAME=single-token\n', 'single-token'),
            ('PRETTY_NAME=literal\\ space\n', 'literal space'),
            ('PRETTY_NAME=literal\\;text\n', 'literal;text'),
            ('PRETTY_NAME="literal \\$VARIABLE"\n', 'literal $VARIABLE'),
            ("PRETTY_NAME='literal $VARIABLE; text'\n", 'literal $VARIABLE; text'),
            ('PRETTY_NAME="literal \\q"\n', 'literal \\q'),
            ('PRETTY_NAME=""\n', None),
            ('ID=fixture\n', None),
        ):
            with self.subTest(release=release):
                self.assertEqual(_os_display_name(release), expected)

    def test_inventory_model_requires_one_complete_printable_value(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            model = root / "proc/device-tree/model"
            model.parent.mkdir(parents=True)
            alternate = root / "sys/firmware/devicetree/base/model"
            alternate.parent.mkdir(parents=True)
            alternate.write_bytes(b"Alternate fixture\0")
            for raw, expected in (
                (b"Fictional board", "Fictional board"),
                (b"Fictional board\0", "Fictional board"),
                (b"Fictional board\n", "Fictional board"),
                (b"Fictional board\r\n", "Fictional board"),
                (b"  Fictional board  \0", "Fictional board"),
                ("Modèle fictif\0".encode(), "Modèle fictif"),
                (b"x" * 5000 + b"\0", "x" * 200),
                (b"", None),
                (None, None),
                (b"   \0", None),
                (b"Fictional board\0Other", None),
                (b"Fictional board\0\0", None),
                (b"Fictional board\nOther", None),
                (b"Fictional board\xff", None),
                (b"Fictional board\x01", None),
                (b"Fictional board\n\n", None),
                (b"Fictional board\0\n", None),
                (b"\n", None),
                (b"x" * 65537, None),
            ):
                with self.subTest(raw=repr(raw)[:70], size=len(raw) if raw is not None else None):
                    if raw is None:
                        model.unlink(missing_ok=True)
                    else:
                        model.write_bytes(raw)
                    facts = collect_inventory(FakeRunner([]), root)["inventory"]["facts"]
                    fact = facts["model"]
                    self.assertEqual(fact["value"], expected)
                    self.assertEqual(fact["source"], "/proc/device-tree/model")
                    self.assertEqual(fact["status"], "observed" if expected else "unknown")

    def test_conflicting_and_removed_packages_stay_unknown(self):
        for output in ("install ok installed\t12.6.10-1\ninstall ok installed\t13.0.1-1\n",
                       "deinstall ok config-files\t12.6.10-1\n"):
            self.assertIsNone(self.collect(output)["runtimes"]["cuda"])

    def test_power_mode_requires_one_complete_record(self):
        for output, expected in (
            ("NV Power Mode: 15W\n0\n", {"name": "15W", "id": 0}),
            ("NV Power Mode: MAXN SUPER \r\n3\r\n", {"name": "MAXN SUPER", "id": 3}),
            ("NV Power Mode: 15W\n0\nNV Power Mode: MAXN\n1\n", None),
            ("NV Power Mode:\n15W\n0\n", None),
            ("NV Power Mode: 15W\n0\n1\n", None),
        ):
            with self.subTest(output=output):
                fact = self.collect(power=output)["inventory"]["facts"]["power_mode"]
                self.assertEqual(fact["value"], expected)
                self.assertEqual(fact["status"], "observed" if expected else "unknown")

    def test_opencv_build_information(self):
        header = "General configuration for OpenCV 4.12.0-dev =====================================\n"
        yes = "  NVIDIA CUDA: YES (ver 12.6, CUFFT CUBLAS)\n"
        no = "  NVIDIA CUDA: NO\n"
        for result, version, cuda in (
            (ok(header + yes + "  Install to: /private/build/path"), "4.12.0-dev", True),
            (ok(header + no), "4.12.0-dev", False),
            (ok(header), "4.12.0-dev", None),
            (ok(header + yes + no), "4.12.0-dev", None),
            (ok(header + "  NVIDIA CUDA: requested"), "4.12.0-dev", None),
            (ok(header + yes + header), None, None),
            (ok(yes), None, None),
            (bad(stdout=header + yes), None, None),
            (CmdResult([], 0, header + yes, truncated=True), None, None),
            (CmdResult([], 0, header + yes, timed_out=True), None, None),
        ):
            with self.subTest(result=result):
                def runner(argv, timeout):
                    if argv == ["opencv_version", "--verbose"]:
                        self.assertEqual(timeout, 5)
                        return replace(result, argv=list(argv))
                    return bad()
                with tempfile.TemporaryDirectory() as directory:
                    record = collect_inventory(runner, Path(directory))
                facts = record["inventory"]["facts"]
                self.assertEqual(facts["opencv_version"]["value"], version)
                self.assertIs(facts["opencv_cuda_build"]["value"], cuda)
                self.assertEqual(facts["opencv_cuda_build"]["status"], "unknown" if cuda is None else "observed")
                if cuda is not None:
                    self.assertEqual(facts["opencv_cuda_build"]["scope"], "environment")
                self.assertNotIn("/private/build/path", json.dumps(record))
                summary_text = "\n".join(summary(facts))
                self.assertEqual("OpenCV" in summary_text, cuda is False)
                if cuda is False:
                    self.assertIn("OpenCV CUDA operations require a CUDA-enabled OpenCV build", summary_text)

    def test_inventory_command_evidence_requires_complete_typed_receipts(self):
        opencv = "General configuration for OpenCV 4.12.0 =====================================\n  NVIDIA CUDA: YES\n"
        power = "NV Power Mode: 15W\n0\n"
        for command, output, keys, values in (
                (("opencv_version", "--verbose"), opencv, ("opencv_version", "opencv_cuda_build"), ("4.12.0", True)),
                (("nvpmodel", "-q"), power, ("power_mode",), ({"name": "15W", "id": 0},))):
            for change in ({}, {"returncode": False}, {"returncode": 0.0}, {"returncode": 1},
                           {"not_found": True}, {"not_found": None}, {"not_found": 0},
                           {"timed_out": True}, {"timed_out": None}, {"timed_out": 0},
                           {"truncated": True}, {"truncated": None}, {"truncated": 0},
                           {"stdout": output.encode()}, {"stdout": None}, {"stdout": [output]},
                           {"stderr": None}, {"stderr": b"bad"}):
                with self.subTest(command=command, change=change):
                    details = {"returncode": 0, "stdout": output, **change}
                    result = CmdResult(list(command), **details)
                    def runner(argv, timeout):
                        return result if tuple(argv) == command else bad()
                    with tempfile.TemporaryDirectory() as directory:
                        facts = collect_inventory(runner, Path(directory))["inventory"]["facts"]
                    for key, value in zip(keys, values):
                        self.assertEqual(facts[key]["value"], None if change else value)
                        self.assertEqual(facts[key]["status"], "unknown" if change else "observed")

    def test_inventory_observations_require_exact_bound_command_receipts(self):
        opencv = "General configuration for OpenCV 4.12.0 =====================================\n  NVIDIA CUDA: YES\n"
        power = "NV Power Mode: 15W\n0\n"
        cases = (
            (("opencv_version", "--verbose"), opencv, ("opencv_version", "opencv_cuda_build"), ("4.12.0", True)),
            (("nvpmodel", "-q"), power, ("power_mode",), ({"name": "15W", "id": 0},)),
        )
        for command, output, keys, values in cases:
            for variant in ("empty", "wrong_command", "wrong_argument", "mutation", "nontext_argv",
                            "tuple", "list"):
                with self.subTest(command=command, variant=variant):
                    def runner(argv, timeout):
                        if tuple(argv) != command:
                            return CmdResult(list(argv), 1)
                        self.assertEqual(timeout, 5)
                        receipt = CmdResult(list(argv), 0, output)
                        if variant == "empty":
                            receipt.argv = []
                        elif variant == "wrong_command":
                            receipt.argv[0] = "unrelated"
                        elif variant == "wrong_argument":
                            receipt.argv[-1] = "--unrelated"
                        elif variant == "mutation":
                            argv[-1] = "--unrelated"
                            receipt.argv = argv
                        elif variant == "nontext_argv":
                            receipt.argv[-1] = None
                        elif variant == "tuple":
                            receipt.argv = tuple(argv)
                        return receipt
                    with tempfile.TemporaryDirectory() as directory:
                        facts = collect_inventory(runner, Path(directory))["inventory"]["facts"]
                    for key, value in zip(keys, values):
                        valid = variant in ("tuple", "list")
                        self.assertEqual(facts[key]["value"], value if valid else None)
                        self.assertEqual(facts[key]["status"], "observed" if valid else "unknown")

    def test_memory_reports_only_single_bounded_values(self):
        for output, total in (
            ("MemTotal:\t8192 kB\r\nMemAvailable: 0 kB\r\n", 8192 * 1024),
            ("MemTotal: 8192 kB\nMemTotal: 4096 kB\nMemAvailable: 0 kB\n", None),
            ("MemTotal: invalid\nMemTotal: 8192 kB\nMemAvailable: 0 kB\n", None),
            ("MemTotal:\n8192 kB\nMemAvailable: 0 kB\n", None),
            ("MemTotal: " + "9" * 5000 + " kB\nMemAvailable: 0 kB\n", None),
            ("MemTotal: 99999999999999999 kB\nMemAvailable: 0 kB\n", None),
            (f"MemTotal: {2**54 - 1} kB\nMemAvailable: 0 kB\n", (2**54 - 1) * 1024),
            (f"MemTotal: {2**54} kB\nMemAvailable: 0 kB\n", None),
            ("MemTotal: 8192 kB\vother info\nMemAvailable: 0 kB\n", None),
            ("other info\u2028MemTotal: 8192 kB\nMemAvailable: 0 kB\n", None),
        ):
            with self.subTest(total=total, length=len(output)):
                facts = self.collect(memory=output)["inventory"]["facts"]
                self.assertEqual(facts["ram_total_bytes"]["value"], total)
                self.assertEqual(facts["ram_total_bytes"]["status"], "observed" if total is not None else "unknown")
                self.assertEqual(facts["ram_available_bytes"]["value"], 0)
                self.assertEqual(facts["ram_available_bytes"]["status"], "observed")

    def test_missing_sources_and_failed_queries(self):
        with tempfile.TemporaryDirectory() as directory:
            record = collect_inventory(FakeRunner([]), Path(directory),
                                       disk_usage=lambda p: SimpleNamespace(free=0))
        self.assertIsNone(record["runtimes"]["cuda"])
        self.assertEqual(record["inventory"]["facts"]["workspace_free_bytes"]["value"], 0)
        self.assertEqual(record["inventory"]["context"], "unestablished")
        with patch.object(cli, "collect_inventory", return_value=record):
            out = io.StringIO()
            self.assertEqual(cli.main(["device", "--inventory", "--json", "--strict"], out=out), 3)
            self.assertEqual(json.loads(out.getvalue()), record)

    def test_normal_command_remains_compatible(self):
        runner = FakeRunner([(("dpkg-query",), bad())])
        out = io.StringIO()
        self.assertEqual(cli.main(["device", "--json"], out=out, runner=runner), 0)
        self.assertNotIn("inventory", json.loads(out.getvalue()))
