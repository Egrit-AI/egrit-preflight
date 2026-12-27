"""smoke: one explicitly requested, CPU-only linux/arm64 container run with a fixed, allowlisted test command.

The image's own entrypoint is replaced by the test command, so the only program started is the one named here.
This limits what Egrit-Preflight itself asks the image to do. It does not make an untrusted image safe to run.
"""

import re
import shlex
import uuid

from . import host as hostmod
from . import outcomes as o
from . import safe
from .image import DIGEST_RE, repo_name, valid_reference
from .runner import run as default_run

MODULE_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*")
# The module name is passed as an argument, never spliced into the code string.
IMPORT_CODE = "import importlib,sys; importlib.import_module(sys.argv[1]); print('imported', sys.argv[1])"

def _os_release_has_id(text, _module):
    """Check the captured file reports one nonempty, unambiguous OS ID.

    Do not execute shell syntax or turn VERSION_ID, comments or display strings
    into an ID. This remains image-reported CPU smoke, not identity attestation.
    """
    lines = []
    for raw in text.split("\n"):
        line = raw.removesuffix("\r")
        # os-release permits line-delimited assignments, not multiline
        # values or continued commands. Lexically check quote/escape
        # closure on each non-comment line without expansion or execution.
        if any(not char.isprintable() and char != "\t" for char in line):
            return False
        trimmed = line.strip(" \t")
        if trimmed and not trimmed.startswith("#"):
            try:
                shlex.split(line, comments=False, posix=True)
            except ValueError:
                return False
        lines.append(trimmed)
    # Count whitespace-prefixed or malformed ID attempts too; never discard
    # a competing declaration simply because its assignment syntax is wrong.
    assignments = [line for line in lines if re.match(r"ID[ \t]*=", line)]
    if len(assignments) != 1 or not assignments[0].startswith("ID="):
        return False
    value = assignments[0][3:]
    if len(value) >= 2 and value[0] in ('"', "'") and value[-1] == value[0]:
        value = value[1:-1]
    return re.fullmatch(r"[a-z0-9._-]+", value) is not None


# name -> (argv run inside the image, check on stdout given the module, expectation). "{module}" is replaced.
TESTS = {
    "arch": (["uname", "-m"], lambda out, m: out.strip() == "aarch64", "prints 'aarch64'"),
    "os-release": (["cat", "/etc/os-release"], _os_release_has_id, "contains one valid ID= assignment"),
    "python-import": (["python3", "-I", "-B", "-c", IMPORT_CODE, "{module}"],
                      lambda out, m: out.strip() == f"imported {m}", "python3 imports the named module"),
}
DEFAULT_TEST = "arch"
PLATFORM = "linux/arm64"
LIMITS = {"memory": "512m", "cpus": "1", "pids": 128, "tmpfs_tmp": "16m"}
ISOLATION = [
    "no privileged mode, no added capabilities (all dropped), no-new-privileges",
    "no network (--network none), read-only root filesystem, 16 MB noexec /tmp",
    "every VOLUME the image declares is replaced by a 16 MB noexec tmpfs, so nothing is written to the host disk",
    "no host mounts, no device passthrough, no GPU; the plain runc runtime, NVIDIA_VISIBLE_DEVICES=void",
    "user 65534:65534, 512 MB memory, 1 CPU, 128 processes",
    "image entrypoint replaced by the test command",
    "wall-clock timeout: the container is force-removed on expiry, on Ctrl-C and on an internal error",
]
MAX_VOLUMES = 16
VOLUME_RE = re.compile(r"/[A-Za-z0-9._+/-]{1,200}")


def valid_timeout(seconds):
    """A direct container call has the same finite 1–3600 second bound as the CLI."""
    # Range comparisons refuse NaN/infinity without coercing a huge integer
    # to float, and exact types exclude bool and arbitrary numeric objects.
    return type(seconds) in (int, float) and 1 <= seconds <= 3600


def valid_module(module):
    return isinstance(module, str) and len(module) <= 100 and bool(MODULE_RE.fullmatch(module))


