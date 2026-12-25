"""A network-denied execution receipt beside an update assessment (#293).

Every receipt here is invented. No workload is run and nothing is fetched: a receipt is a document, and these tests
show that it is read as a declaration and never as verified execution.
"""
import copy
import hashlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path

from egrit_preflight import cli, receipt, update
from tests.test_update import NEW, OLD, OLD_MANIFEST, inventory

try:
    from jsonschema import Draft202012Validator
except ImportError:  # pragma: no cover - exercised where jsonschema is absent
    Draft202012Validator = None

ROOT = Path(__file__).resolve().parents[1]
SCHEMA_1 = ROOT / "schema" / "update-assessment.schema.json"
SCHEMA_2 = json.loads((ROOT / "schema" / "update-assessment-2.schema.json").read_text(encoding="utf-8"))


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def fields(about=NEW, **change):
    """An invented receipt as a dictionary: a completed, tested, off-target run of the file `about`."""
    doc = {
        "format": receipt.FORMAT,
        "subject": {"workload_digest": "sha256:" + sha(about), "subject_kind": "closure-export",
                    "platform": "linux/amd64"},
        "run": {"completed": True, "exit_status": 0},
        "isolation": {"method": "network-namespace-loopback-only", "non_loopback_interfaces": 0,
                      "outbound_attempt": "refused"},
        "place": {"observed_on": "off-target", "target_id": "secret-board-name"},
        "producer": {"tool": {"name": "secret-lab-tool", "version": "1.2.3"}, "supplier": "operator",
                     "as_of": "2026-12-20", "log_sha256": "ab" * 32},
    }
    for path, value in change.items():
        section, _, key = path.partition("__")
        if key:
            doc[section][key] = value
        else:
            doc[section] = value
    return doc


def raw(about=NEW, **change):
    return json.dumps(fields(about, **change)).encode()


def run(receipt_raw, pin=True, old=OLD, new=NEW, inventory_raw=None):
    return update.assess(old, new, inventory_raw, None, receipt_raw, sha(receipt_raw) if pin is True else pin)


def outcomes(result):
    return {c["id"]: c["outcome"] for c in result["execution_receipt"]["checks"]}


