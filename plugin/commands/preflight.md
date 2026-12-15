---
description: Run egrit-preflight's read-only first checks on this machine and summarise them
---

Use the `egrit-preflight` skill. Run only its step 2, the checks that need no
image, container or network: `egrit-preflight --version`, `device --inventory`,
`doctor`, `target --list --json` and `capture --dry-run`. If the CLI is not
installed, stop and offer step 1 (a pinned, digest-checked release) instead of
installing anything. Then summarise what this machine is, what Preflight can do
here, and what would need the operator's consent or a physical Jetson. Run
nothing that pulls, runs a container or contacts the network.

$ARGUMENTS
