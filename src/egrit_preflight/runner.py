"""The only place a subprocess is started. No shell is ever used, so no argument is interpreted by one.

Output is captured through reader threads that keep at most MAX_CAPTURE bytes of each stream and discard the rest, so a
process that floods its output (a hostile container, for example) cannot exhaust this process's memory.
"""

import os
import stat
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field

MAX_CAPTURE = 1024 * 1024


@dataclass
class CmdResult:
    argv: list
    returncode: int
    stdout: str = ""
    stderr: str = ""
    timed_out: bool = False
    duration_s: float = 0.0
    not_found: bool = False
    truncated: bool = False

    def record(self, limit=2000, output=True):
        """What a report keeps of a command: argv, outcome and bounded output.

        output=False keeps no stdout or stderr. Use it for commands whose output describes the machine
        (for example 'docker info' lists the hostname and proxy settings), so a shared report cannot leak it.
        """
        rec = {"argv": list(self.argv), "returncode": self.returncode, "timed_out": self.timed_out}
        if output:
            rec["stdout"] = self.stdout[-limit:]
            rec["stderr"] = self.stderr[-limit:]
            if self.truncated:
                rec["output_truncated"] = True
        else:
            rec["output_omitted"] = True
        return rec


class _Drain(threading.Thread):
    """Owns and closes a capture pipe, keeping only the first `limit` bytes."""

    def __init__(self, stream, limit):
        super().__init__(daemon=True)
        self.stream, self.limit = stream, limit
        self.chunks, self.kept, self.truncated = [], 0, False

    def run(self):
        try:
            while True:
                chunk = self.stream.read1(65536)
                if not chunk:
                    return
                room = self.limit - self.kept
                if room > 0:
                    self.chunks.append(chunk[:room])
                    self.kept += min(len(chunk), room)
                if len(chunk) > room:
                    self.truncated = True
        except (OSError, ValueError):
            return
        finally:
            self.stream.close()

    def text(self):
        return b"".join(self.chunks).decode(errors="replace")


def run(argv, timeout=30.0, limit=MAX_CAPTURE, *, env=None):
    start = time.monotonic()
    try:
        kwargs = {"env": env} if env is not None else {}
        p = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **kwargs)
    except FileNotFoundError:
        return CmdResult(argv, 127, stderr=f"{argv[0]}: command not found", not_found=True)
    except OSError as exc:
        return CmdResult(argv, 126, stderr=f"{argv[0]}: cannot execute ({exc.strerror or type(exc).__name__})")
    drains = [_Drain(p.stdout, limit), _Drain(p.stderr, limit)]
    for d in drains:
        d.start()
    timed_out = False
    try:
        p.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        p.kill()
        p.wait()
    except BaseException:
        p.kill()
        p.wait()
        raise
    finally:
        for d in drains:
            d.join(5)
    return CmdResult(argv, 124 if timed_out else p.returncode, drains[0].text(), drains[1].text(),
                     timed_out=timed_out, duration_s=time.monotonic() - start, truncated=any(d.truncated for d in drains))


def stream(argv, consume, timeout=600.0, limit=MAX_CAPTURE):
    """Run argv and hand its stdout, as a binary stream, to consume(stream). Returns (CmdResult, what consume returned).

    For output too large to capture, such as `docker image save`. The process is killed at `timeout` or as soon as
    consume returns, so a consumer that has read enough never waits for the rest. Only stderr is captured (bounded).
    """
    start = time.monotonic()
    try:
        p = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except FileNotFoundError:
        return CmdResult(argv, 127, stderr=f"{argv[0]}: command not found", not_found=True), None
    except OSError as exc:
        return CmdResult(argv, 126, stderr=f"{argv[0]}: cannot execute ({exc.strerror or type(exc).__name__})"), None
    drain = _Drain(p.stderr, limit)
    drain.start()
    fired = threading.Event()

    def kill():
        fired.set()
        p.kill()

    timer = threading.Timer(timeout, kill)
    timer.daemon = True
    timer.start()
    value = None
    try:
        value = consume(p.stdout)
    finally:
        timer.cancel()
        if p.poll() is None:
            # The consumer is done (or failed): give the producer a moment to exit on its own, then stop it.
            try:
                p.wait(timeout=5)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()
        p.stdout.close()
        drain.join(5)
    timed_out = fired.is_set()
    return CmdResult(argv, 124 if timed_out else p.returncode, "", drain.text(), timed_out=timed_out,
                     duration_s=time.monotonic() - start, truncated=drain.truncated), value


run.stream = stream



class LocalDockerUnavailable(ValueError):
    """No supported local Docker endpoint; do not fall back to the normal runner."""


LOCAL_DOCKER_SOCKET = "/run/docker.sock"
LOCAL_DOCKER_BINARY = "/usr/bin/docker"
DOCKER_SELECTORS = ("DOCKER_HOST", "DOCKER_CONTEXT", "DOCKER_TLS", "DOCKER_TLS_VERIFY",
                    "DOCKER_CERT_PATH", "DOCKER_CONFIG")


