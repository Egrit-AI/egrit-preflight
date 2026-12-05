"""doctor in every environment (#120), from planted roots and a scripted runner. Not hardware verification."""

import functools
import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from egrit_preflight import cli, doctor
from egrit_preflight.doctor import run_doctor
from egrit_preflight.runner import CmdResult
from tests.fakes import FakeRunner, INFO_ARM, bad, docker_ok

NO_DOCKER = [(("docker",), CmdResult(["docker"], 127, "", "not found", not_found=True))]
DENIED = [(("docker", "info"), bad("permission denied while trying to connect to the Docker daemon socket at "
                                   "unix:///var/run/docker.sock"))] + docker_ok()
RELEASE = "# R36 (release), REVISION: 4.7, GCID: 1, BOARD: generic, EABI: aarch64\n"


def character_devices(path):
    meta = path.stat()
    return SimpleNamespace(st_mode=0o020644) if path.parent.name == "dev" else meta


class Root:
    def __init__(self, files=(), executables=()):
        self.files, self.executables = dict(files), executables

    def __enter__(self):
        self.directory = tempfile.TemporaryDirectory()
        root = Path(self.directory.name)
        for name, data in self.files.items():
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text(data)
        for name in self.executables:
            (root / "usr/bin").mkdir(parents=True, exist_ok=True)
            (root / "usr/bin" / name).write_text("#!/bin/sh\n")
            (root / "usr/bin" / name).chmod(0o755)
        return root

    def __exit__(self, *exc):
        self.directory.cleanup()


def doctor_in(root, rules, machine="aarch64"):
    return run_doctor(FakeRunner(rules), "Linux", machine, Path("/nonexistent"), root=root,
                      env_hooks={"path_env": "/usr/bin", "stat_path": character_devices, "opener": lambda p: None})


def by_id(result, cid):
    return next(c for c in result["checks"] if c["id"] == cid)


def advice(result):
    return " ".join(c.get("remediation") or "" for c in result["checks"])


def human(root, rules, machine="aarch64"):
    wrapped = functools.partial(doctor_in, root, rules, machine)
    out = io.StringIO()
    with patch.object(cli, "run_doctor", lambda **kw: wrapped()):
        code = cli.main(["doctor"], out=out)
    return code, out.getvalue()


CONTAINER = {".dockerenv": "", "proc/self/status": "Name:\tpython3\nCapEff:\t0000000000000000\nNoNewPrivs:\t0\n",
             "etc/nv_tegra_release": RELEASE, "proc/device-tree/model": "NVIDIA Jetson Orin Nano Developer Kit\0",
             "dev/nvhost-ctrl-gpu": "", "dev/nvmap": ""}


class DoctorEnvironmentTests(unittest.TestCase):
    def test_container_without_docker_or_capabilities(self):
        with Root(CONTAINER, executables=("sudo",)) as root:
            r = doctor_in(root, NO_DOCKER)
            code, text = human(root, NO_DOCKER)
        self.assertEqual(by_id(r, "docker.cli")["outcome"], "UNKNOWN")
        self.assertNotIn("FAIL", {c["outcome"] for c in r["checks"]})
        self.assertNotIn("sudo", advice(r))
        self.assertEqual(r["arm64_execution_mode"], "linux-arm64-native")
        self.assertEqual(code, 0)
        self.assertTrue(text.startswith("Environment (read from this process):\n"))
        self.assertIn("Jetson Linux: 36.4.7", text)
        self.assertIn("Container: yes", text)
        self.assertIn("You can use here: device, target, pack, verify, engine", text)
        self.assertIn("smoke (no reachable Docker daemon)", text)
        self.assertNotIn("physical Jetson", text)
        self.assertNotIn("sudo", text)

    def test_working_docker(self):
        with Root({"etc/nv_tegra_release": RELEASE, "dev/nvhost-ctrl-gpu": ""}, executables=("docker",)) as root:
            r = doctor_in(root, docker_ok(INFO_ARM))
        self.assertEqual(by_id(r, "docker.daemon")["outcome"], "PASS")
        self.assertEqual(by_id(r, "arm64.execution")["outcome"], "PASS")
        self.assertIn("gpu-probe", r["usable_here"]["available"])
        self.assertIn("smoke", r["usable_here"]["available"])

    def test_permission_denied_is_fail_with_advice_that_fits(self):
        with Root(CONTAINER, executables=("docker", "sudo")) as root:
            r = doctor_in(root, DENIED)
        c = by_id(r, "docker.daemon")
        self.assertEqual(c["outcome"], "FAIL")
        self.assertIn("permission denied", c["summary"])
        self.assertNotIn("sudo", advice(r))
        with Root({"proc/self/status": "NoNewPrivs:\t0\n"}, executables=("docker", "sudo")) as root:
            host = doctor_in(root, DENIED, machine="x86_64")
        self.assertIn("docker' group", by_id(host, "docker.daemon")["remediation"])

    def test_no_new_privs_means_no_sudo_advice(self):
        with Root({"proc/self/status": "NoNewPrivs:\t1\n"}, executables=("sudo",)) as root:
            r = doctor_in(root, NO_DOCKER, machine="x86_64")
        self.assertNotIn("sudo", advice(r))

    def test_runc_only_with_user_namespaces_allowed(self):
        files = {"proc/sys/user/max_user_namespaces": "15000\n", "proc/sys/kernel/unprivileged_userns_clone": "1\n"}
        with Root(files, executables=("runc",)) as root:
            r = doctor_in(root, NO_DOCKER)
            _, text = human(root, NO_DOCKER)
        self.assertEqual(r["environment"]["runtimes_on_path"], ["runc"])
        self.assertEqual(r["environment"]["user_namespaces"], "allowed")
        self.assertIn("Container runtimes on PATH: runc", text)
        self.assertIn("Unprivileged user namespaces: allowed", text)
        with Root({"proc/sys/user/max_user_namespaces": "15000\n",
                   "proc/sys/kernel/unprivileged_userns_clone": "0\n"}) as root:
            self.assertEqual(doctor_in(root, NO_DOCKER)["environment"]["user_namespaces"], "not allowed")

    def test_non_jetson_arm64_host(self):
        with Root() as root:
            r = doctor_in(root, NO_DOCKER)
        self.assertEqual(r["arm64_execution_mode"], "linux-arm64-native")
        self.assertIsNone(r["environment"]["jetson_linux"])
        self.assertIn("cannot be tested here", by_id(r, "jetson.gpu")["summary"])

    def test_on_a_jetson_never_says_use_a_physical_jetson(self):
        for rules in (NO_DOCKER, docker_ok(INFO_ARM), DENIED):
            with Root(CONTAINER) as root:
                r = doctor_in(root, rules)
                _, text = human(root, rules)
            gpu = by_id(r, "jetson.gpu")
            self.assertEqual(gpu["outcome"], "REQUIRES_HARDWARE")
            self.assertNotIn("physical Jetson", json.dumps(r["checks"]) + text)
            self.assertIn("gpu-probe", gpu["detail"])


if __name__ == "__main__":
    unittest.main()
