"""Offline assessment of a network-denied execution receipt (#268). Synthetic receipts only."""

import copy
import hashlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path

from egrit_preflight import cli, receipt
from egrit_preflight import outcomes as o
from tests.jsonschema_lite import validate

try:
    from jsonschema import Draft202012Validator
except ImportError:  # pragma: no cover - the agreement test needs the real package
    Draft202012Validator = None

ROOT = Path(__file__).resolve().parent.parent
SCHEMAS = {name: json.loads((ROOT / "schema" / f"{name}.schema.json").read_text(encoding="utf-8"))
           for name in ("execution-receipt", "execution-receipt-assessment")}
WORKLOAD = b"synthetic workload"
SHA = hashlib.sha256(WORKLOAD).hexdigest()
GOOD = {
    "format": receipt.RECEIPT_FORMAT, "recorded_at": "2026-12-24T09:00:00Z", "architecture": "aarch64",
    "workload": {"kind": "nix-path-info", "sha256": SHA},
    "isolation": {"separate_network_namespace": True, "non_loopback_interfaces": 0, "ipv4_routes": 0,
                  "ipv6_routes": 0, "outbound_probe": "network-unreachable"},
    "execution": {"started_after_isolation_recorded": True, "exit_code": 0},
}


def changed(path, value):
    doc = copy.deepcopy(GOOD)
    *parents, last = path.split(".")
    target = doc
    for key in parents:
        target = target[key]
    target[last] = value
    return doc


def raw(doc):
    return json.dumps(doc).encode()


def outcomes(doc, workload=SHA):
    result = receipt.assess(raw(doc), workload)
    assert validate(result, SCHEMAS["execution-receipt-assessment"]) == []
    return {c["id"].partition(".")[2]: c["outcome"] for c in result["checks"]}, result


MALFORMED = [
    ("format", "egrit-preflight.execution-receipt/2"), ("recorded_at", "2026-12-24"),
    ("recorded_at", "2026-12-24T09:00:00Z\n"), ("recorded_at", None), ("architecture", "arm64"),
    ("architecture", ["aarch64"]), ("workload", None), ("workload.kind", "wheel"), ("workload.kind", None),
    ("workload.sha256", SHA.upper()), ("workload.sha256", SHA + "\n"), ("workload.sha256", None),
    ("isolation", []), ("isolation.separate_network_namespace", 1), ("isolation.ipv4_routes", False),
    ("isolation.ipv4_routes", -1), ("isolation.ipv6_routes", "0"), ("isolation.ipv6_routes", 0.5),
    ("isolation.non_loopback_interfaces", 2 ** 31), ("isolation.outbound_probe", "ENETUNREACH"),
    ("isolation.host", "lab-7"), ("execution.exit_code", 256), ("execution.exit_code", True),
    ("execution.started_after_isolation_recorded", "yes"), ("extra", 1),
]


