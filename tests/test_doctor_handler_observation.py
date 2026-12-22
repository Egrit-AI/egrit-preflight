"""Doctor distinguishes unreadable handler evidence from known absence."""

import errno
import json
import unittest
from pathlib import Path
from unittest.mock import patch

from egrit_preflight import doctor
from egrit_preflight.runner import CmdResult


SYNTHETIC = Path("/synthetic/qemu-aarch64")
ENVIRONMENT = {"sudo_may_work": False, "jetson_linux": None,
               "gpu_device_nodes_openable": [], "docker_socket_present": False}
DAEMON = {"ServerVersion": "27.0.1", "Architecture": "x86_64",
          "OSType": "linux", "OperatingSystem": "Synthetic"}


def inspect(value):
    def read(path):
        if path != SYNTHETIC:
            raise AssertionError("unexpected file")
        if isinstance(value, Exception):
            raise value
        return value

    def runner(argv, _timeout):
        if argv[:2] == ["docker", "--version"]:
            return CmdResult(argv, 0, "Docker version 27.0.1")
        if argv[:2] == ["docker", "info"]:
            return CmdResult(argv, 0, json.dumps(DAEMON))
        raise AssertionError("unexpected command")

    with patch.object(doctor, "environment", return_value=ENVIRONMENT), \
            patch.object(Path, "read_text", autospec=True, side_effect=read):
        output = doctor.run_doctor(runner, "Linux", "x86_64", SYNTHETIC, local_only=True)
    check = next(row for row in output["checks"] if row["id"] == "arm64.execution")
    return output["binfmt_qemu_aarch64"], check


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

    def test_explicit_states_and_missing_file_keep_existing_meaning(self):
        for supplied, state, outcome in (
                ("enabled\ninterpreter /synthetic\n", "enabled", "PASS"),
                ("disabled\ninterpreter /synthetic\n", "disabled", "FAIL"),
                (FileNotFoundError(), "absent", "FAIL"), (NotADirectoryError(), "absent", "FAIL")):
            with self.subTest(state=state, outcome=outcome):
                observed, check = inspect(supplied)
                self.assertEqual((observed, check["outcome"]), (state, outcome))
