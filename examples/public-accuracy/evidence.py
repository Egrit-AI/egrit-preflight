#!/usr/bin/env python3
"""Freeze a public numerical comparison policy and carry native output evidence.

Last updated: 2026-12-05

This standalone Python 3.8+ module uses only numpy and the standard library. It
does not run a model, interpret rounded text as native output, establish device
identity, or turn a successful transfer into a numerical acceptance result.
The receiver needs the archive's SHA-256 through the existing transfer record.
"""

import argparse
import ast
import base64
import hashlib
import io
import json
import math
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import sys
import tempfile
from datetime import datetime, timezone
import zipfile

import numpy as np


MODEL_SHA256 = "3f03fdef724b22947eed826f1eef1dc5c34151bb4c37d634f1db89dfa2dd1526"
INPUTS_SHA256 = "16cdfa5006482ba118e82a29971b2b59b2dc10bfa4ea9972aa107c3bb51f70c7"
INPUTS_FILE_SHA256 = "130e8ae2e13183fbda38d6145d59285813e155f4e0baf01cffb3e6553c246530"
REFERENCE_SHA256 = "c3773d94350e7ba38eeb0b810f9c76e7338c9cf41274ceccae00f96593818b92"
OUTPUT_NAME = "resnetv17_dense0_fwd"
INPUT_SHAPE = (100, 3, 224, 224)
MAX_ARCHIVE_BYTES = 128 * 1024 * 1024
MAX_UNPACKED_BYTES = 256 * 1024 * 1024
MAX_FILES = 1000
MAX_NPZ_BYTES = 128 * 1024 * 1024
MANIFEST_NAME = "bundle-manifest.json"
POLICY_PATHS = {"a6": "policies/a6-policy.json", "a7": "policies/a7-policy.json"}


class Refused(ValueError):
    """The evidence is ineligible; outcome distinguishes command and data limits."""

    def __init__(self, reason, outcome="not measurable"):
        super().__init__(reason)
        self.outcome = outcome


def now():
    return datetime.now(timezone.utc).isoformat()


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def sha256_arrays(arrays):
    """Hash names, dtype, shape and native contiguous bytes in name order."""
    h = hashlib.sha256()
    for name in sorted(arrays):
        a = np.ascontiguousarray(arrays[name])
        h.update(name.encode())
        h.update(str(a.dtype).encode())
        h.update(str(a.shape).encode())
        h.update(a.tobytes())
    return h.hexdigest()


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise Refused("duplicate JSON key %r" % key)
        result[key] = value
    return result


def _constant(value):
    raise Refused("non-finite JSON number %s" % value)


def _json_bytes(data):
    try:
        value = json.loads(data, object_pairs_hook=_pairs, parse_constant=_constant)
    except (ValueError, TypeError, UnicodeError) as exc:
        raise Refused("invalid JSON: %s" % exc)
    if not isinstance(value, dict):
        raise Refused("a JSON object is required")
    return value


def read_json(path):
    try:
        if Path(path).is_symlink():
            raise Refused("JSON evidence must not be a symlink")
        return _json_bytes(Path(path).read_bytes())
    except OSError as exc:
        raise Refused("cannot read %s: %s" % (path, exc))


def _field(record, key):
    value = record.get(key)
    if not isinstance(value, dict):
        raise Refused("%s must be an object" % key)
    return value


def _write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, sort_keys=True, indent=2, allow_nan=False)
        stream.write("\n")


def _time(value, label):
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        raise Refused("%s needs a dated timestamp with a timezone" % label)
    if parsed.tzinfo is None:
        raise Refused("%s needs a timezone" % label)
    return parsed


def _digest(value, label):
    if not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{64}", value) is None:
        raise Refused("%s must be a complete lowercase SHA-256" % label)
    return value


def _relative(value):
    if not isinstance(value, str) or not value or "\\" in value or "\x00" in value:
        raise Refused("invalid relative evidence path")
    path = PurePosixPath(value)
    if path.is_absolute() or any(part in ("", ".", "..") for part in value.split("/")) \
            or ":" in value:
        raise Refused("unsafe evidence path %r" % value)
    return value


def _no_links(root):
    root = Path(root)
    if not root.is_dir() or root.is_symlink() or any(path.is_symlink() for path in root.rglob("*")):
        raise Refused("evidence directories and their members must not be symlinks")


