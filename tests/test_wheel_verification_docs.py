"""How to verify the wheel (#136): docs/install.md says it and the README links there, release notes after 0.4.0 must, and the
Release workflow runs the check this test runs."""

import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import check_release_notes as check  # noqa: E402

SCRIPT = ROOT / "scripts/check_release_notes.py"
RELEASES = ROOT / "docs/releases"
HARDWARE = "run once on hardware (2026-12-04)"


def good_notes(version="0.5.0"):
    wheel = f"egrit_preflight-{version}-py3-none-any.whl"
    return "\n".join([
        f"# Egrit-Preflight v{version}", "", "## Qualified build", "", "- Wheel SHA-256: `" + "a" * 64 + "`", "",
        "## Verify the wheel", "", "Compare with the `- Wheel SHA-256:` line above.", "", "```sh",
        f"pip download --no-deps egrit-preflight=={version}",
        f"sha256sum {wheel}   # macOS: shasum -a 256 {wheel}", "```", "", "With no pip:", "", "```sh",
        f"python3 -m zipfile -e {wheel} egrit-preflight-{version}",
        f"PYTHONPATH=egrit-preflight-{version} python3 -m egrit_preflight --version", "```", "",
        "## What this release cannot verify", ""])


class ReleaseNotesCheck(unittest.TestCase):
    def test_notes_with_the_whole_section_pass(self):
        self.assertEqual(check.problems(good_notes(), (0, 5, 0)), [])

    def test_each_missing_part_is_named(self):
        text = good_notes()
        for needle, what in check.required((0, 5, 0)):
            with self.subTest(needle):
                body = check.section(text).replace(needle, "")
                broken = text.replace(check.section(text), body)
                found = check.problems(broken, (0, 5, 0))
                self.assertTrue(any(what in line for line in found), found)

    def test_no_heading_two_headings_and_commands_outside_the_section_are_refused(self):
        text = good_notes()
        self.assertTrue(check.problems(text.replace(check.HEADING, "## Checking"), (0, 5, 0)))
        self.assertTrue(check.problems(text + "\n" + check.HEADING + "\n", (0, 5, 0)))
        self.assertTrue(check.problems(text.replace(check.HEADING, "## Other").replace(
            "## What this release cannot verify", check.HEADING), (0, 5, 0)))

    def test_headings_in_examples_do_not_count_as_release_sections(self):
        text = good_notes()
        for fence in ("````", "~~~~"):
            with self.subTest(fence=fence):
                fenced = f"{fence}markdown\n{text}\n{fence}\n"
                self.assertTrue(any("exactly one" in problem for problem in check.problems(fenced, (0, 5, 0))))
                self.assertEqual(check.problems(text + fenced, (0, 5, 0)), [])

    def test_shell_examples_cannot_end_a_real_section(self):
        text = good_notes().replace("```sh\n", "```sh\n## Print the hash for the downloaded wheel\n", 1)
        self.assertEqual(check.problems(text, (0, 5, 0)), [])

    def test_short_or_different_fences_cannot_expose_example_headings(self):
        for inner in ("~~~", "```"):
            with self.subTest(inner=inner):
                example = f"````markdown\n{inner}\n{good_notes()}\n````\n"
                self.assertIsNone(check.section(example))

    def test_another_versions_commands_do_not_satisfy_this_version(self):
        self.assertTrue(check.problems(good_notes("0.5.0"), (0, 5, 1)))

    def test_history_is_not_checked_and_the_next_version_is(self):
        for version in ((0, 1, 0), (0, 4, 0)):
            self.assertEqual(check.problems("", version), [])
        for version in ((0, 4, 1), (0, 5, 0), (1, 0, 0)):
            self.assertTrue(check.problems("", version), version)

    def test_file_names(self):
        self.assertEqual(check.version_of("docs/releases/v0.10.2.md"), (0, 10, 2))
        for name in ("README.md", "v1.2.md", "v1.2.3.txt", "1.2.3.md"):
            self.assertIsNone(check.version_of(name), name)

    def test_the_command_line_exits_0_1_and_2(self):
        with tempfile.TemporaryDirectory() as d:
            good, bad, other = Path(d) / "v0.5.0.md", Path(d) / "v0.6.0.md", Path(d) / "notes.md"
            good.write_text(good_notes(), encoding="utf-8")
            bad.write_text("# Egrit-Preflight v0.6.0\n", encoding="utf-8")
            other.write_text("", encoding="utf-8")
            for path, code, said in ((good, 0, ""), (bad, 1, "Verify the wheel"), (other, 2, "not named vX.Y.Z.md")):
                done = subprocess.run([sys.executable, "-I", str(SCRIPT), str(path)], capture_output=True, text=True)
                self.assertEqual(done.returncode, code, done.stderr)
                self.assertIn(said, done.stderr)
                self.assertEqual(done.stdout, "")


