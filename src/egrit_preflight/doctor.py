"""doctor: can this machine run linux/arm64 containers, and if not, what should the developer do?"""

import os
import re
from pathlib import Path

from . import context as ctx
from . import host as hostmod
from . import outcomes as o
from . import safe
from .device import l4t_release, read_l4t_bytes
from .runner import CmdResult, _LocalDockerReceipt, bound_docker_request, local_config_in_text, run as default_run

DOCKER_INSTALL = "Install Docker Engine (Linux) or Docker Desktop (macOS): https://docs.docker.com/get-docker/"
DAEMON_HELP = (
    "Start the Docker daemon (Linux: 'sudo systemctl start docker'; macOS: open Docker Desktop). "
    "If the error mentions permission denied, add your user to the 'docker' group or use rootless Docker."
)


DAEMON_HELP_NO_SUDO = (
    "Nothing in this environment can start a Docker daemon. Ask whoever runs it to make a running daemon's socket "
    "available to this process, or use a machine where Docker runs.")
PERMISSION_HELP_NO_SUDO = (
    "Ask whoever runs this machine to give this account access to the Docker socket (the 'docker' group), "
    "or to set up rootless Docker for it.")
# Container runtimes doctor looks for on PATH, besides Docker (#120). Found means present, not working.
OTHER_RUNTIMES = ("podman", "nerdctl", "ctr", "runc", "crun", "apptainer")
ALWAYS = ("device", "target", "pack", "verify", "engine", "capture")


def _namespace_sysctl(root, path):
    """Read one bounded ASCII decimal receipt; distinguish absent and unusable."""
    try:
        if Path(root) == Path("/"):
            raw = safe.read_small_file(Path(root) / path.lstrip("/"), limit=64)
        else:
            # Outside-root refusal is unusable, not an absent optional kernel switch.
            raw = safe.read_inside(root, path, limit=64)
    except FileNotFoundError:
        return "absent", None
    except OSError:
        return "unusable", None
    if not re.fullmatch(rb"(?:0|[1-9][0-9]{0,19})(?:\r?\n)?", raw):
        return "unusable", None
    value = int(raw)
    return ("known", value) if value < 2**64 else ("unusable", None)


def _user_namespaces(root):
    """'allowed', 'not allowed' or None, from the two sysctls; no namespace is created."""
    state, limit = _namespace_sysctl(root, "/proc/sys/user/max_user_namespaces")
    if state != "known":
        return None
    if limit == 0:
        return "not allowed"
    clone_state, clone = _namespace_sysctl(root, "/proc/sys/kernel/unprivileged_userns_clone")
    if clone_state == "absent":
        return "allowed"  # This additional switch is not exposed by every kernel.
    if clone_state != "known" or clone not in (0, 1):
        return None
    return "allowed" if clone == 1 else "not allowed"


def _default_docker_socket_present(root):
    """True/False for ordinary contained lookup; None for a refused alternate-root path."""
    try:
        return ctx._rooted_observation_path(root, root / ctx.RUNTIME_SOCKETS[0].lstrip("/")).exists()
    except safe.OutsideRootError:
        return None


def environment(root=Path("/"), path_env=None, opener=ctx._open_read_only, stat_path=os.stat):
    """What doctor can always read, before any runtime check: board, L4T, container, GPU nodes, runtimes."""
    root = Path(root)
    path_env = os.environ.get("PATH", ctx.DEFAULT_PATH) if path_env is None else path_env
    try:
        release = read_l4t_bytes(root)
    except OSError:
        release = None
    try:
        model = safe.device_tree_model(safe.read_model_bytes(root, "/proc/device-tree/model", limit=65536),
                                       identity=True)
    except OSError:
        model = None
    markers, markers_complete = ctx.container_markers(root)
    status_refused = False
    try:
        status = ctx.read_process_status(root).decode("utf-8", "replace")
    except safe.OutsideRootError:
        # An explicitly escaping link cannot establish absence of privilege restrictions.
        status = ""
        status_refused = True
    except OSError:
        status = ""
    no_new_privs = any(line.split(":", 1)[1].strip() == "1" for line in status.splitlines()
                       if line.startswith("NoNewPrivs:"))
    sudo = ctx._find_binary(root, "sudo", path_env) is not None
    nodes = ctx._gpu_device_nodes(root, opener, stat_path)
    return {
        "board": model or None,
        "jetson_linux": l4t_release(release),
        "release_file_readable": release is not None,
        "container": bool(markers) if markers or markers_complete else None,
        "gpu_device_nodes_openable": sorted(p for p, v in nodes.items() if v == "openable"),
        "runtimes_on_path": [name for name in ("docker",) + OTHER_RUNTIMES
                             if ctx._find_binary(root, name, path_env)],
        "user_namespaces": _user_namespaces(root),
        # sudo advice only where sudo could work: on PATH, outside a container, without no_new_privs.
        "sudo_may_work": sudo and markers_complete and not markers and not no_new_privs and not status_refused,
        "docker_socket_present": _default_docker_socket_present(root),
    }


