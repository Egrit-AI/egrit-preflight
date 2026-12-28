import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from egrit_preflight import cli
from egrit_preflight.device import inspect_device
from egrit_preflight.runner import CmdResult
from tests.fakes import FakeRunner, ok


class DeviceTests(unittest.TestCase):
    def read(self, release=None, package=""):
        runner = FakeRunner([(("dpkg-query",), ok(package))])
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "nv_tegra_release"
            if release is not None:
                path.write_text(release)
            return inspect_device(runner, path)

    def test_reads_independent_sources(self):
        record = self.read("# R36 (release), REVISION: 5.2, BOARD: generic", "install ok installed\t6.2.3-b1")
        self.assertEqual(record["software"], {"jetson_linux": "36.5.2", "jetpack": "6.2.3"})

    def test_partial_install(self):
        record = self.read("# R36 (release), REVISION: 5.2,", "deinstall ok config-files\t6.2.3-b1")
        self.assertEqual(record["software"], {"jetson_linux": "36.5.2", "jetpack": None})

    def test_jetpack_requires_a_complete_healthy_package_record(self):
        release = "# R36 (release), REVISION: 5.2,"
        for output, options, expected in (
            ("hold ok installed\t1:6.2.3-b1", {}, "6.2.3"),
            ("install ok installed\t6.2.3-b1", {}, "6.2.3"),
            ("install reinstreq installed\t6.2.3-b1", {}, None),
            ("install ok installed\t6.2.3-b1", {"timed_out": True}, None),
            ("install ok installed\t6.2.3-b1", {"truncated": True}, None),
        ):
            with self.subTest(output=output, options=options):
                def runner(argv, timeout):
                    self.assertEqual(timeout, 5)
                    if argv[-1] != "nvidia-jetpack":
                        return CmdResult(argv, 1, "")
                    return CmdResult(argv, 0, output, **options)
                with patch("egrit_preflight.device.safe.read_small_file", return_value=release.encode("ascii")):
                    record = inspect_device(runner)
                self.assertEqual(record["software"], {"jetson_linux": "36.5.2", "jetpack": expected})
                self.assertEqual(record["status"], "declared")

    def test_jetpack_requires_the_exact_bound_typed_query(self):
        for variant in ("list", "tuple", "wrong_package", "wrong_format", "unrelated",
                        "empty_argv", "mutation", "bad_stderr", "none_result", "bad_argv",
                        "nontext_argv", "bool_code", "float_code", "bad_stdout", "malformed_flag",
                        "timed_out", "truncated", "not_found"):
            with self.subTest(variant=variant):
                calls = []
                def runner(argv, timeout):
                    calls.append((tuple(argv), timeout))
                    observed = CmdResult(list(argv), 0, "install ok installed\t6.2.3-b1")
                    if variant == "tuple":
                        observed.argv = tuple(argv)
                    elif variant == "wrong_package":
                        observed.argv[-1] = "invented-other"
                    elif variant == "wrong_format":
                        observed.argv[2] = "--invented-format"
                    elif variant == "unrelated":
                        observed.argv = ["invented", "other"]
                    elif variant == "empty_argv":
                        observed.argv = []
                    elif variant == "mutation":
                        argv[-1] = "invented-other"
                        observed.argv = argv
                    elif variant == "bad_stderr":
                        observed.stderr = None
                    elif variant == "none_result":
                        return None
                    elif variant == "bad_argv":
                        observed.argv = " ".join(argv)
                    elif variant == "nontext_argv":
                        observed.argv[-1] = None
                    elif variant == "bool_code":
                        observed.returncode = False
                    elif variant == "float_code":
                        observed.returncode = 0.0
                    elif variant == "bad_stdout":
                        observed.stdout = observed.stdout.encode()
                    elif variant == "malformed_flag":
                        observed.not_found = 0
                    elif variant == "timed_out":
                        observed.timed_out = True
                    elif variant == "truncated":
                        observed.truncated = True
                    elif variant == "not_found":
                        observed.not_found = True
                    return observed
                runtime = {"cuda": {"value": "12.6", "source": "invented",
                                    "status": "observed", "reason": None}}
                release = b"# R36 (release), REVISION: 5.2, BOARD: invented"
                with patch("egrit_preflight.device.safe.read_small_file", return_value=release), \
                        patch("egrit_preflight.device.platform.machine", return_value="invented-arch"):
                    record = inspect_device(runner, runtime_facts=runtime)
                expected = "6.2.3" if variant in ("list", "tuple") else None
                self.assertEqual(record["software"], {"jetpack": expected, "jetson_linux": "36.5.2"})
                self.assertEqual(record["runtimes"], {"cuda": "12.6"})
                self.assertEqual(record["runtime_sources"], {"cuda": {"source": "invented",
                                                                      "status": "observed", "reason": None}})
                self.assertEqual(record["status"], "declared")
                self.assertEqual(record["architecture"], "invented-arch")
                self.assertEqual(calls, [(("dpkg-query", "-W", "-f=${Status}\t${Version}", "nvidia-jetpack"), 5)])

    def test_oversized_release_receipt_is_not_a_declared_version(self):
        prefix = "# R36 (release), REVISION: 5.2, BOARD: generic"
        for release in (prefix + "x" * 1024, prefix + "\n" + "x" * 65536):
            with self.subTest(size=len(release)):
                record = self.read(release, "install ok installed\t6.2.3-b1")
                self.assertEqual(record["software"], {"jetson_linux": None, "jetpack": "6.2.3"})

    @unittest.skipUnless(hasattr(os, "mkfifo"), "FIFO fixture unavailable")
    def test_release_fifo_is_rejected_before_blocking_read(self):
        runner = FakeRunner([(("dpkg-query",), ok("install ok installed\t6.2.3-b1"))])
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "nv_tegra_release"
            os.mkfifo(path)
            # Prevent a regression from ever blocking this test on the FIFO.
            with patch.object(Path, "open", side_effect=AssertionError("blocking release read")):
                record = inspect_device(runner, path)
            self.assertEqual(record["software"], {"jetson_linux": None, "jetpack": "6.2.3"})

    def test_no_sources(self):
        for release in (None, "# R36 (release), REVISION: 5.invalid,"):
            record = self.read(release)
            with patch.object(cli, "inspect_device", return_value=record):
                out = io.StringIO()
                self.assertEqual(cli.main(["device", "--json", "--strict"], out=out), 3)
                self.assertEqual(json.loads(out.getvalue())["software"], {"jetson_linux": None, "jetpack": None})
