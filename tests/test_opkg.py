"""Runtime versions from an opkg status file where dpkg-query is absent (#268). Planted files only."""
import os
import tempfile
import unittest
from pathlib import Path

from egrit_preflight.device import package_version, runtime_version
from egrit_preflight.libversions import ABSENT
from egrit_preflight.opkg import BASIS, SOURCE, STATUS, opkg_version
from egrit_preflight.runner import CmdResult
from tests.fakes import FakeRunner, ok

MISSING = FakeRunner([((), CmdResult([], 127, not_found=True))])


def stanza(name, version, status="install ok installed"):
    return f"Package: {name}\nVersion: {version}\nDepends: libc6\nStatus: {status}\nArchitecture: armv8a\n"


META_TEGRA = "\n".join([stanza("busybox", "1.36.1-r0"), stanza("cuda-cudart", "13.2.86-1-r0"),
                        stanza("tensorrt", "11.4.1.31-1-r0", "install user installed"),
                        stanza("cudnn", "9.20.0.46-1-r0"), stanza("libnvvpi4", "4.1.6-r0")])


class OpkgTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name) / "root"
        self.root.mkdir()

    def plant(self, text):
        path = self.root / STATUS
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text if isinstance(text, bytes) else text.encode())

    def plant_library(self):
        lib = self.root / "usr/lib/libnvinfer.so.11.4.1"
        lib.parent.mkdir(parents=True, exist_ok=True)
        lib.write_bytes(b"\x7fELF stand-in")

    def assert_unknown(self, key="cuda", reason=""):
        """Unknown with a reason, and still unknown once the caller has had the chance to look elsewhere."""
        fact = opkg_version(key, self.root)
        self.assertIsNotNone(fact)
        self.assertEqual((fact["value"], fact["status"], fact["source"]), (None, "unknown", SOURCE))
        self.assertIn(reason, fact["reason"])
        self.assertEqual(runtime_version(MISSING, key, self.root), fact)

    def test_each_runtime_from_meta_tegra_names(self):
        self.plant(META_TEGRA)
        for key, value in (("cuda", "13.2.86"), ("tensorrt", "11.4.1.31"), ("cudnn", "9.20.0.46"), ("vpi", "4.1.6")):
            self.assertEqual(opkg_version(key, self.root),
                             {"value": value, "source": SOURCE, "status": "observed", "reason": None,
                              "basis": BASIS, "partial": False}, key)

    def test_debian_names_epoch_and_crlf(self):
        self.plant((stanza("libnvinfer10", "1:10.3.0.30-1+cuda12.5") + "\n"
                    + stanza("cuda-cudart-12-6", "12.6.68-1")).replace("\n", "\r\n"))
        self.assertEqual(opkg_version("tensorrt", self.root)["value"], "10.3.0.30")
        self.assertEqual(opkg_version("cuda", self.root)["value"], "12.6.68")

    def test_no_database_or_no_matching_package_gives_no_fact(self):
        self.assertIsNone(opkg_version("cuda", self.root))
        self.plant(stanza("busybox", "1.36.1-r0") + "\n" + stanza("cuda-cudart-dev", "13.2.86-1"))
        self.assertIsNone(opkg_version("cuda", self.root))

    def test_a_removed_package_is_silent_and_a_half_installed_one_is_unknown(self):
        for status in ("deinstall ok not-installed", "deinstall ok config-files"):
            with self.subTest(status=status):
                self.plant(stanza("cuda-cudart", "13.2.86-1", status))
                self.assertIsNone(opkg_version("cuda", self.root))
        for status in ("install ok unpacked", "install ok half-installed", "installed", "install ok installed extra", ""):
            with self.subTest(status=status):
                self.plant(stanza("cuda-cudart", "13.2.86-1", status))
                self.assert_unknown(reason="not recorded as fully installed")

    def test_unsupported_status_tokens_do_not_establish_installed_or_absent(self):
        self.plant_library()
        for status in ("invented ok installed", "install bogus installed",
                       "install ok unsupported-state", "install hold,hold installed",
                       "install ok,user installed", "install replace installed",
                       "install reinstreq installed", "invented bogus config-files"):
            with self.subTest(status=status):
                self.plant(stanza("tensorrt", "11.4.1.31-1", status))
                self.assert_unknown("tensorrt", "not recorded as fully installed")

    def test_malformed_unrelated_status_cannot_hide_in_a_silent_database(self):
        self.plant_library()
        self.plant(stanza("busybox", "1.36.1-r0", "invented bogus installed"))
        self.assert_unknown("tensorrt", "malformed")

    def test_recognised_status_vocabulary_preserves_version_and_silence(self):
        for status in ("install ok installed", "install user installed",
                       "unknown hold,noprune,prefer,obsolete,user installed"):
            with self.subTest(status=status):
                self.plant(stanza("cuda-cudart", "13.2.86-1", status))
                self.assertEqual(runtime_version(MISSING, "cuda", self.root)["value"], "13.2.86")
        for status in ("deinstall ok not-installed", "purge ok config-files"):
            with self.subTest(status=status):
                self.plant(stanza("cuda-cudart", "13.2.86-1", status))
                self.assertIsNone(opkg_version("cuda", self.root))
        for status in ("install ok half-configured", "install ok post-inst-failed",
                       "deinstall ok removal-failed"):
            with self.subTest(status=status):
                self.plant(stanza("cuda-cudart", "13.2.86-1", status))
                self.assert_unknown("cuda", "not recorded as fully installed")

    def test_several_versions_stay_unknown_despite_a_library_name(self):
        self.plant_library()
        self.plant(stanza("tensorrt", "11.4.1.31-1") + "\n" + stanza("libnvinfer10", "10.3.0.30-1"))
        self.assert_unknown("tensorrt", "several different versions")

    def test_a_package_listed_twice_is_unknown(self):
        self.plant_library()
        for second in (stanza("tensorrt", "11.4.1.31-1"), stanza("tensorrt", "10.3.0.30-1"),
                       stanza("tensorrt", "11.4.1.31-1", "deinstall ok not-installed")):
            with self.subTest(second=second):
                self.plant(stanza("tensorrt", "11.4.1.31-1") + "\n" + second)
                self.assert_unknown("tensorrt", "more than once")

    def test_package_name_and_version_must_agree(self):
        for key, name, version in (("cuda", "cuda-cudart-12-6", "13.2.86-1"), ("cuda", "cuda-cudart-12-6", "12.60.1-1"),
                                   ("tensorrt", "libnvinfer10", "11.4.1.31-1"), ("cudnn", "libcudnn9", "8.9.7.29-1"),
                                   ("vpi", "libnvvpi4", "3.2.4")):
            with self.subTest(name=name, version=version):
                self.plant(stanza(name, version))
                self.assert_unknown(key, "disagree")

    def test_a_short_version_is_partial(self):
        for key, name, version, partial in (
                ("cuda", "cuda-cudart", "12.6-r0", True), ("tensorrt", "tensorrt", "12.6-r0", True),
                ("cudnn", "cudnn", "12.6-r0", True), ("vpi", "libnvvpi12", "12.6-r0", True),
                ("tensorrt", "tensorrt", "11.4.1-r0", True), ("cuda", "cuda-cudart", "12.6.68-r0", False)):
            with self.subTest(name=name, version=version):
                self.plant(stanza(name, version))
                self.assertIs(opkg_version(key, self.root)["partial"], partial)

    def test_a_prerelease_is_not_the_release(self):
        for version in ("13.2.86~rc1-r0", "13.2.86-rc1-r0", "13.2.86-rc-r0", "13.2.86+rc1-r0", "13.2.86-0rc1-r0",
                        "13.2.86-1beta2", "13.2.86+prerelease-r0", "13.2.86+nightly-r0"):
            with self.subTest(version=version):
                self.plant(stanza("cuda-cudart", version))
                self.assert_unknown(reason="unrecognised version")

    def test_contradictory_dpkg_receipts_never_switch_source(self):
        self.plant(META_TEGRA)
        for result in (CmdResult([], 0, not_found=True), CmdResult([], 127, "row", not_found=True),
                       CmdResult([], 127, not_found=True, timed_out=True),
                       CmdResult([], 127, not_found=True, truncated=True), CmdResult([], 126, not_found=True),
                       CmdResult([], 127, not_found=1), CmdResult([], 127)):
            with self.subTest(result=result):
                fact = runtime_version(lambda argv, timeout: result, "cuda", self.root)
                self.assertIsNone(fact["value"])
                self.assertEqual(fact["source"], "dpkg-query cuda-cudart-*")
                self.assertNotIn(ABSENT, fact["reason"])

    def test_denied_and_dangling_databases_are_unknown_not_absent(self):
        from unittest.mock import patch
        self.plant(META_TEGRA)
        with patch("egrit_preflight.opkg.safe.read_inside", side_effect=PermissionError):
            self.assert_unknown(reason="denied")
        (self.root / STATUS).unlink()
        os.symlink("nowhere", self.root / STATUS)
        self.assert_unknown(reason="leads nowhere")
        (self.root / STATUS).unlink()
        (self.root / STATUS).parent.rmdir()
        os.symlink("nowhere", (self.root / STATUS).parent)
        self.assert_unknown(reason="leads nowhere")

    def test_a_git_revision_is_build_metadata(self):
        self.plant(stanza("cuda-cudart", "13.2.86+git0+1a2b3c4d5e-r0"))
        self.assertEqual(opkg_version("cuda", self.root)["value"], "13.2.86")

    def test_a_database_cut_off_inside_a_line_is_unknown(self):
        self.plant(stanza("busybox", "1.36.1-r0") + "\nPackage: cuda-cud")
        self.assert_unknown(reason="cut off")

    def test_other_text_may_be_utf_8(self):
        self.plant(stanza("cuda-cudart", "13.2.86-1") + "Conffiles:\n /etc/caf\u00e9.conf 0123\n")
        self.assertEqual(opkg_version("cuda", self.root)["value"], "13.2.86")

    def test_one_inventory_reads_the_database_once(self):
        from unittest.mock import patch
        from egrit_preflight import opkg
        from egrit_preflight.inventory import collect_inventory
        for text in (META_TEGRA, "malformed\n"):
            self.plant(text)
            with patch.object(opkg, "_read", wraps=opkg._read) as read:
                collect_inventory(MISSING, self.root)
            self.assertEqual(read.call_count, 1)

    def test_an_empty_database_is_silent(self):
        self.plant(b"")
        self.assertIsNone(opkg_version("cuda", self.root))

    def test_a_malformed_entry_anywhere_makes_the_database_unusable(self):
        good = stanza("cuda-cudart", "13.2.86-1")
        for bad in ("no field here\n", " continuation first\n", "Version: 1.0\nStatus: install ok installed\n",
                    "Package: two words\n", "Package: a\nVersion: 1.0\n 2.0\n", "Package: a\nPackage: b\n", "Package: a\n", "Package: a\nVersion: 1.0\n",
                    "Package: a\nStatus: install ok installed\n"):
            with self.subTest(bad=bad):
                self.plant(good + "\n" + bad)
                self.assert_unknown()


    def test_empty_version_in_unrelated_nonremoved_entry_is_malformed(self):
        self.plant_library()
        good = stanza("cuda-cudart", "13.2.86-1")
        for version in ("", " ", "\t", " \t"):
            for state in ("installed", "unpacked", "half-configured", "half-installed",
                          "post-inst-failed", "removal-failed"):
                bad = stanza("busybox", version, f"install ok {state}")
                for text in (bad + "\n" + good, good + "\n" + bad):
                    with self.subTest(version=version, state=state, text=text):
                        self.plant(text)
                        self.assert_unknown(reason="malformed")
        self.plant(stanza("busybox", ""))
        self.assert_unknown("tensorrt", "malformed")

    def test_empty_unrelated_removed_version_is_silent_and_runtime_reason_is_preserved(self):
        good = stanza("cuda-cudart", "13.2.86-1")
        for state in ("not-installed", "config-files"):
            for version in ("", " ", "1.36.1-r0", None):
                other = stanza("busybox", version or "", f"deinstall ok {state}")
                if version is None:
                    other = other.replace("Version: \n", "")
                for text in (other + "\n" + good, good + "\n" + other):
                    with self.subTest(version=version, state=state, text=text):
                        self.plant(text)
                        self.assertEqual(runtime_version(MISSING, "cuda", self.root)["value"], "13.2.86")
        self.plant(stanza("cuda-cudart", ""))
        self.assert_unknown(reason="unrecognised version")

    def test_malformed_databases_are_unknown(self):
        good = stanza("cuda-cudart", "13.2.86-1")
        for text in (good.replace("Version: 13.2.86-1", "Version: thirteen"),
                     good.replace("Version: 13.2.86-1", "Version: 13"),
                     good + "Version: 12.6.68-1\n",
                     good.replace("Status:", "status: install ok installed\nStatus:"),
                     good.encode() + b"\xff", good.replace("Depends", "Dep\x1bends"),
                     good.replace("\n", "\r")):
            with self.subTest(text=text[:40]):
                self.plant(text)
                self.assert_unknown()

    def test_link_out_of_an_alternate_root_is_not_read(self):
        outside = self.root.parent / "host-status"
        outside.write_text(stanza("cuda-cudart", "13.2.86-1"))
        (self.root / STATUS).parent.mkdir(parents=True)
        os.symlink(outside, self.root / STATUS)
        self.assert_unknown(reason="could not be read")

    def test_non_regular_file_is_not_read(self):
        (self.root / STATUS).mkdir(parents=True)
        self.assert_unknown(reason="could not be read")

    def test_used_only_where_dpkg_query_is_absent_and_before_library_names(self):
        self.plant(META_TEGRA)
        lib = self.root / "usr/lib/libnvinfer.so.11.4.1"
        lib.parent.mkdir(parents=True)
        lib.write_bytes(b"\x7fELF stand-in")
        fact = runtime_version(MISSING, "tensorrt", self.root)
        self.assertEqual((fact["value"], fact["basis"]), ("11.4.1.31", BASIS))
        present = FakeRunner([(("dpkg-query",), ok("install ok installed\t10.3.0.30-1+cuda12.5\n"))])
        fact = runtime_version(present, "tensorrt", self.root)
        self.assertEqual(fact["value"], "10.3.0.30")
        self.assertNotIn("basis", fact)

    def test_silent_database_falls_through_to_library_names(self):
        self.plant(stanza("busybox", "1.36.1-r0"))
        lib = self.root / "usr/lib/libnvinfer.so.11.4.1"
        lib.parent.mkdir(parents=True)
        lib.write_bytes(b"\x7fELF stand-in")
        fact = runtime_version(MISSING, "tensorrt", self.root)
        self.assertEqual((fact["value"], fact["basis"]), ("11.4.1", "library-file-name"))

    def test_inventory_text_and_stack_layer_name_the_opkg_record(self):
        import io
        from unittest.mock import patch
        from egrit_preflight import cli
        from egrit_preflight.inventory import collect_inventory
        self.plant(META_TEGRA)
        record, out = collect_inventory(MISSING, self.root), io.StringIO()
        layer = record["software_stack"]["layers"]["cuda"]
        self.assertEqual((layer["value"], layer["evidence"], layer["basis"]), ("13.2.86", "declared", BASIS))
        with patch.object(cli, "collect_inventory", return_value=record):
            cli.main(["device", "--inventory"], out=out)
        self.assertIn("cuda: 13.2.86\n    from opkg status file /var/lib/opkg/status, not a dpkg record\n",
                      out.getvalue())

    def test_package_version_alone_never_reads_opkg(self):
        self.plant(META_TEGRA)
        self.assertIsNone(package_version(MISSING, "libnvinfer[0-9]*")["value"])


if __name__ == "__main__":
    unittest.main()