def usable_here(env, docker_cli, daemon):
    """The commands that can work in this context, and why the others cannot."""
    available, unavailable = list(ALWAYS), []
    if docker_cli:
        available.append("image")
    else:
        unavailable.append(("image", "no Docker CLI to inspect images or registries"))
    if daemon:
        available += ["smoke", "report"]
        if env["gpu_device_nodes_openable"]:
            available.append("gpu-probe")
        else:
            unavailable.append(("gpu-probe", "no openable GPU device nodes"))
    else:
        for name in ("smoke", "gpu-probe", "report --smoke"):
            unavailable.append((name, "no reachable Docker daemon"))
        if docker_cli:
            available.append("report")
    return {"available": available, "unavailable": [{"command": c, "why": w} for c, w in unavailable]}


_VERSION = r"(?P<version>[0-9]+(?:\.[0-9]+){2}(?:[-+][A-Za-z0-9][A-Za-z0-9.+-]*)?)"
_DOCKER_VERSION = re.compile(r"Docker version " + _VERSION + r"(?:, build [^\r\n]+)?")
_BUILDX_VERSION = re.compile(r"(?P<label>github\.com/docker/buildx )?v?" + _VERSION
                             + r"(?(label)(?:[ \t][^\r\n]+)?)")


def _bound_result(result, argv, *, local_only=False):
    """Keep only typed receipts for this exact command; never echo an unrelated receipt."""
    captured = getattr(result, "argv", None)
    if (type(captured) not in (list, tuple) or
            any(type(part) is not str for part in captured) or
            not bound_docker_request(result, argv, local_only=local_only) or
            type(getattr(result, "returncode", None)) is not int or
            any(type(getattr(result, field, None)) is not str for field in ("stdout", "stderr")) or
            any(type(getattr(result, flag, None)) is not bool
                for flag in ("not_found", "timed_out", "truncated"))):
        return None
    if result.not_found and (result.returncode != 127 or result.stdout or result.timed_out or result.truncated):
        return None
    # The frozen internal receipt retains its validated sanitized transport and safe record method.
    if type(result) is _LocalDockerReceipt:
        return result
    return CmdResult(list(argv), result.returncode, result.stdout, result.stderr,
                     timed_out=result.timed_out, not_found=result.not_found, truncated=result.truncated)


def _captured_version(result, pattern):
    if not _complete_result(result):
        return None
    match = pattern.fullmatch(result.stdout.strip())
    return match["version"] if match else None


def _complete_result(result):
    return (result is not None and result.returncode == 0
            and not (result.not_found or result.timed_out or result.truncated))


