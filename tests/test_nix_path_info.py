"""A supplied `nix path-info --json --recursive` export (#197 P1). Synthetic fixtures; Nix is never run."""

import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from egrit_preflight.nix import inspect_closure_paths

APP = "/nix/store/" + "a" * 32 + "-private-workload-1.0"
LIB = "/nix/store/" + "b" * 32 + "-private-runtime-2.0"
LIBC = "/nix/store/" + "c" * 32 + "-private-libc-2.39"


def digest(path):
    return hashlib.sha256(path.encode()).hexdigest()


def info(references, nar_size=None, closure_size=None, **extra):
    entry = {"narHash": "sha256-" + "A" * 43 + "=", "references": references, "signatures": ["key:private-sig"]}
    if nar_size is not None:
        entry["narSize"] = nar_size
    if closure_size is not None:
        entry["closureSize"] = closure_size
    entry.update(extra)
    return entry


def object_form(sizes=True, closure=True):
    return {APP: info([LIB, APP], 100 if sizes else None, 350 if closure else None),
            LIB: info([LIBC], 200 if sizes else None, 250 if closure else None),
            LIBC: info([], 50 if sizes else None, 50 if closure else None)}


class PathInfoExportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.export = self.root / "private-export.json"

    def present(self, *paths):
        for path in paths:
            (self.root / path.lstrip("/")).mkdir(parents=True)

    def inspect(self, data):
        payload = data if isinstance(data, bytes) else json.dumps(data).encode()
        self.export.write_bytes(payload)
        with patch("egrit_preflight.nix.run", side_effect=AssertionError("ran Nix")):
            return inspect_closure_paths(self.export, self.root)

    def test_json_format_2_wrapper_is_read_like_the_object_form(self):
        # The shape Nix 2.34 prints with --json-format 2, seen on a real export on 2026-12-24.
        self.present(APP, LIB, LIBC)
        wrapped = {"info": {path[len("/nix/store/"):]: entry for path, entry in object_form().items()},
                   "storeDir": "/nix/store", "version": 2}
        plain, result = self.inspect(object_form()), self.inspect(wrapped)
        self.assertEqual((result["state"], result["references"], result["entries"]),
                         (plain["state"], plain["references"], plain["entries"]))
        for changed in ({"version": 3}, {"version": True}, {"storeDir": "/gnu/store"}, {"info": []}, {"more": 1}):
            with self.subTest(changed=changed):
                self.assertEqual(self.inspect(dict(wrapped, **changed))["state"], "error")
        name = APP[len("/nix/store/"):]
        for changed, state in (({"version": 2, "storeDir": "/nix/store"}, plain["state"]), ({"version": 1}, "error"),
                               ({"version": True}, "error"), ({"storeDir": "/gnu/store"}, "error"),
                               ({"path": LIB}, "error")):
            with self.subTest(entry=changed):
                info = dict(wrapped["info"], **{name: dict(wrapped["info"][name], **changed)})
                self.assertEqual(self.inspect(dict(wrapped, info=info))["state"], state)

    def test_self_contained_export_with_consistent_sizes(self):
        self.present(APP, LIB, LIBC)
        result = self.inspect(object_form())
        self.assertEqual(result["format"], "nix-path-info-json")
        self.assertEqual(result["scope"], "declared-path-info-export-static-presence")
        self.assertEqual(result["state"], "observed")
        self.assertEqual(result["references"], {
            "state": "self-contained", "listed_paths": 3, "reference_edges": 3, "missing_path_sha256": [],
            "closure_size_check": "consistent", "declared_nar_bytes": 350})
        self.assertEqual([row["path_sha256"] for row in result["entries"]], [digest(p) for p in sorted((APP, LIB, LIBC))])
        # A self-contained declared graph is not runtime completeness, content identity or an offline run.
        self.assertIsNone(result["closure_complete"])
        self.assertFalse(result["byte_identity_verified"])
        self.assertFalse(result["execution_verified"])
        self.assertNotIn("private", json.dumps(result))
        self.assertEqual(result["sha256"], hashlib.sha256(self.export.read_bytes()).hexdigest())

    def test_array_form_with_a_missing_dependency(self):
        self.present(APP, LIB)
        data = [dict(info([LIB], 100), path=APP), dict(info([LIBC], 200), path=LIB)]
        result = self.inspect(data)
        self.assertEqual(result["state"], "incomplete")
        self.assertEqual(result["references"]["state"], "missing")
        self.assertEqual(result["references"]["missing_path_sha256"], [digest(LIBC)])
        self.assertEqual(result["references"]["closure_size_check"], "not-declared")
        self.assertEqual({row["state"] for row in result["entries"]}, {"present"})
        self.assertIn("references paths it does not list", result["reason"])
        self.assertNotIn("private", json.dumps(result))

    def test_missing_reference_and_missing_store_path_are_both_reported(self):
        self.present(APP)
        data = {APP: info([LIB]), LIB: info([LIBC])}
        result = self.inspect(data)
        self.assertEqual(result["state"], "incomplete")
        self.assertIn("not every listed path was observed present", result["reason"])
        self.assertIn("references paths it does not list", result["reason"])

    def test_bare_store_names_are_canonicalised(self):
        self.present(APP, LIB, LIBC)
        data = {path[len("/nix/store/"):]: dict(entry, references=[ref[len("/nix/store/"):]
                                                                    for ref in entry["references"]])
                for path, entry in object_form().items()}
        result = self.inspect(data)
        self.assertEqual(result["state"], "observed")
        self.assertEqual(result["references"]["state"], "self-contained")

    def test_object_form_refuses_a_conflicting_explicit_path_before_store_lookup(self):
        self.present(APP, LIB)
        for explicit in (LIB, "not-a-store-path", None, 1):
            with self.subTest(explicit=explicit), \
                    patch("egrit_preflight.nix._open_nix_directory", side_effect=AssertionError("looked up store path")):
                result = self.inspect({APP: info([], path=explicit)})
                self.assertEqual(result["state"], "error")
                self.assertEqual(result["entries"], [])
                self.assertIsNone(result["references"])
                self.assertFalse(result["execution_verified"])

    def test_object_form_accepts_matching_explicit_path_in_either_spelling(self):
        self.present(APP)
        for explicit in (APP, APP[len("/nix/store/"):]):
            with self.subTest(explicit=explicit):
                result = self.inspect({APP: info([], path=explicit)})
                self.assertEqual(result["state"], "observed")
                self.assertEqual(result["entries"], [{"path_sha256": digest(APP), "state": "present"}])
                self.assertEqual(result["references"]["state"], "self-contained")
                self.assertFalse(result["execution_verified"])

    def test_disagreeing_closure_sizes_leave_the_result_unknown(self):
        self.present(APP, LIB, LIBC)
        data = object_form()
        data[APP]["closureSize"] = 999
        result = self.inspect(data)
        self.assertEqual(result["references"]["closure_size_check"], "inconsistent")
        self.assertEqual(result["state"], "unknown")
        self.assertIn("closure sizes disagree", result["reason"])

    def test_size_check_needs_every_nar_size_and_a_closed_graph(self):
        self.present(APP, LIB, LIBC)
        data = object_form(sizes=False)
        result = self.inspect(data)
        self.assertEqual(result["references"]["closure_size_check"], "unknown")
        self.assertIsNone(result["references"]["declared_nar_bytes"])
        self.assertEqual(result["state"], "observed")
        no_closure = self.inspect(object_form(closure=False))
        self.assertEqual(no_closure["references"]["closure_size_check"], "not-declared")

    def test_store_root_redirect_is_not_followed(self):
        (self.root / "nix").symlink_to("/nix")
        result = self.inspect(object_form())
        self.assertEqual(result["state"], "unknown")
        self.assertEqual({row["state"] for row in result["entries"]}, {"ambiguous"})

    def test_malformed_exports_fail_before_any_store_lookup(self):
        many = {"/nix/store/" + "d" * 32 + f"-p{i}": info([]) for i in range(1025)}
        wide = {"/nix/store/" + "d" * 32 + f"-p{i}": info(["/nix/store/" + "e" * 32 + f"-r{j}" for j in range(70)])
                for i in range(1000)}
        cases = (
            b"{", b"[]", b"{}", b"[null]", b"[1]", b'{"a": NaN}',
            b'{"' + APP.encode() + b'": {"references": []}, "' + APP.encode() + b'": {"references": []}}',
            {APP: None}, {APP: {"narSize": 1}}, {APP: info("not-a-list")}, {APP: info([APP + "/bin/x"])},
            {APP: info([LIB, LIB])}, {"not-a-store-path": info([])}, [{"references": []}],
            [dict(info([]), path=APP), dict(info([]), path=APP)], many, wide,
        )
        for data in cases:
            with self.subTest(data=str(data)[:60]), \
                    patch("egrit_preflight.nix._under", side_effect=AssertionError("looked up store path")):
                result = self.inspect(data)
                self.assertEqual(result["state"], "error")
                self.assertEqual(result["format"], "nix-path-info-json")
                self.assertEqual(result["entries"], [])
                self.assertIsNone(result["references"])
                self.assertNotIn("private", json.dumps(result))

    def test_plain_list_keeps_its_receipt(self):
        self.present(APP)
        result = self.inspect((APP + "\n").encode())
        self.assertEqual((result["format"], result["scope"], result["state"], result["references"]),
                         ("path-list", "declared-path-list-static-presence", "observed", None))
        oversized = self.inspect(b"x" * (1024 * 1024 + 1))
        self.assertEqual(oversized["state"], "error")

    def test_deterministic_receipt(self):
        self.present(APP, LIB)
        first = json.dumps(self.inspect(object_form()), sort_keys=True)
        self.assertEqual(first, json.dumps(self.inspect(object_form()), sort_keys=True))


if __name__ == "__main__":
    unittest.main()