def _inspect_npz(path):
    """Bound nested ZIP expansion and array allocation before NumPy loads data."""
    path = Path(path)
    if path.is_symlink() or path.stat().st_size > MAX_NPZ_BYTES:
        raise Refused("native array file is a symlink or exceeds its size limit")
    with zipfile.ZipFile(path) as archive:
        entries = archive.infolist()
        names = [entry.filename for entry in entries]
        if not entries or len(entries) > 16 or len(set(names)) != len(names):
            raise Refused("native archive needs one to sixteen uniquely named arrays")
        if sum(entry.file_size for entry in entries) > MAX_NPZ_BYTES:
            raise Refused("native archive expands beyond its size limit")
        for entry in entries:
            _relative(entry.filename)
            if not entry.filename.endswith(".npy") or entry.is_dir() or entry.flag_bits & 1:
                raise Refused("native archive members must be unencrypted NPY arrays")
            with archive.open(entry) as stream:
                version = np.lib.format.read_magic(stream)
                if version not in ((1, 0), (2, 0)):
                    raise Refused("unsupported native NPY header version")
                width = 2 if version == (1, 0) else 4
                length = int.from_bytes(stream.read(width), "little")
                if not 0 < length <= 10000:
                    raise Refused("native NPY header exceeds its size limit")
                header = ast.literal_eval(stream.read(length).decode("latin1").strip())
                if not isinstance(header, dict) or set(header) != {"descr", "fortran_order", "shape"} \
                        or not isinstance(header["descr"], str) or len(header["descr"]) > 16 \
                        or type(header["fortran_order"]) is not bool or not isinstance(header["shape"], tuple):
                    raise Refused("invalid native NPY header")
                shape, dtype = header["shape"], np.dtype(header["descr"])
                if dtype.kind != "f" or not shape or len(shape) > 8 \
                        or any(type(size) is not int or size < 1 for size in shape):
                    raise Refused("native NPY header must describe nonempty floating point arrays")
                size = math.prod(shape) * dtype.itemsize
                if size > MAX_NPZ_BYTES or size + stream.tell() != entry.file_size:
                    raise Refused("declared native array size exceeds its limit or available data")


def load_arrays(path):
    try:
        _inspect_npz(path)
        with np.load(path, allow_pickle=False) as archive:
            if len(archive.files) != len(set(archive.files)):
                raise Refused("duplicate array names")
            arrays = {name: archive[name] for name in archive.files}
    except (OSError, ValueError, TypeError, AttributeError, SyntaxError, EOFError, zipfile.BadZipFile) as exc:
        raise Refused("cannot read native arrays from %s: %s" % (path, exc))
    if not arrays:
        raise Refused("no output arrays")
    for name, a in arrays.items():
        if a.dtype.kind != "f" or not a.size or not np.all(np.isfinite(a)):
            raise Refused("array %r must contain nonempty finite floating point values" % name)
    return arrays


def _selected(arrays, count):
    if set(arrays) != {OUTPUT_NAME} or arrays[OUTPUT_NAME].shape != (count, 1000):
        raise Refused("expected only %s with shape (%d, 1000)" % (OUTPUT_NAME, count))


def validate_reference(reference_dir):
    root = Path(reference_dir)
    _no_links(root)
    record = read_json(root / "run.json")
    arrays = load_arrays(root / "outputs.npz")
    _selected(arrays, 100)
    digest = sha256_arrays(arrays)
    outputs, inputs = _field(record, "outputs"), _field(record, "inputs")
    if digest != REFERENCE_SHA256 or outputs.get("sha256") != digest:
        raise Refused("CPU reference arrays differ from the frozen reference")
    if outputs.get("names") != [OUTPUT_NAME]:
        raise Refused("CPU reference output names differ")
    if _field(record, "model").get("sha256") != MODEL_SHA256 \
            or inputs.get("sha256") != INPUTS_SHA256 or inputs.get("count") != 100:
        raise Refused("CPU reference model or input identity differs")
    if _field(record, "provider").get("name") != "CPUExecutionProvider" \
            or _field(record, "environment").get("onnxruntime") != "1.31.0":
        raise Refused("CPU reference runtime differs from the frozen reference")
    return {"record": record, "arrays": arrays}


def _criteria(test):
    if test == "A6":
        return {"fp16": {"top1_agreement_min": 0.995, "top5_agreement_min": 0.99,
                          "max_abs_error_max": 0.05}}
    return {"fp16": {"top1_agreement_min": 1.0, "max_abs_error_max": 0.05},
            "rebuild": {"max_abs_error_max": 0.05}}


