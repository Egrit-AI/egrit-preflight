"""Explicit, bounded HTTPS reachability observations. No implicit network access."""
import re
import sys

HOSTS = ("pypi.org", "github.com", "nvcr.io", "registry-1.docker.io")
TIMEOUT = 5
# Separate child bounds DNS resolution as well as the socket operation.
_PROBE = """import http.client, sys
conn = http.client.HTTPSConnection(sys.argv[1], timeout=4)
try:
    conn.request("HEAD", "/")
    print(conn.getresponse().status)
finally:
    conn.close()
"""


def check_network_hosts(runner):
    outcomes = {}
    for host in HOSTS:
        requested = (sys.executable, "-I", "-c", _PROBE, host)
        result = runner(list(requested), timeout=TIMEOUT)
        # Attribute a response (or timeout) to this exact fixed request only.
        # Never repair whitespace, contradictory flags, or incomplete captures.
        stdout = getattr(result, "stdout", None)
        returned = getattr(result, "argv", None)
        status = getattr(result, "returncode", None)
        timed_out = getattr(result, "timed_out", None)
        bound = (isinstance(returned, (list, tuple))
                 and all(isinstance(arg, str) for arg in returned)
                 and tuple(returned) == requested and type(status) is int
                 and type(timed_out) is bool and isinstance(stdout, str)
                 and isinstance(getattr(result, "stderr", None), str)
                 and getattr(result, "truncated", None) is False
                 and getattr(result, "not_found", None) is False)
        code = re.fullmatch(r"([1-5][0-9]{2})(?:\r?\n)?", stdout) if isinstance(stdout, str) else None
        if bound and status == 0 and not timed_out and code:
            outcomes[host] = {"http_status": int(code[1]), "reason": None}
        else:
            reason = ("request timed out" if bound and status == 124 and timed_out
                      else "HTTPS response not established")
            outcomes[host] = {"http_status": None, "reason": reason}
    return {"value": outcomes, "source": "explicit direct HTTPS HEAD; no redirects or authentication",
            "status": "observed", "reason": None}