def build_run_argv(ref, test, name, module=None, volumes=()):
    argv_in_image = [module if a == "{module}" else a for a in TESTS[test][0]]
    tmpfs = f"rw,noexec,nosuid,size={LIMITS['tmpfs_tmp']}"
    return ["docker", "run", "--rm", "--name", name, "--label", "egrit-preflight=1",
            "--platform", PLATFORM, "--pull", "never",
            # A daemon whose default runtime is nvidia would honour NVIDIA_VISIBLE_DEVICES from the image's own env.
            "--runtime", "runc", "-e", "NVIDIA_VISIBLE_DEVICES=void",
            "--network", "none", "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
            "--pids-limit", str(LIMITS["pids"]), "--memory", LIMITS["memory"], "--memory-swap", LIMITS["memory"],
            "--cpus", LIMITS["cpus"], "--user", "65534:65534",
            "--tmpfs", f"/tmp:{tmpfs}",
            # --read-only does not cover anonymous volumes created from the image's VOLUME instruction.
            *[a for v in volumes for a in ("--tmpfs", f"{v}:{tmpfs}")],
            "--entrypoint", argv_in_image[0], ref, *argv_in_image[1:]]


def daemon_problem(runner):
    """Check the selected Docker endpoint before pulling or inspecting an image."""
    requested = ("docker", "info", "--format", "{{.ServerVersion}}")
    result = runner(list(requested), 20)
    # A successful exit with an incomplete/contradictory capture cannot
    # authorize image operations. Keep the existing UNKNOWN cause vocabulary
    # without inferring that the host lacks a daemon from malformed metadata.
    if (type(getattr(result, "returncode", None)) is not int
            or any(type(getattr(result, flag, None)) is not bool
                   for flag in ("not_found", "timed_out", "truncated"))
            or not isinstance(getattr(result, "stdout", None), str)
            or not isinstance(getattr(result, "stderr", None), str)
            or not isinstance(getattr(result, "argv", None), (list, tuple))
            or not all(isinstance(arg, str) for arg in result.argv)
            or tuple(result.argv) != requested
            or not callable(getattr(result, "record", None))
            or (result.not_found and (result.returncode != 127 or result.timed_out
                                      or result.truncated or result.stdout != ""))
            or (result.timed_out and result.returncode != 124)
            or result.truncated
            or (result.returncode == 0 and not re.fullmatch(
                r"[0-9][A-Za-z0-9._+~:-]{0,127}(?:\r?\n)?", result.stdout))):
        return o.check("docker.daemon.unreachable", o.UNKNOWN,
                       "Nothing was run: incomplete or malformed Docker daemon version receipt. "
                       "See egrit-preflight doctor.")
    if result.returncode == 0:
        return None
    if result.not_found:
        cause, reason = "docker.cli.missing", "the Docker CLI is missing"
    elif result.timed_out:
        cause, reason = "docker.daemon.timeout", "the Docker daemon did not respond in time"
    elif "permission denied" in result.stderr.lower():
        cause, reason = "docker.daemon.permission", "permission to access the Docker daemon was denied"
    else:
        cause, reason = "docker.daemon.unreachable", "this process could not reach the Docker daemon"
    # Only a limit of the environment is marked "not available here" (#135): no CLI, or no daemon socket at all.
    # A daemon that refuses, times out or sits behind a configured address that does not answer is not one.
    when = None
    if cause == "docker.cli.missing":
        when = o.WHEN_DOCKER_CLI
    elif cause == "docker.daemon.unreachable" and hostmod.no_daemon_socket():
        when = o.WHEN_DOCKER_DAEMON
    return o.check(cause, o.UNKNOWN, f"Nothing was run: {reason}. See egrit-preflight doctor.",
                   command=result.record(), available_when=when)


