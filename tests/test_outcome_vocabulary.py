"""One vocabulary for "cannot tell" (#135): every command, run where nothing can run, must not overstate.

Two planted environments, both with a runner in which no program exists: a machine that is not a Jetson, and a
Jetson seen from inside a container with no capabilities. Scripted, so not hardware verification.
"""

import contextlib
import functools
import io
import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from egrit_preflight import cli, contract, doctor
from egrit_preflight import host as hostmod
from egrit_preflight import observe as observemod
from egrit_preflight import outcomes as o
from egrit_preflight.runner import CmdResult

REPO = Path(__file__).resolve().parents[1]
KIT = REPO / "examples" / "kit"
VALID_REPORT = REPO / "tests" / "fixtures" / "reports" / "valid" / "doctor-only.json"
CONTRACT_DOC = (REPO / "docs" / "report-contract.md").read_text(encoding="utf-8")
PIN = "registry.example/app:1@sha256:" + "3" * 64
RELEASE = "# R36 (release), REVISION: 4.7, GCID: 1, BOARD: generic, EABI: aarch64\n"
WORDS = {o.PASS, o.FAIL, o.UNKNOWN, o.REQUIRES_HARDWARE, o.NOT_AVAILABLE_HERE}

# Advice to run something as an administrator. "--check-sudo" and "sudo -n true" name a check, not advice.
SUDO_ADVICE = re.compile(r"(?<![-\w])sudo\s+(?!-n true)[a-z]|as an administrator|add your user to", re.I)
PHYSICAL = re.compile(r"physical (Jetson|device)", re.I)
# A sentence shaped like a result of a step: nothing ran here, so none of these may appear.
RESULT_SHAPED = re.compile(r"probe failed|initialised and reported|daemon [0-9.]+ reachable|test passed|"
                           r"exited with status|did not meet the expectation|Timed out after|Probe timed out")


def nothing_runs(argv, timeout=30.0):
    return CmdResult(list(argv), 127, "", f"{argv[0]}: command not found", not_found=True)


nothing_runs.stream = lambda argv, consume, timeout=600.0: (nothing_runs(argv), None)


def commands(scratch):
    """Every subcommand at least once: name -> list of argv. `live` ones look at this machine."""
    record, engine_file = scratch / "build-record.json", scratch / "model.engine"
    engine_file.write_bytes(b"not an engine: only hashed")
    config = scratch / "config.json"
    config.write_bytes(b"{}")
    manifest = scratch / "image.manifest"
    manifest.write_bytes(b"busybox cortexa57 1.36.1-r0\n")
    return {
        "update": [["update", "--from", str(manifest), "--to", str(manifest)]],
        "receipt": [["receipt", str(REPO / "examples" / "receipt" / "receipt.json")]],
        "pipeline": [["pipeline", "--workload", str(engine_file), "--config", str(config)]],
        "doctor": [["doctor"], ["doctor", "--json"]],
        "device": [["device"], ["device", "--inventory"], ["device", "--container-readiness"],
                   ["device", "--container-readiness", "--json"], ["device", "--observe"],
                   ["device", "--observe", "--json"]],
        "image": [["image", "--image", PIN], ["image", "--image", PIN, "--json"]],
        "smoke": [["smoke", "--image", PIN, "--yes"], ["smoke", "--image", PIN, "--yes", "--pull"],
                  ["smoke", "--image", PIN, "--yes", "--json"]],
        "gpu-probe": [["gpu-probe", "--image", PIN, "--yes"], ["gpu-probe", "--image", PIN, "--yes", "--json"]],
        "report": [["report", "--image", PIN], ["report", "--image", PIN, "--json"],
                   ["report", "--image", PIN, "--smoke", "--yes", "--json"]],
        "capture": [["capture", "-d", str(scratch / "bundle"), "--image", PIN]],
        "engine": [["engine", "--record", str(engine_file), "-o", str(record)],
                   ["engine", "--engine", str(engine_file), "--build-record", str(record),
                    "--target", str(REPO / "examples" / "target-orin-nano-jetpack-6.2.json")]],
        "target": [["target", "--list"], ["target", "--nearest", "--l4t", "36.4.7"], ["target", "--jetpack", "6.2"]],
        "pack": [["pack", str(KIT / "sample-pack.json")]],
        "verify": [["verify", "pack", str(KIT / "sample-pack.json"), "--trust-roots",
                    str(KIT / "test-trust-roots.json")]],
        "validate": [["validate", str(VALID_REPORT)], ["validate", str(VALID_REPORT), "--json"]],
        "assess": [["assess", "--target", "kp-labs-serval-nano", "--workload", str(KIT / "workload.json")]],
    }


