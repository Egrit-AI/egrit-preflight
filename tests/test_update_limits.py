"""The `update` command's input bounds, at the limit and one past it (#268).

Each limit is exercised through the public entry points with invented inputs. No Nix, BitBake or board is involved.
"""
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from egrit_preflight import cli, update
from tests.test_update import NEW, NEW_ROOT, OLD, OLD_MANIFEST, clients, entry, export, inventory


ALPHABET = "0123456789abcdfghijklmnpqrsvwxyz"  # Nix's base 32: no e, o, t or u.


def leaf(number):
    """An invented store path whose hash part is unique to `number`."""
    digits, n = "", number
    for _ in range(31):
        digits, n = ALPHABET[n % 32] + digits, n // 32
    return "/nix/store/h" + digits + "-leaf"


def closure(count, **root):
    """A valid export of `count` paths: one root that refers to every other path."""
    leaves = [leaf(n) for n in range(count - 1)]
    paths = {NEW_ROOT: entry(leaves, **root)}
    paths.update((leaf, entry([])) for leaf in leaves)
    return export(paths)


class UpdateLimitTests(unittest.TestCase):
    def test_path_count_is_bounded(self):
        # Bug class: an export with more paths than the reader allows is assessed, or one at the limit is refused.
        with patch.object(update, "EXPORT_MAX_PATHS", 5):
            self.assertEqual(update.assess(OLD, closure(5))["kind"], update.NIX)
            with self.assertRaisesRegex(update.Refused, "more than 5"):
                update.assess(OLD, closure(6))
            with self.assertRaisesRegex(update.Refused, "more than 5"):
                update.assess(closure(6), NEW)

    def test_the_real_path_limit_refuses_one_more(self):
        # Bug class: the shipped limit is raised or removed without the refusal being noticed.
        self.assertEqual(update.EXPORT_MAX_PATHS, 65536)
        with self.assertRaisesRegex(update.Refused, "more than 65536"):
            update.assess(OLD, closure(65537))

    def test_reference_count_is_bounded(self):
        # Bug class: the total number of references across an export is not counted, so a dense export is assessed.
        with patch.object(update, "EXPORT_MAX_REFERENCES", 4):
            self.assertEqual(update.assess(OLD, closure(5))["kind"], update.NIX)
            with self.assertRaisesRegex(update.Refused, "too many references"):
                update.assess(OLD, closure(6))

    def test_signature_count_is_bounded(self):
        # Bug class: a path with more signatures than the reader allows is assessed.
        signatures = ["cache.example-%d:c2ln" % n for n in range(update.SIGNATURES_MAX + 1)]
        self.assertEqual(update.assess(OLD, closure(2, signatures=signatures[:-1]))["kind"], update.NIX)
        with self.assertRaisesRegex(update.Refused, "malformed signatures"):
            update.assess(OLD, closure(2, signatures=signatures))

    def test_package_count_is_bounded(self):
        # Bug class: a manifest with more packages than the reader allows is assessed.
        self.assertEqual(update.MANIFEST_MAX_PACKAGES, 32768)
        lines = ["pkg%d all 1.0\n" % n for n in range(update.MANIFEST_MAX_PACKAGES + 1)]
        at_limit = "".join(lines[:-1]).encode("ascii")
        self.assertEqual(update.assess(OLD_MANIFEST, at_limit)["kind"], update.YOCTO)
        with self.assertRaisesRegex(update.Refused, "more than 32768 packages"):
            update.assess(OLD_MANIFEST, "".join(lines).encode("ascii"))


class UpdateFileLimitTests(unittest.TestCase):
    def run_cli(self, files, *extra):
        with tempfile.TemporaryDirectory() as tmp:
            argv = ["update"]
            for flag, data in files.items():
                path = Path(tmp) / flag.strip("-")
                if callable(data):
                    data(path)
                else:
                    path.write_bytes(data)
                argv += [flag, str(path)]
            out, err = io.StringIO(), io.StringIO()
            code = cli.main(argv + list(extra), out=out, err=err)
        return code, out.getvalue(), err.getvalue()

    def assert_refused(self, files):
        code, out, err = self.run_cli(files)
        self.assertEqual((code, out), (2, ""))
        self.assertIn("no assessment was produced", err)

    def test_each_input_file_is_bounded_in_bytes(self):
        # Bug class: an input file one byte over its limit is read and assessed, on any of the four inputs.
        nix = {"--from": OLD, "--to": NEW}
        yocto = {"--from": OLD_MANIFEST, "--to": OLD_MANIFEST}
        with patch.object(update, "EXPORT_MAX_BYTES", len(NEW)), \
                patch.object(update, "MANIFEST_MAX_BYTES", len(OLD_MANIFEST)), \
                patch.object(update, "INVENTORY_MAX_BYTES", len(inventory())):
            # At the limit, every input is read.
            self.assertEqual(self.run_cli(dict(nix, **{"--inventory": inventory()}))[0], 0)
            self.assertEqual(self.run_cli(yocto)[0], 0)
            for files in (dict(nix, **{"--to": NEW + b" "}),
                          dict(nix, **{"--from": OLD + b" " * (len(NEW) - len(OLD) + 1)}),
                          dict(yocto, **{"--to": OLD_MANIFEST + b"\n"}),
                          dict(yocto, **{"--from": OLD_MANIFEST + b"\n"}),
                          dict(nix, **{"--inventory": inventory() + b" "}),
                          dict(nix, **{"--inventory": inventory(), "--after": inventory() + b" "})):
                with self.subTest(over=sorted(files)):
                    self.assert_refused(files)

    def test_the_real_manifest_and_inventory_byte_limits_refuse_one_more(self):
        # Bug class: a shipped byte limit is raised or removed without the refusal being noticed.
        self.assertEqual((update.MANIFEST_MAX_BYTES, update.INVENTORY_MAX_BYTES), (4 * 1024 * 1024, 8 * 1024 * 1024))
        padded = OLD_MANIFEST + b"\n" * (update.MANIFEST_MAX_BYTES + 1 - len(OLD_MANIFEST))
        self.assert_refused({"--from": OLD_MANIFEST, "--to": padded})
        record = clients()
        self.assert_refused({"--from": OLD_MANIFEST, "--to": OLD_MANIFEST,
                             "--inventory": record + b" " * (update.INVENTORY_MAX_BYTES + 1 - len(record))})

    def test_an_input_that_is_not_a_regular_file_is_refused(self):
        # Bug class: a directory or a named pipe given as an input blocks the command or is read as a file.
        kinds = [("directory", lambda path: path.mkdir())]
        if hasattr(os, "mkfifo"):
            kinds.append(("named pipe", lambda path: os.mkfifo(path)))
        for label, make in kinds:
            for flag in ("--from", "--to", "--inventory", "--after"):
                files = {"--from": OLD, "--to": NEW, "--inventory": inventory(), "--after": inventory()}
                files[flag] = make
                with self.subTest(kind=label, flag=flag):
                    self.assert_refused(files)


if __name__ == "__main__":
    unittest.main()
