#!/usr/bin/env python3
"""Capture native TensorRT output arrays for a predeclared public-model check.

Uses the board's existing Python, NumPy, TensorRT bindings and CUDA runtime. No
package is installed or fetched. The raw input is the frozen 100-image, little-
endian float32 NCHW tensor; --count 20 selects its first twenty images. Output
arrays retain the engine's dtype and every bit, rather than a decimal export.

    python3 native.py model.engine in.bin initial --onnx model.onnx \
        --policy a7-policy.json --count 20 --repeat-out repeat

The optional repeat uses the same loaded engine, execution context, batch slots
and neighbouring inputs. Run this command in a new process for a reload check.
The parent process bounds startup, each inference batch and finalization. An
external whole-block deadline is still required. These limits are stop rules;
no inference timing or physical-device qualification is reported.

This runner is tested with synthetic TensorRT/CUDA stand-ins only.
"""

import argparse
import ctypes
import ctypes.util
import glob
import hashlib
import json
import math
import multiprocessing
from multiprocessing.connection import wait
import os
import platform
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

INPUT_SHAPE = (100, 3, 224, 224)
OUTPUT_NAME = "resnetv17_dense0_fwd"
HOST_TO_DEVICE, DEVICE_TO_HOST = 1, 2


class Refused(Exception):
    """The requested capture is not eligible to start or finish."""


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as source:
        for part in iter(lambda: source.read(1 << 20), b""):
            h.update(part)
    return h.hexdigest()


def sha256_arrays(arrays):
    """Canonical name, dtype, shape and bytes, in name order."""
    h = hashlib.sha256()
    for name in sorted(arrays):
        array = np.ascontiguousarray(arrays[name])
        h.update(name.encode())
        h.update(str(array.dtype).encode())
        h.update(str(array.shape).encode())
        h.update(array.tobytes())
    return h.hexdigest()


def _timestamp():
    return datetime.now(timezone.utc).isoformat()


def _date(value):
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (AttributeError, TypeError, ValueError) as exc:
        raise Refused("policy declared must be an ISO timestamp with a timezone") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise Refused("policy declared must include a timezone")
    return parsed


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise Refused("duplicate policy key %r" % key)
        result[key] = value
    return result


def _bad_constant(value):
    raise Refused("non-finite JSON value %s in policy" % value)


def _digest(value, label):
    if not isinstance(value, str) or len(value) != 64 or any(c not in "0123456789abcdef" for c in value):
        raise Refused("%s must be a complete lowercase SHA-256" % label)
    return value


def prepare(inputs_path, onnx_path, policy_path, count, batch, started):
    """Check frozen inputs, model and policy before importing or calling TensorRT."""
    if type(count) is not int or count not in (20, 100):
        raise Refused("count must be 20 or 100 frozen inputs")
    if type(batch) is not int or batch != 10:
        raise Refused("the frozen batch size is 10")
    if sys.byteorder != "little":
        raise Refused("the frozen inputs require little-endian float32; nothing is cast silently")
    policy_bytes = Path(policy_path).read_bytes()
    try:
        policy = json.loads(policy_bytes, object_pairs_hook=_object, parse_constant=_bad_constant)
    except (UnicodeDecodeError, ValueError) as exc:
        raise Refused("policy is not valid UTF-8 JSON: %s" % exc) from exc
    if not isinstance(policy, dict) or not isinstance(policy.get("scope"), dict):
        raise Refused("policy needs an object with a frozen scope")
    if _date(policy.get("declared")) > _date(started):
        raise Refused("policy was declared after this capture started")
    scope = policy["scope"]
    expected = {
        "inputs_count": count, "input_source_count": 100,
        "input_shape": list(INPUT_SHAPE), "input_dtype": "float32",
        "batch_size": batch, "output_name": OUTPUT_NAME,
        "input_selection": {"kind": "prefix", "start": 0, "stop": count, "order": "source"},
    }
    for key, value in expected.items():
        if scope.get(key) != value or (isinstance(value, int) and type(scope.get(key)) is not int):
            raise Refused("policy scope %s must be %r" % (key, value))
    if policy.get("test") != ("A6" if count == 100 else "A7"):
        raise Refused("policy test does not match the selected input count")
    if policy.get("output") != OUTPUT_NAME:
        raise Refused("policy must select output %s" % OUTPUT_NAME)
    selected_sha = _digest(scope.get("input_sha256"), "scope.input_sha256")
    if policy.get("inputs_sha256") != selected_sha:
        raise Refused("policy input hashes disagree")
    model_sha = sha256_file(onnx_path)
    if model_sha != _digest(scope.get("model_sha256"), "scope.model_sha256"):
        raise Refused("ONNX model SHA-256 differs from the predeclared policy")
    raw = Path(inputs_path).read_bytes()
    if len(raw) != int(np.prod(INPUT_SHAPE)) * 4:
        raise Refused("raw input must contain exactly 100 float32 3x224x224 images")
    raw_sha = hashlib.sha256(raw).hexdigest()
    if raw_sha != _digest(scope.get("inputs_file_sha256"), "scope.inputs_file_sha256"):
        raise Refused("raw input SHA-256 differs from the predeclared policy")
    x = np.frombuffer(raw, dtype="<f4").reshape(INPUT_SHAPE)[:count]
    if not np.all(np.isfinite(x)):
        raise Refused("selected inputs contain NaN or infinity")
    if sha256_arrays({"input": x}) != selected_sha:
        raise Refused("selected input tensor hash differs from the predeclared policy")
    return x, policy, hashlib.sha256(policy_bytes).hexdigest(), model_sha, raw_sha


