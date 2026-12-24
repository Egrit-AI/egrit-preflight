"""Read-only update-client evidence (#268). Planted files only; no client, board or Yocto image is used."""
import json
import os
import tempfile
import unittest
from pathlib import Path

from egrit_preflight import outcomes as o, update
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


REGION = "type=boot-gpt-switch\nregion-start=0\nregion-size=4M\n"
SYSTEM = "[system]\ncompatible=x\nbootloader=uboot\n"


def slot(name, bootname=None, device=None, extra=""):
    return (f"[slot.{name}]\ndevice={device or '/dev/' + name}\n" + (f"bootname={bootname}\n" if bootname else "")
            + extra)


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
                                                  "booted_slot": {"state": "missing", "declared_in_config": None,
                                                                  "alternatives": None}})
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
                                                  "booted_slot": {"state": "declared", "declared_in_config": True,
                                                                  "alternatives": 1}})
        text = json.dumps(got)
        for private in ("private-product-name", "mmcblk", "rootfs", "appfs", '"B"'):
            self.assertNotIn(private, text)

    def test_booted_slot_not_in_configuration(self):
        self.plant("/etc/rauc/system.conf", AB)
        self.plant("/proc/cmdline", "rauc.slot=recovery\n")
        self.assertEqual(self.rauc()["booted_slot"], {"state": "declared", "declared_in_config": False, "alternatives": 0})

    def test_command_line_without_or_with_several_slots(self):
        self.plant("/etc/rauc/system.conf", AB)
        for cmdline, state in (("console=ttyS0\n", "missing"), ("rauc.slot=A rauc.slot=B\n", "ambiguous"),
                               ("rauc.slot=\n", "ambiguous"), ("rauc.slot=a/b\n", "ambiguous"),
                               (b"rauc.slot=A\xff\n", "malformed")):
            with self.subTest(cmdline=cmdline):
                self.plant("/proc/cmdline", cmdline)
                self.assertEqual(self.rauc()["booted_slot"],
                                 {"state": state, "declared_in_config": None, "alternatives": None})

    def test_single_slot_is_not_a_second_bootable_slot(self):
        self.plant("/etc/rauc/system.conf", SYSTEM + slot("rootfs.0", "A") + slot("data.0", "D"))
        got = self.rauc()
        self.assertEqual((got["slots"], got["bootable_slots"], got["largest_bootable_class"]), (2, 2, 1))

    def test_ambiguous_configurations(self):
        for text in (AB + "[slot.rootfs.1]\nbootname=C\n", AB.replace("bootname=B", "bootname=A"),
                     AB.replace("bootname=B", "bootname=B\nbootname=C"), AB.replace("bootname=B", "bootname=b b"),
                     AB + "[slot.rootfs.2\n", AB + "[system]\n",
                     SYSTEM + "".join(slot(f"rootfs.{n}") for n in range(65))):
            with self.subTest(text=text[-30:]):
                self.plant("/etc/rauc/system.conf", text)
                got = self.rauc()
                self.assertEqual((got["config"], got["slots"], got["largest_bootable_class"]),
                                 ("ambiguous", None, None))
                self.assertEqual(collect_update_clients(self.root)["detected"], ["rauc"])

    def second_slot(self, config, booted="A"):
        self.plant("/etc/rauc/system.conf", config)
        self.plant("/proc/cmdline", f"rauc.slot={booted}\n")
        # The whole path: planted files, a collected inventory, its JSON, the assessment.
        runner = FakeRunner([((), CmdResult([], 127, not_found=True))])
        record = json.dumps(collect_inventory(runner=runner, root=self.root)).encode()
        checks = update.assess(b"a b 1\n", b"a b 1\n", record)["checks"]
        outcome, = [check["outcome"] for check in checks if check["id"] == "update.rollback"]
        self.assertIn(outcome, (o.PASS, o.UNKNOWN))
        return outcome == o.PASS

    def test_second_slot_in_the_booted_class(self):
        a, b = slot("rootfs.0", "A"), slot("rootfs.1", "B")
        self.assertTrue(self.second_slot(AB))
        self.assertTrue(self.second_slot(SYSTEM + a + b), "type may be omitted: RAUC's default is raw")
        self.assertTrue(self.second_slot(SYSTEM + slot("rootfs.0", "A", extra="readonly=true\n") + b))
        for bootloader in ("barebox", "grub", "efi"):
            self.assertTrue(self.second_slot((SYSTEM + a + b).replace("uboot", bootloader)), bootloader)
        self.assertTrue(self.second_slot((SYSTEM + a + b).replace("uboot", "custom")
                                         + "[handlers]\nbootloader-custom-backend=/usr/lib/backend.sh\n"))
        self.assertTrue(self.second_slot(SYSTEM + a + b + slot("boot.0", device="/dev/d", extra=REGION)
                                         + slot("boot.1", device="/dev/d", extra="type=boot-emmc\n")))
        self.assertTrue(self.second_slot("# caf\u00e9\n" + SYSTEM + a + b + "description=caf\u00e9\n"))
        for name, config, booted in (
                ("booted recovery slot stands alone", AB + slot("recovery.0", "R"), "R"),
                ("the other slot is read-only", SYSTEM + a + slot("rootfs.1", "B", extra="readonly=true\n"), "A"),
                ("the other slot has no boot name", SYSTEM + a + slot("rootfs.1") + slot("x.0", "X"), "A"),
                ("bootloader regions are not systems", SYSTEM + slot("b.0", "A", "/dev/d", REGION)
                 + slot("b.1", "B", "/dev/d", REGION.replace("start=0", "start=0M")), "A"),
                ("bootloader partitions are not systems", SYSTEM + slot("b.0", "A", extra="type=boot-emmc\n")
                 + slot("b.1", "B", extra="type=boot-emmc\n"), "A"),
                ("the bootloader cannot switch", (SYSTEM + a + b).replace("uboot", "noop"), "A"),
                ("booted slot is not declared", AB, "C")):
            with self.subTest(name=name):
                self.assertFalse(self.second_slot(config, booted))
                self.assertEqual(self.rauc()["config"], "observed")
                self.assertEqual(self.rauc()["booted_slot"]["alternatives"], 0)

    def test_contradictory_slot_declarations_are_ambiguous(self):
        a, b = slot("rootfs.0", "A"), slot("rootfs.1", "B")
        for name, config in (
                ("same device", SYSTEM + a + slot("rootfs.1", "B", "/dev/rootfs.0")),
                ("same device, other spelling", SYSTEM + a + slot("rootfs.1", "B", "//dev/x/../rootfs.0")),
                ("missing device", SYSTEM + a + "[slot.rootfs.1]\nbootname=B\n"),
                ("device shared with a child of the booted slot",
                 SYSTEM + a + b + slot("app.0", device="/dev/rootfs.1", extra="parent=rootfs.0\n")),
                ("device shared with a data slot", SYSTEM + a + b + slot("data.0", device="/dev/rootfs.1")),
                ("device shared with a region", SYSTEM + a + b + slot("boot.0", device="/dev/rootfs.1", extra=REGION)),
                ("malformed region", SYSTEM + a + b + slot("boot.0", extra=REGION.replace("start=0", "start=abc"))),
                ("region without its bounds", SYSTEM + a + b + slot("boot.0", extra="type=boot-gpt-switch\n")),
                ("unknown bootloader", (SYSTEM + a + b).replace("uboot", "nonsense")),
                ("custom bootloader without a handler", (SYSTEM + a + b).replace("uboot", "custom")),
                ("misspelt key", SYSTEM + a + b + "raedonly=true\n"),
                ("empty device", SYSTEM + a + b.replace("/dev/rootfs.1", "")),
                ("relative device", SYSTEM + a + slot("rootfs.1", "B", "sda2")),
                ("device twice", SYSTEM + a + b + "device=/dev/other\n"),
                ("type twice", SYSTEM + a + b + "type=ext4\ntype=raw\n"),
                ("bootname twice, same value", SYSTEM + a + b + "bootname=B\n"),
                ("unknown type", SYSTEM + a + b + "type=zip\n"),
                ("malformed readonly", SYSTEM + a + b + "readonly=perhaps\n"),
                ("parent and bootname", SYSTEM + a + b + "parent=rootfs.0\n"),
                ("parent does not exist", SYSTEM + a + b + slot("app.0", extra="parent=rootfs.7\n")),
                ("parent is itself", SYSTEM + a + b + slot("app.0", extra="parent=app.0\n")),
                ("parents in a loop", SYSTEM + a + b + slot("p.0", extra="parent=p.1\n") + slot("p.1", extra="parent=p.0\n")),
                ("index repeated with a zero", SYSTEM + a + b + slot("rootfs.01", "C")),
                ("malformed slot section", SYSTEM + a + b + "[slot.rootfs]\ndevice=/dev/c\n"),
                ("line without a key", SYSTEM + a + b + "nonsense\n"),
                ("key before a section", "x=1\n" + SYSTEM + a + b),
                ("no system section", a + b),
                ("no bootloader", SYSTEM.replace("bootloader=uboot\n", "") + a + b)):
            with self.subTest(name=name):
                self.assertFalse(self.second_slot(config))
                got = self.rauc()
                self.assertEqual((got["config"], got["slots"], got["booted_slot"]["alternatives"]),
                                 ("ambiguous", None, None))

    def test_root_device_may_not_contradict_the_booted_slot(self):
        config = (SYSTEM + slot("rootfs.0", "A", "/dev/disk/by-partlabel/a")
                  + slot("rootfs.1", "B", "/dev/disk/by-partlabel/b"))
        for root in ("root=/dev/disk/by-partlabel/b", "root=PARTLABEL=b", "root=//dev/disk/by-partlabel/./b",
                     "systemd.verity_root_data=PARTLABEL=b"):
            with self.subTest(root=root):
                self.assertFalse(self.second_slot(config, "A " + root))
                self.assertEqual(self.rauc()["booted_slot"],
                                 {"state": "ambiguous", "declared_in_config": None, "alternatives": None})
        for root in ("root=PARTLABEL=a", "root=/dev/disk/by-partlabel/a", "root=/dev/dm-0", "root=UUID=b", "root=b"):
            with self.subTest(root=root):
                self.assertTrue(self.second_slot(config, "A " + root))

    def test_other_spellings_of_the_other_slots_device(self):
        for a, b, roots in (
                ("/dev/disk/by-label/a", "/dev/disk/by-label/b", ("root=LABEL=b",)),
                ("/dev/p1", "/dev/p2", ('root="/dev/p2"', '"root=/dev/p2"', "systemd.verity_root_hash=/dev/p2")),
                ("/dev/disk/by-partuuid/aa-01", "/dev/disk/by-partuuid/aa-02", ("root=PARTUUID=AA-02",)),
                ("/dev/disk/by-partuuid/AA-01", "/dev/disk/by-partuuid/AA-02", ("root=PARTUUID=aa-02",)),
                ("/dev/disk/by-uuid/aa-01", "/dev/disk/by-uuid/aa-02", ("root=UUID=AA-02",))):
            for root in roots:
                with self.subTest(root=root):
                    self.assertFalse(self.second_slot(SYSTEM + slot("r.0", "A", a) + slot("r.1", "B", b), "A " + root))
                    self.assertEqual(self.rauc()["booted_slot"]["state"], "ambiguous")

    def test_root_on_a_child_of_the_booted_slot_agrees_with_it(self):
        config = (SYSTEM + slot("efi.0", "A") + slot("efi.1", "B") + slot("rootfs.0", extra="parent=efi.0\n")
                  + slot("rootfs.1", extra="parent=efi.1\n") + slot("app.0", extra="parent=rootfs.0\n")
                  + slot("data.0"))
        for device, agrees in (("efi.0", True), ("rootfs.0", True), ("app.0", True),
                               ("efi.1", False), ("rootfs.1", False), ("data.0", False)):
            with self.subTest(device=device):
                self.assertIs(self.second_slot(config, "A root=/dev/" + device), agrees)

    def test_container_evidence_is_not_the_boards(self):
        self.assertTrue(self.second_slot(AB))
        self.plant("/.dockerenv", "")
        self.assertFalse(self.second_slot(AB))

    def test_a_system_booted_from_outside_its_slots(self):
        for extra in ("rauc.external", "root=/dev/nfs"):
            self.assertFalse(self.second_slot(AB, "A " + extra))
            self.assertEqual(self.rauc()["booted_slot"]["state"], "ambiguous")

    def test_malformed_and_non_regular_files(self):
        self.plant("/etc/rauc/system.conf", b"[slot.rootfs.0]\n\x1b[31m\n")
        self.assertEqual(self.rauc()["config"], "malformed")
        self.assertEqual(collect_update_clients(self.root)["detected"], ["rauc"])
        (self.root / "etc/sw-versions").mkdir(parents=True)
        self.assertEqual(collect_update_clients(self.root)["clients"]["swupdate"]["sw_versions"], "error")

    def test_link_out_of_the_root_is_not_read(self):
        outside = self.root.parent / "host.conf"
        outside.write_text(AB)
        (self.root / "etc/rauc").mkdir(parents=True)
        os.symlink(outside, self.root / "etc/rauc/system.conf")
        self.assertEqual(self.rauc()["config"], "error")

    def test_configuration_is_read_from_the_first_directory_rauc_searches(self):
        # RAUC's reference (read 2026-12-24): /etc/rauc, /run/rauc, /usr/lib/rauc, first file found only.
        self.plant("/usr/lib/rauc/system.conf", AB)
        self.assertEqual((self.rauc()["config"], self.rauc()["slots"]), ("observed", 3))
        self.assertEqual(collect_update_clients(self.root)["detected"], ["rauc"])
        self.plant("/run/rauc/system.conf", AB.split("[slot.appfs.0]")[0])
        self.assertEqual(self.rauc()["slots"], 2)
        self.plant("/etc/rauc/system.conf", b"\xff")
        self.assertEqual((self.rauc()["config"], self.rauc()["slots"]), ("malformed", None))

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
