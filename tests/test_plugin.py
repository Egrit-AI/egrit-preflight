"""The Claude Code plugin in `plugin/` and its marketplace stay in step with the CLI they describe.

The plugin is instructions only. These checks keep it honest: its manifests parse, its version is the package's,
every `egrit-preflight ...` command it shows parses against the real CLI, and it ships no hooks, servers or code.
"""

import json
import re
import shlex
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path

from egrit_preflight import __version__, cli
from tests.test_docs_commands import STOP, fenced_lines

ROOT = Path(__file__).resolve().parent.parent
PLUGIN = ROOT / "plugin"
SKILL = PLUGIN / "skills" / "egrit-preflight" / "SKILL.md"
COMMAND = PLUGIN / "commands" / "preflight.md"


def frontmatter(path):
    m = re.match(r"---\n(.*?)\n---\n", path.read_text(encoding="utf-8"), flags=re.S)
    if not m:
        return {}
    return dict(line.split(": ", 1) for line in m.group(1).splitlines() if ": " in line)


class Plugin(unittest.TestCase):
    def test_manifests_parse_and_agree_with_the_package(self):
        plugin = json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
        market = json.loads((ROOT / ".claude-plugin" / "marketplace.json").read_text(encoding="utf-8"))
        self.assertEqual(plugin["name"], "egrit-preflight")
        self.assertEqual(plugin["version"], __version__, "plugin.json version must be the CLI release it describes")
        self.assertEqual(plugin["license"], "Apache-2.0")
        entry = [p for p in market["plugins"] if p["name"] == plugin["name"]]
        self.assertEqual(len(entry), 1)
        self.assertEqual((ROOT / entry[0]["source"]).resolve(), PLUGIN.resolve())

    def test_the_plugin_ships_instructions_only(self):
        plugin = json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
        for key in ("hooks", "mcpServers", "lspServers"):
            self.assertNotIn(key, plugin)
        files = {p.relative_to(PLUGIN).as_posix() for p in PLUGIN.rglob("*") if p.is_file()}
        self.assertTrue(all(f.endswith((".md", ".json")) for f in files), files)
        self.assertFalse((PLUGIN / "hooks").exists())

    def test_skill_and_command_have_frontmatter(self):
        skill = frontmatter(SKILL)
        self.assertEqual(skill.get("name"), "egrit-preflight")
        self.assertIn(f"{__version__.rsplit('.', 1)[0]}.x", skill.get("description", ""),
                      "the skill names the CLI minor release it was written for")
        self.assertTrue(frontmatter(COMMAND).get("description"))

    def test_offline_first_checks_do_not_query_the_configured_docker_daemon(self):
        text = SKILL.read_text(encoding="utf-8")
        first_checks = text.split("## 2.", 1)[1].split("## 3.", 1)[0]
        commands = [line.strip() for line in fenced_lines(first_checks) if line.strip()]
        self.assertEqual(commands, [
            "egrit-preflight --version", "egrit-preflight device --inventory",
            "egrit-preflight target --list --json", "egrit-preflight capture --dry-run",
        ])
        self.assertNotIn("`doctor`", COMMAND.read_text(encoding="utf-8"))

    def test_every_command_in_the_skill_parses_against_the_real_cli(self):
        found = 0
        for line in fenced_lines(SKILL.read_text(encoding="utf-8")):
            if not line.strip().startswith("egrit-preflight "):
                continue
            tokens = shlex.split(line, comments=True)
            for i, tok in enumerate(tokens):
                if tok in STOP:
                    tokens = tokens[:i]
                    break
            found += 1
            with self.subTest(line=line), redirect_stderr(StringIO()), redirect_stdout(StringIO()):
                try:
                    cli.build_parser().parse_args(tokens[1:])
                except SystemExit as exit_:
                    self.assertEqual(exit_.code, 0, f"`{line}` does not parse")
        self.assertGreaterEqual(found, 8, "the extractor found almost nothing; it is probably broken")

    def test_the_skill_never_runs_consent_commands_for_the_operator(self):
        text = SKILL.read_text(encoding="utf-8") + COMMAND.read_text(encoding="utf-8")
        for line in fenced_lines(text):
            self.assertNotIn("--yes", line, "a runnable example must not give consent on the operator's behalf")
            self.assertNotIn("sudo", line)
        for word in ("certified", "validated", "qualified"):
            for sentence in re.findall(r"[^.]*\b%s\b[^.]*\." % word, text):
                self.assertRegex(sentence, r"\b(not|never|Do not)\b", sentence)


if __name__ == "__main__":
    unittest.main()
