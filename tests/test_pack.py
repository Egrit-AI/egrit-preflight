"""Target-record packs: format, digest, pin, validity dates and selection, all offline."""

import datetime
import hashlib
import io
import json
import os
import socket
import tempfile
import unittest
from unittest import mock

from egrit_preflight import cli, outcomes as o, pack
from egrit_preflight.image import load_target, load_target_input

from egrit_preflight.image import inspect_image

from .fakes import FakeRunner, image_inspect, ok

NOW = datetime.datetime(2026, 12, 15, tzinfo=datetime.timezone.utc)
RECORD = {"name": "JetPack 6.2 (declared)", "architecture": "aarch64", "status": "declared",
          "software": {"jetpack": "6.2", "jetson_linux": "36.4.3"}, "runtimes": {"cuda": "12.6", "tensorrt": "10.3"}}


def make(**over):
    body = {"format": pack.FORMAT, "pack_id": "example-pack", "issued_at": "2026-12-01T00:00:00Z",
            "expires_at": "2027-03-01T00:00:00Z",
            "records": [{"id": "jetpack-6.2", "record": RECORD},
                        {"id": "jetpack-7.2", "record": dict(RECORD, software={"jetpack": "7.2"})}]}
    body.update(over)
    return pack.seal(body)


class Files(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)

    def write(self, value, name="pack.json"):
        path = os.path.join(self.dir.name, name)
        data = value if isinstance(value, bytes) else json.dumps(value).encode()
        with open(path, "wb") as f:
            f.write(data)
        return path, data