def _requirements(test):
    if test == "A6":
        return {"inputs": 100, "complete_native_outputs": True}
    return {"builds": 5, "inputs": 20, "all_pairs": 10, "top1_agreement_min": 1.0,
            "reload_bitwise": True, "repeat_bitwise": True, "complete_native_outputs": True}


def validate_policy(policy_path, expected_test=None):
    policy = read_json(policy_path)
    test = policy.get("test")
    if test not in ("A6", "A7") or (expected_test is not None and test != expected_test):
        raise Refused("the policy names the wrong test")
    if policy.get("schema_version") != 1 or policy.get("kind") != "native-output-policy":
        raise Refused("unsupported policy format")
    if _time(policy.get("declared"), "policy declaration") > _time(now(), "current time"):
        raise Refused("the policy declaration is in the future")
    table = policy.get("precisions")
    if not isinstance(table, dict):
        raise Refused("missing per-precision policy")
    for criteria in table.values():
        if not isinstance(criteria, dict):
            raise Refused("each precision needs a criteria object")
        for value in criteria.values():
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not np.isfinite(value):
                raise Refused("policy thresholds must be finite numbers")
    if table != _criteria(test) or "criteria" in policy:
        raise Refused("policy criteria differ from the approved rule")
    if policy.get("requirements") != _requirements(test):
        raise Refused("policy requirements differ from the approved rule")
    count = 100 if test == "A6" else 20
    scope = policy.get("scope")
    if not isinstance(scope, dict):
        raise Refused("policy scope is missing")
    fixed = {"model_sha256": MODEL_SHA256, "inputs_file_sha256": INPUTS_FILE_SHA256,
             "inputs_count": count, "input_source_count": 100, "input_shape": list(INPUT_SHAPE),
             "input_dtype": "float32", "output_name": OUTPUT_NAME,
             "reference_outputs_sha256": REFERENCE_SHA256, "reference_path": "reference", "batch_size": 10,
             "input_selection": {"kind": "prefix", "start": 0, "stop": count, "order": "source"}}
    if any(scope.get(key) != value for key, value in fixed.items()):
        raise Refused("policy scope differs from the approved model, inputs, reference or batch layout")
    digest = _digest(policy.get("inputs_sha256"), "selected input hash")
    if scope.get("input_sha256") != digest or policy.get("output") != OUTPUT_NAME:
        raise Refused("policy output or selected input binding is inconsistent")
    if test == "A6" and digest != INPUTS_SHA256:
        raise Refused("A6 must use the complete frozen input set")
    if test == "A7" and digest == INPUTS_SHA256:
        raise Refused("A7 needs its own twenty-input subset hash")
    subset = _digest(scope.get("reference_subset_outputs_sha256"), "selected reference hash")
    if test == "A6" and subset != REFERENCE_SHA256:
        raise Refused("A6 needs the full reference output hash")
    return policy