def complete_command_receipt(result, requested):
    """A result must be complete, coherent and bound to this command."""
    return (type(getattr(result, "returncode", None)) is int
            and all(type(getattr(result, key, None)) is bool
                    for key in ("not_found", "timed_out", "truncated"))
            and not result.truncated
            and isinstance(getattr(result, "stdout", None), str)
            and isinstance(getattr(result, "stderr", None), str)
            and isinstance(getattr(result, "argv", None), (list, tuple))
            and all(isinstance(arg, str) for arg in result.argv)
            and tuple(result.argv) == requested
            and callable(getattr(result, "record", None))
            and (not result.not_found or (result.returncode == 127 and not result.timed_out
                                         and result.stdout == ""))
            and (not result.timed_out or result.returncode == 124))


def declared_volumes(ref, runner, *, platform=PLATFORM):
    """The VOLUME paths the image declares, as (paths, None); or (None, check-ready reason) if they cannot be read."""
    out = None
    # For the optional amd64 probe, even an older daemon's unqualified
    # inspect must establish which platform's volume declaration it read.
    # The digest may name a multi-platform index.
    fmt = ("{{json .Os}} {{json .Architecture}} {{json .Config.Volumes}}"
           if platform == "linux/amd64" else "{{json .Config.Volumes}}")
    for extra in (["--platform", platform], []):
        r = runner(["docker", "image", "inspect", *extra, "--format", fmt, ref], 30)
        # Do not parse incomplete inspect output, or fall back after a
        # malformed receipt: no volume declaration has been established.
        if (type(getattr(r, "returncode", None)) is not int
                or getattr(r, "timed_out", None) is not False
                or getattr(r, "truncated", None) is not False
                or getattr(r, "not_found", None) is not False
                or not isinstance(getattr(r, "stdout", None), str)
                or not isinstance(getattr(r, "stderr", None), str)):
            return None, "unreadable"
        if r.returncode == 0:
            out = r
            break
        last = r
    if out is None:
        missing = re.search(r"No such image|not found", last.stderr, re.I)
        return None, ("missing" if missing else "unreadable")
    text = out.stdout.strip()
    if platform == "linux/amd64":
        prefix = '"linux" "amd64" '
        if not text.startswith(prefix):
            return None, "unreadable"
        text = text[len(prefix):]
        if not text:
            return None, "unreadable"
    if text == "null":  # Docker prints null when the image declares no volumes
        return [], None
    data = safe.loads(text)  # anything else that does not parse is unknown, never "no volumes"
    if not isinstance(data, dict) or len(data) > MAX_VOLUMES:
        return None, "unreadable"
    paths = []
    for v in data:
        if not (isinstance(v, str) and VOLUME_RE.fullmatch(v) and ".." not in v.split("/")):
            return None, "unreadable"
        if v.rstrip("/") not in ("/tmp", ""):  # /tmp is already a tmpfs; a duplicate mount point is an error
            paths.append(v.rstrip("/"))
    return sorted(set(paths)), None


def argument_preflight(ref, test, allow_mutable, module):
    """Return (refused check ID, digest) before any Docker or filesystem action."""
    if not valid_reference(ref):
        return "reference.valid", None
    if test not in TESTS:
        return "smoke.test", None
    if test == "python-import" and not valid_module(module):
        return "smoke.module", None
    pinned = DIGEST_RE.search(ref)
    if not pinned and not allow_mutable:
        return "reference.pinned", None
    return None, pinned.group(1) if pinned else None


