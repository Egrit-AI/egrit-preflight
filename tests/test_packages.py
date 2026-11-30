"""CUDA and TensorRT versions read from an image's package database, kept apart from what its environment declares.

Every archive here is built in the test from made-up bytes (tests/fakes.py): no vendor image, layer or package database
is downloaded or copied. A mocked Docker is never hardware verification.
"""

import io
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path

from egrit_preflight import contract
from egrit_preflight.image import inspect_image
from egrit_preflight.packages import parse_status, read_archive, runtime_versions, upstream
from egrit_preflight.runner import stream
from tests.fakes import (DIGEST, FakeRunner, bad, dpkg_status, image_archive, image_inspect, layer, ok, save_rule,
                         _tar)

REF = f"registry.example/l4t-jetpack:r36.4.0@{DIGEST}"
STATUS = "var/lib/dpkg/status"
JETPACK_LIKE = dpkg_status(("base-files", "13ubuntu10"), ("cuda-cudart-12-6", "12.6.68-1"),
                           ("libnvinfer10", "10.3.0.30-1+cuda12.5"), ("libnvinfer-dev", "10.3.0.30-1+cuda12.5"),
                           ("tensorrt", "10.3.0.30-1+cuda12.5"), ("cuda-runtime-12-6", "12.6.11-1"))


def by_id(r, cid):
    return next(c for c in r["checks"] if c["id"] == cid)


def target(cuda="12.6", tensorrt="10.3"):
    p = Path(tempfile.mkdtemp()) / "t.json"
    p.write_text(json.dumps({"name": "orin", "status": "declared", "architecture": "aarch64",
                             "software": {"jetpack": "6.2", "jetson_linux": "36.4.3"},
                             "runtimes": {"cuda": cuda, "tensorrt": tensorrt}}))
    return str(p)


def local(archive, env=None):
    """A local arm64 image whose `docker image save` stream is `archive` (None: save fails)."""
    rules = [(("docker", "image", "inspect"), ok(image_inspect("arm64", env)))]
    rules.append(save_rule(archive) if archive is not None else (("docker", "image", "save"), bad("no such image")))
    return FakeRunner(rules)


def run(archive, env=None, tgt=None):
    return inspect_image(REF, tgt or target(), runner=local(archive, env))


def db_of(archive):
    return read_archive(io.BytesIO(archive), time.monotonic() + 60)


