"""doctor in every environment (#120), from planted roots and a scripted runner. Not hardware verification."""

import functools
import io
import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from egrit_preflight import cli, context, doctor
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

    def test_process_status_links_stay_inside_inspected_root(self):
        def forbidden(*args, **kwargs):
            raise AssertionError("fixture attempted a real observation")
        for kind in ("contained_leaf", "contained_parent", "escape_leaf", "escape_relative", "escape_parent", "escape_missing",
                     "ordinary_missing"):
            for nnp in (0, 1):
                for marked in (False, True):
                    with self.subTest(kind=kind, nnp=nnp, marked=marked), tempfile.TemporaryDirectory() as directory:
                        base = Path(directory)
                        root = base / "inside"
                        root.mkdir()
                        (root / "proc").mkdir()
                        status = f"CapEff:\t0000000000201000\nNoNewPrivs:\t{nnp}\n"
                        planted = [root / "usr/bin/sudo", root / "usr/bin/docker"]
                        for exe in planted:
                            exe.parent.mkdir(parents=True, exist_ok=True)
                            exe.write_text("# synthetic executable")
                            exe.chmod(0o755)
                        if marked:
                            (root / ".dockerenv").touch()
                        target = root / "status-receipt" if kind.startswith("contained") else base / "status-receipt"
                        if kind.endswith("parent"):
                            target.mkdir()
                            (target / "status").write_text(status)
                            (root / "proc/self").symlink_to(target)
                        elif kind != "ordinary_missing":
                            if kind != "escape_missing":
                                target.write_text(status)
                            (root / "proc/self").mkdir()
                            (root / "proc/self/status").symlink_to("../../../status-receipt" if kind == "escape_relative" else target)
                        facts = context.collect_context(
                            FakeRunner([]), root=root, path_env="/usr/bin", find_spec=lambda _: None,
                            opener=forbidden, connect=forbidden, statvfs=lambda _: SimpleNamespace(f_frsize=4096, f_blocks=1),
                            getrlimit=None, list_fds=forbidden, own_pid=12345,
                            now=lambda: datetime(2026, 12, 4))
                        contained = kind.startswith("contained")
                        self.assertEqual(facts["capabilities"]["value"],
                                         ["CAP_NET_ADMIN", "CAP_SYS_ADMIN"] if contained else None)
                        self.assertEqual(facts["capabilities"]["status"], "observed" if contained else "unknown")
                        env = doctor.environment(root=root, path_env="/usr/bin", opener=forbidden)
                        expected_sudo = not marked and ((contained and not nnp) or kind == "ordinary_missing")
                        self.assertEqual(env["sudo_may_work"], expected_sudo)
                        result = doctor_in(root, DENIED, machine="x86_64")
                        self.assertEqual(result["environment"]["sudo_may_work"], expected_sudo)
                        if not expected_sudo:
                            self.assertNotIn("sudo", advice(result))

    def test_live_root_process_status_uses_existing_bounded_reader(self):
        with patch.object(context.safe, "read_small_file", return_value=b"fixture") as read, \
                patch.object(context.safe, "read_inside", side_effect=AssertionError("unexpected alternate reader")):
            self.assertEqual(context.read_process_status(Path("/")), b"fixture")
        read.assert_called_once_with(Path("/proc/self/status"), limit=65536)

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

    def test_malformed_namespace_sysctl_receipts_do_not_establish_allowance(self):
        limit_path = "proc/sys/user/max_user_namespaces"
        clone_path = "proc/sys/kernel/unprivileged_userns_clone"
        for bad in ("-1", "+15000", "15_000", "１５０００", " 15000 ", "15000\n1\n",
                    "0\v", "01", str(2**64), "9" * 100):
            with self.subTest(limit=bad), Root({limit_path: bad, clone_path: "1\n"}) as root:
                self.assertIsNone(doctor_in(root, NO_DOCKER)["environment"]["user_namespaces"])
        for bad in ("", "2", "-1", "yes", "０", "1\n0\n", " 1 ", "01", "1\v"):
            with self.subTest(clone=bad), Root({limit_path: "15000\n", clone_path: bad}) as root:
                self.assertIsNone(doctor_in(root, NO_DOCKER)["environment"]["user_namespaces"])

    def test_namespace_sysctls_distinguish_missing_optional_flag_from_unreadable(self):
        limit_path = "proc/sys/user/max_user_namespaces"
        clone_path = "proc/sys/kernel/unprivileged_userns_clone"
        for limit, clone, expected in (("15000", None, "allowed"), ("15000\r\n", "1\r\n", "allowed"),
                                       ("15000\n", "0\n", "not allowed"), ("0\n", None, "not allowed"),
                                       ("0\n", "bad", "not allowed"), (None, "1\n", None)):
            files = {path: val for path, val in ((limit_path, limit), (clone_path, clone)) if val is not None}
            with self.subTest(limit=limit, clone=clone), Root(files) as root:
                self.assertEqual(doctor_in(root, NO_DOCKER)["environment"]["user_namespaces"], expected)
        with Root({limit_path: "15000\n", clone_path: "1\n"}) as root:
            read = doctor.safe.read_small_file
            def unreadable(path, *args, **kwargs):
                if Path(path) == root / clone_path:
                    raise PermissionError("fixture")
                return read(path, *args, **kwargs)
            with patch.object(doctor.safe, "read_small_file", side_effect=unreadable):
                self.assertIsNone(doctor_in(root, NO_DOCKER)["environment"]["user_namespaces"])

    def test_namespace_receipts_do_not_read_escaping_alternate_root_links(self):
        paths = {"limit": "proc/sys/user/max_user_namespaces",
                 "clone": "proc/sys/kernel/unprivileged_userns_clone"}
        for field, raw in (("limit", "15000\n"), ("limit", "0\n"),
                           ("clone", "1\n"), ("clone", "0\n")):
            for kind in ("contained_leaf", "contained_parent", "escape_leaf", "escape_relative",
                         "escape_parent", "escape_dangling", "absent"):
                with self.subTest(field=field, raw=raw, kind=kind), tempfile.TemporaryDirectory() as directory:
                    base = Path(directory)
                    root = base / "inside"
                    root.mkdir()
                    files = {paths["limit"]: "15000\n", paths["clone"]: "1\n"}
                    files.pop(paths[field])
                    for name, value in files.items():
                        p = root / name
                        p.parent.mkdir(parents=True, exist_ok=True)
                        p.write_text(value)
                    receipt = root / paths[field]
                    contained = kind.startswith("contained")
                    target = (root if contained else base) / "receipt"
                    if kind.endswith("parent"):
                        target.mkdir()
                        (target / receipt.name).write_text(raw)
                        receipt.parent.parent.mkdir(parents=True, exist_ok=True)
                        receipt.parent.symlink_to(target)
                    elif kind != "absent":
                        receipt.parent.mkdir(parents=True, exist_ok=True)
                        if kind != "escape_dangling":
                            target.write_text(raw)
                        receipt.symlink_to("../../../../receipt" if kind == "escape_relative" else target)
                    expected = ("not allowed" if raw == "0\n" else "allowed") if contained else None
                    if kind == "absent" and field == "clone":
                        expected = "allowed"
                    read = doctor.safe.read_small_file
                    reads = []
                    def trace(path, *args, **kwargs):
                        reads.append(Path(path).resolve())
                        return read(path, *args, **kwargs)
                    with patch.object(doctor.safe, "read_small_file", side_effect=trace):
                        actual = doctor_in(root, NO_DOCKER)["environment"]["user_namespaces"]
                        _, human_text = human(root, NO_DOCKER)
                    self.assertEqual(actual, expected)
                    self.assertIn("Unprivileged user namespaces: " + (expected or "not established"), human_text)
                    if kind.startswith("escape"):
                        self.assertFalse(any(path == target or target in path.parents for path in reads))


    def test_live_root_namespace_sysctl_uses_original_bounded_reader(self):
        path = "/proc/sys/user/max_user_namespaces"
        with patch.object(doctor.safe, "read_small_file", return_value=b"15000\n") as read, \
                patch.object(doctor.safe, "read_inside", side_effect=AssertionError("unexpected alternate reader")):
            self.assertEqual(doctor._namespace_sysctl(Path("/"), path), ("known", 15000))
        read.assert_called_once_with(Path(path), limit=64)

    def test_trusted_zero_namespace_limit_does_not_depend_on_optional_link(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            root = base / "inside"
            limit = root / "proc/sys/user/max_user_namespaces"
            limit.parent.mkdir(parents=True)
            limit.write_text("0\n")
            clone = root / "proc/sys/kernel/unprivileged_userns_clone"
            clone.parent.mkdir()
            clone.symlink_to(base / "absent")
            self.assertEqual(doctor_in(root, NO_DOCKER)["environment"]["user_namespaces"], "not allowed")

    def test_refused_gpu_node_does_not_qualify_gpu_probe(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            root = base / "inside"
            root.mkdir()
            node = root / "dev/nvidia0"
            node.parent.mkdir()
            outside = base / "foreign"
            outside.touch()
            node.symlink_to(outside)
            inspected, opened = [], []
            def metadata(path):
                inspected.append(Path(path).resolve())
                path.stat()
                return SimpleNamespace(st_mode=0o020644)
            env = doctor.environment(root, path_env="/usr/bin", opener=opened.append, stat_path=metadata)
            self.assertEqual(env["gpu_device_nodes_openable"], [])
            self.assertNotIn(outside, inspected)
            self.assertEqual(opened, [])
            self.assertNotIn("gpu-probe", doctor.usable_here(env, True, True)["available"])

    def test_refused_default_socket_is_neither_present_nor_absent(self):
        routes = [(("docker", "info"), bad("Cannot connect to the Docker daemon"))] + docker_ok()
        for kind, presence in (("contained", True), ("absent", False), ("escape_leaf", None),
                               ("escape_parent", None), ("escape_dangling", None)):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as directory:
                base = Path(directory)
                root = base / "inside"
                endpoint = root / "var/run/docker.sock"
                endpoint.parent.mkdir(parents=True)
                target = (root if kind == "contained" else base) / "receipt"
                if kind == "escape_parent":
                    target.mkdir()
                    (target / endpoint.name).touch()
                    endpoint.parent.rmdir()
                    endpoint.parent.symlink_to(target)
                elif kind != "absent":
                    if kind != "escape_dangling":
                        target.touch()
                    endpoint.symlink_to(target)
                with patch.dict(doctor.os.environ, {"DOCKER_HOST": ""}):
                    result = doctor_in(root, routes, machine="x86_64")
                    independent_denial = doctor_in(root, DENIED, machine="x86_64")
                    successful_daemon = doctor_in(root, docker_ok(), machine="x86_64")
                with patch.dict(doctor.os.environ, {"DOCKER_HOST": "unix:///synthetic/configured.sock"}):
                    configured_failure = doctor_in(root, routes, machine="x86_64")
                self.assertEqual(by_id(successful_daemon, "docker.daemon")["outcome"], "PASS")
                self.assertEqual(by_id(configured_failure, "docker.daemon")["outcome"], "FAIL")
                self.assertIs(result["environment"]["docker_socket_present"], presence)
                daemon = by_id(result, "docker.daemon")
                if presence is None:
                    self.assertEqual(daemon["outcome"], "UNKNOWN")
                    self.assertIn("socket presence could not be established", daemon["summary"])
                    self.assertNotIn("remediation", daemon)
                    self.assertNotIn(str(target), json.dumps(result))
                elif presence:
                    self.assertEqual(daemon["outcome"], "FAIL")
                else:
                    self.assertIn("no daemon socket", daemon["summary"])
                self.assertEqual(by_id(independent_denial, "docker.daemon")["outcome"], "FAIL")
                self.assertIn("permission denied", by_id(independent_denial, "docker.daemon")["summary"])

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