class ReceiptTests(unittest.TestCase):
    def test_complete_receipt_passes_as_declared_only(self):
        found, result = outcomes(GOOD)
        self.assertEqual(set(found.values()), {o.PASS})
        self.assertEqual({c["evidence"] for c in result["checks"]}, {o.DECLARED})
        self.assertEqual((result["overall"], result["execution_verified"], result["hardware_verified"]),
                         (o.PASS, False, False))

    def test_every_unrecorded_fact_is_unknown(self):
        for section, check in (("isolation", "network_denied"), ("execution", None)):
            for field in GOOD[section]:
                with self.subTest(field=field):
                    found, result = outcomes(changed(f"{section}.{field}", None))
                    expected = check or ("completed" if field == "exit_code" else "network_denied")
                    self.assertEqual([k for k, v in found.items() if v != o.PASS], [expected])
                    self.assertEqual(found[expected], o.UNKNOWN)
                    self.assertEqual(result["overall"], o.UNKNOWN)

    def test_a_recorded_contradiction_fails_even_when_another_fact_is_missing(self):
        for path, value in (("isolation.separate_network_namespace", False), ("isolation.non_loopback_interfaces", 1),
                            ("isolation.ipv4_routes", 2), ("isolation.ipv6_routes", 1),
                            ("isolation.outbound_probe", "connected"), ("isolation.outbound_probe", "refused")):
            with self.subTest(path=path, value=value):
                doc = changed(path, value)
                self.assertEqual(outcomes(doc)[0]["network_denied"], o.FAIL)
                doc["execution"]["started_after_isolation_recorded"] = None
                self.assertEqual(outcomes(doc)[0]["network_denied"], o.FAIL)

    def test_timeout_or_late_record_does_not_show_denial(self):
        self.assertEqual(outcomes(changed("isolation.outbound_probe", "timed-out"))[0]["network_denied"], o.UNKNOWN)
        self.assertEqual(outcomes(changed("execution.started_after_isolation_recorded", False))[0]["network_denied"],
                         o.UNKNOWN)

    def test_exit_code_and_workload(self):
        self.assertEqual(outcomes(changed("execution.exit_code", 137))[0]["completed"], o.FAIL)
        self.assertEqual(outcomes(GOOD, None)[0]["workload"], o.UNKNOWN)
        self.assertEqual(outcomes(GOOD, "0" * 64)[0]["workload"], o.FAIL)

    def test_refusals(self):
        for path, value in MALFORMED:
            with self.subTest(path=path, value=value), self.assertRaises(receipt.Refused):
                receipt.parse(raw(changed(path, value)))
        missing = copy.deepcopy(GOOD)
        del missing["isolation"]["ipv6_routes"]
        text = raw(GOOD)
        for data in (raw(missing), b"", b"[]", b"null", b"\xff", b"[" * 100000, raw(GOOD) + b" " * receipt.MAX_BYTES,
                     text.replace(b'"exit_code": 0', b'"exit_code": 1, "exit_code": 0'),
                     text.replace(b'"exit_code": 0', b'"exit_code": NaN')):
            with self.subTest(data=data[:40]), self.assertRaises(receipt.Refused):
                receipt.parse(data)
        with self.assertRaises(receipt.Refused):
            receipt.parse(raw(changed("recorded_at", "2026-02-30T09:00:00Z")))

    def test_a_refusal_does_not_repeat_the_input(self):
        with self.assertRaises(receipt.Refused) as caught:
            receipt.parse(raw(changed("secret-host-name", "secret-value")))
        self.assertNotIn("secret", str(caught.exception))

    @unittest.skipIf(Draft202012Validator is None, "needs the jsonschema package")
    def test_schema_and_code_agree(self):
        validator = Draft202012Validator(SCHEMAS["execution-receipt"])
        for schema in SCHEMAS.values():
            Draft202012Validator.check_schema(schema)
        self.assertTrue(validator.is_valid(GOOD))
        for path, value in MALFORMED:
            with self.subTest(path=path, value=value):
                self.assertFalse(validator.is_valid(changed(path, value)))


class ReceiptCliTests(unittest.TestCase):
    def run_cli(self, doc, *extra, workload=WORKLOAD):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "receipt.json"
            path.write_bytes(doc)
            argv = ["receipt", str(path)]
            if workload is not None:
                (Path(tmp) / "workload").write_bytes(workload)
                argv += ["--workload", str(Path(tmp) / "workload")]
            out, err = io.StringIO(), io.StringIO()
            return cli.main(argv + list(extra), out=out, err=err), out.getvalue(), err.getvalue()

    def test_exit_codes(self):
        code, out, _ = self.run_cli(raw(GOOD), "--strict")
        self.assertEqual((code, json.loads(out)["workload_file_sha256"]), (0, SHA))
        self.assertEqual(self.run_cli(raw(GOOD), workload=None)[0], 0)
        self.assertEqual(self.run_cli(raw(GOOD), "--strict", workload=None)[0], 3)
        self.assertEqual(self.run_cli(raw(GOOD), workload=b"another")[0], 1)

    def test_refused_input_prints_no_assessment(self):
        for argv in (["receipt", "/nonexistent/receipt.json"], ["receipt", str(ROOT)],
                     ["receipt", str(ROOT / "examples/receipt/receipt.json"), "--workload", "/nonexistent/file"]):
            out, err = io.StringIO(), io.StringIO()
            self.assertEqual((cli.main(argv, out=out, err=err), out.getvalue()), (2, ""))
            self.assertIn("no assessment was produced", err.getvalue())
        self.assertEqual(self.run_cli(b"{}")[:2], (2, ""))

    @unittest.skipUnless(hasattr(os, "mkfifo"), "needs a FIFO")
    def test_a_fifo_is_refused_without_blocking(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.mkfifo(Path(tmp) / "pipe")
            err = io.StringIO()
            self.assertEqual(cli.main(["receipt", str(Path(tmp) / "pipe")], out=io.StringIO(), err=err), 2)

    def test_published_example_matches(self):
        example = ROOT / "examples" / "receipt"
        out = io.StringIO()
        code = cli.main(["receipt", str(example / "receipt.json"), "--workload",
                         str(ROOT / "examples/update/candidate.json")], out=out, err=io.StringIO())
        self.assertEqual(code, 0)
        self.assertEqual(out.getvalue(), (example / "assessment.json").read_text(encoding="utf-8"))
        self.assertEqual(validate(json.loads((example / "receipt.json").read_text(encoding="utf-8")),
                                  SCHEMAS["execution-receipt"]), [])


if __name__ == "__main__":
    unittest.main()