def generate_policies(session_dir, inputs_path, reference_dir, model_path, batch_size=10):
    """Create a fresh session before any candidates. There is no backdate option."""
    root = Path(session_dir)
    if batch_size != 10:
        raise Refused("the approved batch layout is ten inputs")
    if root.exists() and (not root.is_dir() or root.is_symlink() or any(root.iterdir())):
        raise Refused("use a new empty session folder before any candidate run")
    if sha256_file(model_path) != MODEL_SHA256:
        raise Refused("model differs from the approved public model")
    if Path(inputs_path).suffix == ".npz":
        arrays = load_arrays(inputs_path)
    else:
        required_bytes = int(np.prod(INPUT_SHAPE)) * 4
        if Path(inputs_path).stat().st_size != required_bytes:
            raise Refused("the raw source must hold the complete frozen input tensor")
        arrays = {"input": np.fromfile(inputs_path, dtype="<f4").reshape(INPUT_SHAPE)}
    if set(arrays) != {"input"} or arrays["input"].shape != INPUT_SHAPE \
            or arrays["input"].dtype != np.dtype("float32"):
        raise Refused("the source needs the complete frozen float32 input tensor")
    x = np.ascontiguousarray(arrays["input"])
    if sha256_arrays({"input": x}) != INPUTS_SHA256 \
            or hashlib.sha256(x.tobytes()).hexdigest() != INPUTS_FILE_SHA256:
        raise Refused("actual source tensors differ from the frozen inputs")
    reference = validate_reference(reference_dir)
    declared = now()
    policies = {}
    for test, count in (("A6", 100), ("A7", 20)):
        input_sha = sha256_arrays({"input": x[:count]})
        ref_sha = sha256_arrays({OUTPUT_NAME: reference["arrays"][OUTPUT_NAME][:count]})
        scope = {"model_sha256": MODEL_SHA256, "inputs_file_sha256": INPUTS_FILE_SHA256,
                 "input_sha256": input_sha, "inputs_count": count, "input_source_count": 100,
                 "input_shape": list(INPUT_SHAPE), "input_dtype": "float32", "output_name": OUTPUT_NAME,
                 "reference_outputs_sha256": REFERENCE_SHA256, "reference_subset_outputs_sha256": ref_sha,
                 "reference_path": "reference", "batch_size": batch_size,
                 "input_selection": {"kind": "prefix", "start": 0, "stop": count, "order": "source"}}
        policies[test.lower()] = {"kind": "native-output-policy", "schema_version": 1, "test": test,
                                  "declared": declared, "output": OUTPUT_NAME, "inputs_sha256": input_sha,
                                  "precisions": _criteria(test), "scope": scope, "requirements": _requirements(test)}
    root.mkdir(parents=True, exist_ok=True)
    (root / "reference").mkdir()
    shutil.copyfile(Path(reference_dir) / "outputs.npz", root / "reference" / "outputs.npz")
    # Only public model, tensor and CPU runtime facts travel to a hosted device.
    original = reference["record"]
    public_reference = {
        "kind": "run", "created": original.get("created"),
        "model": {"path": "model.onnx", "sha256": MODEL_SHA256},
        "inputs": {"path": "in.bin", "count": 100, "sha256": INPUTS_SHA256},
        "outputs": {"names": [OUTPUT_NAME], "sha256": REFERENCE_SHA256, "layout": "batched"},
        "provider": {"name": "CPUExecutionProvider", "preset": "cpu", "active": ["CPUExecutionProvider"]},
        "environment": {key: original.get("environment", {}).get(key)
                        for key in ("python", "numpy", "onnxruntime", "platform", "machine")},
    }
    _write_json(root / "reference" / "run.json", public_reference)
    for name, policy in policies.items():
        _write_json(root / POLICY_PATHS[name], policy)
    session = {"kind": "native-output-session", "schema_version": 1, "created": declared,
               "policies": dict(POLICY_PATHS),
               "reference": {"path": "reference", "outputs_sha256": REFERENCE_SHA256},
               "inputs": {name: {"count": p["scope"]["inputs_count"], "sha256": p["inputs_sha256"]}
                          for name, p in policies.items()}, "runs": [], "builds": []}
    _write_json(root / "session.json", session)
    return {"session": session, "policies": policies}


def _command(record):
    if not isinstance(record, dict):
        raise Refused("a recorded command outcome is required")
    outcome = record.get("outcome")
    if outcome in ("failed", "timed out", "not run"):
        raise Refused("command %s; its files are not eligible for scoring" % outcome, outcome=outcome)
    if outcome != "passed" or type(record.get("exit_code")) is not int or record["exit_code"] != 0:
        raise Refused("only a successful command with exit_code 0 is eligible")


