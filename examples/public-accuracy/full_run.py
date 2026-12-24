#!/usr/bin/env python3
"""Run a predeclared public native-output session within one bounded block.

Last updated: 2026-12-05

Python 3.8+, numpy, and the adjacent evidence.py and native.py. Preparation of
public inputs may happen earlier in the block; --block-started must name that
actual start. Transfer and cleanup time is reserved before starting any build.
This records execution and data integrity, never a hardware acceptance claim.
"""

import argparse
import json
import math
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import time
from datetime import datetime, timezone

import evidence


BUILD_LIMITS = (1200, 600, 600, 600, 600)
BATCH_LIMIT = 120


def _utc():
    return datetime.now(timezone.utc).isoformat()


def _save(root, record):
    temporary = root / "session.json.partial"
    temporary.write_text(json.dumps(record, sort_keys=True, indent=2, allow_nan=False) + "\n")
    os.replace(str(temporary), str(root / "session.json"))


def _not_run(reason):
    return {"outcome": "not run", "exit_code": None, "reason": reason}


def _stop_group(process):
    """A native helper has a child worker; terminate the entire command group."""
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        return "process did not exit within five seconds of group termination"
    return None


def command(argv, log_path, limit, deadline):
    """Record configured stop limits and exit status, without performance metrics."""
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return _not_run("whole-block execution budget exhausted; transfer time reserved")
    effective = min(limit, remaining)
    result = {"argv": [str(arg) for arg in argv], "started": _utc(),
              "limit_seconds": limit, "effective_limit_seconds": effective,
              "log": log_path.name}
    log_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with log_path.open("xb") as log:
            process = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=log,
                                       stderr=subprocess.STDOUT, start_new_session=True)
            try:
                code = process.wait(timeout=effective)
            except subprocess.TimeoutExpired:
                result.update(outcome="timed out", exit_code=124)
                cleanup = _stop_group(process)
                if cleanup:
                    result["cleanup_failure"] = cleanup
            except KeyboardInterrupt:
                result.update(outcome="failed", exit_code=130, reason="operator interrupted this command")
                cleanup = _stop_group(process)
                if cleanup:
                    result["cleanup_failure"] = cleanup
            except BaseException:
                _stop_group(process)
                raise
            else:
                result.update(outcome="passed" if code == 0 else "timed out" if code == 124 else "failed",
                              exit_code=code)
    except OSError as exc:
        result.update(outcome="failed", exit_code=None, reason=str(exc))
    return result