class CheckPack(Files):
    def refused(self, value, reason, **kw):
        with self.assertRaises(pack.PackRefused) as ctx:
            pack.check_pack(value, now=kw.pop("now", NOW), **kw)
        self.assertEqual(ctx.exception.reason, reason)

    def test_a_sealed_pack_is_usable_offline(self):
        # Prevents a loader that needs the network: sockets are refused for the whole load.
        path, _ = self.write(make())
        with mock.patch.object(socket, "socket", side_effect=AssertionError("network used")):
            loaded, _ = pack.load_pack(path, now=NOW)
        self.assertEqual([e["id"] for e in loaded["records"]], ["jetpack-6.2", "jetpack-7.2"])

    def test_ambiguous_members_refused_before_digest_or_pin(self):
        clean = json.dumps(make(expires_at="2099-01-01T00:00:00Z"), ensure_ascii=True).encode()
        for payload in (clean.replace(b'"pack_id":', b'"pack_id": "other", "pack_id":', 1),
                        clean.replace(b'"jetpack":', b'"jetpack": "8.0", "jetpack":', 1),
                        clean.replace(b'"pack_id":', b'"pack_id": "example-pack", "pack_id":', 1),
                        clean.replace(b'"pack_id":', b'"pack_\\u0069d": "other", "pack_id":', 1)):
            path, data = self.write(payload)
            pin = hashlib.sha256(data).hexdigest()
            with self.subTest(receipt=pin, route="load_pack"):
                with self.assertRaises(pack.PackRefused) as refused:
                    pack.load_pack(path, now=NOW, expected_sha256=pin)
                self.assertEqual(refused.exception.reason, "malformed")
            with self.subTest(receipt=pin, route="load_target_input"):
                rec, err, outcome = load_target_input(path, "jetpack-6.2", pin, now=NOW)
                self.assertIsNone(rec)
                self.assertIsNotNone(err)
                self.assertEqual(outcome, o.FAIL)
            with self.subTest(receipt=pin, route="pack CLI"):
                out, err = io.StringIO(), io.StringIO()
                self.assertEqual(cli.main(["pack", path, "--json", "--sha256", pin], out=out, err=err), 1)
                self.assertEqual(json.loads(out.getvalue())["reason"], "malformed")

    def test_ambiguous_standalone_target_is_not_admitted(self):
        clean = json.dumps(RECORD).encode()
        path, _ = self.write(clean.replace(b'"architecture":', b'"architecture": "amd64", "architecture":', 1))
        record, err, outcome = load_target_input(path)
        self.assertIsNone(record)
        self.assertIsNotNone(err)
        self.assertEqual(outcome, o.FAIL)

    def test_a_changed_byte_is_refused_as_digest_mismatch(self):
        # Prevents an altered record being used because only the format was checked.
        changed = make()
        changed["records"][0]["record"]["software"]["jetpack"] = "6.1"
        self.refused(changed, "digest_mismatch")

    def test_a_signature_field_is_not_covered_and_not_trusted(self):
        # Prevents a pack being treated as signed because it carries a field called signature.
        signed = dict(make(), signature="anything")
        self.assertIs(pack.check_pack(signed, now=NOW), signed)
        self.assertNotIn(b"signature", pack.canonical(signed))

    def test_expiry_and_issue_dates_bound_use(self):
        # Prevents an expired pack, or one dated in the future, being read as current.
        self.refused(make(), "expired", now=datetime.datetime(2027, 3, 1, tzinfo=datetime.timezone.utc))
        self.refused(make(), "not_yet_valid", now=datetime.datetime(2026, 11, 30, tzinfo=datetime.timezone.utc))

    def test_a_clock_margin_only_shortens_the_window(self):
        # Prevents a margin for an untrusted clock extending a pack's life.
        late = datetime.datetime(2027, 2, 28, 23, 0, tzinfo=datetime.timezone.utc)
        pack.check_pack(make(), now=late)
        self.refused(make(), "expired", now=late, clock_margin_seconds=3600)
        with self.assertRaises(ValueError):
            pack.check_pack(make(), now=NOW, clock_margin_seconds=-1)

    def test_malformed_shapes_are_refused_with_fixed_reasons(self):
        # Prevents a malformed pack reaching a comparison, or a refusal without a reason a program can read.
        self.refused([], "malformed")
        self.refused(dict(make(), format="other/1"), "format")
        self.refused(make(expires_at="2026-12-01T00:00:00Z"), "malformed")
        self.refused(make(issued_at="1 December"), "malformed")
        self.refused(make(records=[]), "malformed")
        self.refused(make(records=[{"id": "Bad Id", "record": RECORD}]), "malformed")
        self.refused(make(records=[{"id": "a", "record": "text"}]), "malformed")
        self.refused(make(records=[{"id": "a", "record": RECORD}, {"id": "a", "record": RECORD}]), "duplicate_record")
        missing = make()
        del missing["content_sha256"]
        self.refused(missing, "malformed")
        for reason in ("malformed", "format", "duplicate_record", "digest_mismatch", "expired", "not_yet_valid"):
            self.assertIn(reason, pack.REASONS)

    def test_a_pin_is_checked_against_the_file_bytes(self):
        # Prevents a rewritten pack, digest and all, passing when the user pinned the file they were given.
        path, data = self.write(make())
        pin = hashlib.sha256(data).hexdigest()
        pack.load_pack(path, now=NOW, expected_sha256=pin)
        rewritten = make(pack_id="other-pack")
        path2, _ = self.write(rewritten, "other.json")
        with self.assertRaises(pack.PackRefused) as ctx:
            pack.load_pack(path2, now=NOW, expected_sha256=pin)
        self.assertEqual(ctx.exception.reason, "pin_mismatch")

    def test_selection_needs_an_id_when_there_is_more_than_one(self):
        # Prevents the first record of a pack being used silently for a target the user did not name.
        with self.assertRaises(pack.PackRefused) as ctx:
            pack.select(make())
        self.assertEqual(ctx.exception.reason, "record_required")
        with self.assertRaises(pack.PackRefused) as ctx:
            pack.select(make(), "jetpack-9")
        self.assertEqual(ctx.exception.reason, "unknown_record")
        record, origin = pack.select(make(), "jetpack-6.2")
        self.assertEqual(record, RECORD)
        self.assertEqual(origin["expires_at"], "2027-03-01T00:00:00Z")


