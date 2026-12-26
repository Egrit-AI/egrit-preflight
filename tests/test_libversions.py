"""Runtime versions without dpkg-query (#265), from planted files. No library, Yocto image or board is used."""

import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from egrit_preflight import cli, engine, libversions
from egrit_preflight.device import RUNTIME_PACKAGES, inspect_device, package_version, runtime_version
from egrit_preflight.inventory import collect_inventory
from egrit_preflight.libversions import ABSENT, library_version
from egrit_preflight.runner import CmdResult
from tests.fakes import FakeRunner, bad, ok

MISSING = FakeRunner([((), CmdResult([], 127, not_found=True))])
CUDA = "usr/local/cuda-13.2"
RELEASE = "# R39 (release), REVISION: 2.1, GCID: 1, BOARD: generic, EABI: aarch64\n"


class Planted(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name) / "root"
        self.root.mkdir()

    def plant(self, path, data=b"\x7fELF stand-in"):
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data if isinstance(data, bytes) else data.encode())
        return target

    def link(self, path, to):
        (self.root / path).parent.mkdir(parents=True, exist_ok=True)
        os.symlink(to, self.root / path)

    def yocto(self):
        """The layout meta-tegra's recipes install: versioned names with short links, and no CUDA version file."""
        self.plant(f"{CUDA}/lib/libcudart.so.13.2.86")
        self.link(f"{CUDA}/lib/libcudart.so.13", "libcudart.so.13.2.86")
        self.plant("usr/lib/libnvinfer.so.11.4.1")
        self.link("usr/lib/libnvinfer.so", "libnvinfer.so.11.4.1")
        self.plant("usr/lib/libcudnn.so.9.20.0")
        self.link("usr/lib/libcudnn.so.9", "libcudnn.so.9.20.0")
        self.plant("opt/nvidia/vpi4/lib/aarch64-linux-gnu/libnvvpi.so.4.1.6")
        self.link("opt/nvidia/vpi4/lib64", "lib/aarch64-linux-gnu")