def validate_run(run_dir, policy_path, command=None):
    """Validate a successful native run. An outer command can veto its files."""
    if command is not None:
        _command(command)
    policy = validate_policy(policy_path)
    root = Path(run_dir)
    _no_links(root)
    record = read_json(root / "run.json")
    _command(record.get("command"))
    digest = sha256_file(policy_path)
    if _field(record, "policy").get("sha256") != digest:
        raise Refused("run is bound to a different or mutated policy")
    started = _time(record.get("started"), "run start")
    created = _time(record.get("created"), "run completion")
    if not _time(policy["declared"], "policy declaration") <= started <= created:
        raise Refused("policy must be declared before the candidate starts")
    if record.get("capture_format") != "native-array":
        raise Refused("full native array capture is required; rounded exports cannot qualify")
    if _field(_field(record, "provider"), "options").get("precision") != "fp16":
        raise Refused("candidate precision must be declared as fp16")
    _digest(_field(record, "engine").get("sha256"), "engine identity")
    scope = policy["scope"]
    if record.get("batch_size") != scope["batch_size"]:
        raise Refused("candidate batch layout differs from the policy")
    inputs = _field(record, "inputs")
    if _field(record, "model").get("sha256") != scope["model_sha256"] \
            or inputs.get("sha256") != policy["inputs_sha256"] \
            or inputs.get("count") != scope["inputs_count"]:
        raise Refused("candidate model or input identity differs from the policy")
    if inputs.get("file_sha256") != scope["inputs_file_sha256"] or inputs.get("source_count") != 100 \
            or inputs.get("dtype") != "float32" \
            or inputs.get("shape") != [scope["inputs_count"]] + list(INPUT_SHAPE[1:]):
        raise Refused("candidate raw input identity or layout differs from the policy")
    arrays = load_arrays(root / "outputs.npz")
    _selected(arrays, scope["inputs_count"])
    output = _field(record, "outputs")
    if output.get("names") != [OUTPUT_NAME] or output.get("sha256") != sha256_arrays(arrays):
        raise Refused("actual output arrays differ from their run record")
    if ("dtype" in output and output["dtype"] != str(arrays[OUTPUT_NAME].dtype)) \
            or ("shape" in output and output["shape"] != list(arrays[OUTPUT_NAME].shape)) \
            or ("file_sha256" in output and output["file_sha256"] != sha256_file(root / "outputs.npz")):
        raise Refused("actual output dtype, shape or file hash differs from its run record")
    origin = record.get("capture_origin", "unverified")
    if origin not in ("synthetic", "unverified"):
        raise Refused("capture origin must remain synthetic or unverified")
    return {"record": record, "arrays": arrays, "policy": policy, "policy_sha256": digest,
            "capture_origin": origin}


def validate_session(session_dir):
    """Check transportable evidence, retaining command failures as ineligible rows."""
    root = Path(session_dir)
    _no_links(root)
    session = read_json(root / "session.json")
    if session.get("kind") != "native-output-session" or session.get("schema_version") != 1:
        raise Refused("unsupported session format")
    if session.get("policies") != POLICY_PATHS \
            or session.get("reference") != {"path": "reference", "outputs_sha256": REFERENCE_SHA256}:
        raise Refused("session policy or reference paths differ from the declared layout")
    reference = validate_reference(root / "reference")
    policies = {name: validate_policy(root / path, expected_test=name.upper())
                for name, path in POLICY_PATHS.items()}
    for name, policy in policies.items():
        count = policy["scope"]["inputs_count"]
        if _field(session, "inputs").get(name) != {"count": count, "sha256": policy["inputs_sha256"]}:
            raise Refused("session input binding differs from its policy")
        ref_sha = sha256_arrays({OUTPUT_NAME: reference["arrays"][OUTPUT_NAME][:count]})
        if policy["scope"]["reference_subset_outputs_sha256"] != ref_sha:
            raise Refused("selected CPU reference hash differs from the policy")
    runs = session.get("runs")
    if not isinstance(runs, list) or not isinstance(session.get("builds"), list):
        raise Refused("session needs explicit run and build lists")
    seen, rows = set(), []
    for entry in runs:
        if not isinstance(entry, dict):
            raise Refused("invalid run entry")
        path = _relative(entry.get("path"))
        if path in seen or re.fullmatch(r"a6|build-[1-5]/(?:initial|repeat|reload)", path) is None:
            raise Refused("duplicate or unexpected run path %r" % path)
        seen.add(path)
        test = "a6" if path == "a6" else "a7"
        build = 1 if path == "a6" else int(path.split("/")[0].split("-")[1])
        if type(entry.get("build")) is not int or entry["build"] != build:
            raise Refused("run entry is bound to the wrong build")
        if entry.get("policy") != POLICY_PATHS[test] or "command" not in entry:
            raise Refused("run entry needs its policy and independent command outcome")
        try:
            value = validate_run(root / path, root / POLICY_PATHS[test], command=entry["command"])
        except Refused as exc:
            rows.append({"path": path, "eligible": False, "outcome": exc.outcome, "reason": str(exc)})
        else:
            rows.append({"path": path, "eligible": True, "outcome": "passed",
                         "capture_origin": value["capture_origin"]})
    return {"session": session, "runs": rows, "qualification": "not established"}


