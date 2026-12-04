"""Outcome words and the check record shared by every command."""

PASS = "PASS"
FAIL = "FAIL"
UNKNOWN = "UNKNOWN"
REQUIRES_HARDWARE = "REQUIRES_HARDWARE"
OUTCOMES = (PASS, FAIL, UNKNOWN, REQUIRES_HARDWARE)

# "Cannot run in this environment" (#135). Report version 1 closes the set of outcome values, so this is not a fifth
# outcome: a check that could not run here keeps the outcome it always had (UNKNOWN, or REQUIRES_HARDWARE for the
# checks that are always that) and carries `availability` with the condition that would change it. Text output shows
# the word in place of the outcome. Making it an outcome value is a schema version 2 decision.
NOT_AVAILABLE_HERE = "NOT_AVAILABLE_HERE"
AVAILABILITY_OUTCOMES = (UNKNOWN, REQUIRES_HARDWARE)

# Evidence grades, after Egrit's convention: observed by this tool, declared by somebody, or none.
OBSERVED = "observed"
DECLARED = "declared"
NONE = "none"


def check(check_id, outcome, summary, *, evidence=NONE, detail=None, remediation=None, command=None,
          available_when=None):
    """One check result. Only the fields that carry information are kept, so reports stay small.

    `available_when` marks a check that could not run in this environment and names the condition that would change
    that. It never goes with PASS or FAIL (the check ran and has an answer) or with evidence (nothing was read)."""
    assert outcome in OUTCOMES, outcome
    rec = {"id": check_id, "outcome": outcome, "summary": summary, "evidence": evidence}
    if available_when:
        assert outcome in AVAILABILITY_OUTCOMES and evidence == NONE, (check_id, outcome, evidence)
        rec["availability"] = NOT_AVAILABLE_HERE
        rec["available_when"] = available_when
    if detail is not None:
        rec["detail"] = detail
    if remediation:
        rec["remediation"] = remediation
    if command is not None:
        rec["command"] = command
    return rec


def label(record):
    """The word shown to a person for a check or a result: NOT_AVAILABLE_HERE where that applies, else the outcome."""
    return NOT_AVAILABLE_HERE if record.get("availability") == NOT_AVAILABLE_HERE else record["outcome"]


# Conditions used by more than one command, so the same limit is always worded the same way.
WHEN_DOCKER_CLI = "a Docker CLI is on PATH in this environment"
WHEN_DOCKER_DAEMON = "a running Docker daemon's socket is reachable from this process"
WHEN_GPU_PROBE = ("a container runtime with GPU access is reachable from this process: then 'egrit-preflight "
                  "gpu-probe' runs a bounded CUDA driver probe")


def overall(checks):
    """FAIL beats UNKNOWN beats PASS. REQUIRES_HARDWARE is listed apart and never upgrades or hides a result."""
    outcomes = {c["outcome"] for c in checks}
    if FAIL in outcomes:
        return FAIL
    if UNKNOWN in outcomes:
        return UNKNOWN
    return PASS