class LibraryVersionTests(Planted):
    def unknown(self, key, words):
        fact = library_version(key, self.root)
        self.assertEqual((fact["value"], fact["status"]), (None, "unknown"), fact)
        self.assertIn(words, fact["reason"])
        self.assertIn(ABSENT, fact["reason"])
        self.assertNotIn("basis", fact)

    def test_a_folder_that_cannot_be_looked_at_is_not_missing(self):
        real = os.stat

        def denied(path, *args, **kwargs):
            if str(path).endswith("/usr/lib"):
                raise PermissionError(path)
            return real(path, *args, **kwargs)
        with patch("egrit_preflight.libversions.os.stat", side_effect=denied):
            fact = library_version("cuda", self.root)
        self.assertIsNone(fact["value"])
        self.assertIn("could not be read", fact["reason"])

    def test_yocto_layout_is_read_from_file_names_with_partial_versions_marked(self):
        self.yocto()
        for key, value, partial in (("cuda", "13.2.86", False), ("tensorrt", "11.4.1", True),
                                    ("cudnn", "9.20.0", True), ("vpi", "4.1.6", False)):
            with self.subTest(key=key):
                fact = library_version(key, self.root)
                self.assertEqual((fact["value"], fact["partial"], fact["basis"]), (value, partial, "library-file-name"))
                self.assertTrue(fact["source"].endswith(value))
                self.assertNotIn(str(self.root), fact["source"])

    def test_cuda_vendor_arm_layout_uses_the_existing_filename_provenance(self):
        for folder in ("lib", "lib64", "targets/aarch64-linux/lib", "targets/sbsa-linux/lib"):
            with self.subTest(folder=folder):
                rel = f"usr/local/cuda-9.8/{folder}/libcudart.so.9.8.765"
                path = self.plant(rel)
                fact = runtime_version(MISSING, "cuda", self.root)
                self.assertEqual((fact.get("value"), fact.get("status"), fact.get("basis"), fact.get("partial")),
                                 ("9.8.765", "observed", "library-file-name", False))
                self.assertEqual(fact["source"], f"library file name /{rel}")
                path.unlink()

    def test_cuda_vendor_arm_layout_conflicts_remain_unknown(self):
        self.plant("usr/local/cuda-9.8/targets/sbsa-linux/lib/libcudart.so.9.8.765")
        self.plant("usr/local/cuda-9.8/lib/libcudart.so.9.8.764")
        self.unknown("cuda", "several different versions")

    def test_cuda_vendor_arm_discovery_does_not_search_other_folders(self):
        for folder in ("targets/other-linux/lib", "targets/sbsa-linux/lib64", "targets/sbsa-linux/lib/extra"):
            with self.subTest(folder=folder):
                self.plant(f"usr/local/cuda-9.8/{folder}/libcudart.so.9.8.765")
                self.unknown("cuda", "does not show that the software is absent")

    def test_cuda_version_files_are_used_without_a_library(self):
        for name, text, value in (
                ("version.txt", "CUDA Version 12.6.68\n", "12.6.68"),
                ("version.json", json.dumps({"cuda": {"version": "12.6.11"}}), "12.6.11"),
                ("version.json", json.dumps({"cuda": {"version": "12.6.11"}, "cuda_cudart": {"version": "12.6.68"}}),
                 "12.6.68")):
            with self.subTest(name=name, value=value):
                path = self.plant(f"usr/local/cuda/{name}", text)
                fact = library_version("cuda", self.root)
                self.assertEqual((fact["value"], fact["basis"]), (value, "cuda-version-file"))
                self.assertEqual(fact["source"], f"CUDA version file /usr/local/cuda/{name}")
                path.unlink()

    def test_cuda_json_with_repeated_keys_is_not_a_version_receipt(self):
        for data in (
            '{"cuda":{"version":"11.8"},"cuda":{"version":"12.6"}}',
            '{"cuda_cudart":{"version":"11.8"},"cuda_cudart":{"version":"12.6"}}',
            '{"cuda":{"version":"11.8","version":"12.6"}}',
            '{"cuda_cudart":{"version":"12.6","version":"12.6"}}',
            '{"cuda":{"version":"12.6"},"other":{"version":"1.0","version":"2.0"}}',
        ):
            with self.subTest(data=data):
                path = self.plant("usr/local/cuda/version.json", data)
                self.unknown("cuda", "could not be read as one")
                path.unlink()

    def test_malformed_cuda_json_does_not_promote_a_text_receipt(self):
        self.plant("usr/local/cuda/version.json",
                   '{"cuda":{"version":"11.8","version":"12.6"}}')
        self.plant("usr/local/cuda/version.txt", "CUDA Version 12.6")
        self.unknown("cuda", "could not be read as one")

    def test_unusable_cuda_version_files_are_unknown(self):
        for name, data in (("version.txt", "CUDA Version twelve"), ("version.txt", "CUDA Version 12.6.68\nextra"),
                           ("version.txt", b"\xff\xfe"), ("version.txt", "CUDA Version 12.6.68" + " " * 5000),
                           ("version.json", "{"), ("version.json", "[]"), ("version.json", "{}"),
                           ("version.json", "[" * 60000), ("version.json", '{"cuda": {"version": 12.6}}'),
                           ("version.json", '{"cuda": "12.6"}'), ("version.json", '{"cuda": {"version": "12.6; x"}}'),
                           ("version.json", json.dumps({"cuda": {"version": "12.6.68"}}) + " " * 70000)):
            with self.subTest(name=name, data=data[:30]):
                path = self.plant(f"usr/local/cuda/{name}", data)
                self.unknown("cuda", "could not be read as one")
                path.unlink()

    def test_a_version_file_that_is_not_a_regular_file_does_not_block(self):
        (self.root / "usr/local/cuda").mkdir(parents=True)
        os.mkfifo(self.root / "usr/local/cuda/version.txt")
        self.unknown("cuda", "could not be read as one")

    def test_disagreement_is_unknown(self):
        self.plant(f"{CUDA}/lib/libcudart.so.13.2.86")
        self.plant(f"{CUDA}/version.txt", "CUDA Version 12.6.68")
        self.unknown("cuda", "disagree")
        (self.root / CUDA / "version.txt").write_text("CUDA Version 13.2.2")  # toolkit release, same major.minor
        self.assertEqual(library_version("cuda", self.root)["value"], "13.2.86")

    def test_two_version_files_with_different_patch_versions_are_unknown(self):
        self.plant("usr/local/cuda/version.txt", "CUDA Version 12.6.11")
        self.plant("usr/local/cuda/version.json", json.dumps({"cuda": {"version": "12.6.68"}}))
        self.unknown("cuda", "disagree")

    def test_several_versions_are_unknown(self):
        self.plant("usr/lib/libcudnn.so.9.3.0")
        self.plant("usr/lib/aarch64-linux-gnu/libcudnn.so.8.9.4")
        self.unknown("cudnn", "several different versions")
        self.plant("usr/local/cuda-12.6/lib/libcudart.so.12.6.68")
        self.plant("usr/local/cuda-13.2/lib/libcudart.so.13.2.86")
        self.unknown("cuda", "several different versions")

    def test_one_install_seen_through_links_counts_once(self):
        self.plant(f"{CUDA}/lib/libcudart.so.13.2.86")
        self.plant(f"{CUDA}/version.txt", "CUDA Version 13.2.2")
        self.link("usr/local/cuda", "cuda-13.2")
        self.link(f"{CUDA}/lib64", "lib")
        self.assertEqual(library_version("cuda", self.root)["value"], "13.2.86")

    def test_a_major_version_alone_is_not_a_version(self):
        self.plant("usr/lib/libcudnn.so.9")
        self.unknown("cudnn", "only a major version")

    def test_only_the_named_library_as_a_regular_elf_file_counts(self):
        for name, data in (("libcudnn.so.9.3.0", b""), ("libcudnn.so.9.3.0", b"text"), ("libcudnn.so.9.3.0.bak", None),
                           ("libcudnn_ops.so.9.3.0", None), ("xlibcudnn.so.9.3.0", None), ("libcudnn.so.9.3.x", None),
                           ("libcudnn.so.9.3.0\n", None), ("libcudnn.so.9.\u0663.0", None)):
            with self.subTest(name=name, data=data):
                path = self.plant(f"usr/lib/{name}", b"\x7fELF" if data is None else data)
                self.unknown("cudnn", "does not show that the software is absent")
                path.unlink()
        self.link("usr/lib/libcudnn.so.9.3.0", "nowhere")
        self.unknown("cudnn", "does not show that the software is absent")

    def test_nothing_found_is_never_called_not_installed(self):
        for key in libversions.LIBRARIES:
            with self.subTest(key=key):
                self.unknown(key, "does not show that the software is absent")

    def test_links_out_of_an_alternate_root_are_not_followed(self):
        outside = self.root.parent / "outside"
        (outside / "lib").mkdir(parents=True)
        (outside / "lib/libcudart.so.12.6.68").write_bytes(b"\x7fELF")
        (outside / "version.txt").write_text("CUDA Version 12.6.68")
        self.link("usr/local/cuda", outside)
        self.unknown("cuda", "does not show that the software is absent")
        self.plant("usr/local/cuda-12.6/keep", "")
        self.link("usr/local/cuda-12.6/version.txt", outside / "version.txt")
        self.unknown("cuda", "could not be read as one")

    def test_an_unreadable_or_oversized_folder_is_unknown_even_beside_a_version(self):
        self.plant("usr/lib/libcudnn.so.9.3.0")
        with patch.object(libversions.os, "scandir", side_effect=PermissionError):
            self.unknown("cudnn", "could not be read")
        with patch.object(libversions, "MAX_ENTRIES", 0):
            self.unknown("cudnn", "too many entries")

    def test_no_command_is_run_and_no_library_is_loaded(self):
        self.yocto()
        with patch.object(subprocess, "Popen", side_effect=AssertionError), \
                patch("ctypes.CDLL", side_effect=AssertionError):
            for key in libversions.LIBRARIES:
                self.assertEqual(library_version(key, self.root)["status"], "observed")


