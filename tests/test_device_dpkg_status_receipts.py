"""Runtime package rows are synthetic, never dpkg or Jetson observations."""

import tempfile
from pathlib import Path
import unittest

from egrit_preflight.device import inspect_device
from egrit_preflight.runner import CmdResult


def result(stdout):
    return CmdResult([], 0, stdout)


def device(cuda, tensorrt="install ok installed\t10.3.0.30-1+cuda12.5\n"):
    outputs = {"nvidia-jetpack": "hold ok installed\t1:6.2.3-b1",
               "cuda-cudart-*": cuda, "libnvinfer[0-9]*": tensorrt}

    def run(args, timeout):
        if args[0] != "dpkg-query" or timeout != 5:
            raise AssertionError("unexpected command")
        captured = outputs[args[-1]]
        return captured if isinstance(captured, CmdResult) else result(captured)

    with tempfile.TemporaryDirectory() as directory:
        release = Path(directory) / "nv_tegra_release"
        release.write_text("# R36 (release), REVISION: 5.2, BOARD: generic\n")
        return inspect_device(run, release_file=release)


class DeviceDpkgStatusReceipts(unittest.TestCase):
    def test_runtime_versions_require_a_complete_typed_command_receipt(self):
        valid = "install ok installed\t12.6.68-1\n"
        invalid = [CmdResult([], code, valid) for code in (False, 0.0, None, 1)]
        for field in ("not_found", "timed_out", "truncated"):
            invalid.extend(CmdResult([], 0, valid, **{field: value}) for value in (True, 0, None))
        for captured in invalid:
            with self.subTest(captured=captured):
                record = device(captured)
                self.assertIsNone(record["runtimes"]["cuda"])
                self.assertEqual(record["runtime_sources"]["cuda"]["status"], "unknown")
                self.assertEqual(record["runtimes"]["tensorrt"], "10.3.0.30")
                self.assertEqual(record["software"]["jetpack"], "6.2.3")
        record = device(CmdResult([], 0, valid))
        self.assertEqual(record["runtimes"]["cuda"], "12.6.68")
        self.assertEqual(record["runtime_sources"]["cuda"]["status"], "observed")
        self.assertEqual(record["status"], "declared")

    def test_unrecognised_selection_is_not_a_single_confirmed_version(self):
        for status in ("fictional", "INSTALL", "install?", "inst\u0430ll"):
            for mixed in (False, True):
                row = f"{status} ok installed\t12.6.68-1\n"
                if mixed:
                    row = "install ok installed\t12.6.68-1\n" + row
                with self.subTest(status=status, mixed=mixed):
                    record = device(row)
                    self.assertIsNone(record["runtimes"]["cuda"])
                    self.assertEqual(record["runtime_sources"]["cuda"]["status"], "unknown")
                    self.assertEqual(record["runtimes"]["tensorrt"], "10.3.0.30")
                    self.assertEqual(record["software"]["jetpack"], "6.2.3")

    def test_non_debian_version_characters_do_not_establish_runtime_versions(self):
        for version in ("\uff11\uff12.6.68-1", "\u0662:12.6.68-1", "12.6.68-1+\u03b2", "12.6.68-1_x", "12.6.68-1+bad:tag", "12.6.68+no:epoch",
                        "1:12.6.68-1:bad", "12.6.68-9-"):
            with self.subTest(version=version):
                record = device(f"hold ok installed\t{version}\n")
                self.assertIsNone(record["runtimes"]["cuda"])
                self.assertEqual(record["runtime_sources"]["cuda"]["status"], "unknown")

    def test_documented_selections_and_ordinary_ascii_versions_are_preserved(self):
        for selection in ("unknown", "install", "hold", "deinstall", "purge"):
            with self.subTest(selection=selection):
                record = device(f"deinstall ok config-files\t99.0-1\n{selection} ok installed\t1:12.6.68-1+cuda12.5\n")
                self.assertEqual(record["runtimes"]["cuda"], "12.6.68")
                self.assertEqual(record["runtime_sources"]["cuda"]["status"], "observed")
                self.assertEqual(record["status"], "declared")

    def test_explicit_epoch_allows_upstream_colon_but_not_revision_colon(self):
        for version in ("1:12.6.68+with:epoch", "1:12.6.68+with:epoch-1~exp2",
                        "12.6.68+upstream-x-1~exp2"):
            with self.subTest(version=version):
                record = device(f"install ok installed\t{version}\n")
                self.assertEqual(record["runtimes"]["cuda"], "12.6.68")


    def test_malformed_noninstalled_rows_do_not_establish_a_single_version(self):
        valid = "install ok installed\t12.6.68-1\n"
        malformed = ("noise\n", "install ok installe\t99.0-1\n",
                     "deinstall ok config-files\n", "invalid ok config-files\t99.0-1\n",
                     "deinstall ok config-files\t99.0-1\textra\n",
                     "install badflag installed\t99.0-1\n", "\n")
        for row in malformed:
            for output in (valid + row, row + valid):
                with self.subTest(output=output):
                    record = device(output)
                    self.assertIsNone(record["runtimes"]["cuda"])
                    self.assertEqual(record["runtime_sources"]["cuda"]["status"], "unknown")
                    self.assertEqual(record["runtime_sources"]["cuda"]["reason"],
                                     "package query returned an unrecognised status row")
                    self.assertEqual(record["runtimes"]["tensorrt"], "10.3.0.30")
                    self.assertEqual(record["software"]["jetpack"], "6.2.3")

    def test_documented_noninstalled_rows_and_error_flags_keep_existing_behavior(self):
        for selection in ("unknown", "install", "hold", "deinstall", "purge"):
            for flag in ("ok", "reinstreq"):
                for state in ("not-installed", "config-files", "half-installed", "unpacked",
                              "half-configured", "triggers-awaited", "triggers-pending", "installed"):
                    if flag == "ok" and state == "installed":
                        continue
                    for ending in ("\n", "\r\n"):
                        with self.subTest(selection=selection, flag=flag, state=state, ending=ending):
                            version = "" if state == "not-installed" else "99.0-1"
                            other = f"{selection} {flag} {state}\t{version}{ending}"
                            valid = f"install ok installed\t12.6.68-1{ending}"
                            record = device(other + valid)
                            self.assertEqual(record["runtimes"]["cuda"], "12.6.68")
                            self.assertEqual(record["runtime_sources"]["cuda"]["status"], "observed")

    def test_only_lf_and_crlf_can_delimit_runtime_package_rows(self):
        valid = "install ok installed\t12.6.68-1"
        for separator in ("\r", "\x0b", "\x0c", "\x1c", "\x1d", "\x1e",
                          "\x85", "\u2028", "\u2029", "\0", "\x7f"):
            for output in (valid + separator, valid + separator + valid):
                with self.subTest(output=output):
                    record = device(output)
                    self.assertIsNone(record["runtimes"]["cuda"])
                    self.assertEqual(record["runtime_sources"]["cuda"]["status"], "unknown")
                    self.assertEqual(record["runtimes"]["tensorrt"], "10.3.0.30")
        for separator in ("\n", "\r\n"):
            with self.subTest(separator=separator):
                record = device(separator.join((valid, valid, "")))
                self.assertEqual(record["runtimes"]["cuda"], "12.6.68")