def _budget(started, seconds, reserve):
    if type(seconds) is not int or not 0 < seconds <= 3600:
        raise evidence.Refused("the whole optional block must be between 1 and 3600 seconds")
    if type(reserve) is not int or not 60 <= reserve < seconds:
        raise evidence.Refused("reserve at least 60 seconds for sealing, transfer and cleanup")
    try:
        start = datetime.fromisoformat(started.replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        raise evidence.Refused("block start needs an actual dated timestamp with timezone")
    if start.tzinfo is None:
        raise evidence.Refused("block start needs a timezone")
    age = (datetime.now(timezone.utc) - start).total_seconds()
    if not math.isfinite(age) or age < 0:
        raise evidence.Refused("block start cannot be in the future")
    return time.monotonic() + max(0.0, seconds - reserve - age)


def _new_workspace(path, session):
    work = Path(path).resolve()
    root = Path(session).resolve()
    try:
        work.relative_to(root)
    except ValueError:
        pass
    else:
        raise evidence.Refused("engine workspace must be outside the evidence session")
    if work.exists() or work.is_symlink():
        raise evidence.Refused("use a new engine workspace; never reuse a partial build")
    work.mkdir(parents=True)
    return work


def run(session_dir, inputs_path, model_path, work_dir, archive_path, block_started,
        seconds=3600, reserve=300, trtexec="/usr/src/tensorrt/bin/trtexec", python=sys.executable,
        execute=None):
    """Capture A6 and all fifteen A7 runs, preserving unsuccessful commands."""
    execute = execute or command
    deadline = _budget(block_started, seconds, reserve)
    root = Path(session_dir).resolve()
    archive = Path(archive_path).resolve()
    if archive.exists() or archive.is_symlink():
        raise evidence.Refused("use a new archive path")
    try:
        archive.relative_to(root)
    except ValueError:
        pass
    else:
        raise evidence.Refused("write the archive outside its source session")
    state = evidence.validate_session(root)["session"]
    if state["runs"] or state["builds"] or "capture_started" in state:
        raise evidence.Refused("a session can only be executed once")
    inputs, model = Path(inputs_path).resolve(), Path(model_path).resolve()
    if evidence.sha256_file(inputs) != evidence.INPUTS_FILE_SHA256 \
            or evidence.sha256_file(model) != evidence.MODEL_SHA256:
        raise evidence.Refused("actual public input or model file differs from the policy")
    binary = Path(shutil.which(str(trtexec)) or str(trtexec)).resolve()
    if not binary.is_file():
        raise evidence.Refused("the TensorRT builder executable is unavailable")
    work = _new_workspace(work_dir, root)
    capture = root / "capture"
    capture.mkdir()
    source = Path(__file__).resolve().parent
    for name in ("native.py", "evidence.py", "full_run.py"):
        shutil.copyfile(source / name, capture / name)
    build_shape = "data:" + "x".join(str(value) for value in (10,) + evidence.INPUT_SHAPE[1:])
    state.update(capture_started=_utc(),
                 block={"started": block_started, "limit_seconds": seconds,
                        "reserve_seconds": reserve, "batch_limit_seconds": BATCH_LIMIT},
                 capture_sources={name: evidence.sha256_file(capture / name)
                                  for name in ("native.py", "evidence.py", "full_run.py")},
                 configuration={"precision": "fp16", "precision_status": "declared",
                                "shape": build_shape, "batch_size": 10,
                                "builder_sha256": evidence.sha256_file(binary),
                                "build_flags": ["--fp16", "--shapes=" + build_shape, "--skipInference"],
                                "timing_cache": "fresh builder process; no timingCacheFile supplied; default in-memory cache",
                                "tf32": "builder default; no full-FP32 control claimed"},
                 diagnostics={"fp32_control": {"outcome": "not run", "tf32": "not measured",
                                              "reason": "optional diagnostic; no time reserved in this A6/A7 command"}})
    builds = [{"build": i, "engine": {"path": "build-%d.engine" % i},
               "command": _not_run("pending build")} for i in range(1, 6)]
    runs = [{"path": "a6", "policy": evidence.POLICY_PATHS["a6"], "build": 1,
             "command": _not_run("pending capture")}]
    for i in range(1, 6):
        runs.extend({"path": "build-%d/%s" % (i, mode), "policy": evidence.POLICY_PATHS["a7"],
                     "build": i, "command": _not_run("pending capture")}
                    for mode in ("initial", "repeat", "reload"))
    state.update(builds=builds, runs=runs)
    _save(root, state)

    def capture_run(engine, rows, count):
        args = [str(python), str(capture / "native.py"), str(engine), str(inputs), str(root / rows[0]["path"]),
                "--onnx", str(model), "--policy", str(root / rows[0]["policy"]),
                "--count", str(count), "--batch", "10", "--batch-timeout", str(BATCH_LIMIT)]
        if len(rows) == 2:
            args.extend(["--repeat-out", str(root / rows[1]["path"])])
        # The native supervisor enforces every batch and initialization/write phase.
        # This outer bound also catches failure of the supervisor itself.
        limit = BATCH_LIMIT * (count // 10 * len(rows) + 2 + len(rows))
        result = execute(args, root / "logs" / (rows[0]["path"].replace("/", "-") + ".log"),
                         limit, deadline)
        for row in rows:
            row["command"] = dict(result)
        _save(root, state)
        if result.get("exit_code") == 130:
            state["interruption"] = "operator interrupted a command; incomplete commands cannot qualify"
            return "interrupted"
        return result["outcome"]

    interrupted = False
    try:
        for index, build in enumerate(builds):
            number = index + 1
            engine = work / build["engine"]["path"]
            partial = engine.with_suffix(".engine.partial")
            argv = [str(binary), "--onnx=" + str(model), "--fp16", "--shapes=" + build_shape,
                    "--skipInference", "--saveEngine=" + str(partial)]
            result = execute(argv, root / "logs" / ("build-%d.log" % number), BUILD_LIMITS[index], deadline)
            build["command"] = result
            if result["outcome"] == "passed":
                if not partial.is_file() or partial.stat().st_size == 0:
                    result.update(outcome="failed", reason="successful builder did not leave a nonempty engine")
                else:
                    os.replace(str(partial), str(engine))
                    build["engine"].update(sha256=evidence.sha256_file(engine), bytes=engine.stat().st_size)
            elif partial.is_file():
                build["partial_engine"] = {"sha256": evidence.sha256_file(partial), "bytes": partial.stat().st_size,
                                           "eligible": False}
            _save(root, state)
            if result.get("exit_code") == 130:
                interrupted = True
                state["interruption"] = "operator interrupted a command; incomplete commands cannot qualify"
                break
            if result["outcome"] in ("timed out", "not run"):
                break
            if result["outcome"] != "passed":
                continue
            if number == 1 and capture_run(engine, [runs[0]], 100) in ("timed out", "not run", "interrupted"):
                break
            initial, repeat, reload = runs[1 + index * 3:4 + index * 3]
            outcome = capture_run(engine, [initial, repeat], 20)
            if outcome in ("timed out", "not run", "interrupted"):
                break
            if outcome == "passed" and capture_run(engine, [reload], 20) in ("timed out", "not run", "interrupted"):
                break
    except KeyboardInterrupt:
        interrupted = True
        state["interruption"] = "operator interruption; incomplete commands cannot qualify"
    except Exception as exc:
        state["capture_error"] = "%s: %s" % (type(exc).__name__, exc)
    finally:
        for row in builds + runs:
            if row["command"]["outcome"] == "not run":
                row["command"]["reason"] = "not attempted: prior failure, interruption or available block budget"
        state["capture_finished"] = _utc()
        _save(root, state)
    bundle = evidence.seal(root, archive)
    outcomes = [row["command"]["outcome"] for row in builds + runs]
    if "timed out" in outcomes:
        code = 124
    elif interrupted or state.get("interruption") or state.get("capture_error") \
            or any(outcome != "passed" for outcome in outcomes):
        code = 1
    elif not all(row["eligible"] for row in bundle["runs"]):
        code = 2
    else:
        code = 0
    return {"exit_code": code, "bundle": bundle, "qualification": "not established",
            "scope": "command and transport evidence; independent scoring and hardware provenance remain"}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("session")
    parser.add_argument("--inputs", required=True, help="complete frozen 100-image in.bin")
    parser.add_argument("--onnx", required=True)
    parser.add_argument("--work-dir", required=True, help="new folder outside the evidence session")
    parser.add_argument("--archive", required=True, help="new archive outside the evidence session")
    parser.add_argument("--block-started", required=True, help="UTC start of the optional block, before preparation")
    parser.add_argument("--seconds", type=int, default=3600)
    parser.add_argument("--reserve-seconds", type=int, default=300)
    parser.add_argument("--trtexec", default="/usr/src/tensorrt/bin/trtexec")
    parser.add_argument("--python", default=sys.executable, help="system interpreter with TensorRT bindings")
    args = parser.parse_args(argv)
    try:
        result = run(args.session, args.inputs, args.onnx, args.work_dir, args.archive, args.block_started,
                     args.seconds, args.reserve_seconds, args.trtexec, args.python)
    except (evidence.Refused, OSError) as exc:
        print("refused: %s" % exc, file=sys.stderr)
        return 2
    print(json.dumps(result, sort_keys=True, indent=2, allow_nan=False))
    return result["exit_code"]


if __name__ == "__main__":
    sys.exit(main())
