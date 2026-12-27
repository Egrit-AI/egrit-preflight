"""Hardware-free NIM compatibility controls for issue #165."""

import unittest
from egrit_preflight.nim import FORMAT, assess

DIGEST = "sha256:" + "a" * 64


def candidate(**changes):
    value = {"format": FORMAT, "nim_version": "fixture-1", "image_digest": DIGEST,
             "model": "synthetic-model", "profile_id": "synthetic-profile",
             "cpu_architectures": ["arm64"], "supported_gpu_skus": ["synthetic-gpu"],
             "min_cuda": "12.9", "min_driver": "580", "minimum_memory_mib": 8192,
             "access": "public", "access_authorized": None, "offline_mode": "cached-manifest",
             "cache_complete": True, "manifest_present": True, "assets_present": True,
             "source_url": "https://example.invalid/synthetic", "retrieved": "2026-12-08"}
    value.update(changes)
    return value


def target(**changes):
    value = {"architecture": "arm64", "gpu_sku": "synthetic-gpu", "cuda": "12.9",
             "driver": "580", "memory_mib": 8192}
    value.update(changes)
    return value


def outcome(result, check_id):
    return next(check["outcome"] for check in result["checks"] if check["id"] == check_id)


class NimCompatibility(unittest.TestCase):
    def test_complete_synthetic_declarations_are_only_a_static_candidate(self):
        result = assess(candidate(), target())
        self.assertEqual(result["decision"], "static-candidate")
        self.assertFalse(result["hardware_verified"])
        self.assertEqual({check["evidence"] for check in result["checks"]}, {"declared"})

    def test_unsupported_architecture_or_gpu_is_rejected(self):
        self.assertEqual(assess(candidate(), target(architecture="amd64"))["decision"], "reject")
        result = assess(candidate(), target(gpu_sku="other"))
        self.assertEqual(result["decision"], "reject")
        self.assertEqual(outcome(result, "profile"), "mismatch")

    def test_missing_exact_profile_is_unknown_not_pass(self):
        result = assess(candidate(profile_id=None, supported_gpu_skus=[]), target())
        self.assertEqual(result["decision"], "unresolved")
        self.assertEqual(outcome(result, "profile"), "unknown")

    def test_missing_offline_cache_or_assets_is_rejected(self):
        for field in ("cache_complete", "manifest_present", "assets_present"):
            with self.subTest(field=field):
                result = assess(candidate(**{field: False}), target())
                self.assertEqual(result["decision"], "reject")
                self.assertEqual(outcome(result, "offline-assets"), "mismatch")
        self.assertEqual(outcome(assess(candidate(cache_complete=None), target()), "offline-assets"), "unknown")

    def test_boolean_flags_reject_json_numbers(self):
        for field in ("access_authorized", "cache_complete", "manifest_present", "assets_present"):
            for invalid in (1, 1.0, 0, 0.0):
                with self.subTest(field=field, invalid=invalid):
                    with self.assertRaisesRegex(ValueError, "must be true, false or unknown"):
                        assess(candidate(**{field: invalid}), target())

    def test_identity_tokens_must_be_nonblank(self):
        for changes in ({"profile_id": "   "}, {"cpu_architectures": ["\t"]},
                        {"supported_gpu_skus": ["\n"]}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                assess(candidate(**changes), target())
        for changes in ({"architecture": "   "}, {"gpu_sku": "\t"}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                assess(candidate(), target(**changes))

    def test_malformed_matching_identity_tokens_cannot_become_static_candidate(self):
        for bad in (" arm64", "arm64 ", "arm64\nother", "arm64\x00", "arm64\x1b", "x" * 301):
            for candidate_key, target_key in (("cpu_architectures", "architecture"),
                                               ("supported_gpu_skus", "gpu_sku")):
                for side in ("both", "candidate", "target"):
                    with self.subTest(bad=bad, candidate_key=candidate_key, side=side):
                        # Independently refuse malformed declarations on either side,
                        # even when matching or when the other identity is valid.
                        spec = candidate(**{candidate_key: [bad]}) if side != "target" else candidate()
                        host = target(**{target_key: bad}) if side != "candidate" else target()
                        with self.assertRaises(ValueError):
                            assess(spec, host)
        for bad in (" synthetic-profile", "synthetic-profile\x00", "synthetic\nprofile"):
            with self.subTest(profile=bad), self.assertRaises(ValueError):
                assess(candidate(profile_id=bad), target())

    def test_valid_exact_identity_tokens_keep_internal_spaces(self):
        name = "NVIDIA RTX PRO 6000 (synthetic declaration)"
        result = assess(candidate(supported_gpu_skus=[name], profile_id="synthetic profile"),
                        target(gpu_sku=name))
        self.assertEqual(result["decision"], "static-candidate")
        self.assertFalse(result["hardware_verified"])
        self.assertEqual({check["evidence"] for check in result["checks"]}, {"declared"})

    def test_cached_manifest_flags_do_not_apply_to_local_assets(self):
        local = candidate(offline_mode="local-assets", cache_complete=None,
                          manifest_present=None, assets_present=None)
        result = assess(local, target())
        self.assertEqual(result["decision"], "unresolved")
        self.assertEqual(outcome(result, "offline-assets"), "unknown")
        with self.assertRaisesRegex(ValueError, "only apply to cached-manifest"):
            assess(candidate(offline_mode="local-assets"), target())

    def test_missing_or_refused_entitlement_never_passes(self):
        unknown = assess(candidate(access="credential-required", access_authorized=None), target())
        refused = assess(candidate(access="credential-required", access_authorized=False), target())
        self.assertEqual((unknown["decision"], outcome(unknown, "access")), ("unresolved", "unknown"))
        self.assertEqual((refused["decision"], outcome(refused, "access")), ("reject", "mismatch"))

    def test_explicit_denial_is_not_overridden_by_public_visibility(self):
        for visibility in ("public", "credential-required", "unknown"):
            with self.subTest(visibility=visibility):
                result = assess(candidate(access=visibility, access_authorized=False), target())
                self.assertEqual((result["decision"], outcome(result, "access")), ("reject", "mismatch"))
                self.assertFalse(result["hardware_verified"])

    def test_static_public_visibility_and_credential_authorisation_remain_distinct(self):
        for visibility, flag, expected in (
            ("public", None, "match"), ("public", True, "match"),
            ("credential-required", None, "unknown"), ("credential-required", True, "match"),
            ("unknown", None, "unknown"), ("unknown", True, "unknown"),
        ):
            with self.subTest(visibility=visibility, flag=flag):
                self.assertEqual(outcome(assess(candidate(access=visibility, access_authorized=flag),
                                                target()), "access"), expected)

    def test_runtime_and_memory_minima_fail_closed(self):
        for changes in ({"cuda": "12.6.10"}, {"driver": "579"}, {"memory_mib": 8191}):
            with self.subTest(changes=changes):
                self.assertEqual(assess(candidate(), target(**changes))["decision"], "reject")
        self.assertEqual(assess(candidate(), target(driver=None))["decision"], "unresolved")
        self.assertEqual(assess(candidate(min_cuda="12.9.0", min_driver="580.0"), target())["decision"],
                         "static-candidate")

    def test_digest_must_be_a_canonical_string_not_a_json_value(self):
        for bad in (None, True, False, 0, 1, 1.5, [], ["a"], {}, {"sha256": "a"},
                    "", "sha256:" + "a" * 63, DIGEST + "\n", DIGEST.upper()):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "image digest"):
                assess(candidate(image_digest=bad), target())
        self.assertEqual(assess(candidate(image_digest=DIGEST), target())["decision"], "static-candidate")

    def test_candidate_requires_well_formed_source_and_retrieval_date(self):
        for bad in (None, "", "not a URL", "http://example.invalid", "https:///no-host",
                    "https://example.invalid:invalid", "https://example.invalid:0",
                    "https://user:password@example.invalid/receipt",
                    "https://example.invalid/\nreceipt", " https://example.invalid",
                    "https://example.invalid\\receipt", "https://example.invalid/with space"):
            with self.subTest(source=bad), self.assertRaisesRegex(ValueError, "source_url"):
                assess(candidate(source_url=bad), target())
        for bad in (None, "", "yesterday", "2026-02-30", "2026-13-01", "2026-00-01",
                    "2026-12-32", "0000-01-01", "2026-1-01", "20261208", "2026-12-08T00:00:00Z",
                    "2026-12-08\n"):
            with self.subTest(retrieved=bad), self.assertRaisesRegex(ValueError, "retrieved"):
                assess(candidate(retrieved=bad), target())
        result = assess(candidate(source_url="https://example.invalid:443/docs?version=1#section",
                                  retrieved="2024-02-29"), target())
        self.assertEqual(result["decision"], "static-candidate")
        self.assertFalse(result["hardware_verified"])
        self.assertEqual({c["evidence"] for c in result["checks"]}, {"declared"})

    def test_candidate_source_requires_a_valid_host_authority(self):
        for bad in ("https://foo|bar.invalid/", "https://%zz.invalid/", "https://foo<bar.invalid/",
                    "https://example.invalid:", "https://foo%2ebar.invalid/", "https://.invalid/",
                    "https://foo..invalid/", "https://-foo.invalid/", "https://foo-.invalid/",
                    "https://foo_bar.invalid/", "https://foo.invalid../", "https://" + "x" * 64 + ".invalid/",
                    "https://[2001:db8::1]suffix/", "https://[2001:db8::1]:/",
                    "https://[2001:db8::1]:65536/", "https://[192.0.2.1]/",
                    "https://[fe80::1%25eth0]/", "https://[not-ipv6]/"):
            with self.subTest(source=bad), self.assertRaisesRegex(ValueError, "source_url"):
                assess(candidate(source_url=bad), target())
        for source in ("https://example.invalid/docs?version=1#section",
                       "https://example.invalid:443/", "https://example.invalid./",
                       "https://192.0.2.1/", "https://[2001:db8::1]/",
                       "https://[2001:db8::1]:8443/", "https://例え.テスト/",
                       "https://xn--r8jz45g.xn--zckzah/", "https://例え.テスト:443/path"):
            with self.subTest(source=source):
                result = assess(candidate(source_url=source), target())
                self.assertEqual(result["decision"], "static-candidate")
                self.assertFalse(result["hardware_verified"])
                self.assertEqual({c["evidence"] for c in result["checks"]}, {"declared"})

    def test_candidate_contract_is_closed(self):
        value = candidate(); value["extra"] = True
        with self.assertRaisesRegex(ValueError, "unexpected NIM candidate fields"):
            assess(value, target())


if __name__ == "__main__":
    unittest.main()
