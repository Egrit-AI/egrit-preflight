"""A release-template export is byte-for-byte, declared, and needs no subprocess."""
import io
import json
import unittest
from contextlib import redirect_stderr
from pathlib import Path

from egrit_preflight import cli


ROOT = Path(__file__).resolve().parent.parent


class BundledTargets(unittest.TestCase):
    def test_every_repository_release_template_is_exported_byte_for_byte(self):
        expected = {p.stem.removeprefix("jetpack-"): p.read_bytes()
                    for p in (ROOT / "examples" / "targets").glob("jetpack-*.json")}
        self.assertEqual(set(expected), set(cli.JETPACK_TEMPLATES))
        for version, data in expected.items():
            with self.subTest(version=version):
                out, err = io.StringIO(), io.StringIO()
                status = cli.main(["target", "--jetpack", version], out=out, err=err,
                                  runner=lambda *a, **kw: self.fail("target export must not spawn a process"))
                self.assertEqual(status, 0)
                self.assertEqual(err.getvalue(), "")
                self.assertEqual(out.getvalue().encode("utf-8"), data)
                doc = json.loads(out.getvalue())
                self.assertEqual(doc["status"], "declared")
                self.assertEqual(doc["software"]["jetpack"], version)

    def test_unknown_release_is_a_usage_error(self):
        out = io.StringIO()
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as exc:
            cli.main(["target", "--jetpack", "7.999"], out=out)
        self.assertEqual(exc.exception.code, 2)
        self.assertEqual(out.getvalue(), "")