class TargetInput(Files):
    def test_a_single_record_still_loads_as_before(self):
        # Prevents the pack reader breaking the existing --target input.
        path, _ = self.write(RECORD, "record.json")
        self.assertEqual(load_target(path), (RECORD, None))
        self.assertEqual(load_target_input(path), (RECORD, None, None))

    def test_pack_options_on_a_single_record_are_refused(self):
        # Prevents a pin or an id being ignored, so the user believes a check ran that did not.
        path, _ = self.write(RECORD, "record.json")
        _, err, outcome = load_target_input(path, record_id="jetpack-6.2")
        self.assertEqual(outcome, o.FAIL)
        self.assertIn("one record", err)

    def test_an_expired_pack_reads_unknown_and_an_altered_one_fails(self):
        # Prevents stale evidence reading as wrong, or altered evidence reading as merely stale.
        path, _ = self.write(make())
        later = datetime.datetime(2027, 6, 1, tzinfo=datetime.timezone.utc)
        self.assertEqual(load_target_input(path, "jetpack-6.2", now=later)[2], o.UNKNOWN)
        changed = make()
        changed["expires_at"] = "2099-01-01T00:00:00Z"
        path2, _ = self.write(changed, "changed.json")
        record, err, outcome = load_target_input(path2, "jetpack-6.2", now=NOW)
        self.assertIsNone(record)
        self.assertEqual(outcome, o.FAIL)
        self.assertIn("digest_mismatch", err)
        self.assertEqual(load_target_input(path, "jetpack-6.2", now=NOW), (RECORD, None, None))


class ImageWithAPack(Files):
    def test_an_expired_pack_leaves_every_target_fact_unknown_and_says_why(self):
        # Prevents an expired pack's facts being compared, or the report claiming no target was supplied.
        path, _ = self.write(make())
        runner = FakeRunner([(("docker", "image", "inspect"), ok(image_inspect("arm64", ["L4T_VERSION=36.4.3"])))])
        later = datetime.datetime(2027, 6, 1, tzinfo=datetime.timezone.utc)
        result = inspect_image("nvcr.io/x/y:r36.4.3", path, runner=runner, target_id="jetpack-6.2", now=later)
        checks = {c["id"]: c for c in result["checks"]}
        self.assertEqual(checks["target.record"]["outcome"], o.UNKNOWN)
        for cid in ("target.jetpack", "target.l4t", "runtime.cuda", "runtime.tensorrt"):
            self.assertEqual(checks[cid]["outcome"], o.UNKNOWN)
            self.assertNotIn("No target record supplied", checks[cid]["summary"])
        self.assertNotIn(o.PASS, {checks[c]["outcome"] for c in checks if c.startswith(("target.", "runtime."))})