LIVE = ("doctor", "device", "image", "smoke", "gpu-probe", "report", "capture")


@contextlib.contextmanager
def environment(jetson):
    """Nothing can run. With `jetson`, a Jetson release file is readable from inside a container with no
    capabilities; without it, no Jetson is present at all."""
    with tempfile.TemporaryDirectory() as planted, tempfile.TemporaryDirectory() as scratch:
        root = Path(planted)
        if jetson:
            for name, text in {"etc/nv_tegra_release": RELEASE, ".dockerenv": "",
                               "proc/device-tree/model": "NVIDIA Jetson Orin Nano Developer Kit\0",
                               "proc/self/status": "CapEff:\t0000000000000000\nNoNewPrivs:\t1\n"}.items():
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_text(text)
        machine = "aarch64" if jetson else "x86_64"
        patches = [
            mock.patch.object(cli, "run_doctor", functools.partial(
                doctor.run_doctor, system="Linux", machine=machine, binfmt_path=Path("/nonexistent"), root=root,
                env_hooks={"path_env": "/nonexistent", "opener": lambda p: None})),
            mock.patch.object(cli, "observe_device", functools.partial(
                observemod.observe_device, root=root, machine=lambda: machine)),
            mock.patch.object(hostmod, "JETSON_RELEASE", root / "etc/nv_tegra_release"),
            mock.patch.object(hostmod, "no_daemon_socket", lambda environ=None: True),
        ]
        with contextlib.ExitStack() as stack:
            for patch in patches:
                stack.enter_context(patch)
            yield root, Path(scratch)


def run(argv, root):
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(argv, out=out, err=err, runner=nothing_runs, root=str(root), home=str(root))
    return code, out.getvalue(), err.getvalue()


def checks_in(text):
    """Every check-shaped record in a JSON output, wherever it sits."""
    try:
        doc = json.loads(text)
    except ValueError:
        return []
    found = []

    def walk(node):
        if isinstance(node, dict):
            if "outcome" in node and ("id" in node or "reason" in node):
                found.append(node)
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)
    walk(doc)
    return found


def documented_table():
    """The command table in docs/report-contract.md: command -> the outcome words its row names."""
    section = CONTRACT_DOC.split("### Which command can say what", 1)[1].split("\n## ", 1)[0]
    table = {}
    for line in section.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) >= 2 and cells[0].startswith("`") and not set(cells[0]) <= set("-: "):
            table[cells[0].strip("`").split()[0]] = set(re.findall(r"`([A-Z_]+)`", cells[1]))
    return table