def run_smoke(ref, test=DEFAULT_TEST, timeout=60.0, pull=False, allow_mutable=False, runner=default_run,
              name=None, module=None):
    checks = []
    res = {"reference": ref, "digest": None, "test": test, "platform": PLATFORM, "isolation": ISOLATION,
           "executed": False, "checks": checks}
    # The CLI flags are booleans. Direct callers must use the same
    # explicit opt-ins: a truthy string or integer must not authorize
    # pulling an image or bypassing digest pinning.
    if type(pull) is not bool or type(allow_mutable) is not bool:
        checks.append(o.check("smoke.consent", o.FAIL,
                              "Smoke pull and mutable-reference opt-ins must be booleans; nothing was run."))
        return res
    if not valid_timeout(timeout):
        checks.append(o.check("smoke.timeout", o.FAIL,
                              "Smoke timeout must be a finite number from 1 to 3600 seconds; nothing was run."))
        return res
    refusal, digest = argument_preflight(ref, test, allow_mutable, module)
    if refusal == "reference.valid":
        checks.append(o.check("reference.valid", o.FAIL, "Not a valid image reference.", detail=repr(ref)[:120],
                              remediation="Use name[:tag][@sha256:<64 hex digits>]."))
        return res
    if refusal == "smoke.test":
        checks.append(o.check("smoke.test", o.FAIL, f"Unknown test {test!r}.", detail=sorted(TESTS)))
        return res
    if refusal == "smoke.module":
        checks.append(o.check("smoke.module", o.FAIL, "python-import needs a valid --module name.",
                              detail=repr(module)[:120],
                              remediation="Use a dotted Python module name such as numpy or os.path."))
        return res
    if module is not None:
        res["module"] = module
    res["digest"] = digest
    if refusal == "reference.pinned":
        checks.append(o.check(
            "reference.pinned", o.FAIL, "Refusing to run a mutable tag: the result would not be reproducible.",
            remediation="Pin it: docker buildx imagetools inspect " + ref + " ; then use name:tag@sha256:<digest>. "
                        "Or pass --allow-mutable to run anyway."))
        return res
    checks.append(o.check("reference.pinned", o.PASS if digest else o.UNKNOWN,
                          "Reference is pinned by digest." if digest else "Running a mutable tag (--allow-mutable).",
                          evidence=o.OBSERVED if digest else o.NONE))

    problem = daemon_problem(runner)
    if problem:
        checks.append(problem)
        res["reason"] = problem["summary"]
        return res
    if pull:
        requested = ("docker", "pull", "--platform", PLATFORM, ref)
        p = runner(list(requested), 900)
        if not complete_command_receipt(p, requested):
            checks.append(o.check("image.pull", o.UNKNOWN,
                                  "Image pull receipt was incomplete or malformed; no container was run."))
            return res
        if p.returncode != 0:
            checks.append(_docker_failure(p, "image.pull"))
            return res
    cid = f"smoke.{test}"
    volumes, why = declared_volumes(ref, runner)
    if volumes is None:
        if why == "missing":
            checks.append(o.check(cid, o.UNKNOWN, "Image is not available locally, so nothing was run.",
                                  remediation=f"docker pull --platform {PLATFORM} {ref}   (or pass --pull)"))
        else:
            checks.append(o.check("smoke.volumes", o.UNKNOWN,
                                  "Could not read the image's declared volumes, so nothing was run: a writable image "
                                  "volume would not be bounded.",
                                  remediation="Run 'egrit-preflight doctor'; check that the image can be inspected."))
        return res
    res["volumes_replaced_by_tmpfs"] = volumes
    name = name or f"egrit-preflight-{uuid.uuid4().hex[:12]}"
    argv = build_run_argv(ref, test, name, module, volumes)
    try:
        r = runner(argv, timeout)
    except BaseException:
        _remove(runner, name)  # Ctrl-C or an internal error must not leave the container running
        raise
    # An incoherent result cannot establish execution or a test verdict.
    # Do not record malformed streams/argv, and make the same bounded
    # cleanup attempt as on an internal error.
    if (type(getattr(r, "returncode", None)) is not int
            or any(type(getattr(r, key, None)) is not bool
                   for key in ("not_found", "timed_out", "truncated"))
            or not isinstance(getattr(r, "stdout", None), str)
            or not isinstance(getattr(r, "stderr", None), str)
            or not isinstance(getattr(r, "argv", None), (list, tuple))
            or not all(isinstance(arg, str) for arg in r.argv)
            or not callable(getattr(r, "record", None))
            or (r.not_found and (r.returncode != 127 or r.timed_out or r.truncated))
            or (r.timed_out and r.returncode != 124)):
        gone = _remove(runner, name)
        checks.append(o.check(cid, o.UNKNOWN, "The Docker run receipt was malformed; execution is unverified. "
                              + ("Cleanup reported removal." if gone else
                                 f"Cleanup is unresolved: docker rm -f {name}")))
        return res

    # Docker reserves status 125 for runner errors. It cannot witness the image command.
    launch_unverified = r.returncode == 125 and not r.timed_out
    res["executed"] = not r.not_found and not launch_unverified
    res["command"] = r.record(output=not launch_unverified)
    expect_desc = TESTS[test][2]

    failed = r.returncode != 0 and not r.timed_out  # image-controlled text only classifies a failed run
    if r.timed_out:
        gone = _remove(runner, name)
        checks.append(o.check(cid, o.FAIL, f"Timed out after {timeout:g}s; "
                              + ("container removed." if gone else f"the container may still be running: docker rm -f {name}"),
                              command=r.record(),
                              remediation="Emulated ARM64 is slow. Raise --timeout, or run on native ARM64."))
    elif launch_unverified:
        checks.append(o.check(cid, o.UNKNOWN, "Docker returned 125; execution of the image command is unverified.",
                              command=res["command"],
                              remediation="Run 'egrit-preflight doctor' and check the pinned image is available locally."))
    elif failed and (r.not_found or "Cannot connect to the Docker daemon" in r.stderr or "docker.sock" in r.stderr):
        checks.append(_docker_failure(r, cid))
    elif failed and re.search(r"exec format error|no matching manifest|does not match the specified platform", r.stderr, re.I):
        checks.append(o.check(cid, o.FAIL, "This machine cannot run linux/arm64 containers (or the image has no "
                                           "arm64 variant).", detail=r.stderr.strip()[-300:], command=r.record(),
                              remediation="Run 'egrit-preflight doctor' for the setup steps."))
    elif failed and re.search(r"Unable to find image|No such image|pull access denied", r.stderr, re.I):
        checks.append(o.check(cid, o.UNKNOWN, "Image is not available locally, so nothing was run.",
                              detail=r.stderr.strip()[-300:], command=r.record(),
                              remediation=f"docker pull --platform {PLATFORM} {ref}   (or pass --pull)"))
    elif failed and re.search(r"executable file not found|no such file or directory", r.stderr, re.I):
        checks.append(o.check(cid, o.FAIL, f"'{TESTS[test][0][0]}' is not available in this image.",
                              detail=r.stderr.strip()[-300:], command=r.record(), evidence=o.OBSERVED))
    elif r.returncode != 0:
        checks.append(o.check(cid, o.FAIL, f"Test command exited with status {r.returncode}.",
                              detail=_tail(r.stderr), command=r.record(), evidence=o.OBSERVED))
    elif r.truncated:
        checks.append(o.check(cid, o.UNKNOWN, "The command completed but its output was truncated; "
                                           "the test expectation is unverified.", command=r.record()))
    elif not TESTS[test][1](r.stdout, module):
        checks.append(o.check(cid, o.FAIL, f"Output did not meet the expectation ({expect_desc}).",
                              detail=r.stdout.strip()[-300:], command=r.record(), evidence=o.OBSERVED))
    else:
        checks.append(o.check(cid, o.PASS,
                              f"linux/arm64 container ran the '{test}' test ({expect_desc}{', ' + module if module else ''}).",
                              detail="The result is reported by the image's own binaries; only trust it for an image you trust.",
                              command=r.record(), evidence=o.OBSERVED))

    if res["digest"] is None and res["executed"]:
        res["digest"] = _post_run_digest(ref, runner)
    checks.append(o.check(
        "jetson.gpu", o.REQUIRES_HARDWARE,
        "A passing ARM64 CPU test is not evidence of NVIDIA CUDA, TensorRT or Jetson GPU compatibility.",
        detail="No GPU, device node or NVIDIA runtime was used.",
        available_when=o.WHEN_GPU_PROBE if hostmod.jetson_release_readable() else None))
    return res


