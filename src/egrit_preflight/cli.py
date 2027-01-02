"""Command line. Exit codes: 0 no FAIL; 1 at least one FAIL; 2 usage error or consent not given;
3 unresolved pipeline decision, strict UNKNOWN, or device --observe refused; 4 internal error (the tool failed, there is no result);
130 interrupted."""

import argparse
import hashlib
import json
import math
import os
import re
import sys
from pathlib import Path

from . import __version__, report as reportmod, safe, smoke as smokemod
from . import assessment, engine, pipeline, update
from . import capture as capturemod
from . import catalogue
from . import envid
from . import evidence_validation as evidencemod
from . import profile as profilemod
from .catalogue import JETPACK_TEMPLATES
from . import assessment_v2
from . import outcomes as o
from . import pack as packmod
from . import verify as verifymod
from .device import inspect_device
from .observe import Refused, observe_device
from .context import summary as context_summary
from .inventory import collect_inventory
from .readiness import inspect_readiness
from .gpu_probe import probe, PLATFORMS
from .doctor import run_doctor
from .image import DIGEST_RE, inspect_image, valid_reference
from .runner import LocalDockerUnavailable, local_docker
from .smoke import DEFAULT_TEST, TESTS, run_smoke


MARK = {o.PASS: "PASS", o.FAIL: "FAIL", o.UNKNOWN: "UNKNOWN", o.REQUIRES_HARDWARE: "REQUIRES_HARDWARE",
        o.NOT_AVAILABLE_HERE: "NOT_AVAILABLE_HERE"}


def _human(title, checks, out):
    """Terminal output. Text that came from a container or a registry is scrubbed of control characters first."""
    print(safe.clean(title), file=out)
    for c in checks:
        print(safe.clean(f"  [{MARK[o.label(c)]}] {c['id']}: {c['summary']}"), file=out)
        if c.get("detail") and isinstance(c["detail"], str):
            print(safe.clean(f"      {c['detail']}"), file=out)
        if c.get("available_when"):
            print(safe.clean(f"      available when: {c['available_when']}"), file=out)
        if c.get("remediation"):
            for line in c["remediation"].splitlines():
                print(safe.clean(f"      -> {line}"), file=out)
    print(f"Overall: {o.overall(checks)}", file=out)


def _doctor_environment(env, out):
    """What doctor read before any runtime check (#120). Read from this process; the host is not authenticated."""
    def yes_no(value, yes, no, unknown="not established"):
        return unknown if value is None else (yes if value else no)
    lines = ["Environment (read from this process):",
             f"  Board: {env['board'] or 'not readable'}; Jetson Linux: "
             f"{env['jetson_linux'] or ('not recognised' if env['release_file_readable'] else 'no release file')}",
             "  Container: " + yes_no(env["container"], "yes (a container marker is present)", "no marker found"),
             "  GPU device nodes openable: " + (", ".join(env["gpu_device_nodes_openable"]) or "none"),
             "  Container runtimes on PATH: " + (", ".join(env["runtimes_on_path"]) or "none"),
             "  Unprivileged user namespaces: " + (env["user_namespaces"] or "not established")]
    for line in lines:
        print(safe.clean(line), file=out)


def _doctor_usable(usable, out):
    print(safe.clean("You can use here: " + ", ".join(usable["available"])), file=out)
    if usable["unavailable"]:
        print(safe.clean("Not available here: " + "; ".join(f"{u['command']} ({u['why']})"
                                                           for u in usable["unavailable"])), file=out)


def _seconds(text):
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r} is not a number")
    if not math.isfinite(value) or not 1 <= value <= 3600:
        raise argparse.ArgumentTypeError("must be between 1 and 3600 seconds")
    return value


def _exit(checks, strict):
    outcomes = {c["outcome"] for c in checks}
    if o.FAIL in outcomes:
        return 1
    if strict and o.UNKNOWN in outcomes:
        return 3
    return 0


