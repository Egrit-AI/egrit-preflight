import json
import unittest

from egrit_preflight.image import inspect_image
from tests.fakes import DIGEST, FakeRunner, bad, image_inspect, local_linux_image_inspect, ok


class LocalOnlyImage(unittest.TestCase):
    def test_local_hit_retry_and_miss_never_use_a_registry(self):
        ref = f"offline-test.invalid/app@{DIGEST}"
        for hit, retry in ((True, False), (True, True), (False, False)):
            with self.subTest(hit=hit, retry=retry):
                def inspect(argv):
                    if hit and (not retry or "--platform" in argv):
                        return ok(local_linux_image_inspect("arm64", ["CUDA_VERSION=12.6"]))
                    return bad("No such local image")

                fake = FakeRunner([(("docker", "image", "inspect"), inspect)])
                report = inspect_image(ref, require_digest=True, runner=fake, local_only=True)
                checks = {c["id"]: c for c in report["checks"]}
                self.assertEqual(checks["image.manifest"]["outcome"], "PASS" if hit else "UNKNOWN")
                self.assertEqual(checks["image.architecture"]["outcome"], "PASS" if hit else "UNKNOWN")
                for cid in ("image.sbom", "image.provenance"):
                    self.assertEqual(checks[cid]["outcome"], "UNKNOWN")
                    self.assertIn("not queried", checks[cid]["summary"])
                self.assertFalse(report["provenance"]["signature_verified"])
                self.assertEqual(report["provenance"]["attestations"], [])
                self.assertEqual(checks["jetson.gpu"]["outcome"], "REQUIRES_HARDWARE")
                self.assertTrue(all(c[:3] == ["docker", "image", "inspect"] for c in fake.calls),
                                fake.calls)
                self.assertEqual(sum(c[2] == "inspect" for c in fake.calls), 2 if retry or not hit else 1)
                legacy = FakeRunner(fake.rules)
                inspect_image(ref, require_digest=True, runner=legacy)
                self.assertTrue(any(c[:3] == ["docker", "buildx", "imagetools"] for c in legacy.calls))

    def test_local_index_uses_arm_child_not_daemon_native_metadata(self):
        ref = f"offline-test.invalid/app@{DIGEST}"
        child = "sha256:" + "b" * 64
        native = ok(image_inspect("amd64", ["CUDA_VERSION=11.1"]))
        arm = json.loads(image_inspect("aarch64", ["CUDA_VERSION=12.6"]))
        arm[0]["Os"] = "linux"
        arm[0]["Descriptor"] = {"mediaType": "application/vnd.oci.image.manifest.v1+json", "digest": child}
        arm_result = ok(json.dumps(arm))
        wrong_os = ok(json.dumps([{**arm[0], "Os": "windows"}]))
        absent_os = ok(json.dumps([{k: v for k, v in arm[0].items() if k != "Os"}]))

        for result, established in ((arm_result, True), (native, False), (wrong_os, False), (absent_os, False),
                                    (bad("platform option unavailable"), False)):
            with self.subTest(established=established, reply=result.stdout):
                fake = FakeRunner([(("docker", "image", "inspect"),
                                    lambda argv: result if "--platform" in argv else native)])
                report = inspect_image(ref, require_digest=True, runner=fake, local_only=True)
                checks = {c["id"]: c for c in report["checks"]}
                self.assertEqual(fake.calls, [
                    ["docker", "image", "inspect", ref],
                    ["docker", "image", "inspect", "--platform", "linux/arm64", ref],
                ])
                self.assertEqual(report["digest"], DIGEST)
                self.assertNotIn("11.1", json.dumps(report))
                self.assertEqual(checks["jetson.gpu"]["outcome"], "REQUIRES_HARDWARE")
                if established:
                    self.assertEqual(report["architecture"], "arm64")
                    self.assertEqual(report["declared_dependencies"]["env"]["CUDA_VERSION"], "12.6")
                    self.assertEqual(checks["image.manifest"]["detail"],
                                     {"platform": "linux/arm64", "manifest_digest": child})
                    self.assertEqual(checks["image.architecture"]["outcome"], "PASS")
                else:
                    self.assertIsNone(report["architecture"])
                    self.assertEqual(report["declared_dependencies"], {})
                    self.assertEqual(checks["image.manifest"]["outcome"], "UNKNOWN")
                    self.assertEqual(checks["image.architecture"]["outcome"], "UNKNOWN")

        # The opt-in behavior does not change pre-existing inspection/registry routing.
        legacy = FakeRunner([(("docker", "image", "inspect"), native)])
        result = inspect_image(ref, require_digest=True, runner=legacy)
        self.assertEqual(result["architecture"], "amd64")
        self.assertEqual(result["declared_dependencies"]["env"]["CUDA_VERSION"], "11.1")
        self.assertFalse(any("--platform" in argv for argv in legacy.calls if argv[:3] ==
                             ["docker", "image", "inspect"]))
        self.assertTrue(any(argv[:3] == ["docker", "buildx", "imagetools"] for argv in legacy.calls))

    def test_unlabelled_arm64_retries_and_uses_only_explicit_linux_metadata(self):
        ref = f"offline-test.invalid/app@{DIGEST}"
        unlabelled = ok(image_inspect("arm64", ["CUDA_VERSION=11.1"]))
        confirmed = ok(local_linux_image_inspect("arm64", ["CUDA_VERSION=12.6"]))
        fake = FakeRunner([(("docker", "image", "inspect"),
                            lambda argv: confirmed if "--platform" in argv else unlabelled)])
        report = inspect_image(ref, require_digest=True, runner=fake, local_only=True)
        self.assertEqual(report["declared_dependencies"]["env"]["CUDA_VERSION"], "12.6")
        self.assertEqual(len(fake.calls), 2)

        legacy = FakeRunner([(("docker", "image", "inspect"), unlabelled)])
        default_report = inspect_image(ref, require_digest=True, runner=legacy)
        self.assertEqual(default_report["declared_dependencies"]["env"]["CUDA_VERSION"], "11.1")

    def test_local_one_reference_needs_one_inspection_result(self):
        ref = f"offline-test.invalid/app@{DIGEST}"
        first = json.loads(local_linux_image_inspect("arm64", ["CUDA_VERSION=11.1"]))[0]
        second = json.loads(local_linux_image_inspect("amd64", ["CUDA_VERSION=12.6"]))[0]
        confirmed = ok(local_linux_image_inspect("arm64", ["CUDA_VERSION=12.9"]))
        for rows, retry, established in (
            ([first, second], None, False),
            ([first, None], None, False),
            ([first, first], None, False),
            ([first, second], confirmed, True),
        ):
            with self.subTest(rows=rows, established=established):
                ambiguous = ok(json.dumps(rows))
                fake = FakeRunner([(("docker", "image", "inspect"),
                                    lambda argv: retry if retry and "--platform" in argv else ambiguous)])
                report = inspect_image(ref, require_digest=True, runner=fake, local_only=True)
                checks = {c["id"]: c for c in report["checks"]}
                self.assertEqual(fake.calls, [
                    ["docker", "image", "inspect", ref],
                    ["docker", "image", "inspect", "--platform", "linux/arm64", ref],
                ])
                self.assertEqual(report["digest"], DIGEST)
                self.assertNotIn("11.1", json.dumps(report))
                self.assertNotIn("12.6", json.dumps(report))
                self.assertEqual(checks["jetson.gpu"]["outcome"], "REQUIRES_HARDWARE")
                if established:
                    self.assertEqual(checks["image.manifest"]["outcome"], "PASS")
                    self.assertEqual(checks["image.architecture"]["outcome"], "PASS")
                    self.assertEqual(report["declared_dependencies"]["env"]["CUDA_VERSION"], "12.9")
                else:
                    self.assertEqual(checks["image.manifest"]["outcome"], "UNKNOWN")
                    self.assertEqual(checks["image.architecture"]["outcome"], "UNKNOWN")
                    self.assertIn("Multiple local inspection results", checks["image.manifest"]["summary"])
                    self.assertEqual(report["declared_dependencies"], {})