class Cuda:
    """Minimal synchronous device allocation and copies through the CUDA runtime."""

    def __init__(self):
        candidates = (["libcudart.so", ctypes.util.find_library("cudart")]
                      + sorted(glob.glob("/usr/local/cuda*/lib64/libcudart.so*"), reverse=True))
        self.lib = None
        for name in (item for item in candidates if item):
            try:
                self.lib = ctypes.CDLL(name)
                self.library = name
                break
            except OSError:
                continue
        if self.lib is None:
            raise Refused("the existing CUDA runtime library was not found")
        self.lib.cudaMalloc.argtypes = [ctypes.POINTER(ctypes.c_void_p), ctypes.c_size_t]
        self.lib.cudaMemcpy.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int]
        self.lib.cudaFree.argtypes = [ctypes.c_void_p]
        for function in (self.lib.cudaMalloc, self.lib.cudaMemcpy, self.lib.cudaFree):
            function.restype = ctypes.c_int

    @staticmethod
    def _check(code, operation):
        if code != 0:
            raise RuntimeError("%s failed with CUDA error %d" % (operation, code))

    def malloc(self, nbytes):
        pointer = ctypes.c_void_p()
        self._check(self.lib.cudaMalloc(ctypes.byref(pointer), nbytes), "cudaMalloc")
        return pointer.value

    def to_device(self, pointer, array):
        self._check(self.lib.cudaMemcpy(pointer, array.ctypes.data, array.nbytes, HOST_TO_DEVICE), "cudaMemcpy to device")

    def to_host(self, array, pointer):
        self._check(self.lib.cudaMemcpy(array.ctypes.data, pointer, array.nbytes, DEVICE_TO_HOST), "cudaMemcpy to host")

    def free(self, pointer):
        self._check(self.lib.cudaFree(pointer), "cudaFree")

    def metadata(self):
        """Read the loaded runtime/driver versions and current device ordinal."""
        result = {"runtime_version": None, "driver_version": None, "device_ordinal": None, "query_errors": {}}
        for field, name in (("runtime_version", "cudaRuntimeGetVersion"),
                            ("driver_version", "cudaDriverGetVersion"), ("device_ordinal", "cudaGetDevice")):
            try:
                function = getattr(self.lib, name)
                function.argtypes, function.restype = [ctypes.POINTER(ctypes.c_int)], ctypes.c_int
                value = ctypes.c_int()
                code = function(ctypes.byref(value))
                if code != 0:
                    result["query_errors"][field] = "%s returned CUDA error %d" % (name, code)
                else:
                    result[field] = value.value
            except AttributeError:
                result["query_errors"][field] = "%s is unavailable" % name
        return result


