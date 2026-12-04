"""More execution-context facts (#115, second slice), from planted files. Not hardware verification."""

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from egrit_preflight.context import collect_context, summary
from egrit_preflight.inventory import collect_inventory
from tests.fakes import FakeRunner, ok
from tests.test_context import ContainerCase, hooks_2026_12_04, plant


class MoreContextTests(unittest.TestCase):
    def test_cameras_usb_and_limits(self):
        with ContainerCase() as root:
            plant(root, {"dev/video0": "", "dev/video1": "", "dev/videox": "",
                         "sys/bus/usb/devices/1-1/idVendor": "0955", "sys/bus/usb/devices/1-2/idVendor": "046d",
                         "sys/bus/usb/devices/usb1/busnum": "1"})
            facts = collect_context(FakeRunner([]), root, **hooks_2026_12_04(getrlimit=lambda n: (1024, 4096)))
        self.assertEqual(facts["cameras"]["value"], ["/dev/video0", "/dev/video1"])
        self.assertEqual(facts["usb_devices"]["value"], 2)
        self.assertNotIn("0955", json.dumps(facts))
        self.assertEqual(facts["limits"]["value"], {"open_files": 1024, "processes": 1024})
        self.assertIn("  [ok] Cameras: 2 video devices visible (/dev/video0, /dev/video1); not opened",
                      summary(facts))

    def test_no_cameras_no_usb_and_no_resource_module(self):
        with ContainerCase() as root:
            facts = collect_context(FakeRunner([]), root, **hooks_2026_12_04(getrlimit=None))
        self.assertEqual(facts["cameras"]["value"], [])
        self.assertEqual((facts["usb_devices"]["value"], facts["usb_devices"]["status"]), (None, "unknown"))
        self.assertEqual(facts["limits"]["status"], "unknown")
        self.assertTrue(any(line.startswith("  [x] Cameras: no /dev/video devices visible (changes")
                            for line in summary(facts)))

    def test_swap_cudnn_and_vpi_in_the_inventory(self):
        runner = FakeRunner([
            (("dpkg-query", "-W", "-f=${Status}\t${Version}\n", "libcudnn[0-9]*"),
             ok("install ok installed\t9.3.0.75-1\n")),
            (("dpkg-query", "-W", "-f=${Status}\t${Version}\n", "libnvvpi[0-9]*"),
             ok("install ok installed\t3.2.4\n"))])
        with ContainerCase() as root:
            plant(root, {"proc/meminfo": "MemTotal: 7620 kB\nMemAvailable: 4000 kB\nSwapTotal: 3810 kB\n"})
            facts = collect_inventory(runner, root, disk_usage=lambda p: SimpleNamespace(free=1),
                                      context_hooks=hooks_2026_12_04())["inventory"]["facts"]
        self.assertEqual(facts["swap_total_bytes"]["value"], 3810 * 1024)
        self.assertEqual(facts["cudnn"]["value"], "9.3.0.75")
        self.assertEqual(facts["vpi"]["value"], "3.2.4")


if __name__ == "__main__":
    unittest.main()