class ReceiptResultTests(unittest.TestCase):
    def test_no_receipt_leaves_version_1_byte_for_byte(self):
        # Bug class: adding the receipt reader changes what every existing caller of `update` receives.
        result = update.assess(OLD, NEW, inventory())
        self.assertEqual(result["format"], "egrit-preflight.update-assessment/1")
        self.assertNotIn("execution_receipt", result)
        self.assertNotIn("execution_receipt", result["inputs"])
        self.assertEqual(result["limitations"], list(update.LIMITATIONS))
        self.assertEqual(hashlib.sha256(SCHEMA_1.read_bytes()).hexdigest(),
                         "687fc92728a2e99783bb62e333a669e76e91e85bea5073859a4a929dbd288412")

    def test_a_valid_bound_receipt_never_becomes_verified_execution(self):
        # Bug class: a document's word turns into Preflight's own finding (the quiet upgrade #282 forbids).
        result = run(raw())
        section = result["execution_receipt"]
        self.assertEqual(result["format"], update.FORMAT_2)
        self.assertEqual(section["state"], "valid")
        self.assertIs(section["execution_verified"], False)
        self.assertIs(result["hardware_verified"], False)
        self.assertEqual(section["evidence"], "declared")
        self.assertEqual(section["claims"], "observed-off-target")
        self.assertEqual(section["sha256"], sha(raw()))
        self.assertEqual(result["inputs"]["execution_receipt"], {"sha256": sha(raw())})
        self.assertEqual(outcomes(result), {"receipt.binding": "PASS", "receipt.completed": "PASS",
                                            "receipt.isolation": "PASS", "receipt.place": "REQUIRES_HARDWARE"})
        self.assertTrue(all(c["evidence"] == "declared" for c in section["checks"]))
        self.assertIn("receipt.place", result["requires_hardware"])

    def test_the_place_never_passes_and_a_receipt_never_raises_a_result(self):
        # Bug class: a receipt raises an assessment, or a stated place is counted as a pass.
        order = ["FAIL", "UNKNOWN", "PASS"]
        for place in ("target", "off-target"):
            for record in (None, inventory(), inventory(available=1)):
                with self.subTest(place=place, inventory=record is not None):
                    without = update.assess(OLD, NEW, record)["overall"]
                    result = run(raw(place__observed_on=place), inventory_raw=record)
                    self.assertNotEqual(outcomes(result)["receipt.place"], "PASS")
                    self.assertLessEqual(order.index(result["overall"]), order.index(without))
        # The update's own checks all pass with this inventory, so only the receipt decides the difference.
        self.assertEqual(update.assess(OLD, NEW, inventory())["overall"], "PASS")
        on_target = run(raw(place__observed_on="target"), inventory_raw=inventory())
        self.assertEqual(on_target["execution_receipt"]["claims"], "observed-on-target")
        self.assertEqual(outcomes(on_target)["receipt.place"], "UNKNOWN")
        self.assertEqual(on_target["overall"], "UNKNOWN")
        self.assertNotIn("receipt.place", on_target["requires_hardware"])
        self.assertIs(on_target["hardware_verified"], False)
        off_target = run(raw(), inventory_raw=inventory())
        self.assertEqual(off_target["overall"], "PASS")
        self.assertEqual(off_target["requires_hardware"], ["receipt.place"])

    def test_each_check_met_not_met_and_absent(self):
        # Bug class: a failed or untested run is reported as met.
        cases = [
            ("receipt.completed", {"run": {"completed": True, "exit_status": 1}}, "FAIL"),
            ("receipt.completed", {"run": {"completed": True, "exit_status": 255}}, "FAIL"),
            ("receipt.completed", {"run": {"completed": False, "exit_status": None}}, "FAIL"),
            ("receipt.isolation", {"isolation__non_loopback_interfaces": 1}, "FAIL"),
            ("receipt.isolation", {"isolation__outbound_attempt": "succeeded"}, "FAIL"),
            ("receipt.isolation", {"isolation__outbound_attempt": "unreachable"}, "PASS"),
            ("receipt.isolation", {"isolation__outbound_attempt": "not-attempted"}, "UNKNOWN"),
            ("receipt.isolation", {"isolation__outbound_attempt": "not-attempted",
                                   "isolation__non_loopback_interfaces": 2}, "FAIL"),
            ("receipt.isolation", {"isolation__method": "container-network-none"}, "PASS"),
        ]
        for check_id, change, expected in cases:
            with self.subTest(check=check_id, change=change):
                result = run(raw(**change), inventory_raw=inventory())
                self.assertEqual(outcomes(result)[check_id], expected)
                self.assertEqual(result["overall"], expected)

    def test_without_a_pin_the_binding_is_unknown(self):
        # Bug class: an unpinned receipt is treated as the one the caller expected.
        result = run(raw(), pin=None)
        self.assertEqual(outcomes(result)["receipt.binding"], "UNKNOWN")
        self.assertIs(result["execution_receipt"]["pinned"], False)
        self.assertEqual(result["overall"], "UNKNOWN")
        self.assertEqual(run(raw(), pin="sha256:" + sha(raw()))["execution_receipt"]["pinned"], True)

    def test_a_receipt_only_lowers_the_update_result(self):
        # Bug class: the receipt's checks replace the update's own, hiding a failed update check.
        short = inventory(available=1)
        self.assertEqual(update.assess(OLD, NEW, short)["overall"], "FAIL")
        with_receipt = run(raw(), inventory_raw=short)
        self.assertEqual(with_receipt["overall"], "FAIL")
        self.assertEqual(with_receipt["checks"], update.assess(OLD, NEW, short)["checks"])

    def test_no_name_from_the_receipt_reaches_the_result(self):
        # Bug class: a board name, tool name or log digest from the receipt is copied into shared evidence.
        text = json.dumps(run(raw()))
        for secret in ("secret-board-name", "secret-lab-tool", "1.2.3", "ab" * 32, "linux/amd64", "2026-12-20"):
            self.assertNotIn(secret, text)

    def test_identical_inputs_give_identical_bytes(self):
        self.assertEqual(json.dumps(run(raw())), json.dumps(run(raw())))

    def test_a_manifest_takes_a_receipt_for_an_image_manifest(self):
        new = OLD_MANIFEST + b"extra all 1:2.0-r1\n"
        good = raw(new, subject__subject_kind="image-manifest")
        self.assertEqual(run(good, old=OLD_MANIFEST, new=new)["kind"], update.YOCTO)
        with self.assertRaisesRegex(update.Refused, "subject kind"):
            run(raw(new), old=OLD_MANIFEST, new=new)


