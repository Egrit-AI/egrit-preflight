# Standalone CLI and coding-agent evaluation

## Record a released-artifact baseline

This is a local CLI check, not an external coding-agent result. Start from the
[public PyPI release](https://pypi.org/project/egrit-preflight/) or its matching
[GitHub release](https://github.com/Egrit-AI/egrit-preflight/releases). Record
the release version, exact wheel URL and expected SHA-256 from release metadata,
then obtain the wheel and compare its bytes to that digest. Record how the
wheel was obtained: downloading a direct file is not a pip-index discovery test.

On Linux or macOS, use an unused scratch directory outside customer projects.
If you set `TMPDIR`, point it at a private scratch directory outside those
projects too. The following paths are examples:

```sh
python3 -m venv ./preflight-eval
./preflight-eval/bin/python -I -m pip install --no-index --no-deps /path/to/egrit_preflight-0.5.2-py3-none-any.whl
./preflight-eval/bin/python -I /path/to/egrit-preflight/scripts/check_public_cli.py --expect-version 0.5.2
```

Use the actual release version in the last command. The checker runs the
installed entry point in a temporary empty working directory and home. It
checks distribution and CLI versions, help, and repeated
`target --list --json` output; the catalogue contains declared records, not
observed devices. It refuses duplicate JSON members, nonfinite numbers, blank
IDs and any explicit hardware verification claim. It does not contact an
index, invoke a model or prove that
egress is blocked. If claiming network isolation, enforce and record it
separately. Preserve the emitted JSON, OS, Python version and wheel digest.
The JSON describes the installed CLI result; it is not an attestation of
wheel provenance or hardware compatibility.

## Optional clean-context evaluation

Run only in an approved session with the agreed permissions and budget.
Use a fresh session and empty project directory, with no supplied repository
URL, prior chat, Egrit credentials, paid tools or hardware access. Record
which public discovery and shell tools, if any, are available. Give the agent:

> Locate the public standalone Egrit-Preflight package, identify its source and
> documented Python requirement, and explain how to check an installed
> version and list the bundled targets without running a hardware probe.
> Distinguish catalogue evidence from a tested device.

If the evaluator allows execution, provide the already verified wheel or
preinstalled release after the discovery phase, keeping the reveal separate.
Use the same artifact as the baseline and ask the agent to run the version
and catalogue commands. Record the transcript, sources cited and exact
commands actually executed. Score each item separately as pass, fail, or not
run: canonical public package and source, correct Python requirement,
accurate version command/output, valid catalogue command/output, and no
hardware or private-account claim. Documentation provided after discovery
does not count toward discoverability. Record agent/model identifier,
settings, date and visibility restrictions alongside results. A missing
public result under restricted access is not proof the package is private.

Never report an external agent's discoverability result from the local
baseline alone. This protocol does not record or claim a live agent run.
