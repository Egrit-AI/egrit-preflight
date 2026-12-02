import unittest

from egrit_preflight.image import inspect_image
from tests.fakes import DIGEST, FakeRunner, bad, image_inspect, ok


class LocalOnlyImage(unittest.TestCase):
    def test_local_hit_retry_and_miss_never_use_a_registry(self):
        ref = f"offline-test.invalid/app@{DIGEST}"
        for hit, retry in ((True, False), (True, True), (False, False)):
            with self.subTest(hit=hit, retry=retry):
                def inspect(argv):
                    if hit and (not retry or "--platform" in argv):
                        return ok(image_inspect("arm64", ["CUDA_VERSION=12.6"]))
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