class ReceiptRefusalTests(unittest.TestCase):
    def refused(self, receipt_raw, reason, pin=True):
        with self.assertRaisesRegex(update.Refused, reason):
            run(receipt_raw, pin=pin)

    def test_an_unbound_receipt_is_refused(self):
        # Bug class: a receipt about other bytes, or other than the pinned one, is assessed.
        self.refused(raw(OLD), "subject digest is not the candidate")
        self.refused(raw(), "disagrees with the pin", pin="0" * 64)
        self.refused(raw(), "not a SHA-256 digest", pin="ABC")
        self.refused(raw(), "not a SHA-256 digest", pin="sha256:" + "A" * 64)
        self.refused(raw(subject__subject_kind="artifact"), "subject kind")
        self.refused(raw(subject__subject_kind="image-manifest"), "subject kind")
        with self.assertRaisesRegex(update.Refused, "needs --execution-receipt"):
            update.assess(OLD, NEW, None, None, None, "0" * 64)

    def test_malformed_receipts_are_refused(self):
        # Bug class: a receipt the format does not define is read loosely.
        good = raw()
        text = good.decode()
        cases = [
            (b"not json", "not valid JSON"),
            (b"[]", "not an object"),
            (text.replace('"run":', '"run": {}, "run":', 1).encode(), "repeated field"),
            (text.replace("true", "NaN", 1).encode(), "not valid JSON"),
            (raw(format="egrit-preflight.execution-receipt/2"), "format is not"),
            (json.dumps(dict(fields(), extra=1)).encode(), "does not define"),
            (raw(run__signal=9), "does not define"),
            (raw(producer__name="A Person"), "does not define"),
            (json.dumps({k: v for k, v in fields().items() if k != "place"}).encode(), "lacks a required field"),
            (raw(place={"target_id": None}), "lacks a required field"),
            (raw(isolation={"method": "container-network-none", "non_loopback_interfaces": 0}),
             "lacks a required field"),
            (raw(subject="x"), "not an object"),
            (raw(subject__workload_digest=sha(NEW)), "'workload_digest' is malformed"),
            (raw(subject__workload_digest="sha256:" + sha(NEW).upper()), "'workload_digest' is malformed"),
            (raw(subject__subject_kind="container"), "listed words"),
            (raw(subject__platform="Linux ARM"), "'platform' is malformed"),
            (raw(run__completed="yes"), "not true or false"),
            (raw(run__completed=1), "not true or false"),
            (raw(run__exit_status=256), "exit status from 0 to 255"),
            (raw(run__exit_status=-1), "exit status from 0 to 255"),
            (raw(run__exit_status=True), "exit status from 0 to 255"),
            (raw(run__exit_status=0.0), "exit status from 0 to 255"),
            (raw(isolation__method="firewall"), "listed words"),
            (raw(isolation__non_loopback_interfaces=-1), "count from 0"),
            (raw(isolation__non_loopback_interfaces=False), "count from 0"),
            (raw(isolation__non_loopback_interfaces=65536), "count from 0"),
            (raw(isolation__outbound_attempt="blocked"), "listed words"),
            (raw(place__observed_on="lab"), "listed words"),
            (raw(place__observed_on=None), "listed words"),
            (raw(place__target_id=""), "'target_id'"),
            (raw(place__target_id="x" * 129), "'target_id'"),
            (raw(place__target_id="a\nb"), "'target_id'"),
            (raw(place__target_id=7), "'target_id'"),
            (raw(producer__tool={"name": "t"}), "lacks a required field"),
            (raw(producer__tool={"name": "a b", "version": "1"}), "'tool.name' is malformed"),
            (raw(producer__supplier="Jane"), "listed words"),
            (raw(producer__as_of="2026-02-30"), "not a real calendar date"),
            (raw(producer__as_of="20 December"), "'as_of' is malformed"),
            (raw(producer__log_sha256="xyz"), "'log_sha256' is malformed"),
        ]
        for bad, reason in cases:
            with self.subTest(reason=reason, bad=bad[:60]):
                self.refused(bad, reason, pin=None)

    def test_conflicting_run_fields_are_refused(self):
        # Bug class: a receipt that contradicts itself is read as whichever half suits.
        self.refused(raw(run={"completed": False, "exit_status": 0}), "cannot carry an exit status")
        self.refused(raw(run={"completed": True, "exit_status": None}), "needs an exit status")

    def test_the_size_limit_is_exact(self):
        # Bug class: an oversized receipt is read, or one at the limit is refused.
        self.assertEqual(receipt.MAX_BYTES, 1024 * 1024)
        base = raw()
        at_limit = base + b" " * (receipt.MAX_BYTES - len(base))
        self.assertEqual(run(at_limit)["execution_receipt"]["state"], "valid")
        self.refused(at_limit + b" ", "at most 1048576 bytes")

    def test_an_optional_log_digest_may_be_left_out(self):
        doc = fields()
        del doc["producer"]["log_sha256"]
        self.assertEqual(run(json.dumps(doc).encode())["execution_receipt"]["state"], "valid")
        self.assertEqual(run(raw(place__target_id=None))["execution_receipt"]["state"], "valid")