def environment(cuda, trt):
    """Process-visible runtime facts; the hashed boot ID is only an identity hint."""
    info = cuda.metadata() if hasattr(cuda, "metadata") else {
        "runtime_version": None, "driver_version": None, "device_ordinal": None,
        "query_errors": {"metadata": "runtime metadata queries unavailable"},
    }
    try:
        boot_id = Path("/proc/sys/kernel/random/boot_id").read_bytes().strip()
        boot_sha = hashlib.sha256(boot_id).hexdigest() if boot_id else None
    except OSError:
        boot_sha = None
    return {
        "python": sys.version.split()[0], "platform": platform.platform(), "machine": platform.machine(),
        "numpy": np.__version__, "tensorrt": str(getattr(trt, "__version__", "unknown")),
        "cuda_runtime_library": getattr(cuda, "library", "unknown"),
        "cuda_runtime_version": info["runtime_version"], "cuda_driver_version": info["driver_version"],
        "cuda_device_ordinal": info["device_ordinal"], "cuda_query_errors": info["query_errors"],
        "runtime_variables": {name: os.environ.get(name) for name in ("CUDA_VISIBLE_DEVICES", "NVIDIA_TF32_OVERRIDE")},
        "boot_id_sha256": boot_sha,
        "scope": "container" if any(Path(marker).exists() for marker in
                                     ("/.dockerenv", "/run/.containerenv")) else "process",
        "physical_identity": "unverified",
    }


def describe(engine, trt):
    tensors = []
    for index in range(engine.num_io_tensors):
        name = engine.get_tensor_name(index)
        if engine.get_tensor_format(name) != trt.TensorFormat.LINEAR:
            raise Refused("tensor %r requires a non-linear I/O format" % name)
        if engine.get_tensor_location(name) != trt.TensorLocation.DEVICE:
            raise Refused("tensor %r requires host I/O memory" % name)
        try:
            dtype = np.dtype(trt.nptype(engine.get_tensor_dtype(name)))
        except (TypeError, ValueError) as exc:
            raise Refused("tensor %r has no supported native NumPy dtype" % name) from exc
        tensors.append({
            "name": name,
            "mode": "input" if engine.get_tensor_mode(name) == trt.TensorIOMode.INPUT else "output",
            "dtype": str(dtype),
            "shape": [int(dimension) for dimension in engine.get_tensor_shape(name)],
        })
    return tensors


def infer(engine, x, batch, trt, cuda, repetitions=1, progress=None):
    """All passes use one context, one batch layout and native output buffers."""
    progress = progress or (lambda message: None)
    tensors = describe(engine, trt)
    inputs = [tensor for tensor in tensors if tensor["mode"] == "input"]
    outputs = [tensor for tensor in tensors if tensor["mode"] == "output"]
    if len(inputs) != 1 or [tensor["name"] for tensor in outputs] != [OUTPUT_NAME]:
        raise Refused("engine must have one input and the selected classifier output %s" % OUTPUT_NAME)
    inp = inputs[0]
    if str(x.dtype) != inp["dtype"]:
        raise Refused("inputs are %s but engine input is %s; nothing is cast silently" % (x.dtype, inp["dtype"]))
    if np.dtype(outputs[0]["dtype"]).kind != "f":
        raise Refused("classifier output must have a native floating-point dtype")
    context = engine.create_execution_context()
    if context is None:
        raise Refused("engine supplied no execution context")
    buffers, captures = {}, []
    try:
        for repetition in range(repetitions):
            started, chunks = _timestamp(), []
            for offset in range(0, len(x), batch):
                progress({"phase": "inference", "repetition_index": repetition, "batch_start": offset})
                part = np.ascontiguousarray(x[offset:offset + batch])
                if not context.set_input_shape(inp["name"], tuple(part.shape)):
                    raise Refused("engine refused frozen input shape %s" % (tuple(part.shape),))
                shape = tuple(int(dimension) for dimension in context.get_tensor_shape(OUTPUT_NAME))
                if shape != (batch, 1000):
                    raise Refused("classifier output shape must be (10, 1000), got %r" % (shape,))
                output = np.empty(shape, dtype=np.dtype(outputs[0]["dtype"]))
                host = {inp["name"]: part, OUTPUT_NAME: output}
                addresses = []
                for tensor in tensors:
                    name = tensor["name"]
                    needed = host[name].nbytes
                    pointer, allocated = buffers.get(name, (None, 0))
                    if allocated < needed:
                        if pointer is not None:
                            cuda.free(pointer)
                            del buffers[name]
                        pointer = cuda.malloc(needed)
                        buffers[name] = (pointer, needed)
                    addresses.append(pointer)
                cuda.to_device(buffers[inp["name"]][0], part)
                if not context.execute_v2(addresses):
                    raise RuntimeError("TensorRT execution failed at input %d" % offset)
                cuda.to_host(output, buffers[OUTPUT_NAME][0])
                if not np.all(np.isfinite(output)):
                    raise Refused("native output contains NaN or infinity at input %d" % offset)
                chunks.append(output)
                progress({"phase": "between-batches", "repetition_index": repetition, "batch_start": offset})
            captures.append({"started": started, "created": _timestamp(),
                             "arrays": {OUTPUT_NAME: np.concatenate(chunks, axis=0)}})
    finally:
        for pointer, _ in buffers.values():
            cuda.free(pointer)
    return captures, tensors