def build_parser():
    p = argparse.ArgumentParser(
        prog="egrit-preflight",
        description="Free, open-source ARM64 container preflight checks for NVIDIA Jetson and edge AI development. "
                    "Local only: no account, no telemetry. A pass here is not Jetson, CUDA or TensorRT compatibility.")
    p.add_argument("--version", action="version", version=f"egrit-preflight {__version__}")
    sub = p.add_subparsers(dest="command", required=True, metavar="{doctor,device,gpu-probe,engine,target,pack,verify,validate,image,smoke,report,capture,assess,pipeline,update}")

    def common(sp, image_required=False):
        sp.add_argument("--json", action="store_true", help="print the machine-readable report")
        sp.add_argument("--strict", action="store_true", help="exit 3 if any check is UNKNOWN")

    eng = sub.add_parser("engine", help="compare recorded engine build facts with a target inventory, or write "
                                        "the build record on the building machine")
    common(eng)
    for arg in ("engine", "build-record", "target"):
        eng.add_argument("--" + arg, help="(compare) required with the other two")
    eng.add_argument("--record", metavar="ENGINE",
                     help="write a build record for this engine file from the facts readable on this machine; the "
                          "file is only hashed")
    eng.add_argument("-o", "--output", help="with --record: write the record to this new file (never overwritten)")

    d = sub.add_parser("doctor", help="check Docker, Buildx and ARM64 execution support (read-only)")
    common(d)

    assess = sub.add_parser("assess", help="assess a declared workload offline against a target reference (JSON output)")
    assess.add_argument("--target", choices=sorted(assessment_v2.DEFAULT_CONFIGURATION), required=True)
    assess.add_argument("--workload", required=True,
                        help="a version 1 workload, or a version 2 one (format egrit-preflight.target-workload/2)")
    assess.add_argument("--configuration", help="target reference configuration (version 2 workloads only)")

    pl = sub.add_parser("pipeline", help="compare digest-pinned application pipeline declaration and static facts offline (JSON output)")
    pl.add_argument("--workload", required=True, help="path to workload artifact bytes")
    pl.add_argument("--config", required=True, help="path to configuration artifact bytes")
    pl.add_argument("--declaration", help="path to pipeline declaration JSON (egrit-preflight.pipeline/1)")
    pl.add_argument("--facts", help="path to pipeline facts JSON (egrit-preflight.pipeline-facts/1)")
    pl.add_argument("--declaration-pin", help="independently supplied expected sha256 digest of declaration")
    pl.add_argument("--facts-pin", help="independently supplied expected sha256 digest of facts")
    pl.add_argument("--expected-manifest", help="independently supplied expected sha256 manifest digest")
    pl.add_argument("--expected-platform", help="independently supplied expected platform (e.g. linux/arm64)")
    pl.add_argument("--expected-target", help="independently supplied expected target identity")
    pl.add_argument("--result-format", choices=("3", "4"), default="3",
                    help="result format version: 3 (default), or 4, which tells an observation on the target from one "
                         "off it and does not let an estimate alone establish a match")
    pl.add_argument("--allow-unresolved", action="store_true",
                    help="exit 0 for an unresolved decision; by default unresolved exits 3, because unknown is not success. "
                         "With --result-format 4, a match that rests only on an estimate still exits 3")
    pl.add_argument("--strict", action="store_true",
                    help="accepted for compatibility; unresolved already exits 3 unless --allow-unresolved is given")

    up = sub.add_parser("update", help="assess an update offline from two Nix path-info exports or two Yocto image "
                                       "manifests (JSON output; nothing is fetched or applied)")
    up.add_argument("--from", dest="update_from", required=True, metavar="FILE",
                    help="what the board carries now: 'nix path-info --json --recursive' output, or an image manifest")
    up.add_argument("--to", dest="update_to", required=True, metavar="FILE",
                    help="the candidate, in the same form as --from")
    up.add_argument("--inventory", metavar="FILE",
                    help="a saved 'device --inventory --json' record from the board, taken before the update")
    up.add_argument("--after", metavar="FILE",
                    help="a saved 'device --inventory --json' record taken after the update was applied (Nix)")
    up.add_argument("--execution-receipt", metavar="FILE",
                    help="a network-denied execution receipt for the --to file; read as a declaration, never as "
                         "verified execution. The result is then update-assessment/2")
    up.add_argument("--execution-receipt-pin", metavar="SHA256",
                    help="the receipt's expected SHA-256, obtained separately; a receipt that disagrees is refused")
    up.add_argument("--strict", action="store_true", help="exit 3 if nothing failed but something is UNKNOWN")

    device = sub.add_parser("device", help="read local JetPack and Jetson Linux versions")
    device.add_argument("--container-readiness", action="store_true", help="inspect NVIDIA container prerequisites without executing a container")
    device.add_argument("--inventory", action="store_true", help="include sourced local device and runtime facts")
    device.add_argument("--observe", action="store_true",
                        help="write a target record graded observed, read from this device's own files; refused, "
                             "with every reason, unless each fact is read on an aarch64 host outside a container")
    device.add_argument("--check-sudo", action="store_true",
                        help="with --inventory: run 'sudo -n true' once to see whether admin rights need a password "
                             "(it can write a line to the host's security log; no other sudo command is ever run)")
    device.add_argument("--check-network", action="store_true",
                        help="with --inventory: explicitly contact four public package/registry hosts using HTTPS HEAD")
    device.add_argument("--flake-lock", metavar="FILE", help="with --inventory: hash a supplied local flake.lock and inspect its header")
    device.add_argument("--nix-closure", metavar="FILE", help="with --inventory: inspect static presence of a supplied list of Nix store paths, or of a nix path-info --json export and its references")
    device.add_argument("--workspace", default=".", help="filesystem to measure with --inventory (default current directory)")
    device.add_argument("--json", action="store_true", help="print a target record suitable for image --target")
    device.add_argument("--strict", action="store_true", help="exit 3 if requested facts or readiness checks are unknown; not hardware acceptance")

    gpu = sub.add_parser("gpu-probe", help="initialise the CUDA driver in a trusted pinned image")
    gpu.add_argument("--image", required=True)
    gpu.add_argument("--platform", choices=PLATFORMS, default=PLATFORMS[0],
                     help="linux/amd64 is a non-Jetson driver diagnostic; default linux/arm64")
    gpu.add_argument("--check-default-runtime", action="store_true",
                     help="amd64 only: also execute using the daemon default runtime with device 0 visible")
    gpu.add_argument("--access", choices=("nvidia", "cdi"), default="nvidia")
    gpu.add_argument("--timeout", type=_seconds, default=30.0)
    gpu.add_argument("--pull", action="store_true")
    gpu.add_argument("--yes", action="store_true", help="consent to GPU access and image execution")
    gpu.add_argument("--json", action="store_true")

    target = sub.add_parser("target", help="print a bundled declared JetPack or board target record as JSON, "
                                           "list them, or show the nearest ones to a Jetson Linux release")
    which = target.add_mutually_exclusive_group(required=True)
    which.add_argument("--jetpack", choices=JETPACK_TEMPLATES, help="JetPack release to export")
    which.add_argument("--board", choices=sorted(catalogue.BOARD_NAMES),
                       help="vendor board to export, for image or report --target; its installed versions are not "
                            "established")
    which.add_argument("--list", action="store_true", help="list every bundled record with its source and date")
    which.add_argument("--nearest", action="store_true",
                       help="the bundled records either side of this device's Jetson Linux (or --l4t); neighbours, "
                            "never this device's release")
    which.add_argument("--from-profile", metavar="PROFILE",
                       help="read a vendor target profile (docs/vendor-target-profile.md) and print the target record "
                            "it supports, graded declared; a profile with any problem is refused with every reason")
    target.add_argument("--l4t", help="with --nearest: a Jetson Linux version such as 36.4.7, instead of this device's")
    target.add_argument("--json", action="store_true", help="with --list or --nearest: print JSON")

    pk = sub.add_parser("pack", help="check a target-record pack offline: format, digest and validity dates")
    pk.add_argument("pack", help="the pack file")
    pk.add_argument("--sha256", help="refuse the pack unless the file's SHA-256 is this (a pin obtained separately)")
    pk.add_argument("--record", help="print this record of the pack as JSON")
    pk.add_argument("--json", action="store_true", help="print the result as JSON")

    vf = sub.add_parser("verify", help="check the signature on a pack or a receipt against your own trust roots, offline")
    vf.add_argument("kind", choices=("pack", "receipt"), help="what the file is")
    vf.add_argument("file", help="the signed pack or receipt")
    vf.add_argument("--trust-roots", required=True, help="JSON file of key ids to public keys and their roles")
    vf.add_argument("--json", action="store_true", help="print the answer as JSON")

    val = sub.add_parser("validate", help="check saved Preflight JSON, archive or native capture paste offline")
    val.add_argument("file", metavar="FILE", help="a local regular JSON, archive or native capture paste file")
    val.add_argument("--reference-sha256", metavar="PIN",
                     help="independently supplied reference digest, only for a version 2 target assessment")
    val.add_argument("--json", action="store_true", help="print the validation result as JSON")

    def target_options(sp):
        sp.add_argument("--target-id", help="with a target-record pack as --target: the id of the record to use")
        sp.add_argument("--target-pack-sha256", help="with a pack as --target: refuse it unless the file's SHA-256 is this")

    i = sub.add_parser("image", help="inspect an image reference (nothing is pulled or run)")
    i.add_argument("--image", required=True, help="image reference, ideally name:tag@sha256:<digest>")
    i.add_argument("--target", help="target record JSON with JetPack / L4T / CUDA versions")
    i.add_argument("--require-digest", action="store_true", help="treat a mutable tag as FAIL, not UNKNOWN")
    target_options(i)
    common(i)

    s = sub.add_parser("smoke", help="run one CPU-only linux/arm64 container test (needs --yes)")
    s.add_argument("--image", required=True, help="image reference, ideally name:tag@sha256:<digest>")
    s.add_argument("--test", default=DEFAULT_TEST, choices=sorted(TESTS), help="allowlisted test (default: arch)")
    s.add_argument("--module", help="module name for --test python-import (no network, no GPU)")
    s.add_argument("--timeout", type=_seconds, default=60.0, help="seconds before the container is removed (default 60)")
    s.add_argument("--pull", action="store_true", help="allow 'docker pull --platform linux/arm64' of the image first")
    s.add_argument("--allow-mutable", action="store_true", help="run a tag that is not pinned by digest")
    s.add_argument("--yes", action="store_true", help="consent to running this image's code in a container")
    common(s)

    r = sub.add_parser("report", help="doctor (+ image, + smoke) as one report")
    r.add_argument("--image")
    r.add_argument("--dry-run", action="store_true", help="preview report steps without running or writing anything")
    r.add_argument("--local-only", action="store_true",
                   help="inspect metadata using only the Linux system Docker socket; no registry lookup or image save")
    r.add_argument("--target", help="target record JSON, such as one saved from target --jetpack or target --board; "
                                    "recorded only with --image")
    target_options(r)
    r.add_argument("--require-digest", action="store_true")
    r.add_argument("--smoke", action="store_true", help="also run the smoke test (needs --image and --yes)")
    r.add_argument("--test", default=DEFAULT_TEST, choices=sorted(TESTS))
    r.add_argument("--module", help="module name for --test python-import")
    r.add_argument("--timeout", type=_seconds, default=60.0)
    r.add_argument("--pull", action="store_true")
    r.add_argument("--allow-mutable", action="store_true")
    r.add_argument("--yes", action="store_true")
    r.add_argument("-o", "--output", help="write the report to this file; print a short summary instead, or the whole report as well with --json")
    common(r)
    cap = sub.add_parser("capture", help="run the read-only commands once and write one bundle that can leave the "
                                         "machine, with a hash line and a paste-safe form")
    cap.add_argument("-d", "--directory", help="the new bundle directory (default preflight-capture-<UTC time>); "
                                               "never an existing path")
    cap.add_argument("--dry-run", action="store_true",
                     help="preview capture steps without running or writing anything")
    cap.add_argument("--json", action="store_true", help="print the machine-readable capture plan (with --dry-run)")
    cap.add_argument("--image", help="also inspect this digest-pinned image from the local Docker only (no registry)")
    cap.add_argument("--engine", help="also compare this engine (with --build-record and --engine-target)")
    cap.add_argument("--build-record", help="the engine's build record")
    cap.add_argument("--engine-target", help="the inventory or target record to compare the engine with")
    cap.add_argument("--workload", help="also assess this declared workload (with --assess-target)")
    cap.add_argument("--assess-target", choices=sorted(assessment_v2.DEFAULT_CONFIGURATION),
                     help="the target for --workload")
    cap.add_argument("--flake-lock", metavar="FILE", help="include a supplied local flake.lock digest and header in inventory")
    cap.add_argument("--nix-closure", metavar="FILE", help="include static presence evidence for a supplied list of Nix store paths or a nix path-info --json export")
    cap.add_argument("--paste", action="store_true",
                     help="also print the bundle as narrow, numbered, checksummed lines for copying from a console")
    cap.add_argument("--restore", metavar="FILE",
                     help="rebuild a bundle from pasted text (FILE, or - for standard input) into -d DIRECTORY")
    return p