class ReceiptCliTests(unittest.TestCase):
    def run_cli(self, files, *extra):
        with tempfile.TemporaryDirectory() as tmp:
            argv = ["update"]
            for flag, data in files.items():
                path = os.path.join(tmp, flag.strip("-") + ".dat")
                Path(path).write_bytes(data)
                argv += [flag, path]
            out, err = io.StringIO(), io.StringIO()
            code = cli.main(argv + list(extra), out=out, err=err)
            return code, out.getvalue(), err.getvalue()

    def test_cli_reads_a_receipt_and_exit_follows_its_checks(self):
        # Bug class: the exit status ignores the receipt, so a failed run exits 0.
        files = {"--from": OLD, "--to": NEW, "--inventory": inventory(), "--execution-receipt": raw()}
        code, out, err = self.run_cli(files, "--execution-receipt-pin", sha(raw()))
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(json.loads(out)["format"], update.FORMAT_2)
        self.assertEqual(self.run_cli(files, "--strict")[0], 3)
        failed = dict(files, **{"--execution-receipt": raw(run={"completed": True, "exit_status": 2})})
        self.assertEqual(self.run_cli(failed)[0], 1)

    def test_cli_refuses_with_exit_2_and_no_assessment(self):
        files = {"--from": OLD, "--to": NEW, "--execution-receipt": raw(OLD)}
        code, out, err = self.run_cli(files)
        self.assertEqual((code, out), (2, ""))
        self.assertIn("no assessment was produced", err)
        code, out, err = self.run_cli({"--from": OLD, "--to": NEW}, "--execution-receipt-pin", "0" * 64)
        self.assertEqual((code, out), (2, ""))
        self.assertIn("needs --execution-receipt", err)
        code, out, err = self.run_cli({"--from": OLD, "--to": NEW, "--execution-receipt": raw()},
                                      "--execution-receipt-pin", "1" * 64)
        self.assertEqual((code, out), (2, ""))

    def test_cli_refuses_a_link_a_directory_and_a_missing_receipt(self):
        # Bug class: a receipt that is not the named regular file is followed or read.
        with tempfile.TemporaryDirectory() as tmp:
            paths = {}
            for name, data in (("old", OLD), ("new", NEW), ("real", raw())):
                paths[name] = os.path.join(tmp, name)
                Path(paths[name]).write_bytes(data)
            link = os.path.join(tmp, "link")
            os.symlink(paths["real"], link)
            fifo = os.path.join(tmp, "fifo")
            os.mkfifo(fifo)
            for bad in (link, fifo, tmp, os.path.join(tmp, "absent")):
                with self.subTest(bad=os.path.basename(bad)):
                    out, err = io.StringIO(), io.StringIO()
                    code = cli.main(["update", "--from", paths["old"], "--to", paths["new"],
                                     "--execution-receipt", bad], out=out, err=err)
                    self.assertEqual((code, out.getvalue()), (2, ""))
                    self.assertIn("--execution-receipt", err.getvalue())
            out = io.StringIO()
            self.assertEqual(cli.main(["update", "--from", paths["old"], "--to", paths["new"],
                                       "--execution-receipt", paths["real"]], out=out, err=io.StringIO()), 0)