def run_doctor(runner=default_run, system=None, machine=None, binfmt_path=hostmod.BINFMT_AARCH64, *, local_only=False,
               root=Path("/"), env_hooks=None):
    host = hostmod.detect_host(system, machine)
    env = environment(root, **(env_hooks or {}))
    checks = []
    docker = {"cli_version": None, "daemon_version": None, "buildx_version": None,
              "daemon_architecture": None, "daemon_os": None, "docker_desktop": None}

    argv = ("docker", "--version")
    r = _bound_result(runner(list(argv), 10), argv, local_only=local_only)
    cli_version = _captured_version(r, _DOCKER_VERSION)
    if cli_version is None:
        # An environment without Docker is a limit of the environment, not a fault (#120).
        detail = ("Docker CLI not found: container checks cannot run in this environment."
                  if r is not None and not (r.timed_out or r.truncated)
                  and (r.not_found or r.returncode != 0) else
                  "Docker CLI version could not be read: container checks cannot run in this environment.")
        checks.append(o.check("docker.cli", o.UNKNOWN, detail,
                              remediation=DOCKER_INSTALL if env["sudo_may_work"] else
                              "Use a machine where Docker is installed, or ask whoever runs this environment for one.",
                              command=r.record() if r is not None else None,
                              available_when=o.WHEN_DOCKER_CLI))
        cli_ok = False
    else:
        docker["cli_version"] = cli_version
        checks.append(o.check("docker.cli", o.PASS, f"Docker CLI {docker['cli_version']}.", evidence=o.OBSERVED,
                              command=r.record()))
        cli_ok = True

    info = None
    if cli_ok:
        argv = ("docker", "info", "--format", "{{json .}}")
        r = _bound_result(runner(list(argv), 20), argv, local_only=local_only)
        info = hostmod.parse_docker_info(r.stdout) if _complete_result(r) else None
        if info is not None and local_config_in_text(
                r, info.get("ServerVersion"), info.get("Architecture"), info.get("OSType")):
            # Do not promote a private transport path (even masked) to an observed identity.
            info = None
        if info is None and (r is None or r.returncode == 0 or r.not_found or r.timed_out or r.truncated):
            # A missing, incomplete or malformed result is not evidence of daemon unreachability or denial.
            checks.append(o.check("docker.daemon", o.UNKNOWN,
                                  "Docker daemon reachability could not be established: incomplete or malformed "
                                  "docker info result.", command=r.record(output=False) if r is not None else None))
        elif info is None:
            stderr = r.report_text(r.stderr) if type(r) is _LocalDockerReceipt else r.stderr
            detail = hostmod.first_line(stderr) or "no output from 'docker info'"
            denied = "permission denied" in (r.stderr or "").lower()
            if denied:
                checks.append(o.check("docker.daemon", o.FAIL, "Docker daemon refused this user: permission denied.",
                                      detail=detail,
                                      remediation=DAEMON_HELP if env["sudo_may_work"] else PERMISSION_HELP_NO_SUDO,
                                      command=r.record(output=False)))
            elif env["docker_socket_present"] is None and not os.environ.get("DOCKER_HOST"):
                checks.append(o.check("docker.daemon", o.UNKNOWN,
                                      "Docker daemon reachability is unknown: default socket presence "
                                      "could not be established.", detail=detail, command=r.record(output=False)))
            elif not env["docker_socket_present"] and not os.environ.get("DOCKER_HOST"):
                checks.append(o.check("docker.daemon", o.UNKNOWN,
                                      "No Docker daemon is reachable from this process (no daemon socket): "
                                      "an environment limit.", detail=detail,
                                      remediation=DAEMON_HELP if env["sudo_may_work"] else DAEMON_HELP_NO_SUDO,
                                      command=r.record(output=False), available_when=o.WHEN_DOCKER_DAEMON))
            else:
                checks.append(o.check("docker.daemon", o.FAIL, "Docker daemon is not reachable.", detail=detail,
                                      remediation=DAEMON_HELP if env["sudo_may_work"] else DAEMON_HELP_NO_SUDO,
                                      command=r.record(output=False)))
        else:
            docker["daemon_version"] = info.get("ServerVersion")
            docker["daemon_architecture"] = hostmod.normalise_arch(info.get("Architecture"))
            docker["daemon_os"] = info.get("OSType")
            docker["docker_desktop"] = "docker desktop" in str(info.get("OperatingSystem", "")).lower()
            checks.append(o.check("docker.daemon", o.PASS, f"Docker daemon {docker['daemon_version']} reachable.",
                                  evidence=o.OBSERVED, command=r.record(output=False)))
    else:
        checks.append(o.check("docker.daemon", o.UNKNOWN, "Not checked: no Docker CLI.",
                              available_when=o.WHEN_DOCKER_CLI))

    if local_only:
        checks.append(o.check("docker.buildx", o.UNKNOWN, "Not checked in local-only mode."))
    elif cli_ok:
        argv = ("docker", "buildx", "version")
        r = _bound_result(runner(list(argv), 10), argv)
        buildx_version = _captured_version(r, _BUILDX_VERSION)
        if buildx_version is not None:
            docker["buildx_version"] = buildx_version
            checks.append(o.check("docker.buildx", o.PASS, f"Docker Buildx {docker['buildx_version']}.",
                                  evidence=o.OBSERVED, command=r.record()))
        else:
            if r is None or r.timed_out or r.truncated or (r.returncode == 0 and not r.not_found):
                checks.append(o.check("docker.buildx", o.UNKNOWN, "Docker Buildx version could not be read.",
                                      command=r.record() if r is not None else None))
            else:
                checks.append(o.check(
                    "docker.buildx", o.UNKNOWN,
                    "Docker Buildx not found. It is needed to inspect registry manifests; local smoke tests do not need it.",
                    remediation="Install the docker-buildx plugin: https://docs.docker.com/build/install-buildx/",
                    command=r.record()))
    else:
        checks.append(o.check("docker.buildx", o.UNKNOWN, "Not checked: no Docker CLI.",
                              available_when=o.WHEN_DOCKER_CLI))

    binfmt = hostmod.binfmt_status(binfmt_path) if host["os"] == "linux" else None
    mode = hostmod.execution_mode(host, docker["daemon_architecture"], binfmt)
    arm64 = _arm64_check(mode, host, docker, binfmt, info is not None)
    limits = [c for c in checks if c["id"] in ("docker.cli", "docker.daemon") and c.get("availability")]
    if info is None and limits:
        # Not assessed because of the same environment limit as the Docker check above it, so it says the same.
        arm64 = o.check(arm64["id"], arm64["outcome"], arm64["summary"], detail=arm64.get("detail"),
                        available_when=limits[-1]["available_when"])
    checks.append(arm64)
    if env["jetson_linux"]:
        # On a Jetson, never send the user to "a physical Jetson" (#120).
        checks.append(o.check(
            "jetson.gpu", o.REQUIRES_HARDWARE,
            f"Jetson Linux {env['jetson_linux']} read from /etc/nv_tegra_release. doctor runs no GPU work, so CUDA, "
            "TensorRT and the NVIDIA driver are not checked by it.",
            detail="Run 'egrit-preflight gpu-probe' for a bounded CUDA driver probe where a container runtime is "
                   "reachable, and 'egrit-preflight device --inventory' to see whether the GPU device nodes open.",
            available_when=o.WHEN_GPU_PROBE))
    else:
        checks.append(o.check(
            "jetson.gpu", o.REQUIRES_HARDWARE,
            "CUDA, TensorRT, the NVIDIA driver and Jetson device nodes cannot be tested here.",
            detail="ARM64 user-space emulation or a native ARM64 run does not provide a Jetson GPU. "
                   "Use a physical Jetson for these checks."))

    daemon = info is not None
    return {"host": host, "docker": docker, "arm64_execution_mode": mode, "binfmt_qemu_aarch64": binfmt,
            "checks": checks, "environment": env, "usable_here": usable_here(env, cli_ok, daemon)}


