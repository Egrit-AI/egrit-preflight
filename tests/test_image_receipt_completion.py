"""Synthetic command receipts only; never invokes Docker or a registry."""
import json
import unittest

from egrit_preflight import image
from egrit_preflight.runner import CmdResult

DIGEST = "sha256:" + "a" * 64
ATT = "sha256:" + "b" * 64
REF = "fixture.invalid/image"
LOCAL = [{"Architecture": "arm64", "Os": "linux", "RepoDigests": ["fixture@" + DIGEST],
          "Config": {"Env": ["CUDA_VERSION=12.6"]}}]
INDEX = {"manifests": [{"digest": DIGEST, "platform": {"os": "linux", "architecture": "arm64"}}]}
CONFIG = {"architecture": "arm64", "os": "linux", "config": {"Env": ["CUDA_VERSION=12.6"]}}
FLAGS = ("timed_out", "truncated", "not_found")


def reply(argv, payload, flag=None):
    return CmdResult(list(argv), 0, json.dumps(payload), **({flag: True} if flag else {}))


def outcome(checks, name):
    return next(c["outcome"] for c in checks if c["id"] == name)


class ImageReceiptCompletion(unittest.TestCase):
    def test_local_inspection_needs_complete_receipt(self):
        for flag in (*FLAGS, None):
            with self.subTest(flag=flag):
                result, checks = {"digest": None, "platforms": None, "architecture": None}, []
                image._inspect_manifest(REF, result, checks, lambda argv, timeout: reply(argv, LOCAL, flag),
                                        local_only=True)
                self.assertEqual(outcome(checks, "image.manifest"), "UNKNOWN" if flag else "PASS")
                self.assertEqual(result.get("architecture"), None if flag else "arm64")
                self.assertEqual(result.get("digest"), None if flag else DIGEST)

    def test_registry_index_and_config_need_complete_receipts(self):
        for flag in (*FLAGS, None):
            with self.subTest(flag=flag):
                def runner(argv, timeout):
                    if argv[1:3] == ["image", "inspect"]:
                        return CmdResult(argv, 1)
                    return reply(argv, INDEX, flag)
                result, checks = {"digest": None, "platforms": None, "architecture": None}, []
                got = image._inspect_manifest(REF, result, checks, runner)
                self.assertEqual(outcome(checks, "image.manifest"), "UNKNOWN" if flag else "PASS")
                self.assertEqual(got, None if flag else INDEX)
    def test_registry_fetches_need_complete_receipts(self):
        for flag in (*FLAGS, None):
            with self.subTest(flag=flag, path="index"):
                self.assertEqual(image._fetch_index(REF, lambda argv, timeout: reply(argv, INDEX, flag)),
                                 None if flag else INDEX)
            with self.subTest(flag=flag, path="config"):
                cfg, _ = image._registry_config(REF, lambda argv, timeout: reply(argv, CONFIG, flag))
                self.assertEqual(cfg, None if flag else CONFIG)

    def test_attestation_receipts_do_not_promote_failed_captures(self):
        index = {"manifests": INDEX["manifests"] + [{"digest": ATT, "annotations": {
            "vnd.docker.reference.digest": DIGEST, "vnd.docker.reference.type": image.ATTESTATION_TYPE}}]}
        payload = {"layers": [{"annotations": {image.PREDICATE_KEY: "https://spdx.dev/Document"}}]}
        for flag in (*FLAGS, None):
            with self.subTest(flag=flag):
                result, checks = {"source": "local image", "digest": DIGEST}, []
                image._provenance(REF, index, result, checks,
                                  lambda argv, timeout: reply(argv, payload, flag))
                self.assertEqual(outcome(checks, "image.sbom"), "UNKNOWN" if flag else "PASS")
    def test_digest_tag_receipts_do_not_promote_failed_captures(self):
        payload = {"layers": []}
        for flag in (*FLAGS, None):
            with self.subTest(flag=flag):
                result = {"source": "local image", "digest": DIGEST}
                prov, checks = {"attestations": []}, []
                listed = image._tag_artifacts(REF, result, prov, checks,
                                              lambda argv, timeout: reply(argv, payload, flag))
                self.assertEqual(listed, not bool(flag))
                self.assertEqual(bool(prov["attestations"]), not bool(flag))