class ReportIdentity(Files):
    def test_two_entries_of_one_pack_share_the_archive_digest_and_keep_their_own_ids_from_one_read(self):
        # Prevents a report naming the archive but not the entry checked, or hashing a second read of the file.
        from egrit_preflight import report as reportmod, safe
        sealed = make()
        path, data = self.write(sealed)
        archive = "sha256:" + hashlib.sha256(data).hexdigest()
        doctor = {"checks": [], "host": {"os": "linux", "architecture": "x86_64"}, "arm64_execution_mode": "qemu",
                  "binfmt_qemu_aarch64": True, "docker": {}}
        seen = {}
        for rid in ("jetpack-6.2", "jetpack-7.2"):
            runner = FakeRunner([(("docker", "image", "inspect"), ok(image_inspect("arm64")))])
            reads = []
            real = safe.read_small_file

            def counting(p, *a, **k):
                if os.path.abspath(p) == os.path.abspath(path):
                    reads.append(p)
                return real(p, *a, **k)

            with mock.patch.object(safe, "read_small_file", side_effect=counting):
                img = inspect_image("nvcr.io/x/y:r36.4.3", path, runner=runner, target_id=rid, now=NOW)
                rep = reportmod.build_report(doctor, image=img, target_path=path)
            self.assertEqual(len(reads), 1, rid)
            origin = rep["target"]["record"]["pack"]
            self.assertEqual(origin["record_id"], rid)
            self.assertEqual(origin["archive_sha256"], archive)
            self.assertEqual(rep["provenance"]["inputs"]["target_record_sha256"], archive)
            self.assertEqual(origin["content_sha256"], sealed["content_sha256"])
            self.assertNotEqual(origin["content_sha256"], archive.split(":", 1)[1])
            seen[rid] = origin
        self.assertEqual(seen["jetpack-6.2"]["pack_id"], seen["jetpack-7.2"]["pack_id"])
        self.assertEqual(seen["jetpack-6.2"]["expires_at"], "2027-03-01T00:00:00Z")

    def test_the_contract_reader_holds_rule_14(self):
        # Prevents a report whose pack entry names a different file from the one its provenance digest describes.
        import copy
        from egrit_preflight import contract, report as reportmod
        path, _ = self.write(make())
        runner = FakeRunner([(("docker", "image", "inspect"), ok(image_inspect("arm64")))])
        img = inspect_image("nvcr.io/x/y:r36.4.3", path, runner=runner, target_id="jetpack-6.2", now=NOW)
        doctor = {"checks": [], "host": {"os": "linux", "architecture": "x86_64"}, "arm64_execution_mode": "qemu",
                  "binfmt_qemu_aarch64": True, "docker": {}}
        good = json.loads(reportmod.dumps(reportmod.build_report(doctor, image=img, target_path=path)))
        self.assertFalse([p for p in contract.check_report(good) if "pack" in p])
        for change in (lambda d: d["provenance"]["inputs"].update(target_record_sha256="sha256:" + "0" * 64),
                       lambda d: d["target"]["record"]["pack"].pop("expires_at"),
                       lambda d: d["target"]["record"]["pack"].update(record_id="Bad Id")):
            bad = copy.deepcopy(good)
            change(bad)
            self.assertTrue([p for p in contract.check_report(bad) if "pack" in p])

    def test_a_single_record_report_carries_no_pack_identity(self):
        # Prevents a pack field appearing, empty or guessed, on a report made from one record file.
        from egrit_preflight import report as reportmod
        path, data = self.write(RECORD, "record.json")
        runner = FakeRunner([(("docker", "image", "inspect"), ok(image_inspect("arm64")))])
        img = inspect_image("nvcr.io/x/y:r36.4.3", path, runner=runner)
        self.assertNotIn("pack", img["target"])
        doctor = {"checks": [], "host": {"os": "linux", "architecture": "x86_64"}, "arm64_execution_mode": "qemu",
                  "binfmt_qemu_aarch64": True, "docker": {}}
        rep = reportmod.build_report(doctor, image=img, target_path=path)
        self.assertEqual(rep["provenance"]["inputs"]["target_record_sha256"], "sha256:" + hashlib.sha256(data).hexdigest())


class PackCommand(Files):
    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        code = cli.main(list(argv), out=out, err=err)
        return code, out.getvalue()

    def test_the_command_reports_usable_and_refused_packs(self):
        # Prevents the command exiting 0 for a pack it refused.
        future = make(issued_at="2026-01-01T00:00:00Z", expires_at="2099-01-01T00:00:00Z")
        path, _ = self.write(future)
        code, text = self.run_cli("pack", path, "--json")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(text)["records"], ["jetpack-6.2", "jetpack-7.2"])
        code, text = self.run_cli("pack", path, "--record", "jetpack-6.2")
        self.assertEqual((code, json.loads(text)), (0, RECORD))
        old = make(issued_at="2020-01-01T00:00:00Z", expires_at="2020-02-01T00:00:00Z")
        path2, _ = self.write(old, "old.json")
        code, text = self.run_cli("pack", path2, "--json")
        self.assertEqual((code, json.loads(text)["reason"]), (1, "expired"))


if __name__ == "__main__":
    unittest.main()