@unittest.skipIf(Draft202012Validator is None, "needs the jsonschema package (installed in the CI verifier job)")
class ReceiptSchemaTests(unittest.TestCase):
    def setUp(self):
        Draft202012Validator.check_schema(SCHEMA_2)
        self.validator = Draft202012Validator(SCHEMA_2)

    def results(self):
        changes = [{}, {"place__observed_on": "target"}, {"isolation__outbound_attempt": "not-attempted"},
                   {"run": {"completed": True, "exit_status": 3}}, {"isolation__non_loopback_interfaces": 1}]
        for change in changes:
            for pin in (True, None):
                for record in (None, inventory(), inventory(available=1)):
                    yield run(raw(**change), pin=pin, inventory_raw=record)
        new = OLD_MANIFEST + b"extra all 1:2.0-r1\n"
        yield run(raw(new, subject__subject_kind="image-manifest"), old=OLD_MANIFEST, new=new)

    def test_every_producer_result_validates(self):
        count = 0
        for result in self.results():
            count += 1
            self.assertEqual([e.message for e in self.validator.iter_errors(result)], [])
        self.assertEqual(count, 31)

    def test_forged_results_are_refused(self):
        # Bug class: an edited result claims more than a receipt can give and still passes the schema.
        good = run(raw())
        self.assertTrue(self.validator.is_valid(good))

        def forged(change):
            doc = copy.deepcopy(good)
            change(doc)
            return doc

        def check(doc, check_id):
            return next(c for c in doc["execution_receipt"]["checks"] if c["id"] == check_id)

        cases = {
            "execution verified": lambda d: d["execution_receipt"].update(execution_verified=True),
            "hardware verified": lambda d: d.update(hardware_verified=True),
            "observed evidence": lambda d: d["execution_receipt"].update(evidence="observed"),
            "overall pass over an unknown check": lambda d: d.update(overall="PASS"),
            "overall fail with no failed check": lambda d: d.update(overall="FAIL"),
            "place passes": lambda d: check(d, "receipt.place").update(outcome="PASS"),
            "place unknown for an off-target claim": lambda d: check(d, "receipt.place").update(outcome="UNKNOWN",
                                                                                            evidence="none"),
            "place left out of requires_hardware": lambda d: d.update(requires_hardware=[]),
            "on-target claim over an off-target check": lambda d: d["execution_receipt"].update(
                claims="observed-on-target"),
            "binding passes without a pin": lambda d: d["execution_receipt"].update(pinned=False),
            "binding fails": lambda d: check(d, "receipt.binding").update(outcome="FAIL"),
            "observed check": lambda d: check(d, "receipt.completed").update(evidence="observed"),
            "a failed check with overall unknown": lambda d: check(d, "receipt.completed").update(outcome="FAIL"),
            "a check dropped": lambda d: d["execution_receipt"]["checks"].pop(),
            "checks reordered": lambda d: d["execution_receipt"]["checks"].reverse(),
            "an update check among the receipt's": lambda d: check(d, "receipt.completed").update(
                id="update.rollback"),
            "another state": lambda d: d["execution_receipt"].update(state="absent"),
            "section removed": lambda d: d.pop("execution_receipt"),
            "version 1 name": lambda d: d.update(format="egrit-preflight.update-assessment/1"),
            "a name added": lambda d: d["execution_receipt"].update(target_id="board"),
            "input digest removed": lambda d: d["inputs"].pop("execution_receipt"),
        }
        for name, change in cases.items():
            with self.subTest(case=name):
                self.assertFalse(self.validator.is_valid(forged(change)))

    def test_version_1_schema_refuses_a_version_2_result(self):
        old = Draft202012Validator(json.loads(SCHEMA_1.read_text(encoding="utf-8")))
        self.assertFalse(old.is_valid(run(raw())))
        self.assertTrue(old.is_valid(update.assess(OLD, NEW)))


if __name__ == "__main__":
    unittest.main()