class NothingCanRun(unittest.TestCase):
    def outputs(self, jetson, only=None):
        with environment(jetson) as (root, scratch):
            for name, argvs in commands(scratch).items():
                if only and name not in only:
                    continue
                for argv in argvs:
                    code, out, err = run(argv, root)
                    yield name, argv, code, out, err

    def test_every_subcommand_is_run_by_this_test(self):
        parser = cli.build_parser()
        names = set(next(a for a in parser._actions if a.dest == "command").choices)
        with tempfile.TemporaryDirectory() as scratch:
            self.assertEqual(names, set(commands(Path(scratch))),
                             "a new command must be added to this test and to the table in report-contract.md")

    def test_no_command_crashes_or_fails_for_an_environment_limit(self):
        for jetson in (False, True):
            for name, argv, code, out, err in self.outputs(jetson, LIVE):
                with self.subTest(jetson=jetson, argv=argv):
                    self.assertNotEqual(code, 4, err)
                    self.assertNotIn("[FAIL]", out)
                    self.assertNotRegex(out, r"^FAIL:")
                    for check in checks_in(out):
                        self.assertNotEqual(check["outcome"], o.FAIL, check)

    def test_exit_status_never_reads_as_a_failed_check(self):
        """A limit of the environment is not exit 1. gpu-probe is the stated exception: only PASS is exit 0."""
        for jetson in (False, True):
            for name, argv, code, out, err in self.outputs(jetson, LIVE):
                with self.subTest(jetson=jetson, argv=argv):
                    if name == "gpu-probe":
                        self.assertEqual(code, 1)
                    elif "--observe" in argv:
                        self.assertEqual(code, 3)
                    else:
                        self.assertEqual(code, 0, out + err)
        with environment(False) as (root, _):
            self.assertEqual(run(["doctor", "--strict"], root)[0], 3)

    def test_no_result_shaped_sentence_for_a_step_that_did_not_run(self):
        for jetson in (False, True):
            for name, argv, code, out, err in self.outputs(jetson, LIVE):
                with self.subTest(jetson=jetson, argv=argv):
                    self.assertNotRegex(out + err, RESULT_SHAPED)
                    for line in out.splitlines():
                        if "[PASS]" in line:
                            # No external program ran. A reference can establish its own shape, and report can retain
                            # the two board files doctor already read (#213).
                            self.assertRegex(line,
                                             r"\[PASS\] (reference\.(valid|pinned)|board\.(module|jetson_linux)):",
                                             line)
                    for check in checks_in(out):
                        if check.get("outcome") == o.PASS:
                            self.assertIn(check.get("id"),
                                          ("reference.valid", "reference.pinned", "board.module",
                                           "board.jetson_linux"), check)
                        elif "evidence" in check:
                            self.assertEqual(check["evidence"], o.NONE, check)

    def test_what_could_not_run_says_so_and_says_what_would_change_it(self):
        for jetson in (False, True):
            seen = set()
            for name, argv, code, out, err in self.outputs(jetson, LIVE):
                for check in checks_in(out):
                    if check.get("availability"):
                        seen.add(name)
                        self.assertEqual(check["availability"], o.NOT_AVAILABLE_HERE)
                        self.assertIn(check["outcome"], o.AVAILABILITY_OUTCOMES, check)
                        self.assertTrue(check.get("available_when"), check)
                    else:
                        self.assertNotIn("available_when", check)
                if "--json" not in argv and "[NOT_AVAILABLE_HERE]" in out:
                    self.assertIn("available when: ", out)
            self.assertLessEqual({"doctor", "device", "image", "smoke", "gpu-probe", "report"}, seen)

    def test_docker_checks_are_not_available_here_rather_than_unknown(self):
        with environment(False) as (root, _):
            doc = json.loads(run(["doctor", "--json"], root)[1])
            self.assertEqual(contract.check_report(doc), [])
            for cid in ("docker.cli", "docker.daemon", "docker.buildx", "arm64.execution"):
                check = next(c for c in doc["checks"] if c["id"] == cid)
                self.assertEqual((check["outcome"], check.get("availability")), (o.UNKNOWN, o.NOT_AVAILABLE_HERE))
            text = run(["doctor"], root)[1]
            self.assertIn("[NOT_AVAILABLE_HERE] docker.cli:", text)
            self.assertIn("Overall: UNKNOWN", text)

    def test_no_sudo_advice_where_there_are_no_privileges(self):
        for name, argv, code, out, err in self.outputs(True):
            with self.subTest(argv=argv):
                self.assertNotRegex(out + err, SUDO_ADVICE)

    def test_never_use_a_physical_jetson_where_a_release_file_is_readable(self):
        for name, argv, code, out, err in self.outputs(True):
            with self.subTest(argv=argv):
                self.assertNotRegex(out + err, PHYSICAL)
        # Off a Jetson the words are still used: REQUIRES_HARDWARE means no Jetson is present at all.
        with environment(False) as (root, _):
            self.assertRegex(run(["doctor"], root)[1], PHYSICAL)

    def test_on_a_jetson_the_gpu_check_is_not_available_here(self):
        with environment(True) as (root, _):
            doc = json.loads(run(["report", "--image", PIN, "--json"], root)[1])
            self.assertEqual(contract.check_report(doc), [])
            for check in (c for c in doc["checks"] if c["id"] == "jetson.gpu"):
                # Rule 2 of report version 1 stands: the outcome value does not change.
                self.assertEqual(check["outcome"], o.REQUIRES_HARDWARE)
                self.assertEqual(check["availability"], o.NOT_AVAILABLE_HERE)
            self.assertIn("[NOT_AVAILABLE_HERE] jetson.gpu:", run(["doctor"], root)[1])
        with environment(False) as (root, _):
            doc = json.loads(run(["doctor", "--json"], root)[1])
            self.assertNotIn("availability", next(c for c in doc["checks"] if c["id"] == "jetson.gpu"))
            self.assertIn("[REQUIRES_HARDWARE] jetson.gpu:", run(["doctor"], root)[1])

    def test_a_refusal_says_which_word_each_missing_fact_is(self):
        with environment(True) as (root, _):
            code, out, _ = run(["device", "--observe", "--json"], root)
            self.assertEqual(code, 3)
            doc = json.loads(out)
            self.assertEqual([m["reason"] for m in doc["missing"]], doc["reasons"])
            marker = next(m for m in doc["missing"] if "container marker" in m["reason"])
            self.assertEqual(marker["availability"], o.NOT_AVAILABLE_HERE)
            self.assertTrue(marker["available_when"])
            self.assertTrue(all(m["outcome"] in (o.UNKNOWN, o.REQUIRES_HARDWARE) for m in doc["missing"]))
            self.assertRegex(run(["device", "--observe"], root)[1], r"- \[NOT_AVAILABLE_HERE\] a container marker")
        with environment(False) as (root, _):
            doc = json.loads(run(["device", "--observe", "--json"], root)[1])
            arch = next(m for m in doc["missing"] if "architecture" in m["reason"])
            self.assertEqual(arch["outcome"], o.REQUIRES_HARDWARE)


