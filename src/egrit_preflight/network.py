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
        code = result.stdout.strip()
        if (not result.timed_out and not result.truncated and result.returncode == 0
                and re.fullmatch(r"[1-5][0-9]{2}", code)):
            outcomes[host] = {"http_status": int(code), "reason": None}
        else:
            reason = "request timed out" if result.timed_out else "HTTPS response not established"
            outcomes[host] = {"http_status": None, "reason": reason}
    return {"value": outcomes, "source": "explicit direct HTTPS HEAD; no redirects or authentication",
            "status": "observed", "reason": None}
