"""Inventory workspace free-space evidence through synthetic usage results."""

import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from egrit_preflight import inventory


def synthetic_disk(value):
    seen = []
    workspace = Path("/synthetic/workspace")

    def usage(path):
        seen.append(path)
        if isinstance(value, Exception):
            raise value
        return value

    record = {"architecture": "aarch64", "software": {"jetpack": None, "jetson_linux": None}}
    known = {"value": None, "source": "synthetic package database", "status": "unknown", "reason": "synthetic"}
    hooks = {
        "package_version": known, "inspect_device": record, "read_os_release": ("", None, "/etc/os-release"),
        "_opencv_build": (known, known), "collect_context": {"container": {"value": False}},
        "collect_nix_capability": known, "scope_facts": None, "environment": {},
        "collect_carrier_discovery": {}, "collect_stack_evidence": {},
    }
    with ExitStack() as stack:
        for name, mocked in hooks.items():
            stack.enter_context(patch.object(inventory, name, return_value=mocked))
        stack.enter_context(patch.object(inventory, "_read", return_value=""))
        result = inventory.collect_inventory(
            runner=lambda *args, **kwargs: SimpleNamespace(returncode=1, timed_out=False, truncated=False),
            root=Path("/synthetic"), workspace=workspace, disk_usage=usage,
        )
    assert seen == [workspace], seen
    return result["inventory"]["facts"]["workspace_free_bytes"]


class WorkspaceSpaceEvidence(unittest.TestCase):
    def test_malformed_readings_do_not_establish_available_space(self):
        for value in (-1, True, 1024.25, "1024", {}, float("inf")):
            with self.subTest(value=value):
                self.assertEqual(synthetic_disk(SimpleNamespace(free=value)), {
                    "value": None, "source": "workspace filesystem", "status": "unknown",
                    "reason": "free space was not a nonnegative byte count",
                })

    def test_missing_stat_data_stays_unknown_and_real_zero_is_observed(self):
        for value in (SimpleNamespace(), None, OSError("synthetic private"), SimpleNamespace(free=None)):
            with self.subTest(value=value):
                result = synthetic_disk(value)
                self.assertEqual((result["status"], result["value"]), ("unknown", None))
                self.assertNotIn("synthetic private", result["reason"])
        for free in (0, 1000, 2**40):
            self.assertEqual(synthetic_disk(SimpleNamespace(free=free)), {
                "value": free, "source": "workspace filesystem", "status": "observed", "reason": None,
            })