class FallbackTests(Planted):
    """Where the second source is, and is not, consulted."""

    def test_the_package_database_still_decides_wherever_dpkg_query_exists(self):
        self.yocto()
        for result in (bad(), ok(""), ok("malformed"), CmdResult([], 124, timed_out=True),
                       ok("install ok installed\t1.2.3")):
            with self.subTest(result=result):
                runner = FakeRunner([((), result)])
                for key, pattern in RUNTIME_PACKAGES.items():
                    self.assertEqual(runtime_version(runner, key, self.root), package_version(runner, pattern))

    def test_a_missing_dpkg_query_is_named_apart_from_a_failed_one(self):
        self.assertEqual(package_version(MISSING, "x")["reason"], ABSENT)
        self.assertIn("failed, timed out", package_version(FakeRunner([]), "x")["reason"])

    def test_inventory_and_stack_carry_the_basis_and_never_a_jetpack_version(self):
        self.yocto()
        self.plant("etc/nv_tegra_release", RELEASE)
        record = collect_inventory(MISSING, self.root)
        self.assertEqual(record["runtimes"], {"cuda": "13.2.86", "tensorrt": "11.4.1"})
        self.assertEqual(record["software"], {"jetpack": None, "jetson_linux": "39.2.1"})
        self.assertTrue(record["runtime_sources"]["tensorrt"]["partial"])
        facts, layers = record["inventory"]["facts"], record["software_stack"]["layers"]
        self.assertEqual((facts["cudnn"]["value"], facts["vpi"]["value"]), ("9.20.0", "4.1.6"))
        for name in ("cuda", "tensorrt"):
            self.assertEqual((layers[name]["evidence"], layers[name]["basis"]), ("declared", "library-file-name"))
        self.assertTrue(layers["tensorrt"]["partial"])
        self.assertNotIn("partial", layers["cuda"])

    def test_plain_inventory_text_names_the_source_and_marks_a_partial_version(self):
        self.yocto()
        record, out = collect_inventory(MISSING, self.root), io.StringIO()
        with patch.object(cli, "collect_inventory", return_value=record):
            cli.main(["device", "--inventory"], out=out)
        self.assertIn("cudnn: 9.20.0\n    from library file name /usr/lib/libcudnn.so.9.20.0, not a package record; "
                      "partial version\n", out.getvalue())
        self.assertIn("libcudart.so.13.2.86, not a package record\n", out.getvalue())

    def test_device_record_uses_the_live_root(self):
        path = self.plant("etc/nv_tegra_release", RELEASE)
        with patch("egrit_preflight.device.library_version", return_value=library_version("vpi", self.root)) as read:
            self.assertEqual(inspect_device(MISSING, path)["runtimes"], {"cuda": None, "tensorrt": None})
        self.assertEqual({call.args[1] for call in read.call_args_list}, {Path("/")})

    def test_an_engine_build_record_does_not_take_a_partial_version(self):
        self.yocto()
        built = engine.record(self.plant("model.engine"), MISSING, self.root)
        self.assertIsNone(built["tensorrt"])
        self.assertEqual(built["facts"]["tensorrt"]["reason"], ABSENT)


if __name__ == "__main__":
    unittest.main()