class TheDocumentedVocabulary(unittest.TestCase):
    def test_the_contract_defines_each_word_with_an_exit_status(self):
        section = CONTRACT_DOC.split("## The outcome vocabulary", 1)[1].split("### Which command can say what", 1)[0]
        for word in sorted(WORDS):
            self.assertRegex(section, r"\| `" + word + r"` \|", f"{word} has no row")
        self.assertIn("exit", section.lower())
        self.assertIn("refusal", section.lower())

    def test_the_table_lists_every_command_and_only_known_words(self):
        table = documented_table()
        parser = cli.build_parser()
        names = set(next(a for a in parser._actions if a.dest == "command").choices)
        self.assertEqual(set(table), names)
        for name, words in table.items():
            self.assertLessEqual(words, WORDS, name)

    def test_validate_reports_a_verdict_not_a_runtime_outcome(self):
        with contextlib.ExitStack() as guard:
            for boundary in ("socket.socket", "socket.getaddrinfo", "subprocess.Popen"):
                guard.enter_context(mock.patch(boundary, side_effect=AssertionError(boundary)))
            code, out, err = run(["validate", str(VALID_REPORT), "--json"], REPO)
            self.assertEqual((code, err), (0, ""))
            self.assertEqual(json.loads(out), {"valid": True, "kind": "report", "version": "1", "code": None})
            self.assertEqual(checks_in(out), [])

    def test_no_command_says_a_word_its_row_does_not_name(self):
        table = documented_table()
        marker = re.compile(r"\[(" + "|".join(sorted(WORDS)) + r")\]")
        for jetson in (False, True):
            with environment(jetson) as (root, scratch):
                for name, argvs in commands(scratch).items():
                    for argv in argvs:
                        _, out, err = run(argv, root)
                        # Only the vocabulary's own words count: assess has lower-case words of its own format.
                        said = set(marker.findall(out + err)) | ({o.label(c) for c in checks_in(out)} & WORDS)
                        self.assertLessEqual(said, table[name], f"{argv} said {sorted(said - table[name])}")


if __name__ == "__main__":
    unittest.main()