def _members(root):
    rows = {}
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise Refused("symlinks are not evidence bundle members")
        if path.is_dir():
            continue
        if not path.is_file():
            raise Refused("only regular files can be bundled")
        name = _relative(path.relative_to(root).as_posix())
        if name == MANIFEST_NAME:
            raise Refused("the bundle manifest name is reserved")
        rows[name] = {"sha256": sha256_file(path), "bytes": path.stat().st_size}
    if len(rows) > MAX_FILES or sum(row["bytes"] for row in rows.values()) > MAX_UNPACKED_BYTES:
        raise Refused("evidence bundle exceeds its declared size limit")
    return rows


def seal(session_dir, archive_path):
    """Seal all native data and records. Outputs stay byte-for-byte unchanged."""
    root, target = Path(session_dir), Path(archive_path)
    if not root.is_dir() or root.is_symlink():
        raise Refused("a regular session directory is required")
    if target.exists() or target.is_symlink():
        raise Refused("the bundle destination already exists")
    try:
        target.resolve().relative_to(root.resolve())
    except ValueError:
        pass
    else:
        raise Refused("write the archive outside its source session")
    rows = _members(root)
    summary = validate_session(root)
    manifest = {"kind": "native-output-bundle", "schema_version": 1, "files": rows}
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        with target.open("xb") as raw, zipfile.ZipFile(raw, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr(MANIFEST_NAME, json.dumps(manifest, sort_keys=True, allow_nan=False))
            for name in rows:
                archive.write(root / name, arcname=name)
        if target.stat().st_size > MAX_ARCHIVE_BYTES:
            raise Refused("compressed evidence bundle exceeds its size limit")
        # Refuse a file that changed between manifest calculation and archiving.
        _inspect_archive(target)
    except Exception:
        if target.is_file():
            target.unlink()
        raise
    return {"path": str(target), "sha256": sha256_file(target), "files": len(rows),
            "bytes": target.stat().st_size, "runs": summary["runs"], "qualification": "not established"}


def _inspect_archive(source):
    size = len(source) if isinstance(source, bytes) else Path(source).stat().st_size
    if size > MAX_ARCHIVE_BYTES:
        raise Refused("archive is too large")
    try:
        with zipfile.ZipFile(io.BytesIO(source) if isinstance(source, bytes) else source) as archive:
            infos = archive.infolist()
            names = [item.filename for item in infos]
            if len(names) != len(set(names)) or len(names) > MAX_FILES + 1:
                raise Refused("duplicate or excessive archive members")
            if sum(item.file_size for item in infos) > MAX_UNPACKED_BYTES:
                raise Refused("archive expands beyond its size limit")
            for item in infos:
                _relative(item.filename)
                mode = item.external_attr >> 16
                if item.is_dir() or item.flag_bits & 1 or stat.S_IFMT(mode) not in (0, stat.S_IFREG):
                    raise Refused("archive members must be unencrypted regular files")
            if MANIFEST_NAME not in names:
                raise Refused("archive has no manifest")
            manifest = _json_bytes(archive.read(MANIFEST_NAME))
            files = manifest.get("files")
            if manifest.get("kind") != "native-output-bundle" or manifest.get("schema_version") != 1 \
                    or not isinstance(files, dict) or set(files) != set(names) - {MANIFEST_NAME}:
                raise Refused("archive members differ from its manifest")
            for name, row in files.items():
                if not isinstance(row, dict) or type(row.get("bytes")) is not int or row["bytes"] < 0:
                    raise Refused("invalid manifest size")
                data = archive.read(name)
                if len(data) != row["bytes"] \
                        or hashlib.sha256(data).hexdigest() != _digest(row.get("sha256"), "member hash"):
                    raise Refused("archive member %r differs from its manifest" % name)
            return manifest
    except (OSError, zipfile.BadZipFile, RuntimeError, EOFError) as exc:
        raise Refused("cannot verify archive: %s" % exc)


def receive(archive_path, destination, expected_sha256):
    """Restore into a new directory only after checking the externally held hash."""
    path, target = Path(archive_path), Path(destination)
    if target.exists() or target.is_symlink():
        raise Refused("receive into a new directory")
    # Hash, inspect and extract one immutable bounded snapshot. Reopening a path
    # would allow a replacement archive to escape the already checked hash.
    with path.open("rb") as stream:
        snapshot = stream.read(MAX_ARCHIVE_BYTES + 1)
    if len(snapshot) > MAX_ARCHIVE_BYTES:
        raise Refused("archive is too large")
    if hashlib.sha256(snapshot).hexdigest() != _digest(expected_sha256, "external bundle hash"):
        raise Refused("archive differs from the externally recorded SHA-256")
    manifest = _inspect_archive(snapshot)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = Path(tempfile.mkdtemp(prefix=".receive-", dir=str(target.parent)))
    try:
        with zipfile.ZipFile(io.BytesIO(snapshot)) as archive:
            for name in manifest["files"]:
                output = temporary / name
                output.parent.mkdir(parents=True, exist_ok=True)
                with output.open("xb") as stream:
                    stream.write(archive.read(name))
        result = validate_session(temporary)
        if target.exists() or target.is_symlink():
            raise Refused("receive destination appeared during verification")
        temporary.rename(target)
    except Exception:
        shutil.rmtree(temporary, ignore_errors=True)
        raise
    return {"path": str(target), "sha256": expected_sha256, "files": len(manifest["files"]),
            "runs": result["runs"], "qualification": "not established"}


def export_text(archive_path):
    path = Path(archive_path)
    if path.stat().st_size > MAX_ARCHIVE_BYTES:
        raise Refused("archive is too large for export")
    data = path.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    body = base64.b64encode(data).decode("ascii")
    lines = [body[i:i + 76] for i in range(0, len(body), 76)]
    return ("BEGIN NATIVE-OUTPUT-BUNDLE sha256=%s bytes=%d\n%s\nEND NATIVE-OUTPUT-BUNDLE\n"
            % (digest, len(data), "\n".join(lines)))


def restore_text(text, archive_path, expected_sha256):
    """Restore wrapped base64; the expected hash must come from the transfer record."""
    lines = text.replace("\r", "").strip().split("\n")
    header = re.fullmatch(r"BEGIN NATIVE-OUTPUT-BUNDLE sha256=([0-9a-f]{64}) bytes=([0-9]+)", lines[0])
    if not header or lines[-1] != "END NATIVE-OUTPUT-BUNDLE" or len(lines) < 3:
        raise Refused("paste-safe bundle framing is incomplete")
    expected = _digest(expected_sha256, "external bundle hash")
    if header.group(1) != expected or int(header.group(2)) > MAX_ARCHIVE_BYTES:
        raise Refused("paste header differs from the external hash or size limit")
    if len(text) > MAX_ARCHIVE_BYTES * 2:
        raise Refused("paste is too large")
    try:
        data = base64.b64decode("".join(lines[1:-1]), validate=True)
    except (ValueError, UnicodeError) as exc:
        raise Refused("invalid base64 paste: %s" % exc)
    if len(data) != int(header.group(2)) or hashlib.sha256(data).hexdigest() != expected:
        raise Refused("paste is truncated or differs from its external hash")
    target = Path(archive_path)
    with target.open("xb") as stream:
        stream.write(data)
    return {"path": str(target), "sha256": expected, "bytes": len(data)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    commands = parser.add_subparsers(dest="action", required=True)
    prepare = commands.add_parser("prepare")
    prepare.add_argument("session")
    prepare.add_argument("--inputs", required=True)
    prepare.add_argument("--reference", required=True)
    prepare.add_argument("--model", required=True)
    check = commands.add_parser("check")
    check.add_argument("session")
    sealing = commands.add_parser("seal")
    sealing.add_argument("session")
    sealing.add_argument("archive")
    receiving = commands.add_parser("receive")
    receiving.add_argument("archive")
    receiving.add_argument("destination")
    receiving.add_argument("--sha256", required=True)
    exporting = commands.add_parser("export")
    exporting.add_argument("archive")
    restoring = commands.add_parser("restore")
    restoring.add_argument("text_file")
    restoring.add_argument("archive")
    restoring.add_argument("--sha256", required=True)
    args = parser.parse_args(argv)
    try:
        if args.action == "prepare":
            result = generate_policies(args.session, args.inputs, args.reference, args.model)
        elif args.action == "check":
            result = validate_session(args.session)
        elif args.action == "seal":
            result = seal(args.session, args.archive)
        elif args.action == "receive":
            result = receive(args.archive, args.destination, args.sha256)
        elif args.action == "export":
            print(export_text(args.archive), end="")
            return 0
        else:
            result = restore_text(Path(args.text_file).read_text(), args.archive, args.sha256)
    except (Refused, OSError) as exc:
        print("refused: %s" % exc, file=sys.stderr)
        return 2
    print(json.dumps(result, sort_keys=True, allow_nan=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
