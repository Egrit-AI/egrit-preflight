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
        result = runner([sys.executable, "-I", "-c", _PROBE, host], timeout=TIMEOUT)
        # The child emits one ASCII status code. Never repair whitespace,
        # contradictory command flags or a value from an incomplete capture.
        stdout = getattr(result, "stdout", None)
        code = re.fullmatch(r"([1-5][0-9]{2})(?:\r?\n)?", stdout) if isinstance(stdout, str) else None
        complete = (type(result.returncode) is int and result.returncode == 0
                    and all(getattr(result, flag, None) is False
                            for flag in ("timed_out", "truncated", "not_found")))
        if complete and code:
            outcomes[host] = {"http_status": int(code[1]), "reason": None}
        else:
            reason = "request timed out" if getattr(result, "timed_out", None) is True else "HTTPS response not established"
            outcomes[host] = {"http_status": None, "reason": reason}
    return {"value": outcomes, "source": "explicit direct HTTPS HEAD; no redirects or authentication",
            "status": "observed", "reason": None}
