"""Read-only update-client evidence (#268). Planted files only; no client, board or Yocto image is used."""
import json
import os
import tempfile
import unittest
from pathlib import Path

from egrit_preflight.inventory import collect_inventory
from egrit_preflight.update_client import collect_update_clients
from tests.fakes import FakeRunner
from egrit_preflight.runner import CmdResult

AB = """[system]
compatible=private-product-name
bootloader=uboot

[keyring]
path=/etc/rauc/ca.cert.pem

[slot.rootfs.0]
device=/dev/mmcblk0p1
type=ext4
bootname=A

[slot.rootfs.1]
device=/dev/mmcblk0p2
type=ext4
bootname=B

[slot.appfs.0]
device=/dev/mmcblk0p3
parent=rootfs.0
"""


class UpdateClientTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name) / "root"
        self.root.mkdir()

    def plant(self, path, text):
        target = self.root / path.lstrip("/")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(text if isinstance(text, bytes) else text.encode())

    def rauc(self):
        return collect_update_clients(self.root)["clients"]["rauc"]

    def test_nothing_visible(self):
        got = collect_update_clients(self.root)
        self.assertEqual(got["detected"], [])
        self.assertEqual(got["clients"]["rauc"], {"config": "missing", "slots": None, "bootable_slots": None,
                                                  "largest_bootable_class": None,
                                                  "booted_slot": {"state": "missing", "declared_in_config": None}})
        self.assertEqual(set(got["clients"]["swupdate"].values()) | set(got["clients"]["mender"].values()),
                         {"missing"})
        self.assertIn("alternate root", got["scope"])

    def test_rauc_a_b_configuration_and_booted_slot(self):
        self.plant("/etc/rauc/system.conf", AB)
        self.plant("/proc/cmdline", "console=ttyTCU0 root=/dev/mmcblk0p2 rauc.slot=B quiet\n")
        got = collect_update_clients(self.root)
        self.assertEqual(got["detected"], ["rauc"])
        self.assertEqual(got["clients"]["rauc"], {"config": "observed", "slots": 3, "bootable_slots": 2,
                                                  "largest_bootable_class": 2,
                                                  "booted_slot": {"state": "declared", "declared_in_config": True}})
        text = json.dumps(got)
        for private in ("private-product-name", "mmcblk", "rootfs", "appfs", '"B"'):
            self.assertNotIn(private, text)

    def test_booted_slot_not_in_configuration(self):
        self.plant("/etc/rauc/system.conf", AB)
        self.plant("/proc/cmdline", "rauc.slot=recovery\n")
        self.assertEqual(self.rauc()["booted_slot"], {"state": "declared", "declared_in_config": False})

    def test_command_line_without_or_with_several_slots(self):
        self.plant("/etc/rauc/system.conf", AB)
        for cmdline, state in (("console=ttyS0\n", "missing"), ("rauc.slot=A rauc.slot=B\n", "ambiguous"),
                               ("rauc.slot=\n", "ambiguous"), ("rauc.slot=a/b\n", "ambiguous"),
                               (b"rauc.slot=A\xff\n", "malformed")):
            with self.subTest(cmdline=cmdline):
                self.plant("/proc/cmdline", cmdline)
                self.assertEqual(self.rauc()["booted_slot"], {"state": state, "declared_in_config": None})

    def test_single_slot_is_not_a_second_bootable_slot(self):
        self.plant("/etc/rauc/system.conf", "[slot.rootfs.0]\nbootname=A\n[slot.data.0]\nbootname=D\n")
        got = self.rauc()
        self.assertEqual((got["slots"], got["bootable_slots"], got["largest_bootable_class"]), (2, 2, 1))

    def test_ambiguous_configurations(self):
        for text in (AB + "[slot.rootfs.1]\nbootname=C\n", AB.replace("bootname=B", "bootname=A"),
                     AB.replace("bootname=B", "bootname=B\nbootname=C"), AB.replace("bootname=B", "bootname=b b"),
                     AB + "[slot.rootfs.2\n", AB + "[system]\n",
                     "".join(f"[slot.rootfs.{n}]\n" for n in range(65))):
            with self.subTest(text=text[-30:]):
                self.plant("/etc/rauc/system.conf", text)
                got = self.rauc()
                self.assertEqual((got["config"], got["slots"], got["largest_bootable_class"]),
                                 ("ambiguous", None, None))
                self.assertEqual(collect_update_clients(self.root)["detected"], ["rauc"])

    def test_malformed_and_non_regular_files(self):
        self.plant("/etc/rauc/system.conf", b"[slot.rootfs.0]\n\x1b[31m\n")
        self.assertEqual(self.rauc()["config"], "malformed")
        (self.root / "etc/sw-versions").mkdir(parents=True)
        self.assertEqual(collect_update_clients(self.root)["clients"]["swupdate"]["sw_versions"], "error")

    def test_link_out_of_the_root_is_not_read(self):
        outside = self.root.parent / "host.conf"
        outside.write_text(AB)
        (self.root / "etc/rauc").mkdir(parents=True)
        os.symlink(outside, self.root / "etc/rauc/system.conf")
        self.assertEqual(self.rauc()["config"], "error")

    def test_swupdate_and_mender_markers(self):
        self.plant("/etc/sw-versions", "private-app 1.2.3\n")
        self.plant("/etc/mender/artifact_info", "artifact_name=private-release-7\n")
        self.plant("/var/lib/mender/device_type", "device_type=private-board\n")
        got = collect_update_clients(self.root)
        self.assertEqual(got["detected"], ["mender", "swupdate"])
        self.assertEqual(got["clients"]["swupdate"], {"sw_versions": "observed", "hwrevision": "missing",
                                                      "config": "missing"})
        self.assertEqual(got["clients"]["mender"], {"artifact_info": "observed", "config": "missing",
                                                    "device_type": "observed"})
        self.assertNotIn("private", json.dumps(got))

    def test_inventory_carries_it_outside_the_strict_fact_set(self):
        self.plant("/etc/rauc/system.conf", AB)
        runner = FakeRunner([((), CmdResult([], 127, not_found=True))])
        record = collect_inventory(runner=runner, root=self.root)
        self.assertEqual(record["update_clients"]["detected"], ["rauc"])
        self.assertNotIn("update_clients", record["inventory"]["facts"])


if __name__ == "__main__":
    unittest.main()
