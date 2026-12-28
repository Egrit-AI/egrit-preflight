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
from unittest.mock import patch

from egrit_preflight import contract
from egrit_preflight.cli import main
from egrit_preflight.image import inspect_image
from egrit_preflight.packages import parse_status, read_archive, runtime_versions, upstream
from egrit_preflight.runner import stream
from egrit_preflight import packages as packages_module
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
    def test_republished_tag_keeps_digest_and_cuda_evidence_together(self):
        tag = REF.split("@")[0]
        for suffix, minor, agrees in (("a", "2", False), ("b", "6", True)):
            digest = "sha256:" + suffix * 64
            version = "12." + minor
            status = dpkg_status(("cuda-cudart-12-" + minor, version + "-1"))
            runner = local(image_archive([layer({STATUS: status})]), env=["CUDA_VERSION=12.6"])
            reference = tag + "@" + digest
            output = io.StringIO()
            self.assertEqual(main(["image", "--image", reference, "--target", target(), "--json"],
                                  out=output, runner=runner), 0)
            report, problems = contract.load_report(output.getvalue())
            self.assertEqual(problems, [])
            self.assertEqual(report["image"]["digest"], digest)
            self.assertEqual(report["image"]["reference"], reference)
            self.assertFalse(report["hardware_verified"])
            self.assertIn(["docker", "image", "save", reference], runner.calls)
            check = by_id(report, "runtime.cuda")
            self.assertEqual(check["detail"]["observed_in_image"]["value"], version)
            self.assertEqual(check["detail"]["declared"]["value"], "12.6")
            self.assertEqual(check["detail"]["agree"], agrees)
            self.assertEqual(check["outcome"], "REQUIRES_HARDWARE" if agrees else "UNKNOWN")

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


class DuplicateStatusFields(unittest.TestCase):
    def test_conflicting_required_fields_do_not_promote_runtime_receipts(self):
        good = ("Package: cuda-cudart-12-6\n"
                "Status: install ok installed\n"
                "Architecture: arm64\n"
                "Version: 12.6.68-1\n")
        contradictory = (
            "Package: unrelated\n",
            "Status: deinstall ok config-files\n",
            "Architecture: amd64\n",
            "Version: 12.6.99-1\n",
            "sTaTuS: deinstall ok config-files\n",
            "Version: 12.6.68-1\n",
        )
        for duplicate in contradictory:
            with self.subTest(duplicate=duplicate):
                text = good + duplicate
                self.assertEqual(parse_status(text), [])
                entry = runtime_versions(text, ["/var/lib/dpkg/status"])["cuda"]
                self.assertIsNone(entry["value"])
                self.assertEqual(entry["reason_code"], "database_unreadable")
                self.assertTrue(entry["reason"])
        self.assertEqual(parse_status(good), [("cuda-cudart-12-6", "12.6.68-1")])
        self.assertEqual(runtime_versions(good, ["/var/lib/dpkg/status"])["cuda"]["value"], "12.6.68")

    def test_repeated_package_identity_in_separate_stanzas_is_ambiguous(self):
        installed = dpkg_status(("cuda-cudart-12-6", "12.6.68-1"))
        removed = dpkg_status(("cuda-cudart-12-6", "12.6.99-1", "deinstall ok config-files"))
        changed = dpkg_status(("cuda-cudart-12-6", "12.6.99-1"))
        incomplete = installed.replace(b"Version: 12.6.68-1\n", b"")
        folded = removed.replace(b"Package:", b"pAcKaGe:").replace(b"Architecture:", b"aRcHiTeCtUrE:")
        for first, second in ((installed, removed), (removed, installed), (installed, installed),
                              (installed, changed), (installed, incomplete), (installed, folded),
                              (folded, installed)):
            for architecture in ("arm64", "amd64"):
                with self.subTest(first=first, second=second, arch=architecture):
                    text = (first + b"\n" + second).decode().replace(
                        "Architecture: arm64", "Architecture: " + architecture).replace(
                        "aRcHiTeCtUrE: arm64", "aRcHiTeCtUrE: " + architecture)
                    self.assertEqual(parse_status(text, architecture), [])
                    versions = runtime_versions(text, ["/var/lib/dpkg/status"], architecture)
                    for entry in versions.values():
                        self.assertIsNone(entry["value"])
                        self.assertEqual(entry["reason_code"], "database_unreadable")
        # Noncanonical headers alone still do not promote an installed observation.
        folded_installed = installed.replace(b"Package:", b"pAcKaGe:").replace(
            b"Architecture:", b"aRcHiTeCtUrE:")
        self.assertEqual(parse_status(folded_installed.decode()), [])
        # Same package name but a different architecture is not a duplicate identity.
        foreign = removed.replace(b"Architecture: arm64", b"Architecture: amd64")
        text = (installed + b"\n" + foreign).decode()
        self.assertEqual(parse_status(text), [("cuda-cudart-12-6", "12.6.68-1")])
        self.assertEqual(runtime_versions(text, ["/var/lib/dpkg/status"])["cuda"]["value"], "12.6.68")

    def test_independent_stanzas_and_continuation_are_not_duplicate_fields(self):
        text = ("Package: cuda-cudart-12-6\nStatus: install ok installed\nArchitecture: arm64\n"
                "Version: 12.6.68-1\nDescription: CUDA\n Status: text continuation\n\n"
                "Package: libnvinfer10\nStatus: install ok installed\nArchitecture: arm64\n"
                "Version: 10.3.0.30-1\n")
        versions = runtime_versions(text, ["/var/lib/dpkg/status"])
        self.assertEqual(versions["cuda"]["value"], "12.6.68")
        self.assertEqual(versions["tensorrt"]["value"], "10.3.0.30")


