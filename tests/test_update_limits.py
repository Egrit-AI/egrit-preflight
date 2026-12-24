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

    def assert_refused(self, files, flag, limit):
        code, out, err = self.run_cli(files)
        self.assertEqual((code, out), (2, ""))
        # The refusal names the input and its bound, so another parser error cannot pass for this one.
        self.assertIn("%s: not a regular file of at most %d bytes; no assessment was produced" % (flag, limit), err)

    def test_each_input_file_is_bounded_in_bytes(self):
        # Bug class: an input file one byte over its limit is read and assessed, or one exactly at it is refused,
        # on any of the four inputs.
        after = inventory(system=NEW_ROOT)
        export_limit, record_limit = max(len(OLD), len(NEW)) + 8, max(len(inventory()), len(after)) + 8
        manifest_limit = len(OLD_MANIFEST) + 8

        def pad(raw, size, fill=b" "):
            return raw + fill * (size - len(raw))

        nix = {"--from": pad(OLD, export_limit), "--to": pad(NEW, export_limit),
               "--inventory": pad(inventory(), record_limit), "--after": pad(after, record_limit)}
        yocto = {"--from": pad(OLD_MANIFEST, manifest_limit, b"\n"), "--to": pad(OLD_MANIFEST, manifest_limit, b"\n"),
                 "--inventory": pad(clients(), record_limit)}
        with patch.object(update, "EXPORT_MAX_BYTES", export_limit), \
                patch.object(update, "MANIFEST_MAX_BYTES", manifest_limit), \
                patch.object(update, "INVENTORY_MAX_BYTES", record_limit):
            # Exactly at the limit, every input is read and an assessment is produced.
            for kind, files in ((update.NIX, nix), (update.YOCTO, yocto)):
                self.assertEqual({len(raw) for flag, raw in files.items() if flag in ("--from", "--to")},
                                 {export_limit if kind == update.NIX else manifest_limit})
                code, out, err = self.run_cli(files)
                self.assertEqual((code, err), (0, ""))
                result = json.loads(out)
                self.assertEqual(result["kind"], kind)
                self.assertEqual(result["inputs"]["after"] is not None, "--after" in files)
                self.assertIsNotNone(result["inputs"]["inventory"])
            # One byte more, on one input at a time, is refused by name.
            for files, limits in ((nix, {"--from": export_limit, "--to": export_limit,
                                         "--inventory": record_limit, "--after": record_limit}),
                                  (yocto, {"--from": manifest_limit, "--to": manifest_limit,
                                           "--inventory": record_limit})):
                for flag, limit in limits.items():
                    with self.subTest(kind=files is nix and "nix" or "yocto", over=flag):
                        self.assertEqual(len(files[flag]), limit)
                        self.assert_refused(dict(files, **{flag: files[flag] + b"\n"}), flag, limit)

    def test_the_real_manifest_and_inventory_byte_limits_refuse_one_more(self):
        # Bug class: a shipped byte limit is raised or removed without the refusal being noticed.
        self.assertEqual((update.EXPORT_MAX_BYTES, update.MANIFEST_MAX_BYTES, update.INVENTORY_MAX_BYTES),
                         (64 * 1024 * 1024, 4 * 1024 * 1024, 8 * 1024 * 1024))
        padded = OLD_MANIFEST + b"\n" * (update.MANIFEST_MAX_BYTES + 1 - len(OLD_MANIFEST))
        self.assert_refused({"--from": OLD_MANIFEST, "--to": padded}, "--to", update.MANIFEST_MAX_BYTES)
        self.assert_refused({"--from": padded, "--to": OLD_MANIFEST}, "--from", update.MANIFEST_MAX_BYTES)
        record = clients()
        self.assert_refused({"--from": OLD_MANIFEST, "--to": OLD_MANIFEST,
                             "--inventory": record + b" " * (update.INVENTORY_MAX_BYTES + 1 - len(record))},
                            "--inventory", update.INVENTORY_MAX_BYTES)

    def test_an_input_that_is_not_a_regular_file_is_refused(self):
        # Bug class: a directory or a named pipe given as an input blocks the command or is read as a file.
        kinds = [("directory", lambda path: path.mkdir())]
        if hasattr(os, "mkfifo"):
            kinds.append(("named pipe", lambda path: os.mkfifo(path)))
        limits = {"--from": update.EXPORT_MAX_BYTES, "--to": update.EXPORT_MAX_BYTES,
                  "--inventory": update.INVENTORY_MAX_BYTES, "--after": update.INVENTORY_MAX_BYTES}
        for label, make in kinds:
            for flag, limit in limits.items():
                files = {"--from": OLD, "--to": NEW, "--inventory": inventory(),
                         "--after": inventory(system=NEW_ROOT)}
                files[flag] = make
                with self.subTest(kind=label, flag=flag):
                    self.assert_refused(files, flag, limit)


if __name__ == "__main__":
    unittest.main()