def _arm64_check(mode, host, docker, binfmt, daemon_ok):
    cid = "arm64.execution"
    if not daemon_ok:
        return o.check(cid, o.UNKNOWN, "ARM64 execution not assessed: Docker daemon unavailable.",
                       detail=f"mode: {mode}")
    daemon_os = docker["daemon_os"]
    if isinstance(daemon_os, str) and daemon_os.strip() and daemon_os.strip().lower() != "linux":
        return o.check(cid, o.UNKNOWN, "ARM64 Linux execution not assessed: selected Docker daemon does not report Linux.")
    if mode == "linux-arm64-native":
        return o.check(cid, o.PASS, "Native ARM64 Linux: containers run linux/arm64 without emulation.",
                       evidence=o.OBSERVED, detail=f"mode: {mode}")
    if mode == "macos-apple-silicon-vm":
        return o.check(cid, o.PASS,
                       "Apple Silicon: linux/arm64 containers run in Docker's Linux VM, without x86 emulation.",
                       evidence=o.OBSERVED if docker["daemon_architecture"] == "arm64" else o.DECLARED,
                       detail=f"mode: {mode}")
    if mode == "macos-intel-docker-desktop-emulation":
        return o.check(cid, o.UNKNOWN,
                       "Intel Mac: Docker Desktop emulates linux/arm64 (QEMU), slowly, if enabled. Only a smoke test shows it works.",
                       detail=f"mode: {mode}", remediation="Run: egrit-preflight smoke --image <ref> --yes")
    if mode == "linux-x86_64-qemu":
        if binfmt is None:
            return o.check(cid, o.UNKNOWN, "QEMU aarch64 handler status could not be established.",
                           detail=f"mode: {mode}")
        if binfmt == "enabled":
            return o.check(cid, o.PASS,
                           "x86_64 Linux with a QEMU aarch64 handler registered. A smoke test confirms it runs.",
                           evidence=o.OBSERVED, detail=f"mode: {mode}; binfmt qemu-aarch64: enabled")
        return o.check(cid, o.FAIL, f"x86_64 Linux without an enabled QEMU aarch64 handler (binfmt: {binfmt}).",
                       detail=f"mode: {mode}", remediation=hostmod.QEMU_MANUAL_SETUP)
    return o.check(cid, o.UNKNOWN, f"Host {host['os']}/{host['architecture']} is not a supported workstation type.",
                   detail=f"mode: {mode}")