PLACEHOLDER = "IMAGE_REF"
BARE_USAGE = {
    "image": lambda: ("usage: egrit-preflight image --image REFERENCE [--target FILE]\n"
                      "Inspects an image without pulling or running it, for example:\n"
                      "  egrit-preflight image --image ubuntu:24.04@sha256:<digest>"),
    "target": lambda: ("usage: egrit-preflight target (--jetpack VERSION | --board BOARD | --list | --nearest [--l4t X.Y.Z]) [--json]\n"
                       "Prints a bundled, declared target record. Releases: " + ", ".join(JETPACK_TEMPLATES)
                       + ". Boards: " + ", ".join(sorted(catalogue.BOARD_NAMES))),
    "pack": lambda: ("usage: egrit-preflight pack PACK_FILE [--sha256 HEX] [--record ID] [--json]\n"
                     "Checks a target-record pack offline: format, digest and validity dates."),
}


def _file_problem(exc):
    """One plain sentence for a file that could not be read, instead of a bare [Errno 2]."""
    if isinstance(exc, FileNotFoundError):
        return f"File not found: {safe.clean(exc.filename)}"
    if isinstance(exc, PermissionError):
        return f"Permission denied reading {safe.clean(exc.filename)}"
    if isinstance(exc, IsADirectoryError):
        return f"Expected a file, found a directory: {safe.clean(exc.filename)}"
    return safe.clean(exc)


def _consent_refusal(args, err):
    print("Refusing to run: smoke executes code from the image inside a container.\n"
          "Containers isolate processes; they are not a security boundary against a hostile image. "
          "Only test images you trust.\nIt would run (with --network none, read-only, all capabilities dropped, "
          "no mounts, no GPU):\n  " + " ".join(smokemod.build_run_argv(args.image, args.test, "NAME", args.module or "MODULE")) +
          "\nRe-run with --yes to consent.", file=err)
    return 2


def main(argv=None, out=None, err=None, **hooks):
    """hooks (runner=...) let tests replace the subprocess runner."""
    out, err = out or sys.stdout, err or sys.stderr
    try:
        try:
            return _main(argv, out, err, hooks)
        finally:
            # Small writes, including argparse help, can stay buffered until interpreter shutdown.
            if out is sys.stdout:
                out.flush()
    except BrokenPipeError:
        if out is sys.stdout:
            _silence(out)
        return 141


def _main(argv, out, err, hooks):
    words = list(sys.argv[1:] if argv is None else argv)
    if len(words) == 1 and words[0] in BARE_USAGE:
        print(BARE_USAGE[words[0]](), file=err)
        return 2
    args = build_parser().parse_args(argv)
    if getattr(args, "image", None) and PLACEHOLDER in args.image:
        print(f"Replace {PLACEHOLDER} with your image reference, for example "
              "ubuntu:24.04@sha256:<digest> (see the README for how to find a digest).", file=err)
        return 2
    try:
        makes_report = (args.command == "report" and not args.dry_run) or (
            args.command in {"doctor", "image", "smoke"} and args.json)
        if makes_report and "SOURCE_DATE_EPOCH" in os.environ:
            reportmod.timestamp()  # Fail before Docker operations or report output writes.
        return _run(args, out, err, hooks)
    except (reportmod.InvalidSourceDateEpoch, LocalDockerUnavailable) as exc:
        print(f"egrit-preflight: {exc}", file=err)
        return 2
    except KeyboardInterrupt:
        print("egrit-preflight: interrupted", file=err)
        return 130
    except BrokenPipeError:
        raise
    except Exception as exc:
        # A crash must not look like a failed check (exit 1). Set EGRIT_PREFLIGHT_DEBUG=1 for the traceback.
        if os.environ.get("EGRIT_PREFLIGHT_DEBUG"):
            raise
        print(f"egrit-preflight: internal error ({type(exc).__name__}); no result was produced. "
              "Please report it with the command you ran. EGRIT_PREFLIGHT_DEBUG=1 shows the traceback.", file=err)
        return 4


