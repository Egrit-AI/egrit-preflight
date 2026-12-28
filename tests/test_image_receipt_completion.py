"""Synthetic command receipts only; never invokes Docker or a registry."""
import json
import unittest

from egrit_preflight import image
from egrit_preflight.runner import CmdResult

DIGEST = "sha256:" + "a" * 64
ATT = "sha256:" + "b" * 64
REF = "fixture.invalid/image"
LOCAL = [{"Architecture": "arm64", "Os": "linux", "RepoDigests": ["fixture@" + DIGEST],
          "Config": {"Env": ["CUDA_VERSION=12.6"]}}]
INDEX = {"manifests": [{"digest": DIGEST, "platform": {"os": "linux", "architecture": "arm64"}}]}
CONFIG = {"architecture": "arm64", "os": "linux", "config": {"Env": ["CUDA_VERSION=12.6"]}}
FLAGS = ("timed_out", "truncated", "not_found")


def reply(argv, payload, flag=None):
    return CmdResult(list(argv), 0, json.dumps(payload), **({flag: True} if flag else {}))


def outcome(checks, name):
    return next(c["outcome"] for c in checks if c["id"] == name)


class ImageReceiptCompletion(unittest.TestCase):
    def test_local_inspection_needs_complete_receipt(self):
        for flag in (*FLAGS, None):
            with self.subTest(flag=flag):
                result, checks = {"digest": None, "platforms": None, "architecture": None}, []
                image._inspect_manifest(REF, result, checks, lambda argv, timeout: reply(argv, LOCAL, flag),
                                        local_only=True)
                self.assertEqual(outcome(checks, "image.manifest"), "UNKNOWN" if flag else "PASS")
                self.assertEqual(result.get("architecture"), None if flag else "arm64")
                self.assertEqual(result.get("digest"), None if flag else DIGEST)

    def test_local_inspection_rejects_wrong_request_and_malformed_shape(self):
        for local_only in (True, False):
            for variant in ("empty", "unrelated", "different_ref", "different_platform", "mutation",
                            "bool_code", "float_code", "falsey_flag", "none_flag",
                            "bad_stdout", "bad_stderr", "none_result"):
                with self.subTest(local_only=local_only, variant=variant):
                    def runner(argv, timeout):
                        if argv[:3] != ["docker", "image", "inspect"]:
                            self.assertFalse(local_only)
                            return CmdResult(argv, 1)
                        observed = reply(argv, LOCAL)
                        if variant == "empty":
                            observed.argv = []
                        elif variant == "unrelated":
                            observed.argv = ["docker", "info"]
                        elif variant == "different_ref":
                            observed.argv[-1] = "fixture.invalid/other"
                        elif variant == "different_platform":
                            observed.argv = ["docker", "image", "inspect", "--platform", "linux/amd64", REF]
                        elif variant == "mutation":
                            argv[-1] = "fixture.invalid/other"
                            observed.argv = argv
                        elif variant == "bool_code":
                            observed.returncode = False
                        elif variant == "float_code":
                            observed.returncode = 0.0
                        elif variant == "falsey_flag":
                            observed.not_found = 0
                        elif variant == "none_flag":
                            observed.truncated = None
                        elif variant == "bad_stdout":
                            observed.stdout = observed.stdout.encode()
                        elif variant == "bad_stderr":
                            observed.stderr = None
                        elif variant == "none_result":
                            return None
                        return observed
                    result, checks = {"digest": None, "platforms": None, "architecture": None}, []
                    image._inspect_manifest(REF, result, checks, runner, local_only=local_only)
                    self.assertEqual(outcome(checks, "image.manifest"), "UNKNOWN")
                    self.assertEqual(outcome(checks, "image.architecture"), "UNKNOWN")
                    self.assertIsNone(result["architecture"])
                    self.assertIsNone(result["digest"])
                    self.assertNotIn("source", result)
                    self.assertNotIn("declared_dependencies", result)

    def test_local_inspection_retries_and_accepts_exact_success(self):
        for sequence in (list, tuple):
            for retry in (False, True):
                with self.subTest(sequence=sequence, retry=retry):
                    calls = []
                    def runner(argv, timeout):
                        calls.append(tuple(argv))
                        r = reply(argv, LOCAL)
                        r.argv = sequence(argv)
                        if retry and "--platform" not in argv:
                            r.argv = ["docker", "image", "inspect", "fixture.invalid/other"]
                        return r
                    result, checks = {"digest": None, "platforms": None, "architecture": None}, []
                    image._inspect_manifest(REF, result, checks, runner, local_only=True)
                    self.assertEqual(outcome(checks, "image.manifest"), "PASS")
                    self.assertEqual(outcome(checks, "image.architecture"), "PASS")
                    self.assertEqual(result["digest"], DIGEST)
                    self.assertEqual(result["declared_dependencies"]["env"]["CUDA_VERSION"], "12.6")
                    self.assertEqual(len(calls), 2 if retry else 1)

    def test_failed_registry_detail_does_not_borrow_local_or_raise(self):
        for remote, expected in ((None, "no output"), (0, "no output"),
                                 (b"invalid", "no output"), ("  ", "no output"),
                                 ("remote failure", "remote failure")):
            with self.subTest(remote=remote):
                def runner(argv, timeout):
                    if argv[:3] == ["docker", "image", "inspect"]:
                        return CmdResult(list(argv), 1, stderr="unrelated local diagnostic")
                    return CmdResult(list(argv), 1, stderr=remote)
                result, checks = {"digest": None, "platforms": None, "architecture": None}, []
                image._inspect_manifest(REF, result, checks, runner)
                manifest = next(c for c in checks if c["id"] == "image.manifest")
                self.assertEqual(manifest["outcome"], "UNKNOWN")
                self.assertEqual(manifest["detail"], expected)
                self.assertNotIn("unrelated local", json.dumps(manifest, default=str))

    def test_registry_receipts_are_typed_and_bound_for_every_query(self):
        index = {"manifests": INDEX["manifests"] + [{"digest": ATT, "annotations": {
            "vnd.docker.reference.digest": DIGEST, "vnd.docker.reference.type": image.ATTESTATION_TYPE}}]}
        attestation = {"layers": [{"annotations": {image.PREDICATE_KEY: "https://spdx.dev/Document"}}]}
        payloads = {"raw": INDEX, "config": CONFIG, "index": INDEX,
                    "attestation": attestation, "tags": {"layers": []}}
        variants = ("bool_code", "float_code", "timed_out", "truncated", "not_found_flag",
                    "bad_stdout", "bad_stderr", "empty_argv", "wrong_ref", "wrong_format",
                    "nontext_argv", "mutation", "none_result", "missing_flag", "bad_argv_type",
                    "list", "tuple")
        for path, payload in payloads.items():
            for variant in variants:
                with self.subTest(path=path, variant=variant):
                    def runner(argv, timeout):
                        if argv[:3] == ["docker", "image", "inspect"]:
                            return CmdResult(list(argv), 1, stderr="unrelated local diagnostic")
                        observed = reply(argv, payload)
                        if variant == "bool_code":
                            observed.returncode = False
                        elif variant == "float_code":
                            observed.returncode = 0.0
                        elif variant == "timed_out":
                            observed.timed_out = None
                        elif variant == "truncated":
                            observed.truncated = 0
                        elif variant == "not_found_flag":
                            observed.not_found = ""
                        elif variant == "bad_stdout":
                            observed.stdout = observed.stdout.encode()
                        elif variant == "bad_stderr":
                            observed.stderr = None
                        elif variant == "empty_argv":
                            observed.argv = []
                        elif variant == "wrong_ref":
                            observed.argv[-1] = "fixture.invalid/other"
                        elif variant == "wrong_format":
                            observed.argv = ["docker", "buildx", "imagetools", "inspect",
                                             "--format", "invented", argv[-1]]
                        elif variant == "nontext_argv":
                            observed.argv[-1] = None
                        elif variant == "mutation":
                            argv[-1] = "fixture.invalid/other"
                            observed.argv = argv
                        elif variant == "none_result":
                            return None
                        elif variant == "missing_flag":
                            del observed.truncated
                            # A SimpleNamespace does not inherit the dataclass field's default.
                            from types import SimpleNamespace
                            observed = SimpleNamespace(**vars(observed))
                        elif variant == "bad_argv_type":
                            observed.argv = " ".join(argv)
                        elif variant == "tuple":
                            observed.argv = tuple(argv)
                        return observed

                    valid = variant in ("list", "tuple")
                    result, checks = {"digest": None, "platforms": None, "architecture": None}, []
                    if path == "raw":
                        got = image._inspect_manifest(REF, result, checks, runner)
                        self.assertEqual(outcome(checks, "image.manifest"), "PASS" if valid else "UNKNOWN")
                        self.assertEqual(got, INDEX if valid else None)
                        if not valid:
                            self.assertEqual(outcome(checks, "image.architecture"), "UNKNOWN")
                            self.assertIsNone(result["digest"])
                            self.assertIsNone(result["architecture"])
                            self.assertNotIn("source", result)
                            self.assertNotIn("declared_dependencies", result)
                            manifest = next(c for c in checks if c["id"] == "image.manifest")
                            self.assertNotIn("command", manifest)
                            self.assertEqual(manifest["detail"], "no output")
                    elif path == "config":
                        cfg, command = image._registry_config(REF, runner)
                        self.assertEqual(cfg, CONFIG if valid else None)
                        if not valid:
                            self.assertIsNone(command)
                    elif path == "index":
                        self.assertEqual(image._fetch_index(REF, runner), INDEX if valid else None)
                    elif path == "attestation":
                        image._provenance(REF, index, result, checks, runner)
                        self.assertEqual(outcome(checks, "image.sbom"), "PASS" if valid else "UNKNOWN")
                        self.assertEqual(bool(result["provenance"]["attestations"]), valid)
                    else:
                        result.update(source="local image", digest=DIGEST)
                        prov = {"attestations": []}
                        self.assertEqual(image._tag_artifacts(REF, result, prov, checks, runner), valid)
                        self.assertEqual(bool(prov["attestations"]), valid)

    def test_bound_registry_missing_cli_and_ordinary_failure_keep_diagnostics(self):
        for not_found in (False, True):
            with self.subTest(not_found=not_found):
                def runner(argv, timeout):
                    if argv[:3] == ["docker", "image", "inspect"]:
                        return CmdResult(list(argv), 1, stderr="unrelated local diagnostic")
                    return CmdResult(list(argv), 1, stderr="remote failure", not_found=not_found)
                result, checks = {"digest": None, "platforms": None, "architecture": None}, []
                image._inspect_manifest(REF, result, checks, runner)
                manifest = next(c for c in checks if c["id"] == "image.manifest")
                self.assertEqual(manifest["outcome"], "UNKNOWN")
                if not_found:
                    self.assertIn("Docker CLI is missing", manifest["summary"])
                else:
                    self.assertEqual(manifest["detail"], "remote failure")
                    self.assertEqual(manifest["command"]["argv"][-1], REF)
                self.assertNotIn("unrelated local", json.dumps(manifest))
                self.assertNotIn("source", result)

    def test_registry_raw_requires_a_json_object_before_observing_metadata(self):
        malformed = ("", "  ", "invented non-JSON", '{"x":', "[]", "null",
                     '"invented"', "42", "true")
        for raw in malformed:
            for pinned in (None, DIGEST):
                for available_config in (False, True):
                    with self.subTest(raw=raw, pinned=pinned, available_config=available_config):
                        calls = []
                        def runner(argv, timeout):
                            calls.append(tuple(argv))
                            if argv[:3] == ["docker", "image", "inspect"]:
                                return CmdResult(list(argv), 1)
                            if "--format" in argv:
                                return reply(argv, CONFIG) if available_config else CmdResult(list(argv), 1)
                            return CmdResult(list(argv), 0, raw)
                        result = {"digest": pinned, "architecture": None, "platforms": None}
                        checks = []
                        got = image._inspect_manifest(REF, result, checks, runner)
                        self.assertIsNone(got)
                        self.assertEqual(outcome(checks, "image.manifest"), "UNKNOWN")
                        self.assertEqual(outcome(checks, "image.architecture"), "UNKNOWN")
                        self.assertEqual(result["digest"], pinned)
                        self.assertIsNone(result["architecture"])
                        self.assertIsNone(result["platforms"])
                        self.assertNotIn("source", result)
                        self.assertNotIn("digest_note", result)
                        self.assertNotIn("declared_dependencies", result)
                        self.assertEqual(len(calls), 3)
                        self.assertFalse(any("--format" in c for c in calls))

    def test_registry_raw_valid_objects_keep_existing_inspection_paths(self):
        for obj, index in ((INDEX, True), ({}, False), ({"schemaVersion": 2}, False)):
            for pinned in (None, DIGEST):
                for available_config in (False, True):
                    with self.subTest(obj=obj, pinned=pinned, available_config=available_config):
                        calls = []
                        raw = json.dumps(obj)
                        def runner(argv, timeout):
                            calls.append(tuple(argv))
                            if argv[:3] == ["docker", "image", "inspect"]:
                                return CmdResult(list(argv), 1)
                            if "--format" in argv:
                                return reply(argv, CONFIG) if available_config else CmdResult(list(argv), 1)
                            return CmdResult(list(argv), 0, raw)
                        result = {"digest": pinned, "architecture": None, "platforms": None}
                        checks = []
                        self.assertEqual(image._inspect_manifest(REF, result, checks, runner), obj)
                        self.assertEqual(outcome(checks, "image.manifest"), "PASS")
                        self.assertEqual(result["source"], "registry manifest")
                        import hashlib
                        self.assertEqual(result["digest"], pinned or
                                         "sha256:" + hashlib.sha256(raw.encode()).hexdigest())
                        self.assertEqual(result["architecture"], "arm64" if index or available_config else None)
                        self.assertEqual(len(calls), 3 if index else 4)

    def test_registry_json_rejects_repeated_decoded_members_at_every_query(self):
        index = {"manifests": INDEX["manifests"] + [{"digest": ATT, "annotations": {
            "vnd.docker.reference.digest": DIGEST, "vnd.docker.reference.type": image.ATTESTATION_TYPE}}]}
        attestation = {"layers": [{"annotations": {image.PREDICATE_KEY: "https://spdx.dev/Document"}}]}
        valid = {"raw": json.dumps(INDEX), "config": json.dumps(CONFIG), "index": json.dumps(INDEX),
                 "attestation": json.dumps(attestation), "tags": '{"layers":[]}'}
        # Each last-wins body still parses as a plausible positive response. Even equal or escaped
        # equivalent names are ambiguous between readers, and nested members are covered.
        duplicate = {
            "raw": ('{"manifests":[],"manifests":' + json.dumps(INDEX["manifests"]) + '}',
                    '{"manifests":[{"platform":{"os":"linux","architecture":"amd64","architecture":"arm64"}}]}',
                    '{"manifests":[{"platform":{"os":"linux","architecture":"amd64","architectur\\u0065":"arm64"}}]}',
                    '{"manifests":' + json.dumps(INDEX["manifests"]) + ',"manifests":' +
                    json.dumps(INDEX["manifests"]) + '}'),
            "config": ('{"architecture":"amd64","architecture":"arm64","config":{}}',
                       '{"architecture":"amd64","architectur\\u0065":"arm64","config":{}}',
                       '{"architecture":"arm64","architecture":"arm64","config":{}}',
                       '{"architecture":"arm64","config":{"Env":[],"Env":["CUDA_VERSION=12.6"]}}'),
            "attestation": ('{"layers":[],"layers":' + json.dumps(attestation["layers"]) + '}',
                            '{"layers":[{"annotations":{"in-toto.io/predicate-type":"invented",'
                            '"in-toto.io/predicate-type":"https://spdx.dev/Document"}}]}',
                            '{"layers":' + json.dumps(attestation["layers"]) + ',"lay\\u0065rs":' +
                            json.dumps(attestation["layers"]) + '}',
                            '{"layers":' + json.dumps(attestation["layers"]) + ',"layers":' +
                            json.dumps(attestation["layers"]) + '}'),
            "tags": ('{"layers":[],"layers":[]}', '{"layers":[{"digest":"a","digest":"b"}]}',
                     '{"layers":[],"lay\\u0065rs":[]}', '{"label":"a","label":"b"}'),
        }
        duplicate["index"] = duplicate["raw"]
        for path in valid:
            for raw, accepted in [(valid[path], True)] + [(value, False) for value in duplicate[path]]:
                for pinned in (None, DIGEST):
                    with self.subTest(path=path, raw=raw, accepted=accepted, pinned=pinned):
                        calls = []
                        def runner(argv, timeout):
                            calls.append(tuple(argv))
                            if argv[:3] == ["docker", "image", "inspect"]:
                                return CmdResult(list(argv), 1)
                            return CmdResult(list(argv), 0, raw)
                        result, checks = {"digest": pinned, "platforms": None, "architecture": None}, []
                        if path == "raw":
                            got = image._inspect_manifest(REF, result, checks, runner)
                            self.assertEqual(outcome(checks, "image.manifest"), "PASS" if accepted else "UNKNOWN")
                            self.assertEqual(got, INDEX if accepted else None)
                            if not accepted:
                                self.assertEqual(outcome(checks, "image.architecture"), "UNKNOWN")
                                self.assertEqual(result["digest"], pinned)
                                self.assertIsNone(result["architecture"])
                                self.assertNotIn("source", result)
                                self.assertNotIn("declared_dependencies", result)
                                self.assertFalse(any("--format" in c for c in calls))
                                self.assertEqual(len(calls), 3)
                        elif path == "config":
                            cfg, _ = image._registry_config(REF, runner)
                            self.assertEqual(cfg, CONFIG if accepted else None)
                        elif path == "index":
                            self.assertEqual(image._fetch_index(REF, runner), INDEX if accepted else None)
                        elif path == "attestation":
                            image._provenance(REF, index, result, checks, runner)
                            self.assertEqual(outcome(checks, "image.sbom"), "PASS" if accepted else "UNKNOWN")
                            self.assertEqual(bool(result["provenance"]["attestations"]), accepted)
                        else:
                            result.update(source="local image", digest=DIGEST)
                            prov = {"attestations": []}
                            self.assertEqual(image._tag_artifacts(REF, result, prov, checks, runner), accepted)
                            self.assertEqual(bool(prov["attestations"]), accepted)

    def test_registry_index_and_config_need_complete_receipts(self):
        for flag in (*FLAGS, None):
            with self.subTest(flag=flag):
                def runner(argv, timeout):
                    if argv[1:3] == ["image", "inspect"]:
                        return CmdResult(argv, 1)
                    return reply(argv, INDEX, flag)
                result, checks = {"digest": None, "platforms": None, "architecture": None}, []
                got = image._inspect_manifest(REF, result, checks, runner)
                self.assertEqual(outcome(checks, "image.manifest"), "UNKNOWN" if flag else "PASS")
                self.assertEqual(got, None if flag else INDEX)
    def test_registry_fetches_need_complete_receipts(self):
        for flag in (*FLAGS, None):
            with self.subTest(flag=flag, path="index"):
                self.assertEqual(image._fetch_index(REF, lambda argv, timeout: reply(argv, INDEX, flag)),
                                 None if flag else INDEX)
            with self.subTest(flag=flag, path="config"):
                cfg, _ = image._registry_config(REF, lambda argv, timeout: reply(argv, CONFIG, flag))
                self.assertEqual(cfg, None if flag else CONFIG)

    def test_attestation_receipts_do_not_promote_failed_captures(self):
        index = {"manifests": INDEX["manifests"] + [{"digest": ATT, "annotations": {
            "vnd.docker.reference.digest": DIGEST, "vnd.docker.reference.type": image.ATTESTATION_TYPE}}]}
        payload = {"layers": [{"annotations": {image.PREDICATE_KEY: "https://spdx.dev/Document"}}]}
        for flag in (*FLAGS, None):
            with self.subTest(flag=flag):
                result, checks = {"source": "local image", "digest": DIGEST}, []
                image._provenance(REF, index, result, checks,
                                  lambda argv, timeout: reply(argv, payload, flag))
                self.assertEqual(outcome(checks, "image.sbom"), "UNKNOWN" if flag else "PASS")
    def test_digest_tag_receipts_do_not_promote_failed_captures(self):
        payload = {"layers": []}
        for flag in (*FLAGS, None):
            with self.subTest(flag=flag):
                result = {"source": "local image", "digest": DIGEST}
                prov, checks = {"attestations": []}, []
                listed = image._tag_artifacts(REF, result, prov, checks,
                                              lambda argv, timeout: reply(argv, payload, flag))
                self.assertEqual(listed, not bool(flag))
                self.assertEqual(bool(prov["attestations"]), not bool(flag))