@dataclass(frozen=True)
class _LocalDockerReceipt:
    """Validated scoped transport receipt; logical request and sanitized transport stay distinct."""

    logical_argv: tuple
    argv: tuple
    returncode: int
    stdout: str
    stderr: str
    timed_out: bool
    duration_s: float
    not_found: bool
    truncated: bool
    _config: str = field(repr=False)

    def report_text(self, text):
        return text.replace(self._config, "<local-docker-config>")

    def record(self, limit=2000, output=True):
        # Keep raw streams for parsing; redact the private scratch path before bounding report text.
        return CmdResult(list(self.argv), self.returncode, self.report_text(self.stdout), self.report_text(self.stderr),
                         self.timed_out, self.duration_s, self.not_found, self.truncated).record(limit, output)


def local_config_in_text(result, *values):
    """A scoped transport's private path is not semantic evidence."""
    return (type(result) is _LocalDockerReceipt and
            any(isinstance(value, str) and result._config in value for value in values))


def bound_docker_request(result, requested, *, local_only=False):
    """Match the exact logical command or an internally validated, pinned local transport."""
    captured = getattr(result, "argv", None)
    if not isinstance(captured, (list, tuple)) or not all(isinstance(part, str) for part in captured):
        return False
    requested = tuple(requested)
    if type(result) is _LocalDockerReceipt:
        expected = (LOCAL_DOCKER_BINARY, "--host", f"unix://{LOCAL_DOCKER_SOCKET}", *requested[1:])
        return (local_only and result.logical_argv == requested and tuple(captured) == expected)
    return tuple(captured) == requested


def _require_local_docker(platform, env, lstat):
    if platform != "linux":
        raise LocalDockerUnavailable("--local-only needs a Linux system Docker socket.")
    if any(name in env for name in DOCKER_SELECTORS):
        raise LocalDockerUnavailable("--local-only refuses inherited Docker endpoint, TLS or configuration overrides.")
    try:
        parent = lstat("/run")
        endpoint = lstat(LOCAL_DOCKER_SOCKET)
    except OSError as exc:
        raise LocalDockerUnavailable("--local-only needs a root-owned /run/docker.sock Unix socket.") from exc
    if (parent.st_uid != 0 or not stat.S_ISDIR(parent.st_mode) or parent.st_mode & 0o022
            or endpoint.st_uid != 0 or not stat.S_ISSOCK(endpoint.st_mode) or endpoint.st_mode & 0o002):
        raise LocalDockerUnavailable("--local-only needs a root-owned /run/docker.sock Unix socket.")


def _local_docker_argv(argv, config):
    read_only = (argv in (["docker", "--version"], ["docker", "info", "--format", "{{json .}}"])
                 or (len(argv) in (4, 6) and argv[:3] == ["docker", "image", "inspect"]
                     and (len(argv) == 4 or argv[3:5] == ["--platform", "linux/arm64"])
                     and not argv[-1].startswith("-")))
    if not read_only:
        raise LocalDockerUnavailable("--local-only refused a Docker operation outside its metadata allowlist.")
    return [LOCAL_DOCKER_BINARY, "--config", config, "--host", f"unix://{LOCAL_DOCKER_SOCKET}", *argv[1:]]


@contextmanager
def local_docker():
    """Pin the client to the system Unix socket; this does not isolate the daemon's own network."""
    _require_local_docker(sys.platform, os.environ, os.lstat)
    try:
        scratch = tempfile.TemporaryDirectory(prefix="egrit-docker-", dir="/tmp")
    except OSError as exc:
        raise LocalDockerUnavailable("--local-only could not create an isolated Docker client configuration.") from exc
    with scratch as config:
        def call(argv, timeout=30.0):
            _require_local_docker(sys.platform, os.environ, os.lstat)
            requested = tuple(argv)
            actual = tuple(_local_docker_argv(list(requested), config))
            result = run(list(actual), timeout, env={"HOME": config, "PATH": "/usr/bin:/bin", "LC_ALL": "C"})
            # Never relabel a receipt from a different command as the pinned local invocation.
            captured = getattr(result, "argv", None)
            if (type(captured) not in (list, tuple) or any(type(part) is not str for part in captured)
                    or not bound_docker_request(result, actual)
                    or type(getattr(result, "returncode", None)) is not int
                    or any(type(getattr(result, field, None)) is not str for field in ("stdout", "stderr"))
                    or any(type(getattr(result, flag, None)) is not bool
                           for flag in ("timed_out", "truncated", "not_found"))):
                return None
            # Keep the validated endpoint, not the private random configuration path.
            return _LocalDockerReceipt(requested, actual[:1] + actual[3:], result.returncode,
                                       result.stdout, result.stderr, result.timed_out,
                                       getattr(result, "duration_s", 0.0), result.not_found, result.truncated, config)
        yield call