def _report_problem(args):
    """Report usage/consent checks that require only the parsed arguments."""
    if args.local_only and (not valid_reference(args.image) or not DIGEST_RE.search(args.image)
                            or args.smoke or args.pull or args.allow_mutable):
        return "report --local-only needs a digest-pinned --image and forbids --smoke, --pull and --allow-mutable."
    if args.smoke and not (args.image and args.yes):
        return "report --smoke needs --image and --yes (consent to run the image)."
    return None


def _report_steps(args):
    return ("doctor",) + (("image",) if args.image else ()) + (("smoke",) if args.smoke else ())


def _run_report_steps(args, steps, runner_kw):
    """Run the same ordered selection exposed by the preview."""
    kw = dict(runner_kw, local_only=True) if args.local_only else runner_kw
    results = {}
    for step in steps:
        if step == "doctor":
            results[step] = run_doctor(**kw)
        elif step == "image":
            results[step] = inspect_image(args.image, args.target, args.local_only or args.require_digest,
                                          target_id=args.target_id, pack_sha256=args.target_pack_sha256, **kw)
        elif step == "smoke":
            results[step] = run_smoke(args.image, args.test, args.timeout, args.pull, args.allow_mutable,
                                       module=args.module, **kw)
    return results["doctor"], results.get("image"), results.get("smoke")


def _report_preview(args, steps, out):
    planned = []
    for step in steps:
        if step == "doctor":
            planned.append({"id": step, "intent": "Read host facts and check the Docker client and daemon."})
        elif step == "image":
            reference_valid = valid_reference(args.image)
            registry = not args.local_only and reference_valid
            if not reference_valid:
                intent = "Check image reference syntax; an invalid reference cannot be inspected."
            elif args.local_only:
                intent = "Inspect local image metadata only, without a registry lookup or image save."
            else:
                intent = "Inspect image metadata, with possible registry queries and local image streaming."
            planned.append({"id": step, "intent": intent, "registry_metadata": "conditional" if registry else "disabled",
                            "local_image_stream": "conditional" if registry else "disabled",
                            "pull": "disabled", "container_run": "disabled"})
        elif step == "smoke":
            refusal, _ = smokemod.argument_preflight(args.image, args.test, args.allow_mutable, args.module)
            blocked = {
                "reference.valid": "invalid image reference",
                "smoke.test": "unknown smoke test",
                "smoke.module": "python-import requires a valid module name",
                "reference.pinned": "image is not pinned and mutable tags were not allowed",
            }
            action = "disabled" if refusal else "conditional"
            intent = ("No smoke Docker actions: " + blocked[refusal] + "." if refusal else
                      "Attempt the consented CPU-only test if smoke's own daemon and image checks allow it.")
            planned.append({
                "id": step, "test": args.test, "intent": intent, "blocked_reason": refusal,
                "pull": action if args.pull else "disabled", "container_run": action,
                "cleanup": action, "timeout_seconds": args.timeout,
            })
    endpoint = "system-unix-socket" if args.local_only else "configured"
    if args.local_only:
        endpoint_note = ("A live run uses the Linux system Docker socket and may create temporary client "
                         "configuration. This is not proof of daemon network isolation.")
    else:
        endpoint_note = "A live run uses the configured Docker endpoint, which may be remote."
    plan = {
        "format": "egrit-preflight.report-plan/1",
        "executed": False,
        "docker_endpoint": endpoint,
        "docker_note": endpoint_note,
        "steps": planned,
        "image_reference": args.image if valid_reference(args.image) else None,
        "target_input_requested": bool(args.target),
        "output": {"file": args.output or None, "file_checked": False, "stdout": "json" if args.json else "text"},
        "notes": ["--pull has no effect without --smoke."] if args.pull and "smoke" not in steps else [],
        "scope": "Report plan only: no checks executed, external requests made or report files written.",
    }
    if args.json:
        out.write(json.dumps(plan, indent=2, sort_keys=True, ensure_ascii=True) + "\n")
        return 0
    print(plan["scope"], file=out)
    print(endpoint_note, file=out)
    if plan["image_reference"]:
        print("Image reference: " + plan["image_reference"], file=out)
    for row in planned:
        print(f"  {row['id']}: {row['intent']}", file=out)
        if row["id"] == "smoke":
            print(f"    Docker pull: {row['pull']}; container cleanup: {row['cleanup']}.", file=out)
    if plan["target_input_requested"]:
        print("  Report assembly: a live run may read the requested target input.", file=out)
    for note in plan["notes"]:
        print("  " + note, file=out)
    if args.output:
        print("  Output intent: write " + safe.clean(args.output) + " (path not checked).", file=out)
    else:
        print("  Output intent: standard output.", file=out)
    return 0


def _environment(hooks):
    """The environment block (#131); tests pass `environment` to fix it."""
    if "environment" in hooks:
        return hooks["environment"]
    return envid.environment(Path(hooks.get("root") or "/"))


def _environment_line(env):
    started = f", started {env['started_at']}" if env.get("started_at") else ""
    identity = f", id {env['id'][:19]}…" if env.get("id") else ", id not established"
    return f"Environment: {env['kind']}{started}{identity} (compares outputs; does not authenticate the host)"


def _capture_restore(args, out, err):
    if (not args.directory or any((args.image, args.engine, args.build_record, args.engine_target, args.workload,
                                  args.paste)) or args.flake_lock is not None or args.nix_closure is not None):
        print("usage: egrit-preflight capture --restore FILE -d NEW_DIRECTORY", file=err)
        return 2
    try:
        text = sys.stdin.read() if args.restore == "-" else \
            safe.read_small_file(args.restore, limit=4 * capturemod.MAX_RESTORE_BYTES).decode("utf-8", "replace")
    except OSError as exc:
        print("Restore: " + _file_problem(exc), file=err)
        return 2
    try:
        digest = capturemod.restore(text, args.directory)
    except capturemod.Damaged as exc:
        print(safe.clean(f"Restore failed, nothing was written: {exc}"), file=err)
        return 1
    except capturemod.RestoreIncomplete:
        print("Restore failed: output may remain and is not verified.", file=err)
        return 1
    except FileExistsError:
        print(f"Restore: {safe.clean(args.directory)} already exists; choose a new directory", file=err)
        return 2
    print(f"capture {digest} {safe.clean(args.directory)} (restored; every file agrees with SHA256SUMS)", file=out)
    return 0


def _capture_steps(args):
    """Select capture steps without inspecting paths, clocks, the environment or Docker."""
    if not args.image:
        image_reason = "not requested: give --image REF@sha256:DIGEST"
    elif not (valid_reference(args.image) and DIGEST_RE.search(args.image)):
        image_reason = ("the image reference is not pinned by digest; capture inspects only a "
                        "digest-pinned image in the local Docker, with no registry lookup")
    else:
        image_reason = None
    return (
        ("device-inventory", None),
        ("device-container-readiness", None),
        ("image", image_reason),
        ("engine", None if args.engine else "not requested: give --engine, --build-record and --engine-target"),
        ("assess", None if args.workload else "not requested: give --workload and --assess-target"),
    )