def _familiar_repository(ref):
    """Normalize Docker Hub familiar names, without aliasing other registries."""
    name = repo_name(ref)
    first, slash, path = name.partition("/")
    if slash and ("." in first or ":" in first or first == "localhost"):
        if first not in ("docker.io", "index.docker.io"):
            return name
    else:
        path = name
    if "/" not in path:
        path = "library/" + path
    return "docker.io/" + path


def _valid_reported_repository(repository):
    """Conservative repository syntax at the evidence boundary, not CLI admission."""
    parts = repository.split("/")
    if not parts or any(not part for part in parts):
        return False
    first = parts[0]
    if len(parts) > 1 and ("." in first or ":" in first or first == "localhost"):
        host, separator, port = first.partition(":")
        label = r"[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?"
        if not re.fullmatch(rf"{label}(?:\.{label})*", host):
            return False
        if separator and (not re.fullmatch(r"[0-9]{1,5}", port) or not 1 <= int(port) <= 65535):
            return False
        parts = parts[1:]
    # Distribution path components: lower-case alphanumerics separated by
    # a single dot/underscore, double underscore, or one or more hyphens.
    component = r"[a-z0-9]+(?:(?:[._]|__|-+)[a-z0-9]+)*"
    return all(re.fullmatch(component, part) is not None for part in parts)