def run(engine_path, inputs_path, out_dir, onnx_path, policy_path, count=100,
        batch=10, repeat_out=None, trt=None, cuda=None, progress=None):
    started = _timestamp()
    destinations = [Path(out_dir)] + ([Path(repeat_out)] if repeat_out is not None else [])
    if len({str(path.resolve()) for path in destinations}) != len(destinations):
        raise Refused("initial and repeat destinations must be distinct")
    if any(path.exists() for path in destinations):
        raise Refused("capture destinations must be new directories; an existing run is never overwritten")
    x, policy, policy_sha, model_sha, raw_sha = prepare(inputs_path, onnx_path, policy_path, count, batch, started)
    synthetic = trt is not None or cuda is not None
    if trt is None:
        try:
            import tensorrt as trt
        except ImportError as exc:
            raise Refused("the existing TensorRT Python bindings are not importable: %s" % exc) from exc
    cuda = cuda if cuda is not None else Cuda()
    runtime_environment = environment(cuda, trt)
    engine_bytes = Path(engine_path).read_bytes()
    if not engine_bytes:
        raise Refused("engine file is empty")
    runtime = trt.Runtime(trt.Logger(trt.Logger.WARNING))
    engine = runtime.deserialize_cuda_engine(engine_bytes)
    if engine is None:
        raise Refused("TensorRT could not load this engine in the current runtime")
    captures, tensors = infer(engine, x, batch, trt, cuda, len(destinations), progress)
    captures[0]["started"] = started
    context_id, records = uuid.uuid4().hex, []
    for repetition, (destination, capture) in enumerate(zip(destinations, captures)):
        if progress is not None:
            progress({"phase": "writing", "repetition_index": repetition})
        arrays = capture["arrays"]
        record = {
            "kind": "run", "started": capture["started"], "created": capture["created"],
            "capture_format": "native-array", "capture_origin": "synthetic" if synthetic else "unverified",
            "policy": {"path": Path(policy_path).name, "sha256": policy_sha, "declared": policy["declared"]},
            "model": {"path": Path(onnx_path).name, "sha256": model_sha},
            "inputs": {"path": Path(inputs_path).name, "count": count, "sha256": sha256_arrays({"input": x}),
                       "file_sha256": raw_sha, "source_count": 100, "selection": "first %d" % count,
                       "dtype": str(x.dtype), "shape": list(x.shape)},
            "outputs": {"names": [OUTPUT_NAME], "sha256": sha256_arrays(arrays), "layout": "batched",
                        "dtype": str(arrays[OUTPUT_NAME].dtype), "shape": list(arrays[OUTPUT_NAME].shape)},
            "provider": {"preset": "tensorrt-engine-fp16", "name": "TensorRT engine, native runtime",
                         "options": {"precision": "fp16", "precision_status": "declared"},
                         "active": ["TensorRT " + str(getattr(trt, "__version__", "unknown"))]},
            "engine": {"path": Path(engine_path).name, "sha256": hashlib.sha256(engine_bytes).hexdigest(),
                       "bytes": len(engine_bytes), "tensors": tensors,
                       "built_from_model": "declared by the operator; retain the independent build command and log"},
            "runner": {"script": Path(__file__).name, "sha256": sha256_file(__file__)},
            "batch": batch, "batch_size": batch, "execution_context": context_id,
            "repetition_index": repetition, "process_id": os.getpid(),
            "command": {"outcome": "passed", "exit_code": 0},
            "environment": runtime_environment,
        }
        destination.mkdir(parents=True, exist_ok=False)
        np.savez(destination / "outputs.npz", **arrays)
        record["outputs"]["file_sha256"] = sha256_file(destination / "outputs.npz")
        # Written last. The calling process must also exit zero before a run is eligible.
        (destination / "run.json").write_text(json.dumps(record, indent=2, sort_keys=True, allow_nan=False) + "\n")
        records.append(record)
    return records