class CommittedDocuments(unittest.TestCase):
    def test_every_release_after_0_4_0_carries_the_section(self):
        # Passes with nothing to check until the first such notes exist; v0.1.0 to v0.4.0 are history.
        for notes in sorted(RELEASES.glob("v*.md")):
            version = check.version_of(notes)
            self.assertIsNotNone(version, f"{notes.name} is not named vX.Y.Z.md")
            with self.subTest(notes.name):
                self.assertEqual(check.problems(notes.read_text(encoding="utf-8"), version), [])
                if version > check.LAST_WITHOUT_BLOCK:
                    self.assertIn(HARDWARE, check.section(notes.read_text(encoding="utf-8")))

    def test_the_workflow_runs_the_check_on_the_tagged_notes(self):
        workflow = (ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8")
        self.assertIn('python scripts/check_release_notes.py "docs/releases/$GITHUB_REF_NAME.md"', workflow)
        build = workflow[workflow.index("  build:"):workflow.index("  publish:")]
        self.assertIn("check_release_notes.py", build, "the check must run before anything is published")

    def test_the_readme_install_section_has_both_routes(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("](https://github.com/Egrit-AI/egrit-preflight/blob/main/docs/install.md)", readme)
        install = (ROOT / "docs" / "install.md").read_text(encoding="utf-8")
        self.assertIn("### Verify the wheel", install)
        block = install[install.index("### Verify the wheel"):]
        for needle in (
            "pip download --index-url https://pypi.org/simple",
            '"egrit-preflight==${VERSION}"', 'sha256sum "$WHEEL"', 'shasum -a 256 "$WHEEL"',
            "- Wheel SHA-256:", 'python3 -m zipfile -e "$WHEEL" "$UNPACKED"',
            'PYTHONPATH="$UNPACKED"', "python3 -m egrit_preflight --version", "no dependencies", HARDWARE,
            'python3 -m venv "$VENV"', '. "$VENV/bin/activate"', '"./${WHEEL}[verify]"',
        ):
            self.assertIn(needle, block)
        self.assertNotRegex(block, r"egrit_preflight-\d+\.\d+\.\d+-py3-none-any\.whl")

    def test_readme_examples_use_the_same_selected_version(self):
        readme = (ROOT / "docs" / "install.md").read_text(encoding="utf-8")
        verify = readme[readme.index("\n### Verify the wheel\n"):readme.index("To install from the current source:")]
        blocks = re.findall(r"```sh\n(.*?)```", verify, re.DOTALL)
        version = "99.8.7"
        wheel = f"egrit_preflight-{version}-py3-none-any.whl"
        unpacked = f"egrit-preflight-{version}"
        commands = "".join(blocks).replace("VERSION='X.Y.Z'", f"VERSION='{version}'", 1)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name in ("python3", "sha256sum", "egrit-preflight"):
                stub = root / name
                stub.write_text(
                    "#!/bin/sh\n"
                    'printf "%s|%s" "${0##*/}" "${PYTHONPATH-}"\n'
                    'for arg do printf "|%s" "$arg"; done\n'
                    'printf "\\n"\n'
                    'if [ "${1-}" = "-m" ] && [ "${2-}" = "venv" ]; then\n'
                    '  /bin/mkdir -p "$3/bin"\n'
                    '  : > "$3/bin/activate"\n'
                    'fi\n',
                    encoding="utf-8",
                )
                stub.chmod(0o700)
            done = subprocess.run(
                ("/bin/sh", "-eu", "-c", commands), cwd=root, env={"PATH": str(root)},
                capture_output=True, text=True,
            )
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout.splitlines(), [
            f"python3||-m|pip|download|--index-url|https://pypi.org/simple|--only-binary=:all:|--no-deps|egrit-preflight=={version}",
            f"sha256sum||{wheel}",
            f"python3||-m|venv|.preflight-venv-{version}",
            f"python3||-m|pip|install|--no-index|--no-deps|./{wheel}",
            "egrit-preflight||--version",
            f"python3||-m|zipfile|-e|{wheel}|{unpacked}",
            f"python3|{unpacked}|-m|egrit_preflight|--version",
        ])

    def test_readme_refuses_existing_install_and_unpack_destinations(self):
        readme = (ROOT / "docs" / "install.md").read_text(encoding="utf-8")
        verify = readme[readme.index("\n### Verify the wheel\n"):readme.index("To install from the current source:")]
        blocks = re.findall(r"```sh\n(.*?)```", verify, re.DOTALL)
        setup, = (block for block in blocks if "VERSION='X.Y.Z'" in block)
        cases = (
            (".preflight-venv-X.Y.Z", 'python3 -m venv "$VENV"'),
            ("egrit-preflight-X.Y.Z", 'python3 -m zipfile -e "$WHEEL" "$UNPACKED"'),
        )
        for name, needle in cases:
            block, = (block for block in blocks if needle in block)
            for kind in ("directory", "dangling symlink"):
                with self.subTest(name=name, kind=kind), tempfile.TemporaryDirectory() as directory:
                    root = Path(directory)
                    occupied = root / name
                    if kind == "directory":
                        occupied.mkdir()
                    else:
                        occupied.symlink_to("missing")
                    stub = root / "python3"
                    stub.write_text("#!/bin/sh\nprintf 'unexpected invocation\\n'\n", encoding="utf-8")
                    stub.chmod(0o700)
                    done = subprocess.run(
                        ("/bin/sh", "-eu", "-c", setup + block), cwd=root, env={"PATH": str(root)},
                        capture_output=True, text=True,
                    )
                    self.assertEqual(done.returncode, 1, done.stderr)
                    self.assertEqual(done.stdout, "")
                    self.assertTrue(occupied.exists() or occupied.is_symlink())

    def test_contributing_gives_the_template(self):
        text = (ROOT / "CONTRIBUTING.md").read_text(encoding="utf-8")
        releasing = text[text.index("## Releasing"):]
        for needle, _ in check.required((0, 0, 0)):
            self.assertIn(needle.replace("0.0.0", "X.Y.Z"), releasing)
        for needle in (check.HEADING, HARDWARE, "scripts/check_release_notes.py"):
            self.assertIn(needle, releasing)


class QuickStartOrder(unittest.TestCase):
    def test_the_first_command_needs_nothing_and_no_fenced_command_has_a_shell_placeholder(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        quick = readme[readme.index("\n## Quickstart\n"):]
        order = [quick.index(text) for text in ("egrit-preflight device --inventory", "egrit-preflight doctor",
                                                "egrit-preflight image --image ", "egrit-preflight smoke --image ")]
        self.assertEqual(order, sorted(order))
        from tests.test_docs_commands import commands
        for doc, line, _ in commands():
            self.assertNotRegex(line, r"<[A-Za-z][^>]*>",
                                f"{doc}: `{line}` has a placeholder the shell reads as a redirect")


if __name__ == "__main__":
    unittest.main()