class ArchiveEvidenceBoundaries(unittest.TestCase):
    def assert_unknown(self, archive, reason=None):
        c = by_id(run(archive), "runtime.cuda")
        self.assertEqual((c["outcome"], c["detail"]["image_source"]), ("UNKNOWN", "unknown"))
        self.assertIsNone(c["detail"]["observed_in_image"])
        if reason:
            self.assertIn(reason, c["detail"]["not_established"]["observed_in_image"])

    def test_repeated_identity_across_status_files_refuses_observation(self):
        installed = dpkg_status(("cuda-cudart-12-6", "12.6.68-1"))
        removed = dpkg_status(("cuda-cudart-12-6", "12.6.99-1", "deinstall ok config-files"))
        for fmt in ("docker", "oci"):
            with self.subTest(fmt=fmt):
                self.assert_unknown(image_archive([layer({STATUS: installed,
                                                           "var/lib/dpkg/status.d/duplicate": removed})],
                                                  fmt=fmt), "repeats a package")

    def _manifest_fixtures(self):
        import hashlib
        empty, installed = layer({}), layer({STATUS: JETPACK_LIKE})

        def digest(data):
            return "sha256:" + hashlib.sha256(data).hexdigest()

        def blob(data):
            return ("blobs/sha256/" + digest(data).split(":")[1], data)

        old, new = digest(empty), digest(installed)
        ordinary = json.dumps({"layers": [{"digest": new}]}).encode()
        old_manifest = json.dumps({"layers": [{"digest": old}]}).encode()
        descriptor = lambda data, arch="arm64": {"digest": digest(data), "platform": {
            "os": "linux", "architecture": arch}}
        index = lambda *descriptors: json.dumps({"manifests": descriptors}).encode()
        docker = b'[{"Layers":["installed/layer.tar"]}]'
        entries = [("empty/layer.tar", empty), ("installed/layer.tar", installed),
                   blob(empty), blob(installed), blob(ordinary), blob(old_manifest)]

        def export(archive_index=None, manifest=docker, *documents):
            items = list(entries)
            if manifest is not None:
                items.append(("manifest.json", manifest))
            if archive_index is not None:
                items.append(("index.json", archive_index))
            items.extend(blob(doc) for doc in documents)
            return _tar(items)

        selected = [
            ("docker-conflict", export(None, b'[{"Layers":["empty/layer.tar"],"Layers":["installed/layer.tar"]}]')),
            ("docker-escaped", export(None, br'[{"Layers":["empty/layer.tar"],"Laye\u0072s":["installed/layer.tar"]}]')),
            ("docker-identical", export(None, b'[{"Layers":["installed/layer.tar"],"Layers":["installed/layer.tar"]}]')),
            ("docker-nested", export(None, br'[{"Layers":["installed/layer.tar"],"meta":{"x":1,"\u0078":1}}]')),
        ]
        manifests = (
            ("oci-layers", ('{"layers":[{"digest":"%s"}],"layers":[{"digest":"%s"}]}' % (old, new)).encode()),
            ("oci-digest", ('{"layers":[{"digest":"%s","digest":"%s"}]}' % (old, new)).encode()),
            ("oci-identical", ('{"layers":[{"digest":"%s","digest":"%s"}]}' % (new, new)).encode()),
            ("oci-escaped", (r'{"layers":[{"digest":"%s","dige\u0073t":"%s"}]}' % (old, new)).encode()),
        )
        for label, doc in manifests:
            selected.append((label, export(index(descriptor(doc)), docker, doc)))
        repeated_index = ('{"manifests":[{"digest":"%s"}],"manifests":[{"digest":"%s"}]}'
                          % (digest(old_manifest), digest(ordinary))).encode()
        selected.append(("oci-top-index", export(repeated_index)))
        selected.append(("oci-nested-index", export(index(descriptor(repeated_index)), docker, repeated_index)))
        descriptor_duplicate = ('{"manifests":[{"digest":"%s","digest":"%s"}]}'
                                % (digest(old_manifest), digest(ordinary))).encode()
        selected.append(("oci-top-descriptor", export(descriptor_duplicate)))
        selected.append(("oci-nested-descriptor",
                         export(index(descriptor(descriptor_duplicate)), docker, descriptor_duplicate)))
        unrelated = manifests[1][1]
        controls = [
            ("plain-docker", export()),
            ("absent-selected-index", export(b'{"manifests":[]}')),
            ("ordinary-unparseable-index", export(b'{"manifests":')),
            ("unrelated-duplicate-blob", export(None, docker, unrelated)),
            ("plain-oci", export(index(descriptor(ordinary)), None)),
            ("unselected-docker-manifest", export(index(descriptor(ordinary)),
                                                  b'[{"Layers":[],"Layers":["installed/layer.tar"]}]')),
            ("unselected-foreign-oci-manifest",
             export(index(descriptor(ordinary), descriptor(unrelated, "amd64")), None, unrelated)),
        ]
        return selected, controls

    def test_selected_archive_manifests_refuse_repeated_json_members(self):
        selected, _ = self._manifest_fixtures()
        for label, archive in selected:
            with self.subTest(label=label):
                text, paths, reason = db_of(archive)
                self.assertIsNone(text)
                self.assertEqual(paths, [])
                self.assertEqual(reason.code, "manifest_unusable")
                self.assertIn("repeated JSON object members", reason)
                with patch("egrit_preflight.host.jetson_release_readable", return_value=False):
                    self.assert_unknown(archive, "repeated JSON object members")

    def test_archive_manifest_selection_preserves_unrelated_and_absent_metadata(self):
        _, controls = self._manifest_fixtures()
        for label, archive in controls:
            with self.subTest(label=label):
                text, paths, reason = db_of(archive)
                self.assertIsNone(reason)
                self.assertEqual(runtime_versions(text, paths)["cuda"]["value"], "12.6.68")
                self.assertEqual(runtime_versions(text, paths)["tensorrt"]["value"], "10.3.0.30")
                with patch("egrit_preflight.host.jetson_release_readable", return_value=False):
                    report = run(archive)
                self.assertEqual(by_id(report, "runtime.cuda")["detail"]["image_source"], "observed_in_image")

    def _outer_path_fixtures(self):
        import hashlib
        empty, installed = layer({}), layer({STATUS: JETPACK_LIKE})

        def digest(data):
            return "sha256:" + hashlib.sha256(data).hexdigest()

        def blob(data):
            return ("blobs/sha256/" + digest(data).split(":")[1], data)

        def manifest(data):
            return json.dumps({"layers": [{"digest": digest(data)}]}).encode()

        def descriptor(data, arch="arm64"):
            return {"digest": digest(data), "platform": {"os": "linux", "architecture": arch}}

        def index(*descriptors):
            return json.dumps({"manifests": descriptors}).encode()

        old, good = manifest(empty), manifest(installed)
        old_index, good_index = index(descriptor(old)), index(descriptor(good))
        docker = b'[{"Layers":["chosen/layer.tar"]}]'
        old_docker = b'[{"Layers":["empty/layer.tar"]}]'
        docker_base = [("chosen/layer.tar", installed), ("empty/layer.tar", empty)]
        oci_base = [blob(empty), blob(installed), blob(old), blob(good)]
        meta = "manifest_unusable"
        lyr = "layer_unavailable"
        selected = [
            ("docker-manifest", docker_base + [("manifest.json", old_docker), ("manifest.json", docker)], meta),
            ("docker-equal-manifest", docker_base + [("manifest.json", docker), ("manifest.json", docker)], meta),
            ("docker-normalized-manifest", docker_base + [("./manifest.json", old_docker), ("manifest.json", docker)], meta),
            ("docker-layer", [("chosen/layer.tar", empty), ("chosen/layer.tar", installed),
                              ("manifest.json", docker)], lyr),
            ("docker-equal-layer", [("chosen/layer.tar", installed), ("chosen/layer.tar", installed),
                                    ("manifest.json", docker)], lyr),
            ("docker-normalized-layer", [("./chosen/layer.tar", empty), ("chosen/layer.tar", installed),
                                         ("manifest.json", docker)], lyr),
            ("docker-regular-link", [("chosen/layer.tar", empty), ("chosen/layer.tar", "->../target/layer.tar"),
                                     ("target/layer.tar", installed), ("manifest.json", docker)], lyr),
            ("docker-link-target", [("chosen/layer.tar", "->../target/layer.tar"),
                                    ("target/layer.tar", empty), ("target/layer.tar", installed),
                                    ("manifest.json", docker)], lyr),
            ("docker-link-intermediate", [("chosen/layer.tar", "->../middle/layer.tar"),
                                          ("middle/layer.tar", empty), ("./middle/layer.tar", "->../target/layer.tar"),
                                          ("target/layer.tar", installed), ("manifest.json", docker)], lyr),
            ("docker-layer-directory", [("chosen/layer.tar", None), ("chosen/layer.tar", installed),
                                         ("manifest.json", docker)], lyr),
            ("oci-index", oci_base + docker_base + [("index.json", old_index), ("index.json", good_index),
                                                    ("manifest.json", docker)], meta),
            ("oci-index-before-fallback", docker_base + [("index.json", b'{"manifests":[]}'),
                                                         ("./index.json", b'{"manifests":[]}'),
                                                         ("manifest.json", docker)], meta),
            ("oci-manifest", oci_base + [("blobs/sha256/" + digest(good).split(":")[1], good),
                                         ("index.json", good_index)], meta),
            ("oci-layer", oci_base + [("blobs/sha256/" + digest(installed).split(":")[1], installed),
                                      ("index.json", good_index)], lyr),
        ]
        nested = index(descriptor(good))
        selected.append(("oci-nested-index", oci_base + docker_base + [blob(nested), blob(nested),
                                                                       ("index.json", index(descriptor(nested))),
                                                                       ("manifest.json", docker)], meta))
        # Eight resolvable link hops, with the duplicate only at the final path.
        chain = [("chosen/layer.tar", "->../hop0/layer.tar")]
        chain += [(f"hop{i}/layer.tar", f"->../hop{i + 1}/layer.tar") for i in range(6)]
        chain += [("hop6/layer.tar", "->../target/layer.tar")]
        selected.append(("docker-final-link-target", chain + [("target/layer.tar", empty),
                                                                ("target/layer.tar", installed),
                                                                ("manifest.json", docker)], lyr))

        controls = [
            ("docker-unique", docker_base + [("manifest.json", docker)]),
            ("docker-unrelated", docker_base + [("unrelated.json", b"{}"), ("unrelated.json", b'{"x":1}'),
                                                ("manifest.json", docker)]),
            ("docker-single-link", [("chosen/layer.tar", "->../target/layer.tar"),
                                    ("target/layer.tar", installed), ("manifest.json", docker)]),
            ("docker-repeated-reference", [("chosen/layer.tar", installed),
                                           ("manifest.json", b'[{"Layers":["chosen/layer.tar","chosen/layer.tar"]}]')]),
            ("docker-inner-overlay", [("chosen/layer.tar", _tar([(STATUS, b""), (STATUS, JETPACK_LIKE)])),
                                     ("manifest.json", docker)]),
            ("oci-unique", oci_base + [("index.json", good_index)]),
            ("oci-unselected-foreign", oci_base + [blob(old), ("index.json", index(descriptor(good),
                                                                                   descriptor(old, "amd64")))]),
            ("oci-unselected-docker", oci_base + docker_base + [("index.json", good_index),
                                                                ("manifest.json", old_docker), ("manifest.json", docker)]),
        ]
        repeated_reference = json.dumps({"layers": [{"digest": digest(installed)},
                                                    {"digest": digest(installed)}]}).encode()
        controls.append(("oci-repeated-reference", oci_base + [blob(repeated_reference),
                                                               ("index.json", index(descriptor(repeated_reference)))]))
        return selected, controls

    def test_selected_outer_archive_paths_refuse_duplicate_normalized_names(self):
        selected, _ = self._outer_path_fixtures()
        for label, entries, code in selected:
            with self.subTest(label=label):
                archive = _tar(entries)
                text, paths, reason = db_of(archive)
                self.assertIsNone(text)
                self.assertEqual(paths, [])
                self.assertEqual(reason.code, code)
                self.assertIn("repeats a selected", reason)
                with patch("egrit_preflight.host.jetson_release_readable", return_value=False):
                    self.assert_unknown(archive, "repeats a selected")

    def test_outer_archive_unselected_duplicates_and_repeated_references_are_unchanged(self):
        _, controls = self._outer_path_fixtures()
        for label, entries in controls:
            with self.subTest(label=label):
                archive = _tar(entries)
                text, paths, reason = db_of(archive)
                self.assertIsNone(reason)
                self.assertEqual(runtime_versions(text, paths)["cuda"]["value"], "12.6.68")
                self.assertEqual(runtime_versions(text, paths)["tensorrt"]["value"], "10.3.0.30")
                with patch("egrit_preflight.host.jetson_release_readable", return_value=False):
                    report = run(archive)
                self.assertEqual(by_id(report, "runtime.cuda")["detail"]["image_source"], "observed_in_image")

    def test_root_and_parent_opaque_markers_remove_lower_databases(self):
        # A root opaque marker hides every lower root child, including var. The upper layer's own files survive.
        for fmt in ("docker", "oci"):
            for directory in ("", "var/", "var/lib/", "var/lib/dpkg/"):
                with self.subTest(fmt=fmt, directory=directory):
                    self.assert_unknown(image_archive([
                        layer({STATUS: JETPACK_LIKE}), _tar([(directory + ".wh..wh..opq", b"")])], fmt=fmt),
                        "no Debian package database")
        upper = {"var/lib/dpkg/status.d/runtime": dpkg_status(("cuda-cudart-11-4", "11.4.298-1"))}
        archive = image_archive([layer({STATUS: JETPACK_LIKE}),
                                 _tar([(".wh..wh..opq", b""), *upper.items()])])
        c = by_id(run(archive, tgt=target(cuda="11.4")), "runtime.cuda")
        self.assertEqual(c["detail"]["observed_in_image"]["value"], "11.4.298")

    def test_literal_backslashes_and_absolute_paths_are_not_database_paths(self):
        # POSIX image paths do not turn a literal backslash into a directory separator.
        for path in (r"var\lib\dpkg\status", "/var/lib/dpkg/status"):
            with self.subTest(path=path):
                self.assert_unknown(image_archive([_tar([(path, JETPACK_LIKE)])]), "no Debian package database")
        # Nor may a misleading whiteout name hide a real database.
        archive = image_archive([layer({STATUS: JETPACK_LIKE}), _tar([(r"var\lib\dpkg\.wh.status", b"")])])
        self.assertEqual(by_id(run(archive), "runtime.cuda")["detail"]["image_source"], "observed_in_image")

    def test_package_architecture_must_match_the_inspected_image(self):
        for arch in ("amd64", "all", None):
            with self.subTest(arch=arch):
                field = b"" if arch is None else ("Architecture: " + arch + "\n").encode()
                db = JETPACK_LIKE.replace(b"Architecture: arm64\n", field)
                self.assert_unknown(image_archive([layer({STATUS: db})]), "no installed")
        # A foreign-architecture package does not contradict a separately installed arm64 package.
        foreign = dpkg_status(("cuda-cudart-11-4", "11.4.298-1")).replace(b"Architecture: arm64", b"Architecture: amd64")
        c = by_id(run(image_archive([layer({STATUS: JETPACK_LIKE + b"\n" + foreign})])), "runtime.cuda")
        self.assertEqual(c["detail"]["observed_in_image"]["value"], "12.6.68")

    def test_archive_platform_selection_uses_the_inspected_image(self):
        # Image architecture failure remains separate, but an amd64 image must not borrow an arm64 child's files.
        db = JETPACK_LIKE.replace(b"Architecture: arm64", b"Architecture: amd64")
        archive = image_archive([layer({STATUS: db})], fmt="oci", arch="amd64")
        runner = local(archive)
        runner.rules[0] = (("docker", "image", "inspect"), ok(image_inspect("amd64")))
        r = inspect_image(REF, target(), runner=runner)
        self.assertEqual(by_id(r, "image.architecture")["outcome"], "FAIL")
        self.assertEqual(by_id(r, "runtime.cuda")["detail"]["observed_in_image"]["value"], "12.6.68")

    def test_unknown_image_architecture_does_not_adopt_package_architecture(self):
        runner = local(image_archive([layer({STATUS: JETPACK_LIKE})]))
        runner.rules[0] = (("docker", "image", "inspect"), ok(image_inspect("unrecognised")))
        c = by_id(inspect_image(REF, target(), runner=runner), "runtime.cuda")
        self.assertEqual((c["outcome"], c["detail"]["image_source"]), ("UNKNOWN", "unknown"))
        self.assertFalse(any(call[:3] == ["docker", "image", "save"] for call in runner.calls))

    def test_malformed_oci_index_types_are_unknown_without_an_exception(self):
        for value in (1, True, "not a descriptor list", {"digest": "x"}, [None], [1]):
            with self.subTest(value=value):
                self.assert_unknown(_tar([("index.json", json.dumps({"manifests": value}).encode())]),
                                    "no single image")

    def test_ambiguous_oci_platforms_are_not_selected_by_archive_order(self):
        import hashlib
        db = layer({STATUS: JETPACK_LIKE})
        digest = lambda b: "sha256:" + hashlib.sha256(b).hexdigest()
        manifest = json.dumps({"layers": [{"digest": digest(db)}]}).encode()
        descriptor = {"digest": digest(manifest), "platform": {"os": "linux", "architecture": "arm64"}}
        archive = _tar([("blobs/sha256/" + digest(db)[7:], db),
                        ("blobs/sha256/" + digest(manifest)[7:], manifest),
                        ("index.json", json.dumps({"manifests": [descriptor, descriptor]}).encode())])
        self.assert_unknown(archive, "no single image")

    def _platform_fallback_fixtures(self):
        import hashlib
        empty, installed = layer({}), layer({STATUS: JETPACK_LIKE})

        def digest(data):
            return "sha256:" + hashlib.sha256(data).hexdigest()

        def blob(data):
            return ("blobs/sha256/" + digest(data).split(":")[1], data)

        def manifest(data):
            return json.dumps({"layers": [{"digest": digest(data)}]}).encode()

        def descriptor(data, arch="arm64", os_name="linux"):
            return {"digest": digest(data), "platform": {"os": os_name, "architecture": arch}}

        def index(*descriptors):
            return json.dumps({"manifests": descriptors}).encode()

        old, good = manifest(empty), manifest(installed)
        base = [blob(empty), blob(installed), blob(old), blob(good)]
        docker = [("chosen/layer.tar", installed), ("manifest.json", b'[{"Layers":["chosen/layer.tar"]}]')]
        conflict = [
            ("multiple-distinct", index(descriptor(old), descriptor(good)), []),
            ("multiple-distinct-reversed", index(descriptor(good), descriptor(old)), []),
            ("multiple-identical", index(descriptor(good), descriptor(good)), []),
            ("foreign-only", index(descriptor(old, "amd64")), []),
            ("wrong-os", index(descriptor(old, "arm64", "windows")), []),
            ("foreign-and-wrong-os", index(descriptor(old, "amd64"), descriptor(good, "arm64", "windows")), []),
        ]
        for label, doc, _ in tuple(conflict):
            # The selected top-level descriptor may lead to another explicit index.
            conflict.append(("nested-" + label, index(descriptor(doc)), [blob(doc)]))

        def archive(index_bytes=None, extra=(), fallback=True):
            entries = list(base)
            if index_bytes is not None:
                entries.append(("index.json", index_bytes))
            entries.extend(extra)
            if fallback:
                entries.extend(docker)
            return _tar(entries)

        refused = [(label, archive(doc, extra, fallback), fallback)
                   for label, doc, extra in conflict for fallback in (False, True)]
        single_nested = index(descriptor(good))
        attestation = dict(descriptor(old, "unknown", "unknown"),
                           annotations={"vnd.docker.reference.type": "attestation-manifest"})
        controls = [
            ("docker-only", archive()),
            ("empty-index", archive(index())),
            ("malformed-index", archive(b'{"manifests":')),
            ("malformed-descriptors", archive(b'{"manifests":[null]}')),
            ("unknown-platform", archive(index(descriptor(good, "unknown", "unknown")))),
            ("incomplete-platform", archive(index({"digest": digest(good), "platform": {"os": "linux"}}))),
            ("attestation-only", archive(index(attestation))),
            ("ordinary-oci", archive(index(descriptor(good)), fallback=False)),
            ("matching-and-foreign", archive(index(descriptor(old, "amd64"), descriptor(good)), fallback=False)),
            ("matching-and-attestation", archive(index(attestation, descriptor(good)), fallback=False)),
            ("platformless-single", archive(index({"digest": digest(good)}), fallback=False)),
            ("platformless-nested", archive(index({"digest": digest(single_nested)}), [blob(single_nested)], False)),
        ]
        # A single matching OCI manifest wins; its empty database does not use legacy Docker metadata.
        empty_selected = archive(index(descriptor(old)))
        return refused, controls, empty_selected

    def test_explicit_oci_platform_conflicts_never_fall_back_to_unbound_docker(self):
        refused, _, _ = self._platform_fallback_fixtures()
        for label, archive, fallback in refused:
            with self.subTest(label=label, fallback=fallback):
                text, paths, reason = db_of(archive)
                self.assertIsNone(text)
                self.assertEqual(paths, [])
                self.assertEqual(reason.code, "manifest_unusable")
                self.assertIn("explicit OCI platform selection is ambiguous or incompatible", reason)
                with patch("egrit_preflight.host.jetson_release_readable", return_value=False):
                    self.assert_unknown(archive, "explicit OCI platform selection")

    def test_oci_platform_selection_preserves_ordinary_fallback_and_unique_index(self):
        _, controls, empty_selected = self._platform_fallback_fixtures()
        for label, archive in controls:
            with self.subTest(label=label):
                text, paths, reason = db_of(archive)
                self.assertIsNone(reason)
                self.assertEqual(runtime_versions(text, paths)["cuda"]["value"], "12.6.68")
                self.assertEqual(runtime_versions(text, paths)["tensorrt"]["value"], "10.3.0.30")
                with patch("egrit_preflight.host.jetson_release_readable", return_value=False):
                    report = run(archive)
                self.assertEqual(by_id(report, "runtime.cuda")["detail"]["image_source"], "observed_in_image")
        text, paths, reason = db_of(empty_selected)
        self.assertIsNone(text)
        self.assertEqual(paths, [])
        self.assertEqual(reason.code, "database_absent")

    def test_status_file_quota_stops_before_reading_the_excess_file(self):
        # A small quota exercises the same branch without allocating a large hostile archive.
        files = {"var/lib/dpkg/status.d/" + str(n): JETPACK_LIKE for n in range(4)}
        with patch.object(packages_module, "MAX_STATUS_D_FILES", 1), \
                patch.object(packages_module, "_read_member", wraps=packages_module._read_member) as read:
            self.assert_unknown(image_archive([layer(files)]), "more than 1 files")
            self.assertEqual(read.call_count, 1)

    def test_total_database_bytes_are_bounded_across_layers(self):
        # A per-file cap alone allows arbitrarily many retained databases in earlier or unselected layers.
        archive = image_archive([layer({STATUS: JETPACK_LIKE})] * 3)
        with patch.object(packages_module, "MAX_STORED_BYTES", len(JETPACK_LIKE) * 2):
            self.assert_unknown(archive, "retained image metadata")

    def test_bounded_refusal_does_not_restart_a_stopped_export(self):
        # The real stream runner stops a producer that is still writing after its consumer returns a quota refusal.
        files = {"var/lib/dpkg/status.d/" + str(n): JETPACK_LIKE for n in range(4)}
        archive = image_archive([layer(files)])
        runner = local(archive)
        runner.rules[1] = (("docker", "image", "save"), bad("export stopped", code=-9, stdout=archive))
        with patch.object(packages_module, "MAX_STATUS_D_FILES", 1):
            c = by_id(inspect_image(REF, target(), runner=runner), "runtime.cuda")
        self.assertIn("more than 1 files", c["detail"]["not_established"]["observed_in_image"])
        self.assertEqual(sum(call[:3] == ["docker", "image", "save"] for call in runner.calls), 1)

    def test_only_real_installed_status_states_supply_versions(self):
        for status in ("install reinstreq installed", "install ok unpacked", "deinstall ok config-files",
                       "nonsense ok installed"):
            with self.subTest(status=status):
                self.assert_unknown(image_archive([layer({STATUS: dpkg_status(
                    ("cuda-cudart-12-6", "12.6.68-1", status))})]), "no installed")
        for status in ("install ok installed", "hold ok installed", "deinstall ok installed"):
            with self.subTest(status=status):
                c = by_id(run(image_archive([layer({STATUS: dpkg_status(
                    ("cuda-cudart-12-6", "12.6.68-1", status))})])), "runtime.cuda")
                self.assertEqual(c["detail"]["image_source"], "observed_in_image")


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