def _post_run_digest(ref, runner):
    """A mutable tag lookup is advisory only; never a run-time identity proof."""
    requested = ("docker", "image", "inspect", "--format", "{{index .RepoDigests 0}}", ref)
    d = runner(list(requested), 15)
    if (type(getattr(d, "returncode", None)) is not int or d.returncode != 0
            or any(getattr(d, flag, None) is not False for flag in ("not_found", "timed_out", "truncated"))
            or not isinstance(getattr(d, "stdout", None), str)
            or not isinstance(getattr(d, "stderr", None), str)
            or not isinstance(getattr(d, "argv", None), (list, tuple))
            or not all(isinstance(arg, str) for arg in d.argv)
            or tuple(d.argv) != requested):
        return None
    value = d.stdout[:-2] if d.stdout.endswith("\r\n") else d.stdout.removesuffix("\n")
    if not valid_reference(value):
        return None
    digest = DIGEST_RE.search(value)
    if not digest:
        return None
    repository = value[:digest.start()]
    if (not _valid_reported_repository(repository) or repo_name(repository) != repository
            or _familiar_repository(repository) != _familiar_repository(ref)):
        return None
    return digest.group(1)


def _remove(runner, name):
    """Force-remove the container, once more if the first attempt fails. True if it is gone (or never existed)."""
    for _ in range(2):
        try:
            r = runner(["docker", "rm", "-f", name], 30)
        except Exception:
            continue
        if (type(getattr(r, "returncode", None)) is not int
                or getattr(r, "timed_out", None) is not False
                or getattr(r, "truncated", None) is not False
                or getattr(r, "not_found", None) is not False
                or not isinstance(getattr(r, "stdout", None), str)
                or not isinstance(getattr(r, "stderr", None), str)):
            continue
        # A successful deletion or an exact daemon absence diagnostic for
        # this name may establish removal; an incomplete or unrelated
        # error must retain the unresolved state.
        absent = (r.returncode == 1 and re.fullmatch(
            r"(?i:(?:Error(?: response from daemon)?:[ \t]*)?No such container: )" + re.escape(name),
            r.stderr.strip()))
        if r.returncode == 0 or absent:
            return True
    return False


def _tail(text, lines=3, limit=300):
    """The last few non-blank lines: a traceback's useful part is its end, not its last 300 characters."""
    kept = [ln for ln in (text or "").splitlines() if ln.strip() and set(ln.strip()) - set("^~")]
    return "\n".join(kept[-lines:])[-limit:]


def _docker_failure(r, cid):
    detail = (r.stderr or "").strip()[-300:]
    if r.not_found:
        # No Docker CLI is a limit of the environment, not a failed check (#135): nothing ran.
        return o.check(cid, o.UNKNOWN, "Nothing was run: the Docker CLI is missing. See egrit-preflight doctor.",
                       detail=detail, available_when=o.WHEN_DOCKER_CLI)
    return o.check(cid, o.FAIL, "Docker could not complete the request.", detail=detail, command=r.record(),
                   remediation="Run 'egrit-preflight doctor' to see what is missing.")
