"""device --observe inside a container (#121): mount evidence from fixture mountinfo files. Not hardware verification."""

import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from egrit_preflight import cli
from egrit_preflight.context import collect_context
from egrit_preflight.envid import scope_facts
from egrit_preflight.image import load_target_detail
from egrit_preflight.observe import Refused, mount_evidence, observe_device, parse_mountinfo
from tests.fakes import FakeRunner
from tests.test_observe import FILES, JETPACK, NOW, planted

RELEASE_BIND_RO = "1201 1100 179:1 /etc/nv_tegra_release /etc/nv_tegra_release ro,relatime master:1 - ext4 " \
                  "/dev/mmcblk0p1 rw\n"
OVERLAY_ROOT = "1100 1000 0:52 / / rw,relatime master:2 - overlay overlay rw,lowerdir=/x,upperdir=/y,workdir=/z\n"
CSV_MOUNTS = "".join(f"{1300 + i} 1100 179:1 /usr/lib/aarch64-linux-gnu/tegra/lib{i}.so "
                     f"/usr/lib/aarch64-linux-gnu/tegra/lib{i}.so ro,relatime - ext4 /dev/mmcblk0p1 rw\n"
                     for i in range(3))
CASES = {
    "read-only bind from a block device": OVERLAY_ROOT + CSV_MOUNTS + RELEASE_BIND_RO,
    "release file in the overlay": OVERLAY_ROOT + CSV_MOUNTS,
    "writable bind mount": OVERLAY_ROOT + RELEASE_BIND_RO.replace(" ro,relatime", " rw,relatime"),
    "read-only tmpfs": OVERLAY_ROOT + "1201 1100 0:60 / /etc/nv_tegra_release ro - tmpfs tmpfs ro\n",
}


def container_root(directory, mountinfo, release=True):
    files = dict(FILES) if release else {k: v for k, v in FILES.items() if k != "etc/nv_tegra_release"}
    files["proc/self/mountinfo"] = mountinfo
    return planted(directory, files, extra=(".dockerenv",))


def observe(root, machine="aarch64"):
    return observe_device(FakeRunner([JETPACK]), root, lambda: machine, NOW)


