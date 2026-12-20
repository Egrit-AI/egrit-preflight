"""Synthetic input for bounded visible Nix cache declarations."""
from pathlib import Path
import unittest
from unittest.mock import patch

from egrit_preflight import nix_cache

ROOT = Path("/synthetic")


def observe(base=None, extra=None):
    document = []
    for key, names in (("substituters", base), ("extra-substituters", extra)):
        if names is not None:
            document.append(key + " = " + " ".join(f"https://{name}.invalid/private" for name in names))
    with patch.object(nix_cache, "_read_config", return_value="\n".join(document).encode()):
        return nix_cache.inspect_cache_configuration(ROOT, ROOT / "etc")


class CacheProjectionBound(unittest.TestCase):
    def test_individually_bounded_lists_cannot_exceed_combined_budget(self):
        limit = nix_cache.MAX_VALUES
        for count, other in ((limit, 1), (limit // 2, limit // 2 + 1), (1, limit)):
            with self.subTest(base=count, extra=other):
                with patch.object(nix_cache, "_host", wraps=nix_cache._host) as project:
                    receipt = observe(["one"] * count, ["two"] * other)
                self.assertEqual(receipt["state"], "over-limit")
                self.assertIsNone(receipt["substituter_hosts"])
                self.assertFalse(receipt["effective_configuration_verified"])
                self.assertFalse(receipt["cache_trust_verified"])
                project.assert_not_called()

    def test_exact_boundary_still_projects_unique_hosts(self):
        left = nix_cache.MAX_VALUES - 1
        actual = observe(["one"] * left, ["two"])
        self.assertEqual(actual["state"], "observed")
        self.assertEqual(actual["substituter_hosts"], ["one.invalid", "two.invalid"])
        self.assertIsNone(actual["trusted_key_names"])
        self.assertFalse(actual["effective_configuration_verified"])
        self.assertFalse(actual["cache_trust_verified"])

    def test_missing_and_explicit_empty_declarations_remain_distinct(self):
        self.assertIsNone(observe()["substituter_hosts"])
        self.assertEqual(observe([], None)["substituter_hosts"], [])
        self.assertEqual(observe(None, [])["substituter_hosts"], [])
        self.assertEqual(observe(None, ["only"])["substituter_hosts"], ["only.invalid"])