def _worker(arguments, connection):
    code = 0
    try:
        run(arguments["engine"], arguments["inputs"], arguments["out_dir"], arguments["onnx"],
            arguments["policy"], arguments["count"], arguments["batch"], arguments["repeat_out"],
            progress=lambda details: connection.send(dict(details, event="progress")))
        connection.send({"event": "result", "exit_code": 0, "message": "native arrays captured"})
    except Refused as exc:
        code = 2
        connection.send({"event": "result", "exit_code": code, "message": "refused: %s" % exc})
    except Exception as exc:  # the supervisor retains an explicit nonzero command outcome
        code = 1
        connection.send({"event": "result", "exit_code": code, "message": "failed: %s" % exc})
    finally:
        connection.close()
    raise SystemExit(code)


def _stop(process):
    if process.is_alive():
        process.terminate()
        process.join(2)
    if process.is_alive():
        process.kill()
        process.join(2)


def supervise(arguments, process_context=None, worker=None):
    """A parent watchdog also bounds startup, failed workers and finalization."""
    limit = arguments["batch_timeout"]
    if not math.isfinite(limit) or not 0 < limit <= 120:
        raise Refused("batch timeout must be finite, greater than zero and at most 120 seconds")
    context = process_context or multiprocessing.get_context("spawn")
    receiver, sender = context.Pipe(duplex=False)
    process = context.Process(target=worker or _worker, args=(arguments, sender))
    phase, result, pipe_open = "initialization", None, True
    deadline = time.monotonic() + limit
    process.start()
    sender.close()
    try:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                _stop(process)
                return 124, "TIMED OUT during %s; limit %s seconds" % (phase, limit)
            handles = [process.sentinel] + ([receiver] if pipe_open else [])
            ready = wait(handles, timeout=remaining)
            if not ready:
                _stop(process)
                return 124, "TIMED OUT during %s; limit %s seconds" % (phase, limit)
            if pipe_open and receiver in ready:
                try:
                    message = receiver.recv()
                except EOFError:
                    pipe_open = False
                else:
                    if not isinstance(message, dict) or message.get("event") not in ("progress", "result"):
                        _stop(process)
                        return 1, "failed: invalid worker message"
                    if message["event"] == "result":
                        result, phase = message, "finalization"
                    else:
                        phase = message.get("phase", "inference")
                    deadline = time.monotonic() + limit
            if process.sentinel in ready:
                # A spawn sentinel may become readable just before waitpid can
                # reap the process. Keep this wait inside the same deadline.
                process.join(min(0.1, max(0.0, deadline - time.monotonic())))
                if process.exitcode is None:
                    continue
                # A pipe can remain readable after the exit sentinel; drain queued messages.
                while pipe_open and receiver.poll():
                    try:
                        message = receiver.recv()
                    except EOFError:
                        pipe_open = False
                        break
                    if isinstance(message, dict) and message.get("event") == "result":
                        result = message
                if result is None:
                    return 1, "failed: worker exited without a completion record (exit %s)" % process.exitcode
                code = result.get("exit_code")
                if type(code) is not int or code not in (0, 1, 2) or process.exitcode != code:
                    return 1, "failed: worker completion disagrees with process exit %s" % process.exitcode
                return code, result.get("message", "worker finished")
    finally:
        _stop(process)
        receiver.close()
        if not process.is_alive():
            process.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("engine")
    parser.add_argument("inputs", help="the complete frozen 100-image in.bin")
    parser.add_argument("out_dir", help="a new capture directory")
    parser.add_argument("--onnx", required=True)
    parser.add_argument("--policy", required=True)
    parser.add_argument("--count", type=int, choices=(20, 100), default=100)
    parser.add_argument("--batch", type=int, default=10)
    parser.add_argument("--repeat-out", help="a new directory for an identical pass in the same execution context")
    parser.add_argument("--batch-timeout", type=float, default=120.0)
    arguments = vars(parser.parse_args(argv))
    try:
        code, message = supervise(arguments)
    except Refused as exc:
        code, message = 2, "refused: %s" % exc
    print("native: " + message, file=sys.stdout if code == 0 else sys.stderr)
    return code


if __name__ == "__main__":
    sys.exit(main())