def _capture_preview(args, steps, out):
    descriptions = {
        "device-inventory": "Read host and workspace inventory and query the configured Docker client.",
        "device-container-readiness": "Check the configured Docker client and daemon without running a container.",
        "image": "Inspect only local image metadata through the Linux system Docker socket.",
        "engine": "Read the requested local engine and comparison records.",
        "assess": "Read and assess the requested local version 2 workload.",
    }
    if args.flake_lock is not None:
        descriptions["device-inventory"] += " Hash the supplied flake.lock and inspect its header."
    if args.nix_closure is not None:
        descriptions["device-inventory"] += " Inspect static presence of supplied Nix store paths and any exported references."
    rows = [
        {"id": step, "selection": "skipped" if reason else "selected", "intent": reason or descriptions[step],
         "docker_endpoint": ("configured" if step in {"device-inventory", "device-container-readiness"}
                             else "system-unix-socket" if step == "image" and not reason else None)}
        for step, reason in steps
    ]
    directory = args.directory or "preflight-capture-<UTC time>"
    image_selected = any(step == "image" and reason is None for step, reason in steps)
    plan = {
        "format": "egrit-preflight.capture-plan/1",
        "executed": False,
        "steps": rows,
        "image_reference": args.image if image_selected else None,
        "actions": {"registry_metadata": "disabled", "local_image_stream": "disabled",
                    "pull": "disabled", "container_run": "disabled",
                    "local_docker_client_cleanup": "conditional" if image_selected else "disabled"},
        "output": {"directory": directory, "directory_is_template": not bool(args.directory),
                   "directory_checked": False, "paste": args.paste},
        "notes": [
            "Inventory and readiness may use a remote configured Docker endpoint.",
            "Runtime availability, input readability and outcomes are unknown until execution.",
        ],
        "scope": "Capture plan only: no checks executed, input paths read or bundle written.",
    }
    if args.json:
        out.write(json.dumps(plan, indent=2, sort_keys=True, ensure_ascii=True) + "\n")
        return 0
    print(plan["scope"], file=out)
    for row in rows:
        print(f"  {row['id']} ({row['selection']}): {row['intent']}", file=out)
    for note in plan["notes"]:
        print("  " + note, file=out)
    if plan["image_reference"]:
        print("  Image reference: " + plan["image_reference"], file=out)
        print("  Local Docker client temporary configuration cleanup: conditional.", file=out)
    print("  No registry metadata request, Docker pull or container run is planned.", file=out)
    print("  Output intent: write " + safe.clean(directory) + " (path not checked).", file=out)
    if args.paste:
        print("  Also print paste-safe bundle lines if capture writes a bundle.", file=out)
    return 0


def _capture(args, out, err, hooks):
    """capture (#129): the read-only commands once, into one bundle."""
    if args.dry_run and args.restore is not None:
        print("capture: --dry-run does not support --restore", file=err)
        return 2
    if args.json and not args.dry_run:
        print("capture: --json needs --dry-run", file=err)
        return 2
    if args.restore:
        return _capture_restore(args, out, err)
    engine_inputs = (args.engine, args.build_record, args.engine_target)
    if any(engine_inputs) and not all(engine_inputs) or bool(args.workload) != bool(args.assess_target):
        print("capture: --engine needs --build-record and --engine-target; --workload needs --assess-target", file=err)
        return 2
    selected = _capture_steps(args)
    if args.dry_run:
        return _capture_preview(args, selected, out)
    now = hooks.get("now")
    directory = Path(args.directory) if args.directory else capturemod.default_directory(now)
    if os.path.lexists(directory):
        print(f"capture: {safe.clean(directory)} already exists; choose a new directory", file=err)
        return 2
    runner, root = hooks.get("runner"), Path(hooks.get("root") or "/")
    kw = {"runner": runner} if runner else {}
    home = Path(hooks.get("home") or os.path.expanduser("~"))
    docker_dir_before = (home / ".docker").exists()
    results, steps = {}, {}

    for step, reason in selected:
        if reason:
            steps[step] = capturemod.not_run(reason)
        elif step == "device-inventory":
            results[step] = collect_inventory(root=root, workspace=".", flake_lock_path=args.flake_lock,
                                              closure_path=args.nix_closure, **kw)
        elif step == "device-container-readiness":
            results[step] = inspect_readiness(**kw)
        elif step == "image":
            try:
                if runner:
                    results["image"] = inspect_image(args.image, None, True, runner=runner, local_only=True)
                else:
                    with local_docker() as local_runner:
                        results["image"] = inspect_image(args.image, None, True, runner=local_runner, local_only=True)
            except LocalDockerUnavailable as exc:
                steps["image"] = capturemod.not_run(f"the local Docker could not be used: {safe.clean(exc)}")
        elif step == "engine":
            try:
                checks = engine.compare(args.engine, args.build_record, args.engine_target)
                results["engine"] = {"checks": checks, "overall": o.overall(checks)}
            except (ValueError, OSError) as exc:
                steps["engine"] = capturemod.not_run(
                    "an input could not be read: " + (_file_problem(exc) if isinstance(exc, OSError)
                                                      else safe.clean(str(exc))))
        elif step == "assess":
            try:
                workload = safe.loads(safe.read_small_file(args.workload).decode("utf-8"))
                if not (isinstance(workload, dict) and "format" in workload):
                    raise ValueError("capture assesses a version 2 workload only")
                results["assess"] = assessment_v2.assess(workload, args.assess_target)
            except (ValueError, OSError) as exc:
                steps["assess"] = capturemod.not_run(
                    "the workload could not be read or assessed: " + (_file_problem(exc) if isinstance(exc, OSError)
                                                                       else safe.clean(str(exc))))

    try:
        digest, written = capturemod.write_bundle(directory, results, steps, _environment(hooks), now)
    except FileExistsError:
        print(f"capture: {safe.clean(directory)} already exists; choose a new directory", file=err)
        return 2
    except OSError as exc:
        print("capture: " + _file_problem(exc), file=err)
        return 2
    print(f"capture {digest} {safe.clean(directory)}", file=out)
    for name, step in sorted(steps.items()):
        state = f"ran, {step['file']}" if step["ran"] else "not run: " + step["reason"]
        print(safe.clean(f"  {name}: {state}"), file=out)
    extra = []
    if not docker_dir_before and (home / ".docker").exists():
        extra.append((home / ".docker", "created by the Docker client during the run, not by capture"))
    for line in capturemod.footprint(written, extra):
        print(safe.clean(line), file=out)
    if args.paste:
        for line in capturemod.paste_lines(directory):
            print(line, file=out)
    return 0