class ObservedInImage(unittest.TestCase):
    def test_versions_are_read_from_packages_when_no_variable_is_set(self):
        # Prevents the reported bug: an image built on NVIDIA's JetPack base installs CUDA and TensorRT but sets no
        # CUDA_VERSION or TENSORRT_VERSION, and the report said "unknown" although the image holds the answer.
        for fmt in ("docker", "oci"):
            with self.subTest(fmt=fmt):
                r = run(image_archive([layer({}), layer({STATUS: JETPACK_LIKE}, compress=fmt == "oci")], fmt=fmt))
                for cid, value, package in (("runtime.cuda", "12.6.68", "cuda-cudart-12-6"),
                                            ("runtime.tensorrt", "10.3.0.30", "libnvinfer10")):
                    c = by_id(r, cid)
                    self.assertEqual(c["outcome"], "REQUIRES_HARDWARE")
                    self.assertEqual(c["evidence"], "declared")  # the target side is declared; rule 5 holds
                    self.assertEqual(c["detail"]["image_source"], "observed_in_image")
                    self.assertIsNone(c["detail"]["declared"])
                    self.assertEqual(c["detail"]["observed_in_image"]["value"], value)
                    self.assertEqual([p["name"] for p in c["detail"]["observed_in_image"]["packages"]], [package])
                    self.assertEqual(c["detail"]["observed_in_image"]["database"], ["/var/lib/dpkg/status"])
                    self.assertIn("observed in the image's package database", c["summary"])

    def test_observed_major_mismatch_with_the_target_fails(self):
        # Prevents an observed version that contradicts the target from being softened to UNKNOWN.
        c = by_id(run(image_archive([layer({STATUS: JETPACK_LIKE})]), tgt=target(cuda="11.4")), "runtime.cuda")
        self.assertEqual(c["outcome"], "FAIL")
        self.assertIn("in its package database", c["summary"])

    def test_declared_only_keeps_the_existing_result(self):
        # Prevents a regression for images that set the variables and have no package database (or a failed export).
        for archive in (image_archive([layer({})]), None):
            with self.subTest(archive=archive is not None):
                r = run(archive, env=["CUDA_VERSION=12.6.1", "TENSORRT_VERSION=10.3.0"])
                c = by_id(r, "runtime.cuda")
                self.assertEqual(c["outcome"], "REQUIRES_HARDWARE")
                self.assertEqual(c["summary"], "Declared CUDA versions agree at major version; whether the device "
                                               "libraries satisfy the image needs a physical Jetson.")
                self.assertEqual(c["detail"]["image_source"], "declared")
                self.assertEqual(c["detail"]["declared"], {"variable": "CUDA_VERSION", "value": "12.6.1"})
                self.assertIn("observed_in_image", c["detail"]["not_established"])

    def test_both_sources_agreeing_are_both_shown(self):
        # Prevents one source silently replacing the other: both appear, with their agreement stated.
        r = run(image_archive([layer({STATUS: JETPACK_LIKE})]), env=["CUDA_VERSION=12.6.3", "TENSORRT_VERSION=10.3.0"])
        for cid in ("runtime.cuda", "runtime.tensorrt"):
            c = by_id(r, cid)
            self.assertEqual(c["outcome"], "REQUIRES_HARDWARE")
            self.assertEqual((c["detail"]["image_source"], c["detail"]["agree"]), ("both", True))
            self.assertIn("matching its declared", c["summary"])

    def test_both_sources_disagreeing_is_a_conflict_not_a_pass(self):
        # Prevents a disagreement between the environment and the installed package from being resolved silently
        # (in either direction) into a comparison with the target.
        r = run(image_archive([layer({STATUS: JETPACK_LIKE})]), env=["CUDA_VERSION=11.4.19", "TENSORRT_VERSION=8.5.2"])
        for cid in ("runtime.cuda", "runtime.tensorrt"):
            c = by_id(r, cid)
            self.assertEqual(c["outcome"], "UNKNOWN")
            self.assertEqual((c["detail"]["image_source"], c["detail"]["agree"]), ("both", False))
            self.assertIn("disagreement is not resolved", c["summary"])
        # Without a target the conflict is still shown.
        c = by_id(inspect_image(REF, None, runner=local(image_archive([layer({STATUS: JETPACK_LIKE})]),
                                                        ["CUDA_VERSION=11.4.19"])), "runtime.cuda")
        self.assertEqual((c["outcome"], c["detail"]["agree"]), ("UNKNOWN", False))

    def test_a_whiteout_in_a_later_layer_deletes_the_database(self):
        # Prevents reading a package database that a later layer removed: the container would not see it.
        for hide in ({"whiteouts": [STATUS]}, {"whiteouts": ["var/lib/dpkg"]}, {"opaque": ["var/lib/dpkg"]},
                     {"whiteouts": ["var"]}):
            with self.subTest(hide=hide):
                archive = image_archive([layer({STATUS: JETPACK_LIKE}), layer({}, **hide)])
                text, paths, reason = db_of(archive)
                self.assertIsNone(text)
                self.assertIn("no Debian package database", reason)
                c = by_id(run(archive), "runtime.cuda")
                self.assertEqual((c["outcome"], c["detail"]["image_source"]), ("UNKNOWN", "unknown"))

    def test_layer_order_and_whiteouts_apply_bottom_up(self):
        # Prevents reading layers in archive order or applying a whiteout to its own layer or to the layers above it.
        old = dpkg_status(("cuda-cudart-11-4", "11.4.298-1"))
        new = dpkg_status(("cuda-cudart-12-6", "12.6.68-1"))
        cases = (([layer({STATUS: old}), layer({STATUS: new})], "12.6.68"),
                 ([layer({STATUS: new}), layer({STATUS: old})], "11.4.298"),
                 ([layer({STATUS: old}), layer({STATUS: new}, whiteouts=[STATUS])], "12.6.68"),
                 ([layer({STATUS: old}), layer({}, whiteouts=[STATUS]), layer({STATUS: new})], "12.6.68"))
        for layers, want in cases:
            with self.subTest(want=want):
                text, paths, _ = db_of(image_archive(layers))
                self.assertEqual(runtime_versions(text, paths)["cuda"]["value"], want)

    def test_status_d_files_are_read_and_their_whiteouts_honoured(self):
        # Prevents missing a database kept as one file per package (distroless style), or a deleted one.
        d = "var/lib/dpkg/status.d/"
        text, paths, _ = db_of(image_archive([layer({d + "cudart": dpkg_status(("cuda-cudart-12-6", "12.6.68-1")),
                                                     d + "nvinfer": dpkg_status(("libnvinfer10", "10.3.0.30-1"))})]))
        self.assertEqual(paths, ["/var/lib/dpkg/status.d/cudart", "/var/lib/dpkg/status.d/nvinfer"])
        self.assertEqual(runtime_versions(text, paths)["tensorrt"]["value"], "10.3.0.30")
        text, paths, _ = db_of(image_archive([layer({d + "cudart": dpkg_status(("cuda-cudart-12-6", "12.6.68-1"))}),
                                              layer({}, whiteouts=[d + "cudart"])]))
        self.assertIsNone(text)

    def test_no_package_database_is_unknown_with_a_reason(self):
        # Prevents an image without dpkg (Alpine, scratch) reading as "no CUDA installed": it is not established.
        c = by_id(run(image_archive([layer({})])), "runtime.cuda")
        self.assertEqual(c["outcome"], "UNKNOWN")
        self.assertEqual(c["summary"], "Image declares no CUDA version.")
        self.assertIn("no Debian package database", c["detail"]["not_established"]["observed_in_image"])

    def test_unrecognised_package_names_are_unknown_not_a_guess(self):
        # Prevents guessing a version from metapackages, development packages or look-alike names.
        db = dpkg_status(("tensorrt", "10.3.0.30-1+cuda12.5"), ("cuda-runtime-12-6", "12.6.11-1"),
                         ("libnvinfer-dev", "10.3.0.30-1"), ("cuda-cudart-dev-12-6", "12.6.68-1"),
                         ("libnvinfer10-extra", "10.3.0.30-1"), ("my-cuda-cudart-12-6", "12.6.68-1"))
        r = run(image_archive([layer({STATUS: db})]))
        for cid in ("runtime.cuda", "runtime.tensorrt"):
            c = by_id(r, cid)
            self.assertEqual((c["outcome"], c["detail"]["image_source"]), ("UNKNOWN", "unknown"))
            self.assertIsNone(c["detail"]["observed_in_image"])
            self.assertIn("no installed", c["detail"]["not_established"]["observed_in_image"])

    def test_removed_inconsistent_or_ambiguous_packages_give_no_version(self):
        # Prevents counting a removed package, a name/version mismatch, or picking one of two installed runtimes.
        for db, why in ((dpkg_status(("cuda-cudart-12-6", "12.6.68-1", "deinstall ok config-files")), "no installed"),
                        (dpkg_status(("cuda-cudart-12-6", "11.4.1-1")), "does not match"),
                        (dpkg_status(("cuda-cudart-12-6", "12.6.68-1"), ("cuda-cudart-11-4", "11.4.298-1")),
                         "several installed packages")):
            with self.subTest(why=why):
                text, paths, _ = db_of(image_archive([layer({STATUS: db})]))
                entry = runtime_versions(text, paths)["cuda"]
                self.assertIsNone(entry["value"])
                self.assertIn(why, entry["reason"])

    def test_registry_only_image_never_downloads_layers(self):
        # Prevents a registry inspection from fetching layers: the package database is then not established.
        runner = FakeRunner([(("docker", "image", "inspect"), bad("No such image")),
                             (("docker", "buildx", "imagetools"), bad("unreachable"))])
        inspect_image(REF, target(), runner=runner)
        self.assertFalse(any(c[:3] == ["docker", "image", "save"] for c in runner.calls))

    def test_unreadable_archives_are_unknown_not_a_crash(self):
        # Prevents a hostile or odd export from crashing the tool or reading as an empty database.
        zstd = _tar([("manifest.json", json.dumps([{"Layers": ["0/layer.tar"]}]).encode()),
                     ("0/layer.tar", b"\x28\xb5\x2f\xfd" + b"\0" * 2000)])
        missing = _tar([("manifest.json", json.dumps([{"Layers": ["0/layer.tar"]}]).encode())])
        link = image_archive([layer({STATUS: "->/etc/shadow"})])
        for archive, why in ((b"not a tar", "not a readable tar"), (zstd, "zstd"), (missing, "missing"),
                             (_tar([("x", b"y")]), "names no single image"), (link, "not a regular file")):
            with self.subTest(why=why):
                text, _, reason = db_of(archive)
                self.assertIsNone(text)
                self.assertIn(why, reason)
                self.assertEqual(by_id(run(archive), "runtime.cuda")["outcome"], "UNKNOWN")

    def test_a_shared_layer_stored_as_a_symbolic_link_is_followed(self):
        # Prevents missing a layer that Docker's archive format stores once and links to (../<id>/layer.tar).
        db = layer({STATUS: dpkg_status(("cuda-cudart-12-6", "12.6.68-1"))})
        archive = _tar([("0/layer.tar", db), ("1/layer.tar", "->../0/layer.tar"),
                        ("manifest.json", json.dumps([{"Layers": ["1/layer.tar"]}]).encode())])
        text, paths, _ = db_of(archive)
        self.assertEqual(runtime_versions(text, paths)["cuda"]["value"], "12.6.68")

    def test_paths_that_climb_out_of_the_layer_are_ignored(self):
        # Prevents ../ or absolute member names from being mistaken for the image's own database.
        evil = _tar([("../var/lib/dpkg/status", JETPACK_LIKE)])
        text, _, reason = db_of(image_archive([evil]))
        self.assertIsNone(text)
        self.assertIn("no Debian package database", reason)

    def test_reports_with_observed_values_stay_valid_under_the_unchanged_contract(self):
        # Prevents the new detail from breaking schema version 1 or the reference reader a consumer pins.
        from egrit_preflight import report as reportmod
        from tests.fakes import docker_ok
        for env in ([], ["CUDA_VERSION=12.6.1"], ["CUDA_VERSION=11.4.1"]):
            runner = local(image_archive([layer({STATUS: JETPACK_LIKE})]), env)
            runner.rules += docker_ok()
            from egrit_preflight.doctor import run_doctor
            rep = reportmod.build_report(run_doctor(runner=runner), image=inspect_image(REF, target(), runner=runner))
            self.assertEqual(contract.check_report(json.loads(reportmod.dumps(rep))), [])


