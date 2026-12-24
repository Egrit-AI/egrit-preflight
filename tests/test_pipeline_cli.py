import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from egrit_preflight import cli, pipeline

ROOT = Path(__file__).resolve().parent.parent


class PipelineCliTests(unittest.TestCase):
    def setUp(self):
        self.manifest = pipeline.digest(b"manifest-bytes")
        self.workload = json.dumps({
            "format": "egrit-preflight.target-workload/2",
            "manifests": [{"platform": "linux/arm64", "digest": self.manifest}],
            "model_digest": None, "accelerators": [], "cpu_path": None,
            "binary": {"result": "unknown", "evidence": {"kind": "declared"}},
            "memory": {"resident_bytes": None, "evidence": {"kind": "declared"}},
        }).encode()
        self.config = b'{"batch":1}'
        self.platform = "linux/arm64"
        self.target = "jetson-orin-nx"
        self.declaration = json.dumps({
            "format": pipeline.FORMAT,
            "workload_digest": pipeline.digest(self.workload),
            "config_digest": pipeline.digest(self.config),
            "manifest_digest": self.manifest,
            "platform": self.platform,
            "inputs": {"image": {"dtype": "uint8", "shape": [1, 3, 224, 224], "layout": "nchw"}},
            "preprocessing": [pipeline.digest(b"pre")],
            "postprocessing": [pipeline.digest(b"post")],
            "runtime_dependencies": {"tensorrt": "10.3.0"},
            "resources": {"memory_bytes": 1024},
        }).encode("utf-8")
        self.facts = json.dumps({
            "format": pipeline.FACTS,
            "workload_digest": pipeline.digest(self.workload),
            "config_digest": pipeline.digest(self.config),
            "manifest_digest": self.manifest,
            "platform": self.platform,
            "target_id": self.target,
            "inputs": {"image": {"dtype": "uint8", "shape": [1, 3, 224, 224], "layout": "nchw"}},
            "preprocessing": [pipeline.digest(b"pre")],
            "postprocessing": [pipeline.digest(b"post")],
            "runtime_dependencies": {"tensorrt": "10.3.0"},
            "resources": {"memory_bytes": 2048},
        }).encode("utf-8")

    def _run(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with patch("socket.socket", side_effect=AssertionError("unexpected socket")), \
             patch("socket.getaddrinfo", side_effect=AssertionError("unexpected DNS lookup")), \
             patch("subprocess.Popen", side_effect=AssertionError("unexpected child process")):
            code = cli.main(argv, out=out, err=err)
        return code, out.getvalue(), err.getvalue()

    def test_cli_static_match(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            (d / "w.bin").write_bytes(self.workload)
            (d / "c.json").write_bytes(self.config)
            (d / "decl.json").write_bytes(self.declaration)
            (d / "facts.json").write_bytes(self.facts)
            argv = [
                "pipeline",
                "--workload", str(d / "w.bin"),
                "--config", str(d / "c.json"),
                "--declaration", str(d / "decl.json"),
                "--facts", str(d / "facts.json"),
                "--declaration-pin", pipeline.digest(self.declaration),
                "--facts-pin", pipeline.digest(self.facts),
                "--expected-manifest", self.manifest,
                "--expected-platform", self.platform,
                "--expected-target", self.target,
            ]
            code, out, err = self._run(argv)
            self.assertEqual(self._run(argv), (code, out, err))
            # Re-pin both caller documents to the opaque model. They still cannot
            # establish the identity of a platform manifest in those bytes.
            opaque = b"opaque-model"
            (d / "w.bin").write_bytes(opaque)
            for filename, option in (("decl.json", "--declaration-pin"), ("facts.json", "--facts-pin")):
                path = d / filename
                record = json.loads(path.read_bytes())
                record["workload_digest"] = pipeline.digest(opaque)
                path.write_text(json.dumps(record), encoding="utf-8")
                argv[argv.index(option) + 1] = pipeline.digest(path.read_bytes())
            strict_code, strict_out, strict_err = self._run(argv + ["--strict"])
            self.assertEqual(strict_code, 3, strict_err)
            self.assertEqual(json.loads(strict_out)["decision"], "unresolved")
        self.assertEqual(code, 0, err)
        result = json.loads(out)
        self.assertEqual(result["format"], pipeline.RESULT)
        self.assertEqual(result["decision"], "static-match")
        self.assertEqual(result["target_id"], self.target)

    def test_cli_result_format_4_is_asked_for_and_an_estimate_exits_3(self):
        # Bug class: a script that reads only the exit status takes an estimate for a match, or the default
        # output changes format under callers that asked for nothing (#282).
        declaration = json.loads(self.declaration)
        declaration["provenance"] = {"resources": {
            "grade": "estimated", "supplier": "tool", "reference": "estimate from the pinned model file",
            "as_of": "2026-12-23", "tool": {"name": "example-estimator", "version": "1.2.3"},
            "measures": "worst-case"}}
        declaration = json.dumps(declaration).encode("utf-8")
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            (d / "w.bin").write_bytes(self.workload)
            (d / "c.json").write_bytes(self.config)
            (d / "decl.json").write_bytes(declaration)
            (d / "facts.json").write_bytes(self.facts)
            argv = [
                "pipeline",
                "--workload", str(d / "w.bin"),
                "--config", str(d / "c.json"),
                "--declaration", str(d / "decl.json"),
                "--facts", str(d / "facts.json"),
                "--declaration-pin", pipeline.digest(declaration),
                "--facts-pin", pipeline.digest(self.facts),
                "--expected-manifest", self.manifest,
                "--expected-platform", self.platform,
                "--expected-target", self.target,
            ]
            default = self._run(argv)
            explicit = self._run(argv + ["--result-format", "3"])
            # --allow-unresolved excuses "nothing established", not a match that rests on a prediction.
            for extra, expected in (([], 3), (["--strict"], 3), (["--allow-unresolved"], 3),
                                    (["--allow-unresolved", "--strict"], 3)):
                code, out, err = self._run(argv + ["--result-format", "4"] + extra)
                self.assertEqual(code, expected, (extra, err))
                result = json.loads(out)
                self.assertEqual(result["format"], pipeline.RESULT_4)
                self.assertEqual((result["decision"], result["estimate_only_matches"]), ("unresolved", ["resources"]))
                self.assertEqual({c["outcome"] for c in result["checks"]}, {"match"})
            # The ordinary override is kept in version 4: unresolved with no estimate behind a match exits 0.
            for extra, expected in (([], 3), (["--allow-unresolved"], 0), (["--allow-unresolved", "--strict"], 3)):
                code, out, err = self._run(argv[:5] + ["--result-format", "4"] + extra)
                self.assertEqual(code, expected, (extra, err))
                plain = json.loads(out)
                self.assertEqual((plain["decision"], plain["estimate_only_matches"]), ("unresolved", []))
            # An estimate behind a mismatch elsewhere still rejects with exit 1.
            wrong = argv[:argv.index("--expected-target") + 1] + ["another-target", "--result-format", "4"]
            code, out, err = self._run(wrong + ["--allow-unresolved"])
            self.assertEqual((code, json.loads(out)["decision"]), (1, "reject"), err)
            with self.assertRaises(SystemExit) as refused:
                with patch("sys.stderr", io.StringIO()):
                    self._run(argv + ["--result-format", "5"])
            self.assertEqual(refused.exception.code, 2)
        # The same files without the flag: version 3, unchanged, byte for byte with the explicit request.
        self.assertEqual(default, explicit)
        self.assertEqual(default[0], 0, default[2])
        legacy = json.loads(default[1])
        self.assertEqual((legacy["format"], legacy["decision"], legacy["weakest_match_grade"]),
                         (pipeline.RESULT, "static-match", "ungraded"))
        self.assertNotIn("estimate_only_matches", legacy)

    def test_cli_unresolved_exits_3_by_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            (d / "w.bin").write_bytes(self.workload)
            (d / "c.json").write_bytes(self.config)
            (d / "decl.json").write_bytes(self.declaration)
            base = [
                "pipeline",
                "--workload", str(d / "w.bin"),
                "--config", str(d / "c.json"),
                "--declaration", str(d / "decl.json"),
            ]
            # Unknown is not success: unresolved exits 3 unless the caller opts out.
            for extra, expected in (([], 3), (["--strict"], 3), (["--allow-unresolved"], 0),
                                    (["--allow-unresolved", "--strict"], 3)):
                code, out, _ = self._run(base + extra)
                self.assertEqual(code, expected, extra)
                self.assertEqual(json.loads(out)["decision"], "unresolved")

    def test_cli_refuses_tampered_pin(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            (d / "w.bin").write_bytes(self.workload)
            (d / "c.json").write_bytes(self.config)
            (d / "decl.json").write_bytes(self.declaration)
            code, out, _ = self._run([
                "pipeline",
                "--workload", str(d / "w.bin"),
                "--config", str(d / "c.json"),
                "--declaration", str(d / "decl.json"),
                "--declaration-pin", "sha256:" + "0" * 64,
            ])
        self.assertEqual(code, 2)
        self.assertEqual(out, "")

    def test_cli_usage_error_on_malformed_or_missing_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            (d / "w.bin").write_bytes(self.workload)
            (d / "c.json").write_bytes(self.config)
            (d / "bad.json").write_bytes(b"{not-json")
            code, _, err = self._run([
                "pipeline",
                "--workload", str(d / "w.bin"),
                "--config", str(d / "c.json"),
                "--declaration", str(d / "bad.json"),
            ])
            self.assertEqual(code, 2)
            self.assertTrue(err)
            code2, _, err2 = self._run([
                "pipeline",
                "--workload", str(d / "missing.bin"),
                "--config", str(d / "c.json"),
            ])
            self.assertEqual(code2, 2)
            self.assertTrue(err2)

    def test_cli_large_artifact_streaming_hash(self):
        large_workload = b"x" * (1024 * 1024 + 4096)
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            (d / "w.bin").write_bytes(large_workload)
            (d / "c.json").write_bytes(self.config)
            code, out, err = self._run([
                "pipeline",
                "--workload", str(d / "w.bin"),
                "--config", str(d / "c.json"),
            ])
        self.assertEqual(code, 3, err)  # unresolved
        report = json.loads(out)
        self.assertEqual(report["workload_digest"], pipeline.digest(large_workload))
        self.assertEqual(report["decision"], "unresolved")

    def test_assessment_schema_parity(self):
        schema = json.loads((ROOT / "schema" / "pipeline-assessment-3.schema.json").read_text(encoding="utf-8"))
        report = pipeline.assess(
            self.workload,
            self.config,
            expected_manifest=self.manifest,
            expected_platform="linux/arm64",
            expected_target="jetson-orin-nano",
        )
        self.assertEqual(set(report.keys()), set(schema["required"]))
        self.assertEqual(report["expected_manifest_digest"], self.manifest)
        self.assertEqual(report["expected_platform"], "linux/arm64")
        self.assertEqual(report["expected_target_id"], "jetson-orin-nano")
        schema = json.loads((ROOT / "schema" / "pipeline-assessment-4.schema.json").read_text(encoding="utf-8"))
        report = pipeline.assess(self.workload, self.config, result_format=pipeline.RESULT_4)
        self.assertEqual(set(report.keys()), set(schema["required"]))
        self.assertEqual(set(report.keys()), set(schema["properties"]))


class PipelineSchemaTests(unittest.TestCase):
    def test_schemas_are_valid_json_with_expected_ids(self):
        expected = {
            "pipeline.schema.json": pipeline.FORMAT,
            "pipeline-facts.schema.json": pipeline.FACTS,
            "pipeline-assessment-3.schema.json": pipeline.RESULT,
            "pipeline-assessment-4.schema.json": pipeline.RESULT_4,
        }
        for filename, schema_id in expected.items():
            path = ROOT / "schema" / filename
            self.assertTrue(path.is_file(), f"Missing schema {path}")
            data = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(data["$id"], schema_id)
            self.assertFalse(data["additionalProperties"])