def _validate_file(args, out, err):
    """Read one bounded, named file and let the offline evidence library decide validity."""
    path = args.file
    try:
        # Do not turn URI, UNC, or stdin syntax into a file operation.
        if (not path or path == "-" or path.replace("\\", "/").startswith("//")
                or re.match(r"^[A-Za-z][A-Za-z0-9+.-]*://", path)
                or re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:", os.path.splitdrive(path)[1])):
            raise ValueError("expected a local file path")
        raw = safe.read_small_file(path, limit=evidencemod.MAX_EVIDENCE_BYTES)
    except (OSError, ValueError):
        result = {"valid": False, "kind": None, "version": None, "code": "unreadable_input"}
        code = 2
    else:
        result = evidencemod.validate_evidence(raw, expected_reference_sha256=args.reference_sha256)
        code = 0 if result["valid"] else 1
    if args.json:
        out.write(json.dumps(result, sort_keys=True, ensure_ascii=True) + "\n")
    elif code == 2:
        print("Could not read a bounded local regular file (unreadable_input).", file=err)
    elif code == 1:
        print(f"Invalid evidence: {result['code']}.", file=out)
    else:
        print(f"Valid evidence structure: {result['kind']} version {result['version']} "
              "(not proof of authenticity or hardware execution).", file=out)
    return code


def _target_from_profile(path, out, err):
    """A vendor target profile, read by the reference reader (#128). The record goes to standard output, so it can be
    saved for image --target; what the profile does and does not establish goes to standard error."""
    try:
        raw = safe.read_small_file(path, limit=profilemod.MAX_PROFILE_BYTES + 1)
    except OSError as exc:
        print("Profile: " + _file_problem(exc), file=err)
        return 2
    doc, problems = profilemod.load_profile(raw)
    if doc is None:
        print(f"Profile refused: {safe.clean(path)} is not an acceptable vendor target profile. Nothing from it is "
              "used. Every reason:", file=err)
        for problem in problems:
            print(safe.clean(f"  - {problem}"), file=err)
        return 1
    record = profilemod.to_target_record(doc)
    record["profile"] = {"file": os.path.basename(path), "file_sha256": "sha256:" + hashlib.sha256(raw).hexdigest(),
                         **{k: doc["identity"][k] for k in ("vendor", "product", "model", "profile_revision")}}
    out.write(json.dumps(record, indent=2) + "\n")
    assessed = profilemod.assess_profile(doc)
    print(safe.clean(f"Vendor target profile {path}: {record['name']}. Every fact is the vendor's statement, graded "
                     "declared; none is promoted to observed."), file=err)
    for c in assessed["checks"]:
        print(safe.clean(f"  [{MARK[c['outcome']]}] {c['id']}: {c['summary']}"), file=err)
    for s in record["sources"]:
        print(safe.clean(f"  source: {s['what']}, {s['url'] or 'observed, no URL'} (retrieved {s['retrieved']})"),
              file=err)
    print("A fact written \"not established\" gives UNKNOWN in image --target. Profile complete: "
          f"{'yes' if assessed['complete'] else 'no'} (whether it is fully and consistently written; not a "
          "compatibility result).", file=err)
    return 0


def _engine_record(args, out, err, hooks):
    if args.engine or args.build_record or args.target:
        print("--record writes a build record; it does not take --engine, --build-record or --target", file=err)
        return 2
    try:
        built = engine.record(args.record, runner=hooks.get("runner"), root=hooks.get("root"), now=hooks.get("now"))
    except (ValueError, OSError) as exc:
        print("Engine record: " + (_file_problem(exc) if isinstance(exc, OSError) else safe.clean(str(exc))), file=err)
        return 2
    text = json.dumps(built, indent=2) + "\n"
    if args.output:
        try:
            with open(args.output, "x", encoding="utf-8") as stream:
                stream.write(text)
        except FileExistsError:
            print(f"Engine record: {safe.clean(args.output)} already exists; choose a new file", file=err)
            return 2
        except OSError as exc:
            print("Engine record: " + _file_problem(exc), file=err)
            return 2
        unknown = [name for name, fact in built["facts"].items() if fact["value"] is None]
        print(f"Build record written to {safe.clean(args.output)} for {built['engine_sha256']}", file=out)
        for name, fact in built["facts"].items():
            value = fact["value"] if fact["value"] is not None else "null (" + (fact["reason"] or "unavailable") + ")"
            print(safe.clean(f"  {name}: {value}  [{fact['source']}]"), file=out)
        print(built["scope"], file=out)
    else:
        out.write(text)
        unknown = [name for name, fact in built["facts"].items() if fact["value"] is None]
    return 3 if args.strict and unknown else 0


def _silence(stream):
    try:
        fileno = stream.fileno()
    except (AttributeError, OSError, ValueError):
        return
    try:
        with open(os.devnull, "wb") as devnull:
            os.dup2(devnull.fileno(), fileno)
    except OSError:
        pass


def _run(args, out, err, hooks):
    runner = hooks.get("runner")
    kw = {"runner": runner} if runner else {}

    if args.command == "capture":
        return _capture(args, out, err, hooks)

    if args.command == "validate":
        return _validate_file(args, out, err)

    if args.command == "engine":
        if args.record:
            return _engine_record(args, out, err, hooks)
        missing = [f"--{a}" for a in ("engine", "build-record", "target") if not getattr(args, a.replace("-", "_"))]
        if missing or args.output:
            print("usage: egrit-preflight engine --engine FILE --build-record FILE --target FILE [--json] [--strict]\n"
                  "   or: egrit-preflight engine --record ENGINE [-o FILE] [--strict]"
                  + (f"\nMissing: {', '.join(missing)}" if missing else "\n-o goes with --record"), file=err)
            return 2
        try:
            checks = engine.compare(args.engine, args.build_record, args.target)
        except (ValueError, OSError) as exc:
            print("Engine comparison: " + (_file_problem(exc) if isinstance(exc, OSError) else safe.clean(str(exc))),
                  file=err)
            return 2
        if args.json:
            print(json.dumps({"checks": checks, "overall": o.overall(checks)}), file=out)
        else:
            _human("Engine build record", checks, out)
        return _exit(checks, args.strict)

    if args.command == "assess":
        try:
            workload = safe.loads(safe.read_small_file(args.workload).decode("utf-8"))
            if isinstance(workload, dict) and "format" in workload:
                result = assessment_v2.assess(workload, args.target, args.configuration)
            elif args.target != assessment.TARGET:
                raise ValueError("EDGX targets require a version 2 workload")
            elif args.configuration:
                raise ValueError("--configuration needs a version 2 workload")
            else:
                result = assessment.assess(workload)
        except (ValueError, OSError) as exc:
            print(_file_problem(exc) if isinstance(exc, OSError) else safe.clean(exc), file=err)
            return 2
        print(json.dumps(result, indent=2), file=out)
        return 1 if result["decision"] == "reject" else 0

    if args.command == "pipeline":
        try:
            workload = pipeline.read_workload_file(args.workload)
            config = pipeline.digest_file(args.config)
            declaration = safe.read_small_file(args.declaration) if args.declaration else None
            facts = safe.read_small_file(args.facts) if args.facts else None
            result = pipeline.assess(
                workload,
                config,
                declaration=declaration,
                facts=facts,
                declaration_pin=args.declaration_pin,
                facts_pin=args.facts_pin,
                expected_manifest=args.expected_manifest,
                expected_platform=args.expected_platform,
                expected_target=args.expected_target,
                result_format=pipeline.RESULT_4 if args.result_format == "4" else pipeline.RESULT,
            )
        except (ValueError, OSError) as exc:
            print(_file_problem(exc) if isinstance(exc, OSError) else safe.clean(exc), file=err)
            return 2
        print(json.dumps(result, indent=2), file=out)
        if result["decision"] == "reject":
            return 1
        if result["decision"] == "unresolved" and not (args.allow_unresolved and not args.strict):
            return 3
        # A match that rests on an estimate is not what --allow-unresolved excuses (#282): version 4 keeps exit 3,
        # so the exit status alone never passes a prediction for a match.
        if result["decision"] == "unresolved" and result.get("estimate_only_matches"):
            return 3
        return 0

    if args.command == "update":
        try:
            result = update.assess_files(args.update_from, args.update_to, args.inventory, args.after,
                                         args.execution_receipt, args.execution_receipt_pin)
        except update.Refused as exc:
            print(safe.clean(f"egrit-preflight update: {exc}; no assessment was produced."), file=err)
            return 2
        print(json.dumps(result, indent=2), file=out)
        return _exit(result["checks"] + result.get("execution_receipt", {}).get("checks", []), args.strict)

    if args.command == "gpu-probe":
        if not args.yes:
            print("gpu-probe executes a trusted image with GPU access. Re-run with --yes to consent.", file=err)
            return 2
        if args.check_default_runtime and args.platform != "linux/amd64":
            print("--check-default-runtime requires --platform linux/amd64.", file=err)
            return 2
        result = probe(args.image, consent=True, access=args.access, timeout=args.timeout, pull=args.pull,
                       platform=args.platform, check_default_runtime=args.check_default_runtime, **kw)
        if args.json:
            print(json.dumps(result, indent=2), file=out)
        else:
            print(safe.clean(o.label(result) + ": " + result["reason"]), file=out)
            if result.get("available_when"):
                print(safe.clean("available when: " + result["available_when"]), file=out)
            if result.get("command"):
                print(safe.clean(result["command"].get("stderr", "")), file=out)
                print(safe.clean(result["command"].get("stdout", "")), file=out)
            if result.get("cleanup_succeeded") is False:
                print("Cleanup failed; inspect container " + result["container_name"], file=out)
            print(result["scope"], file=out)
            if "isolation_controls" in result:
                print("Daemon default runtime: " + (result["default_runtime"] or "UNKNOWN"), file=out)
                for route, control in result["isolation_controls"].items():
                    print(safe.clean(route + ": " + control["observation"] +
                                     (" — " + control["reason"] if "reason" in control else "")), file=out)
        return 0 if result["outcome"] == o.PASS else 1

    if args.command == "device" and args.observe:
        if (args.inventory or args.container_readiness or args.strict or args.check_sudo or args.check_network
                or args.flake_lock is not None or args.nix_closure is not None):
            print("--observe stands alone: it writes one observed target record or refuses", file=err or out)
            return 2
        try:
            record = observe_device(**kw)
        except Refused as refused:
            if args.json:
                print(json.dumps({"observed": False, "reasons": refused.reasons, "missing": refused.missing},
                                 indent=2), file=out)
            else:
                print("No observed record was written:", file=out)
                for item in refused.missing:
                    print(safe.clean(f"  - [{MARK[o.label(item)]}] {item['reason']}"), file=out)
                    if item.get("available_when"):
                        print(safe.clean("      available when: " + item["available_when"]), file=out)
            return 3
        record["environment"] = _environment(hooks)
        if args.json:
            print(json.dumps(record, indent=2), file=out)
        else:
            print(safe.clean(_environment_line(record["environment"])), file=out)
            if record["observation"].get("partial"):
                print(safe.clean(f"Observed (partial, from inside a container): Jetson Linux "
                                 f"{record['software']['jetson_linux']}; JetPack and the board are not recorded"),
                      file=out)
            else:
                print(safe.clean(f"Observed on {record['observation']['model']}: Jetson Linux "
                                 f"{record['software']['jetson_linux']}, JetPack {record['software']['jetpack']}"),
                      file=out)
            print(record["observation"]["scope"], file=out)
        return 0

    if args.command == "device":
        if args.check_network and not args.inventory:
            print("--check-network needs --inventory", file=err or out)
            return 2
        if args.check_sudo and not args.inventory:
            print("--check-sudo needs --inventory", file=err or out)
            return 2
        if (args.flake_lock is not None or args.nix_closure is not None) and not args.inventory:
            print("--flake-lock and --nix-closure need --inventory", file=err or out)
            return 2
        if args.inventory:
            record = collect_inventory(workspace=args.workspace, check_sudo=args.check_sudo,
                                       check_network=args.check_network, flake_lock_path=args.flake_lock,
                                       closure_path=args.nix_closure, **kw)
        else:
            record = inspect_device(**kw)
            record["environment"] = _environment(hooks)
        if args.inventory and not args.json:
            for line in context_summary(record["inventory"]["facts"]):
                print(safe.clean(line), file=out)
            print(file=out)
        if not args.json:
            print(safe.clean(_environment_line(record["environment"])), file=out)
        if args.container_readiness:
            record["container_readiness"] = inspect_readiness(**kw)
        software = record["software"]
        if args.json:
            print(json.dumps(record, indent=2), file=out)
        else:
            print("Jetson Linux (L4T):", software["jetson_linux"] or "UNKNOWN", file=out)
            print("JetPack (installed nvidia-jetpack package):", software["jetpack"] or "UNKNOWN", file=out)
        unknown = None in software.values()
        if args.inventory:
            facts = record["inventory"]["facts"]
            unknown = any(fact["status"] == "unknown" for fact in facts.values())
            for supplied, key in ((args.flake_lock, "flake_lock"), (args.nix_closure, "closure")):
                if supplied is not None:
                    result = facts["nix"]["value"].get(key)
                    unknown = unknown or not result or result["state"] != "observed"
            if not args.json:
                for name, fact in facts.items():
                    value = fact["value"]
                    if value is None:
                        value = "UNKNOWN, " + (fact.get("reason") or "unavailable") \
                            if name == "admin_without_password" else "UNKNOWN"
                    elif isinstance(value, (dict, list)):
                        value = json.dumps(value)
                    print(safe.clean(f"{name}: {value}"), file=out)
                    if fact.get("basis"):
                        print(safe.clean(f"    from {fact['source']}, "
                                         + ("not a dpkg record" if fact["basis"] == "opkg-status-file"
                                            else "not a package record")
                                         + ("; partial version" if fact.get("partial") else "")), file=out)
                    if fact.get("scope_reason"):
                        print(safe.clean(f"    scope: {fact['scope']} ({fact['scope_reason']})"), file=out)
                print(record["inventory"]["scope"], file=out)
        if args.container_readiness:
            readiness = record["container_readiness"]
            unknown = unknown or any(c["outcome"] == o.UNKNOWN for c in readiness["checks"])
            if not args.json:
                _human(readiness["scope"], readiness["checks"], out)
        return 3 if args.strict and unknown else 0

    if args.command == "target":
        if args.l4t and not args.nearest:
            print("--l4t goes with --nearest", file=err)
            return 2
        if args.from_profile:
            return _target_from_profile(args.from_profile, out, err)
        if args.list:
            if args.json:
                out.write(json.dumps({"format": "egrit-preflight.target-list/1", "records": catalogue.listing(),
                                      "boards": catalogue.boards()}, indent=2) + "\n")
            else:
                for line in catalogue.listing_text():
                    print(line, file=out)
            return 0
        if args.nearest:
            if args.l4t:
                device, source = {"jetson_linux": args.l4t.strip()}, "from --l4t"
            else:
                found = inspect_device(**kw)
                device = dict(found["software"], **{k: found["runtimes"].get(k) for k in ("cuda", "tensorrt")})
                source = "read from /etc/nv_tegra_release on this machine"
            result = catalogue.nearest(device, source)
            if result is None:
                print("No Jetson Linux version to compare: " + (
                    f"{safe.clean(args.l4t)} is not a version such as 36.4.7" if args.l4t else
                    "/etc/nv_tegra_release could not be read here; give --l4t X.Y.Z"), file=err)
                return 2
            if args.json:
                out.write(json.dumps(result, indent=2) + "\n")
            else:
                for line in catalogue.nearest_text(result):
                    print(safe.clean(line), file=out)
            return 0
        if args.board:
            out.write(json.dumps(catalogue.board_record(args.board), indent=2) + "\n")
            return 0
        record = catalogue.record_bytes(args.jetpack)
        if hasattr(out, "buffer"):
            out.buffer.write(record)
        else:
            out.write(record.decode("utf-8"))
        return 0

    if args.command == "pack":
        try:
            pack, _ = packmod.load_pack(args.pack, expected_sha256=args.sha256)
            record, origin = packmod.select(pack, args.record) if args.record else (None, None)
        except packmod.PackRefused as refused:
            if args.json:
                out.write(json.dumps({"usable": False, "reason": refused.reason, "message": str(refused)}) + "\n")
            else:
                print(f"Pack refused: {refused}", file=out)
            return 1
        if record is not None:
            out.write(json.dumps(record, indent=2, sort_keys=True) + "\n")
            return 0
        summary = {"usable": True, "pack_id": pack["pack_id"], "issued_at": pack["issued_at"],
                   "expires_at": pack["expires_at"], "content_sha256": pack["content_sha256"],
                   "records": [e["id"] for e in pack["records"]]}
        if args.json:
            out.write(json.dumps(summary, indent=2) + "\n")
        else:
            print(safe.clean(f"Pack {summary['pack_id']}: usable until {summary['expires_at']} "
                             f"(issued {summary['issued_at']}); records: {', '.join(summary['records'])}"), file=out)
        return 0

    if args.command == "verify":
        try:
            roots = verifymod.load_json(args.trust_roots)
            record = verifymod.load_json(args.file)
        except ValueError as e:
            print(f"egrit-preflight: {safe.clean(e)}", file=err)
            return 2
        result = None
        if args.kind == "pack":
            try:
                packmod.check_pack(record, safe.read_small_file(args.file))
            except packmod.PackRefused as refused:
                result = {"state": "untrusted", "reason": "pack_" + refused.reason, "message": str(refused),
                          "key_id": None}
            if result is None:
                result = verifymod.check_pack_signature(record, roots)
        else:
            result = verifymod.check_receipt(record, roots)
        if args.json:
            out.write(json.dumps(result, indent=2, sort_keys=True) + "\n")
        else:
            line = f"{args.kind}: {result['state'].upper()}"
            if result["key_id"]:
                line += f" (key {result['key_id']})"
            if result["reason"]:
                line += f": {result['reason']}: {result['message']}"
            print(safe.clean(line), file=out)
        return 0 if result["state"] == "trusted" else 1

    if args.command == "doctor":
        doc = run_doctor(**kw)
        if args.json:
            out.write(reportmod.dumps(reportmod.build_report(doc, environment=_environment(hooks))))
        else:
            _doctor_environment(doc["environment"], out)
            _human("Host: {os}/{architecture}; ARM64 mode: ".format(**doc["host"]) + doc["arm64_execution_mode"],
                   doc["checks"], out)
            _doctor_usable(doc["usable_here"], out)
        return _exit(doc["checks"], args.strict)

    if args.command == "image":
        img = inspect_image(args.image, args.target, args.require_digest, target_id=args.target_id,
                            pack_sha256=args.target_pack_sha256, **kw)
        checks = img["checks"]
        if args.json:
            out.write(reportmod.dumps(reportmod.build_report(run_doctor(**kw), image=img, target_path=args.target,
                                                             environment=_environment(hooks))))
        else:
            _human(f"Image: {args.image}  digest: {img['digest'] or 'unknown'}", checks, out)
        return _exit(checks, args.strict)

    if args.command == "smoke":
        if not args.yes:
            return _consent_refusal(args, err)
        sm = run_smoke(args.image, args.test, args.timeout, args.pull, args.allow_mutable, module=args.module, **kw)
        if args.json:
            out.write(reportmod.dumps(reportmod.build_report(run_doctor(**kw), smoke=sm,
                                                             environment=_environment(hooks))))
        else:
            title = sm.get("reason") or f"Smoke ({sm['platform']}, test: {args.test}) digest: {sm['digest'] or 'unknown'}"
            _human(title, sm["checks"], out)
        return _exit(sm["checks"], args.strict)

    # report
    problem = _report_problem(args)
    if problem:
        print(problem, file=err)
        return 2
    steps = _report_steps(args)
    if args.dry_run:
        return _report_preview(args, steps, out)
    if args.output:
        problem = safe.output_path_problem(args.output)
        if problem:
            print(f"egrit-preflight: cannot write the report: {safe.clean(problem)}", file=err)
            return 2
    if args.local_only:
        with local_docker() as local_runner:
            doc, img, sm = _run_report_steps(args, steps, {"runner": local_runner})
    else:
        doc, img, sm = _run_report_steps(args, steps, kw)
    rep = reportmod.build_report(doc, img, sm, args.target, environment=_environment(hooks))
    text = reportmod.dumps(rep)
    if args.output:
        try:
            safe.write_private(args.output, text)
        except OSError as exc:
            print(f"egrit-preflight: cannot write the report: {safe.clean(exc)}", file=err)
            out.write(text)  # the run is not lost
            return 2
    if args.json:
        out.write(text)
    elif args.output:
        _human("Report written to " + args.output, rep["checks"], out)
    else:
        # Text unless --json (#120); the JSON report is printed with --json, or written with -o.
        _human("Report (use --json for the machine-readable report, or -o FILE to write it)", rep["checks"], out)
    return _exit(rep["checks"], args.strict)
