"""Inventory consistency from synthetic Linux memory fields."""

import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from egrit_preflight import inventory
from tests.test_doctor_handler_observation import inspect as inspect_handler


def synthetic_inventory(meminfo, workspace_free=4096):
    root = Path("/fake-root")
    record = {"architecture": "aarch64", "software": {"jetpack": None, "jetson_linux": None}}
    known = {"value": None, "source": "fake package database", "status": "unknown", "reason": "fake"}
    context = {"container": {"value": False}}
    with ExitStack() as mocks:
        for name, value in {
            "runtime_version": known, "inspect_device": record,
            "read_os_release": ("", None, "/etc/os-release"), "_opencv_build": (known, known),
            "collect_context": context, "collect_nix_capability": known, "scope_facts": None,
            "environment": {}, "collect_carrier_discovery": {}, "collect_stack_evidence": {},
        }.items():
            mocks.enter_context(patch.object(inventory, name, return_value=value))
        mocks.enter_context(patch.object(inventory, "_read",
                                          side_effect=lambda _root, path: meminfo if path == "/proc/meminfo" else ""))
        return inventory.collect_inventory(
            runner=lambda argv, timeout: SimpleNamespace(returncode=1, timed_out=False, truncated=False),
            root=root, disk_usage=lambda _path: SimpleNamespace(free=workspace_free),
        )["inventory"]["facts"]


class InventoryMemoryConsistency(unittest.TestCase):
    def test_available_exceeding_observed_total_is_unknown(self):
        for total, available in ((0, 1), (4096, 4097), (4194304, 8388608)):
            with self.subTest(total=total, available=available):
                facts = synthetic_inventory(f"MemTotal: {total} kB\nMemAvailable: {available} kB\nSwapTotal: 4 kB\n")
                self.assertEqual(facts["ram_total_bytes"]["value"], total * 1024)
                self.assertEqual(facts["swap_total_bytes"]["value"], 4096)
                self.assertEqual(facts["ram_available_bytes"], {
                    "value": None, "source": "/proc/meminfo MemAvailable", "status": "unknown",
                    "reason": "available RAM exceeds observed total RAM",
                })

    def test_independent_and_consistent_observations_are_preserved(self):
        cases = (("MemTotal: 4096 kB\nMemAvailable: 4096 kB\n", 4194304),
                 ("MemTotal: 4096 kB\nMemAvailable: 0 kB\n", 0),
                 ("MemAvailable: 8 kB\n", 8192),
                 ("MemTotal: 4096 kB\n", None))
        for content, value in cases:
            with self.subTest(content=content):
                fact = synthetic_inventory(content)["ram_available_bytes"]
                self.assertEqual(fact["value"], value)
                self.assertEqual(fact["status"], "observed" if value is not None else "unknown")

    def test_same_local_snapshot_does_not_promote_unrelated_capability_gaps(self):
        handler_state, arm64 = inspect_handler(PermissionError("synthetic permission gap"))
        result = synthetic_inventory("MemTotal: 8192 kB\nMemAvailable: 8193 kB\nSwapTotal: 0 kB\n", -1)
        self.assertIsNone(handler_state)
        self.assertEqual(arm64["outcome"], "UNKNOWN")
        self.assertNotIn("remediation", arm64)
        self.assertEqual(result["ram_total_bytes"]["value"], 8192 * 1024)
        self.assertEqual(result["swap_total_bytes"]["value"], 0)
        for key in ("ram_available_bytes", "workspace_free_bytes"):
            self.assertEqual((result[key]["value"], result[key]["status"]), (None, "unknown"))
