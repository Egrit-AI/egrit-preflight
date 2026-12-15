# egrit-preflight plugin for Claude Code

A skill (`skills/egrit-preflight/SKILL.md`) and a `/preflight` command that
teach an agent to use the egrit-preflight CLI safely. The plugin contains
instructions only: no hooks, no servers, no code, and it does not install the
CLI. The skill installs a pinned release only after checking its SHA-256.

```text
/plugin marketplace add Egrit-AI/egrit-preflight
/plugin install egrit-preflight@egrit-preflight
```

The skill file follows the open Agent Skills format, so agents that read
skills can also use it directly from this folder. Its version follows the CLI
release it was written for; `tests/test_plugin.py` keeps the two in step and
checks every command it shows against the real CLI.