class Parsing(unittest.TestCase):
    def test_status_parser_keeps_only_safe_installed_entries(self):
        # Prevents control characters or odd values from an image reaching a report.
        db = dpkg_status(("ok-pkg", "1.2-3"), ("bad\x1bname", "1.0"), ("odd", "1.0 \x07"), ("held", "2.0", "hold ok installed"))
        self.assertEqual(parse_status(db.decode()), [("ok-pkg", "1.2-3"), ("held", "2.0")])
        self.assertEqual(upstream("1:12.6.68-1"), "12.6.68")
        self.assertEqual(upstream("10.3.0.30-1+cuda12.5"), "10.3.0.30")


class Stream(unittest.TestCase):
    def test_stream_hands_stdout_to_the_consumer_and_bounds_time(self):
        # Prevents a large export being captured in memory, or a stalled export hanging the tool.
        r, got = stream([sys.executable, "-c", "import sys; sys.stdout.buffer.write(b'x' * 5000000)"],
                        lambda f: len(f.read()), 30)
        self.assertEqual((r.returncode, got, r.stdout), (0, 5000000, ""))
        t = time.monotonic()
        r, got = stream([sys.executable, "-c", "import time; time.sleep(30)"], lambda f: f.read(), 1)
        self.assertTrue(r.timed_out)
        self.assertLess(time.monotonic() - t, 15)
        r, got = stream(["/no/such/command-xyz"], lambda f: 1, 5)
        self.assertEqual((r.returncode, got), (127, None))


if __name__ == "__main__":
    unittest.main()