class MountEvidenceTests(unittest.TestCase):
    def test_only_a_read_only_block_bind_gives_an_observed_l4t(self):
        for name, text in CASES.items():
            with self.subTest(name), tempfile.TemporaryDirectory() as d:
                root = container_root(d, text)
                if name == "read-only bind from a block device":
                    record = observe(root)
                    self.assertEqual(record["software"], {"jetpack": None, "jetson_linux": "36.5.2"})
                    self.assertIs(record["observation"]["partial"], True)
                    self.assertIsNone(record["observation"]["model"])
                    self.assertEqual(record["observation"]["not_recorded"], ["jetpack", "model"])
                    (source,) = record["observation"]["sources"]
                    self.assertEqual(source["source"], "/etc/nv_tegra_release: host file, read-only bind mount from "
                                                       "/dev/mmcblk0p1, seen from inside a container")
                    self.assertEqual(record["observation"]["mount_evidence"],
                                     {"release_file": {"device": "/dev/mmcblk0p1", "fstype": "ext4"},
                                      "nvidia_or_tegra_read_only_bind_mounts": 4})
                    self.assertTrue(record["observation"]["scope"].startswith("Partial:"))
                else:
                    with self.assertRaises(Refused) as caught:
                        observe(root)
                    self.assertTrue(any("container marker" in r for r in caught.exception.reasons))

    def test_ambiguous_or_malformed_mount_receipts_cannot_promote_release_to_device(self):
        controls = (
            RELEASE_BIND_RO.replace(" ro,relatime", " ro,rw,relatime"),
            RELEASE_BIND_RO.replace(" ro,relatime", " ro,ro,relatime"),
            RELEASE_BIND_RO.replace(" ro,relatime", " ro,,relatime"),
            RELEASE_BIND_RO.replace("179:1 /etc/nv_tegra_release", "179:1 relative"),
            RELEASE_BIND_RO.replace("/dev/mmcblk0p1", "/dev/"),
        )
        for malformed in controls:
            with tempfile.TemporaryDirectory() as d:
                root = container_root(d, OVERLAY_ROOT + CSV_MOUNTS + malformed)
                with self.subTest(malformed=malformed, consumer="metadata"):
                    evidence = mount_evidence(root)
                    self.assertIsNone(evidence["release_file"])
                    self.assertEqual(evidence["nvidia_or_tegra_read_only_bind_mounts"], 3)
                with self.subTest(malformed=malformed, consumer="observer"):
                    with self.assertRaises(Refused):
                        observe(root)
                with self.subTest(malformed=malformed, consumer="scope"):
                    facts = {"container": {"value": True, "status": "observed"},
                             "jetson_linux": {"value": "36.5.2", "status": "observed"}}
                    self.assertEqual(scope_facts(facts, root)["jetson_linux"]["scope"], "environment")

    def test_later_contradictory_release_mount_does_not_fall_back_to_earlier_valid_row(self):
        # The upper mount is visible; a lower qualifying row cannot establish its source.
        upper = RELEASE_BIND_RO.replace("1201 ", "1202 ").replace(" ro,relatime", " ro,rw,relatime")
        with tempfile.TemporaryDirectory() as d:
            root = container_root(d, OVERLAY_ROOT + RELEASE_BIND_RO + upper)
            self.assertIsNone(mount_evidence(root)["release_file"])
            with self.assertRaises(Refused):
                observe(root)

    def test_incomplete_mount_table_cannot_attest_an_earlier_release_mount(self):
        upper = RELEASE_BIND_RO.replace("1201 ", "1202 ")
        controls = (
            upper.split(" - ")[0] + "\n",  # upper layer missing filesystem tail
            upper.replace("/dev/mmcblk0p1 rw", "/dev/mmcblk0p1"),
            upper.rstrip("\n"),             # truncated final row
            upper.replace("1202 1100", "bad 1100"),
            upper.replace("179:1", "bogus"),
            upper.replace("179:1 ", "179:1  "),
            upper.replace("1202 ", "1201 "),  # duplicate mount id
            upper.replace("1202 ", "1202\v"),
        )
        for malformed in controls:
            with self.subTest(malformed=malformed), tempfile.TemporaryDirectory() as d:
                root = container_root(d, OVERLAY_ROOT + RELEASE_BIND_RO + malformed)
                self.assertIsNone(mount_evidence(root))
                with self.assertRaises(Refused):
                    observe(root)
                facts = {"container": {"value": True, "status": "observed"},
                         "jetson_linux": {"value": "36.5.2", "status": "observed"}}
                self.assertEqual(scope_facts(facts, root)["jetson_linux"]["scope"], "unknown")

    def test_empty_or_undecodable_mount_table_is_unknown(self):
        for invalid in (b"", b"\xff\n"):
            with self.subTest(invalid=invalid), tempfile.TemporaryDirectory() as d:
                root = container_root(d, "")
                (root / "proc/self/mountinfo").write_bytes(invalid)
                self.assertIsNone(mount_evidence(root))
                with self.assertRaises(Refused):
                    observe(root)

    def test_no_release_file_refuses(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(Refused) as caught:
                observe(container_root(d, CASES["read-only bind from a block device"], release=False))
        self.assertIn("/etc/nv_tegra_release could not be read", caught.exception.reasons)

    def test_partial_record_never_fills_jetpack_even_when_the_package_names_one(self):
        with tempfile.TemporaryDirectory() as d:
            record = observe(container_root(d, CASES["read-only bind from a block device"]))
        self.assertIsNone(record["software"]["jetpack"])
        self.assertNotIn("6.2.3", json.dumps(record))

    def test_without_mount_evidence_the_refusal_is_unchanged(self):
        with tempfile.TemporaryDirectory() as plain, tempfile.TemporaryDirectory() as with_info:
            with self.assertRaises(Refused) as without:
                observe(planted(plain, extra=(".dockerenv",)))
            with self.assertRaises(Refused) as overlay:
                observe(container_root(with_info, CASES["release file in the overlay"]))
        self.assertEqual(without.exception.reasons, overlay.exception.reasons)

    def test_another_architecture_still_refuses(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(Refused):
                observe(container_root(d, CASES["read-only bind from a block device"]), machine="x86_64")

    def test_the_partial_record_loads_as_a_target_and_the_cli_says_partial(self):
        with tempfile.TemporaryDirectory() as d:
            record = observe(container_root(d, CASES["read-only bind from a block device"]))
            path = Path(d) / "target.json"
            path.write_text(json.dumps(record))
            self.assertIsNone(load_target_detail(path)["error"])
        out = io.StringIO()
        with patch.object(cli, "observe_device", return_value=record):
            self.assertEqual(cli.main(["device", "--observe"], out=out), 0)
        self.assertIn("Observed (partial, from inside a container): Jetson Linux 36.5.2; JetPack and the board are "
                      "not recorded", out.getvalue())

    def test_mountinfo_parsing_and_the_inventory_fact_report_counts_only(self):
        mounts = parse_mountinfo("garbage\n" + RELEASE_BIND_RO.replace("/etc/nv_tegra_release /etc",
                                                                        "/a\\040b /etc"))
        self.assertEqual(mounts[0]["root"], "/a b")
        strict_mounts = parse_mountinfo(RELEASE_BIND_RO.replace("/etc/nv_tegra_release /etc", "/a\\040b /etc"),
                                        strict=True)
        self.assertEqual(strict_mounts[0]["root"], "/a b")
        with tempfile.TemporaryDirectory() as d:
            root = container_root(d, CASES["read-only bind from a block device"])
            self.assertEqual(mount_evidence(root)["nvidia_or_tegra_read_only_bind_mounts"], 4)
            fact = collect_context(FakeRunner([]), root, path_env="/nonexistent")["host_file_mounts"]
        self.assertEqual(fact["status"], "observed")
        self.assertNotIn("lib0.so", json.dumps(fact))
        with tempfile.TemporaryDirectory() as d:
            self.assertIsNone(mount_evidence(Path(d)))


if __name__ == "__main__":
    unittest.main()
