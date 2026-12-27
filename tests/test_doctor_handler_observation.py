"""Doctor distinguishes unreadable handler evidence from known absence."""

import errno
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from egrit_preflight import doctor, host
from egrit_preflight.runner import CmdResult


SYNTHETIC = Path("/synthetic/qemu-aarch64")
ENVIRONMENT = {"sudo_may_work": False, "jetson_linux": None,
               "gpu_device_nodes_openable": [], "docker_socket_present": False}
DAEMON = {"ServerVersion": "27.0.1", "Architecture": "x86_64",
          "OSType": "linux", "OperatingSystem": "Synthetic"}


def inspect_path(path):
    def runner(argv, _timeout):
        if argv[:2] == ["docker", "--version"]:
            return CmdResult(argv, 0, "Docker version 27.0.1")
        if argv[:2] == ["docker", "info"]:
            return CmdResult(argv, 0, json.dumps(DAEMON))
        raise AssertionError("unexpected command")

    with patch.object(doctor, "environment", return_value=ENVIRONMENT):
        output = doctor.run_doctor(runner, "Linux", "x86_64", path, local_only=True)
    check = next(row for row in output["checks"] if row["id"] == "arm64.execution")
    return output["binfmt_qemu_aarch64"], check


def inspect(value):
    def read(path, *, limit):
        if path != SYNTHETIC or limit != host.MAX_BINFMT_BYTES:
            raise AssertionError("unexpected file or unbounded read")
        if isinstance(value, Exception):
            raise value
        return value.encode("utf-8")

    with patch.object(host.safe, "read_small_file", side_effect=read):
        return inspect_path(SYNTHETIC)


class HandlerObservation(unittest.TestCase):
    def test_unreadable_and_unrecognised_status_stays_unknown(self):
        for value in (PermissionError("synthetic private"), OSError(errno.EIO, "bad read"),
                      UnicodeDecodeError("utf8", b"\xff", 0, 1, "invalid"),
                      "", "unknown\n", "disabled instead\n"):
            with self.subTest(value=value):
                state, result = inspect(value)
                self.assertIsNone(state)
                self.assertEqual(result["outcome"], "UNKNOWN")
                self.assertNotIn("remediation", result)
                self.assertNotIn("synthetic private", str(result))

    def test_malformed_or_cut_off_kernel_receipts_are_unknown(self):
        cases = (
            b"enabled\vdisabled\n",
            b"enabled\rinterpreter /synthetic\n",
            b"enabled\ninterpreter /synthetic\x00\n",
            b"enabled\nenabled\n",
            b"enabled\ndisabled\n",
            b"disabled\nenabled\n",
            b"enabled",
            b"enabled\n" + b"x" * 16384 + b"\n",
        )
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "qemu-aarch64"
            for receipt in cases:
                with self.subTest(receipt=receipt[:60]):
                    path.write_bytes(receipt)
                    self.assertIsNone(host.binfmt_status(path))
                    state, result = inspect_path(path)
                    self.assertIsNone(state)
                    self.assertEqual(result["outcome"], "UNKNOWN")
                    self.assertNotIn("remediation", result)

    def test_explicit_states_and_missing_file_keep_existing_meaning(self):
        for supplied, state, outcome in (
                ("enabled\ninterpreter /synthetic\n", "enabled", "PASS"),
                ("disabled\ninterpreter /synthetic\n", "disabled", "FAIL"),
                (FileNotFoundError(), "absent", "FAIL"), (NotADirectoryError(), "absent", "FAIL")):
            with self.subTest(state=state, outcome=outcome):
                observed, check = inspect(supplied)
                self.assertEqual((observed, check["outcome"]), (state, outcome))
