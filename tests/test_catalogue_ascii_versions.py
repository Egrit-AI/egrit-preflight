"""Bundled release comparison controls. All version strings here are synthetic/declarations."""

import io
import unittest

from egrit_preflight import catalogue, cli, stack


class CatalogueAsciiVersions(unittest.TestCase):
    def test_non_ascii_digits_are_not_a_recognised_release(self):
        for version in ("３６.５.２", "٣٦.٥.٢", "36.５.2"):
            with self.subTest(version=version):
                self.assertIsNone(catalogue.parse_l4t(version))
                self.assertIsNone(catalogue.nearest({"jetson_linux": version}, "synthetic declaration"))
                pairing = stack._bundled_pairing("6.2.3", version)
                self.assertEqual(pairing["state"], "unknown")
                self.assertIsNone(pairing["record"])
                out, err = io.StringIO(), io.StringIO()
                self.assertEqual(cli.main(["target", "--nearest", "--l4t", version, "--json"], out=out, err=err), 2)
                self.assertEqual(out.getvalue(), "")

    def test_valid_ascii_versions_preserve_catalogue_and_pairing(self):
        self.assertEqual(catalogue.parse_l4t("36.4"), (36, 4, 0))
        self.assertEqual(catalogue.parse_l4t(" 36.5.2 "), (36, 5, 2))
        self.assertEqual(catalogue.nearest({"jetson_linux": "36.5.2"}, "synthetic declaration")["same_release"],
                         ["jetpack-6.2.3"])
        self.assertEqual(stack._bundled_pairing("6.2.3", "36.5.2")["state"], "consistent")
        self.assertEqual(stack._bundled_pairing("6.2.3", "36.4.4")["state"], "conflicting")
