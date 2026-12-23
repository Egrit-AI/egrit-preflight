"""Runtime versions from an opkg status file where dpkg-query is absent (#268). Planted files only."""
import os
import tempfile
import unittest
from pathlib import Path

from egrit_preflight.device import package_version, runtime_version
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

    def test_only_installed_packages_count(self):
        for status in ("install ok unpacked", "deinstall ok not-installed", "install ok half-installed",
                       "installed", "install ok installed extra", ""):
            with self.subTest(status=status):
                self.plant(stanza("cuda-cudart", "13.2.86-1", status))
                self.assertIsNone(opkg_version("cuda", self.root))

    def test_several_versions_stay_unknown(self):
        self.plant(stanza("tensorrt", "11.4.1.31-1") + "\n" + stanza("libnvinfer10", "10.3.0.30-1"))
        self.assertIsNone(opkg_version("tensorrt", self.root))

    def test_malformed_databases_give_no_fact(self):
        good = stanza("cuda-cudart", "13.2.86-1")
        for text in (good.replace("Version: 13.2.86-1", "Version: thirteen"),
                     good.replace("Version: 13.2.86-1", "Version: 13"),
                     good + "Version: 12.6.68-1\n",
                     good.replace("Status:", "status: install ok installed\nStatus:"),
                     good.encode() + b"\xff", good.replace("Depends", "Dep\x1bends"),
                     good.replace("\n", "\r"), b""):
            with self.subTest(text=text[:40]):
                self.plant(text)
                self.assertIsNone(opkg_version("cuda", self.root))

    def test_link_out_of_an_alternate_root_is_not_read(self):
        outside = self.root.parent / "host-status"
        outside.write_text(stanza("cuda-cudart", "13.2.86-1"))
        (self.root / STATUS).parent.mkdir(parents=True)
        os.symlink(outside, self.root / STATUS)
        self.assertIsNone(opkg_version("cuda", self.root))

    def test_non_regular_file_is_not_read(self):
        (self.root / STATUS).mkdir(parents=True)
        self.assertIsNone(opkg_version("cuda", self.root))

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
