"""Offline update assessment (#268). Synthetic exports, manifests and inventory records only."""
import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from egrit_preflight import cli, update
from egrit_preflight import outcomes as o
from tests.jsonschema_lite import validate

ROOT = Path(__file__).resolve().parent.parent
SCHEMA = json.loads((ROOT / "schema" / "update-assessment.schema.json").read_text(encoding="utf-8"))


def store(name, letter="a"):
    return "/nix/store/" + letter * 32 + "-" + name


def sha(text):
    return hashlib.sha256(text.encode("ascii")).hexdigest()


OLD_ROOT, NEW_ROOT = store("nixos-system-board-1", "b"), store("nixos-system-board-2", "c")
LIBC, APP1, APP2 = store("glibc-2.40", "d"), store("app-1.0", "f"), store("app-1.1", "g")


def entry(references, size=100, signatures=("cache.example-1:c2ln",)):
    return {"references": list(references), "narSize": size, "signatures": list(signatures)}


def export(paths):
    return json.dumps(paths).encode("utf-8")


OLD = export({OLD_ROOT: entry([LIBC, APP1]), LIBC: entry([]), APP1: entry([LIBC])})
NEW = export({NEW_ROOT: entry([LIBC, APP2], 300), LIBC: entry([]), APP2: entry([LIBC], 700)})


def inventory(available=10_000, keys=("cache.example-1",), system=OLD_ROOT, generations=(1,), cache_state="observed"):
    value = {
        "scope": {"scope": "unestablished", "state": "unknown", "markers": []},
        "nixos": {"active_system_state": "observed",
                  "referenced_system_store_path_sha256": None if system is None else sha(system),
                  "referenced_system_generation": None},
        "staging_space": {"nix": {"state": "observed", "available_bytes": 10_000},
                          "store": {"state": "observed" if available is not None else "denied",
                                    "available_bytes": available}},
        "retained_system_generations": {
            "state": "observed",
            "generations": [{"generation": n, "state": "observed", "store_path_sha256": "0" * 64}
                            for n in generations]},
        "cache_configuration": {"state": cache_state, "trusted_key_names": None if keys is None else list(keys)},
    }
    return json.dumps({"inventory": {"context": "unestablished", "facts": {
        "container": {"value": False}, "nix": {"value": value}}}}).encode("utf-8")


def outcomes(result):
    return {c["id"]: c["outcome"] for c in result["checks"]}


class NixUpdateTests(unittest.TestCase):
    def test_application_only_update_with_inventory_passes(self):
        result = update.assess(OLD, NEW, inventory())
        self.assertEqual(validate(result, SCHEMA), [])
        self.assertEqual(result["delta"], {"added": 2, "removed": 2, "changed": None, "unchanged": 1,
                                           "added_declared_bytes": 1000})
        self.assertEqual(set(outcomes(result).values()), {o.PASS})
        self.assertEqual(result["overall"], o.PASS)
        self.assertEqual(result["requires_hardware"], [])
        self.assertIs(result["hardware_verified"], False)
        self.assertTrue(all(c["evidence"] == o.DECLARED for c in result["checks"]))

    def test_without_inventory_board_checks_are_unknown(self):
        got = outcomes(update.assess(OLD, NEW))
        for check in ("update.staging_space", "update.rollback", "update.cache_keys", "update.base"):
            self.assertEqual(got[check], o.UNKNOWN, check)
        self.assertEqual(got["update.candidate_closure"], o.PASS)
        self.assertNotIn("update.applied", got)

    def test_insufficient_space_fails(self):
        result = update.assess(OLD, NEW, inventory(available=999))
        self.assertEqual(outcomes(result)["update.staging_space"], o.FAIL)
        self.assertEqual(result["overall"], o.FAIL)
        self.assertEqual(outcomes(update.assess(OLD, NEW, inventory(available=1000)))["update.staging_space"], o.PASS)

    def test_unobserved_space_or_undeclared_size_is_unknown(self):
        self.assertEqual(outcomes(update.assess(OLD, NEW, inventory(available=None)))["update.staging_space"],
                         o.UNKNOWN)
        no_size = export({NEW_ROOT: {"references": [LIBC]}, LIBC: entry([])})
        result = update.assess(OLD, no_size, inventory())
        self.assertIsNone(result["delta"]["added_declared_bytes"])
        self.assertEqual(outcomes(result)["update.staging_space"], o.UNKNOWN)

    def test_conflicting_common_path_declarations_are_refused(self):
        alpha, beta, gamma = store("alpha", "a"), store("beta", "b"), store("gamma", "c")
        def snapshot(references, size):
            return export({alpha: entry(references, size, signatures=()),
                           beta: entry([], 1, signatures=()), gamma: entry([], 2, signatures=())})
        original = snapshot([beta, gamma], 10)
        for variant in (snapshot([beta, gamma], 11), snapshot([beta], 10),
                        snapshot([alpha, gamma], 10)):
            for before, after in ((original, variant), (variant, original)):
                with self.subTest(before=before, after=after), self.assertRaises(update.Refused):
                    update.assess(before, after)

    def test_common_path_reference_order_and_unknown_size_are_not_conflicts(self):
        alpha, beta, gamma = store("alpha", "a"), store("beta", "b"), store("gamma", "c")
        def snapshot(references, size):
            return export({alpha: entry(references, size, signatures=()),
                           beta: entry([], 1, signatures=()), gamma: entry([], 2, signatures=())})
        original = snapshot([beta, gamma], 10)
        for variant in (snapshot([gamma, beta], 10), snapshot([beta[11:], gamma], None),
                        snapshot([beta, gamma], True)):
            for before, after in ((original, variant), (variant, original)):
                with self.subTest(before=before, after=after):
                    assessed = update.assess(before, after)
                    self.assertEqual(assessed["delta"]["unchanged"], 3)
                    self.assertEqual(assessed["delta"]["added"], 0)
                    self.assertEqual(validate(assessed, SCHEMA), [])

    def test_candidate_with_unlisted_reference_is_unknown_and_unsized(self):
        partial = export({NEW_ROOT: entry([LIBC, APP2])})
        result = update.assess(OLD, partial, inventory())
        self.assertEqual(outcomes(result)["update.candidate_closure"], o.UNKNOWN)
        self.assertEqual(outcomes(result)["update.staging_space"], o.UNKNOWN)
        self.assertIsNone(result["delta"]["added_declared_bytes"])

    def test_no_generation_link_is_unknown(self):
        self.assertEqual(outcomes(update.assess(OLD, NEW, inventory(generations=())))["update.rollback"], o.UNKNOWN)

    def test_cache_key_names(self):
        self.assertEqual(outcomes(update.assess(OLD, NEW, inventory(keys=("other-1",))))["update.cache_keys"],
                         o.UNKNOWN)
        self.assertEqual(outcomes(update.assess(OLD, NEW, inventory(keys=None)))["update.cache_keys"], o.UNKNOWN)
        self.assertEqual(outcomes(update.assess(OLD, NEW, inventory(cache_state="ambiguous")))["update.cache_keys"],
                         o.UNKNOWN)
        unsigned = export({NEW_ROOT: entry([LIBC], signatures=()), LIBC: entry([])})
        self.assertEqual(outcomes(update.assess(OLD, unsigned, inventory()))["update.cache_keys"], o.UNKNOWN)
        self.assertEqual(outcomes(update.assess(OLD, OLD, inventory(keys=())))["update.cache_keys"], o.PASS)

    def test_base_binding(self):
        self.assertEqual(outcomes(update.assess(OLD, NEW, inventory(system=NEW_ROOT)))["update.base"], o.FAIL)
        self.assertEqual(outcomes(update.assess(OLD, NEW, inventory(system=None)))["update.base"], o.UNKNOWN)
        two_roots = export({OLD_ROOT: entry([]), LIBC: entry([])})
        self.assertEqual(outcomes(update.assess(two_roots, NEW, inventory()))["update.base"], o.UNKNOWN)

    def test_base_binding_through_generation_link(self):
        record = json.loads(inventory(system=None))
        value = record["inventory"]["facts"]["nix"]["value"]
        value["nixos"]["referenced_system_generation"] = 1
        value["retained_system_generations"]["generations"][0]["store_path_sha256"] = sha(OLD_ROOT)
        self.assertEqual(outcomes(update.assess(OLD, NEW, json.dumps(record).encode()))["update.base"], o.PASS)

    def test_simultaneous_inventory_references_are_ambiguous(self):
        for direct in (OLD_ROOT, NEW_ROOT):
            for derived in (OLD_ROOT, NEW_ROOT):
                record = json.loads(inventory(system=direct))
                value = record["inventory"]["facts"]["nix"]["value"]
                value["nixos"]["referenced_system_generation"] = 1
                value["retained_system_generations"]["generations"][0]["store_path_sha256"] = sha(derived)
                both = json.dumps(record).encode()
                with self.subTest(direct=direct, derived=derived):
                    assessed = update.assess(OLD, NEW, both, both)
                    self.assertEqual(outcomes(assessed)["update.base"], o.UNKNOWN)
                    self.assertEqual(outcomes(assessed)["update.applied"], o.UNKNOWN)

    def test_malformed_generation_identity_is_not_a_reference(self):
        for number, row_number in ((True, 1), (0, 0), (-1, -1), (10**10, 10**10), (1, True), (1, 1.0)):
            record = json.loads(inventory(system=None))
            value = record["inventory"]["facts"]["nix"]["value"]
            value["nixos"]["referenced_system_generation"] = number
            generation = value["retained_system_generations"]["generations"][0]
            generation["generation"] = row_number
            generation["store_path_sha256"] = sha(OLD_ROOT)
            with self.subTest(number=number, row_number=row_number):
                self.assertEqual(outcomes(update.assess(OLD, NEW, json.dumps(record).encode()))["update.base"],
                                 o.UNKNOWN)

    def test_duplicate_generation_rows_remain_ambiguous(self):
        record = json.loads(inventory(system=None))
        value = record["inventory"]["facts"]["nix"]["value"]
        value["nixos"]["referenced_system_generation"] = 1
        generations = value["retained_system_generations"]["generations"]
        generations[0]["store_path_sha256"] = sha(OLD_ROOT)
        for duplicate in ({"generation": True, "state": "observed", "store_path_sha256": sha(OLD_ROOT)},
                          {"generation": 1, "state": "ambiguous"}):
            with self.subTest(duplicate=duplicate):
                generations.append(duplicate)
                self.assertEqual(outcomes(update.assess(OLD, NEW, json.dumps(record).encode()))["update.base"],
                                 o.UNKNOWN)
                generations.pop()

    def test_applied_binding(self):
        self.assertEqual(outcomes(update.assess(OLD, NEW, inventory(), inventory(system=NEW_ROOT)))["update.applied"],
                         o.PASS)
        self.assertEqual(outcomes(update.assess(OLD, NEW, inventory(), inventory()))["update.applied"], o.FAIL)

    def test_platform_layer_requires_hardware_and_never_hides_a_result(self):
        kernel, cuda = store("linux-6.6.50", "h"), store("cudatoolkit-12.6", "j")
        new = export({NEW_ROOT: entry([LIBC, kernel, cuda]), LIBC: entry([]), kernel: entry([]), cuda: entry([])})
        result = update.assess(OLD, new, inventory())
        self.assertEqual(validate(result, SCHEMA), [])
        self.assertEqual(result["platform_layers"], {"kernel": 1, "bootloader": 0, "firmware": 0, "nvidia": 1})
        self.assertEqual(result["requires_hardware"], ["update.platform_layers"])
        self.assertEqual(result["overall"], o.PASS)

    def test_json_format_2_is_read_and_other_wrappers_refused(self):
        def wrap(paths, **changed):
            doc = {"info": {path[11:]: entry for path, entry in json.loads(paths).items()},
                   "storeDir": "/nix/store", "version": 2}
            doc.update(changed)
            return json.dumps(doc).encode("utf-8")
        self.assertEqual(update.assess(wrap(OLD), wrap(NEW), inventory())["delta"],
                         update.assess(OLD, NEW, inventory())["delta"])
        for bad in (wrap(NEW, version=3), wrap(NEW, version="2"), wrap(NEW, version=True),
                    wrap(NEW, storeDir="/gnu/store"), wrap(NEW, info=[]), wrap(NEW, extra=1)):
            with self.subTest(bad=bad[-40:]), self.assertRaises(update.Refused):
                update.assess(OLD, bad)

    def test_an_entry_that_contradicts_its_export_is_refused(self):
        def wrap(paths, **changed):
            info = {path[11:]: dict(entry, storeDir="/nix/store", version=2) for path, entry in json.loads(paths).items()}
            info[NEW_ROOT[11:]].update(changed)
            return json.dumps({"info": info, "storeDir": "/nix/store", "version": 2}).encode("utf-8")

        def keyed(**changed):
            info = {path: dict(entry, storeDir="/nix/store", version=1) for path, entry in json.loads(NEW).items()}
            info[NEW_ROOT].update(changed)
            return json.dumps(info).encode("utf-8")
        for whole in (wrap(NEW), wrap(NEW, path=NEW_ROOT), keyed(), keyed(path=NEW_ROOT)):
            self.assertEqual(update.assess(OLD, whole, inventory())["delta"],
                             update.assess(OLD, NEW, inventory())["delta"])
        shared = ({"storeDir": "/gnu/store"}, {"storeDir": None}, {"version": 3}, {"version": "x"}, {"version": True},
                  {"version": 2.0}, {"path": OLD_ROOT}, {"path": None})
        for bad in ([wrap(NEW, **c) for c in shared + ({"version": 1},)]
                    + [keyed(**c) for c in shared + ({"version": 2},)]):
            with self.subTest(bad=bad[:80]), self.assertRaises(update.Refused):
                update.assess(OLD, bad, inventory())

    def changed_export(self, raw, path, **fields):
        data = json.loads(raw)
        data[path].update(fields)
        return export(data)

    def changed_inventory(self, *keys, value, nix=True):
        record = json.loads(inventory())
        target = record["inventory"]["facts"]["nix"]["value"] if nix else record["inventory"]
        for key in keys[:-1]:
            target = target[key]
        target[keys[-1]] = value
        return json.dumps(record).encode("utf-8")

    def test_zero_size_is_unknown_as_nix_writes_it(self):
        result = update.assess(OLD, self.changed_export(NEW, APP2, narSize=0), inventory())
        self.assertIsNone(result["delta"]["added_declared_bytes"])
        self.assertEqual(outcomes(result)["update.staging_space"], o.UNKNOWN)
        # Not a contradiction of the size the other export knows.
        update.assess(self.changed_export(OLD, LIBC, narSize=0), NEW, inventory())

    def test_nar_hashes_of_a_common_path_must_agree_in_any_spelling(self):
        # One digest in the spellings `nix hash convert` printed for it.
        same = ("sha256-jZtwf5p+rQgy9cBPpL5qC2hB4yn618VYb5+HPHKu64A=",
                "sha256:jZtwf5p+rQgy9cBPpL5qC2hB4yn618VYb5+HPHKu64A=",
                "sha256:107bmrr3r1wzdxccbmzs57il2s0bdaza8ky0ylr0ibbyk9zp16wd",
                "sha256:8d9b707f9a7ead0832f5c04fa4be6a0b6841e329fad7c5586f9f873c72aeeb80", None)
        for first in same:
            for second in same:
                with self.subTest(first=first, second=second):
                    result = update.assess(self.changed_export(OLD, LIBC, narHash=first),
                                           self.changed_export(NEW, LIBC, narHash=second), inventory())
                    self.assertEqual(result["overall"], o.PASS)
        other = "sha256-" + "A" * 43 + "="
        for first in same[:4]:
            with self.subTest(first=first), self.assertRaises(update.Refused):
                update.assess(self.changed_export(OLD, LIBC, narHash=first),
                              self.changed_export(NEW, LIBC, narHash=other), inventory())
        for bad in ("garbage", "", 1, [], {}, "sha256-", "sha256:" + "z" * 52, "sha256:" + "e" * 52,
                    "sha256:" + "A" * 64, "sha512-" + "A" * 86 + "==", "sha256-" + "A" * 44):
            with self.subTest(bad=bad), self.assertRaises(update.Refused):
                update.assess(OLD, self.changed_export(NEW, APP2, narHash=bad), inventory())

    def test_an_export_nix_could_not_have_written_is_refused(self):
        x, y = store("x", "h"), store("y", "i")
        circle = {x: entry([y]), y: entry([x])}
        for name, bad in (("not valid", self.changed_export(NEW, APP2, valid=False)),
                          ("shared hash", export(dict(json.loads(NEW), **{store("other", "g"): entry([])}))),
                          ("circle", export(dict(json.loads(NEW), **circle))),
                          ("signature", self.changed_export(NEW, APP2, signatures=["cache.example-1:x"])),
                          ("no signature", self.changed_export(NEW, APP2, signatures=["cache.example-1:="]))):
            with self.subTest(name=name):
                with self.assertRaises(update.Refused):
                    update.assess(OLD, bad, inventory())
                with self.assertRaises(update.Refused):
                    update.assess(bad, NEW, inventory())
        itself = self.changed_export(NEW, APP2, references=[LIBC, APP2], valid=True,
                                     signatures=["cache.example-1:" + "A" * 86])
        self.assertEqual(update.assess(OLD, itself, inventory())["overall"], o.PASS)

    def test_rollback_needs_every_generation_row_whole_and_distinct(self):
        row = {"generation": 1, "state": "observed", "store_path_sha256": "0" * 64}
        for rows in ([None], [row, row], [row, None], [dict(row, state="denied")], [dict(row, generation=0)],
                     [dict(row, generation=True)], [dict(row, generation="1")], [dict(row, store_path_sha256=None)],
                     [dict(row, store_path_sha256="0" * 63)], [row, dict(row, generation=2, state="ambiguous")], []):
            with self.subTest(rows=rows):
                got = outcomes(update.assess(OLD, NEW, self.changed_inventory(
                    "retained_system_generations", "generations", value=rows)))
                self.assertEqual(got["update.rollback"], o.UNKNOWN)

    def test_inventory_fields_that_disagree_leave_the_check_unknown(self):
        for check, keys, value in (("base", ("nixos", "active_system_state"), "denied"),
                                   ("base", ("nixos", "active_system_state"), None),
                                   ("staging_space", ("staging_space", "nix"), {"state": "denied"}),
                                   ("staging_space", ("staging_space", "nix"), None),
                                   ("staging_space", ("staging_space", "store", "available_bytes"), 2 ** 53)):
            with self.subTest(keys=keys, value=value):
                got = outcomes(update.assess(OLD, NEW, self.changed_inventory(*keys, value=value)))
                self.assertEqual(got["update." + check], o.UNKNOWN)

    def test_an_inventory_with_a_sign_of_a_container_says_nothing_of_the_board(self):
        for keys, value in ((("context",), "container"), (("context",), None),
                            (("facts", "container", "value"), True), (("facts", "container", "value"), None),
                            (("facts", "container"), None),
                            # A Kubernetes or LXC control-group path with no marker file reads this way.
                            (("facts", "nix", "value", "scope", "scope"), "ambiguous"),
                            (("facts", "nix", "value", "scope", "scope"), "container"),
                            (("facts", "nix", "value", "scope"), None)):
            with self.subTest(keys=keys, value=value):
                record = self.changed_inventory(*keys, value=value, nix=False)
                got = outcomes(update.assess(OLD, NEW, record, record))
                for check in ("staging_space", "rollback", "cache_keys", "base", "applied"):
                    self.assertEqual(got["update." + check], o.UNKNOWN, check)

    def test_names_found_in_a_real_system_closure(self):
        # From a nixos-unstable system closure exported on 2026-12-24: an NVMe library is not an NVIDIA component.
        for name, layer in (("libnvme-1.16.2", None), ("util-linux-2.42.4-bin", None), ("linux-headers-7.3", None),
                            ("linux-pam-1.7.3-man", None), ("linux-6.18.68-modules", "kernel"),
                            ("initrd-linux-6.18.68", "kernel"), ("grub-2.14", "bootloader"),
                            ("firmware", "firmware")):
            with self.subTest(name=name):
                layers = update._layers([name])
                self.assertEqual([key for key, count in layers.items() if count], [layer] if layer else [])

    def test_only_libnvme_is_excluded_from_the_nvidia_library_names(self):
        for name in ("libnvme", "libnvme-1.16.2", "libnvme1"):
            self.assertEqual(update._layers([name])["nvidia"], 0, name)
        for name in ("libnvinfer-10.3.0", "libnvidia-container", "libnvvpi3", "libnvjpeg", "libnvjitlink",
                     "libnvfatbin", "libnvptxcompiler", "libnvscibuf", "libnvmedia", "libnvmm"):
            self.assertEqual(update._layers([name])["nvidia"], 1, name)

    def test_missing_inventory_wording(self):
        base = next(c for c in update.assess(OLD, NEW)["checks"] if c["id"] == "update.base")
        self.assertEqual(base["summary"], "No inventory taken before the update was supplied.")

    def test_linux_pam_is_not_a_kernel(self):
        new = export({NEW_ROOT: entry([store("linux-pam-1.6.1", "h")]), store("linux-pam-1.6.1", "h"): entry([])})
        self.assertEqual(update.assess(OLD, new)["platform_layers"]["kernel"], 0)

    def test_no_input_name_reaches_the_result(self):
        text = json.dumps(update.assess(OLD, NEW, inventory()))
        for name in ("nixos-system-board", "glibc", "app-1", "cache.example"):
            self.assertNotIn(name, text)

    def test_deterministic(self):
        self.assertEqual(json.dumps(update.assess(OLD, NEW, inventory())),
                         json.dumps(update.assess(OLD, NEW, inventory())))

    def test_array_form_and_bare_names(self):
        array = json.dumps([dict(entry([]), path=LIBC), dict(entry([LIBC[11:]]), path=NEW_ROOT)]).encode()
        self.assertEqual(update.assess(OLD, array)["delta"]["added"], 1)

    def test_refusals(self):
        duplicate = b'{"%s": {"references": []}, "%s": {"references": []}}' % (LIBC.encode(), LIBC.encode())
        for bad in (b"{}", b"[1]", b"{not json", duplicate,
                    export({LIBC: {"references": "x"}}), export({"/tmp/x": entry([])}),
                    export({LIBC: entry([], signatures=("no-colon",))}),
                    export({LIBC: entry([LIBC, LIBC])})):
            with self.subTest(bad=bad[:30]), self.assertRaises(update.Refused):
                update.assess(OLD, bad)
        with self.assertRaises(update.Refused):
            update.assess(OLD, NEW, b'{"inventory": {}}')
        with self.assertRaises(update.Refused):
            update.assess(OLD, b"busybox cortexa57 1.36\n")


OLD_MANIFEST = b"busybox cortexa57 1.36.1-r0\nmyapp cortexa57 1.0-r0\nkernel-image-5.15 jetson_orin 5.15.148-r0\n"


def clients(config="observed", largest=2, declared=True, state="observed", slots=2, bootable=2, alternatives=1,
            version=2, detected=("rauc",), container=False, context="unestablished",
            nix_scope="unestablished", **extra):
    rauc = {"config": config, "slots": slots, "bootable_slots": bootable, "largest_bootable_class": largest,
            "booted_slot": {"state": state, "declared_in_config": declared, "alternatives": alternatives}, **extra}
    section = {"schema_version": version, "scope": "fixture", "detected": detected,
               "clients": {"rauc": rauc, "swupdate": dict.fromkeys(("sw_versions", "hwrevision", "config"), "missing"),
                           "mender": dict.fromkeys(("artifact_info", "config", "device_type"), "missing")}}
    return json.dumps({"inventory": {"context": context, "facts": {
        "container": {"value": container}, "nix": {"value": {"scope": {"scope": nix_scope}}}}},
                       "update_clients": section}).encode("utf-8")


class YoctoUpdateTests(unittest.TestCase):
    def test_application_change(self):
        new = OLD_MANIFEST.replace(b"myapp cortexa57 1.0-r0", b"myapp cortexa57 1.1-r0") + b"extra all 1:2.0-r1\n"
        result = update.assess(OLD_MANIFEST, new)
        self.assertEqual(validate(result, SCHEMA), [])
        self.assertEqual(result["kind"], update.YOCTO)
        self.assertEqual(result["delta"], {"added": 1, "removed": 0, "changed": 1, "unchanged": 2,
                                           "added_declared_bytes": None})
        self.assertEqual(outcomes(result), {"update.staging_space": o.UNKNOWN, "update.rollback": o.UNKNOWN,
                                            "update.platform_layers": o.PASS})
        self.assertEqual(result["overall"], o.UNKNOWN)
        self.assertNotIn("myapp", json.dumps(result))

    def test_kernel_and_nvidia_change_requires_hardware(self):
        new = (OLD_MANIFEST.replace(b"5.15.148-r0", b"5.15.185-r0") + b"tensorrt-core armv8a 10.3.0-r0\n"
               b"tegra-firmware jetson_orin 36.4.4-r0\n")
        result = update.assess(OLD_MANIFEST, new)
        self.assertEqual(result["platform_layers"], {"kernel": 1, "bootloader": 0, "firmware": 1, "nvidia": 1})
        self.assertEqual(outcomes(result)["update.platform_layers"], o.REQUIRES_HARDWARE)

    def test_refusals(self):
        for bad in (b"", b"\n\n", b"busybox cortexa57\n", b"a b c d\n", b"busybox x 1\nbusybox y 2\n",
                    "caf\u00e9 x 1\n".encode("utf-8"), b"bad\x1bname x 1\n"):
            with self.subTest(bad=bad), self.assertRaises(update.Refused):
                update.assess(OLD_MANIFEST, bad)
        with self.assertRaises(update.Refused):
            update.assess(OLD_MANIFEST, OLD_MANIFEST, inventory())
        with self.assertRaises(update.Refused):
            update.assess(OLD_MANIFEST, OLD_MANIFEST, clients(), clients())
        without_nix = json.loads(clients())
        del without_nix["inventory"]["facts"]["nix"]
        with self.assertRaises(update.Refused):
            update.assess(OLD, NEW, json.dumps(without_nix).encode("utf-8"))

    def test_manifest_rejects_non_line_control_whitespace(self):
        for control in (b"\x0b", b"\x0c", b"\r", b"\x1c", b"\x1d", b"\x1e", b"\x1f"):
            for bad in (b"example" + control + b"all 1.0\n",
                        b"example all 1.0" + control,
                        b"example all 1.0\n" + control + b" \n"):
                with self.subTest(bad=bad), self.assertRaises(update.Refused):
                    update.assess(OLD_MANIFEST, bad)

    def test_manifest_keeps_normal_line_and_field_whitespace(self):
        for raw in (b"example all 1.0\n", b"example\tall\t1.0\r\n",
                    b"  example  all  1.0  \n\t\n"):
            with self.subTest(raw=raw):
                self.assertEqual(update.parse_manifest(raw, "manifest"), {"example": ("all", "1.0")})

    def test_a_manifest_cut_short_is_refused(self):
        whole = b"base-files all 1.0\nlinux-image arm64 6.6.12\n"
        for size in (len(whole) - 1, len(whole) - 3, len(b"base-files all 1.")):
            with self.subTest(size=size), self.assertRaises(update.Refused):
                update.assess(b"base-files all 1.0\n", whole[:size])

    def test_rollback_from_rauc_slot_evidence(self):
        def rollback(record):
            return outcomes(update.assess(OLD_MANIFEST, OLD_MANIFEST, record))["update.rollback"]
        self.assertEqual(rollback(clients()), o.PASS)
        self.assertEqual(rollback(clients(state="declared")), o.PASS)
        for changed in (dict(config="ambiguous"), dict(config="missing"), dict(largest=1), dict(largest=None),
                        dict(largest=True), dict(declared=False), dict(declared=None), dict(state="missing"),
                        dict(state="ambiguous"),
                        # Another version of the record, or one that does not agree with itself.
                        dict(version=1), dict(version=3), dict(version=True), dict(version="2"), dict(version=None),
                        dict(detected=()), dict(detected=None), dict(unexpected=1),
                        dict(detected=("mender", "rauc")), dict(detected=("rauc", "rauc")),
                        dict(container=True), dict(container=None), dict(container=0),
                        dict(nix_scope="ambiguous"), dict(nix_scope=None),
                        dict(context="container"), dict(context=None),
                        dict(slots=None), dict(slots=1), dict(slots=0), dict(slots=-2), dict(slots=True), dict(slots=2.0),
                        dict(slots="2"), dict(slots=65, bootable=2), dict(slots=10**30, bootable=10**30, largest=10**30),
                        dict(bootable=None), dict(bootable=1), dict(bootable=3), dict(largest=3), dict(largest=2, bootable=1),
                        dict(alternatives=0), dict(alternatives=2), dict(alternatives=True), dict(alternatives=None),
                        dict(alternatives=-1), dict(alternatives=10**30)):
            with self.subTest(changed=changed):
                self.assertEqual(rollback(clients(**changed)), o.UNKNOWN)
        self.assertEqual(rollback(json.dumps({"update_clients": {"clients": {}}}).encode()), o.UNKNOWN)
        record = json.loads(clients())
        section = record["update_clients"]
        for holder in (record, section, section["clients"], section["clients"]["rauc"],
                       section["clients"]["rauc"]["booted_slot"], section["clients"]["swupdate"]):
            for lost in list(holder):
                if holder is record and lost == "update_clients" or holder is section and lost == "clients":
                    continue  # Refused as not such a record, tested above.
                with self.subTest(lost=lost):
                    kept = holder.pop(lost)
                    self.assertEqual(rollback(json.dumps(record).encode()), o.UNKNOWN)
                    holder[lost] = kept
        self.assertEqual(rollback(json.dumps(record).encode()), o.PASS)
        section["clients"]["mender"]["config"] = "private"
        self.assertEqual(rollback(json.dumps(record).encode()), o.UNKNOWN)
        result = update.assess(OLD_MANIFEST, OLD_MANIFEST, clients())
        self.assertEqual(validate(result, SCHEMA), [])
        self.assertEqual(outcomes(result)["update.staging_space"], o.UNKNOWN)


class UpdateCliTests(unittest.TestCase):
    def run_cli(self, files, *extra):
        with tempfile.TemporaryDirectory() as tmp:
            argv = ["update"]
            for flag, data in files.items():
                path = Path(tmp) / flag.strip("-")
                if data is not None:
                    path.write_bytes(data)
                argv += [flag, str(path)]
            out, err = io.StringIO(), io.StringIO()
            code = cli.main(argv + list(extra), out=out, err=err)
        return code, out.getvalue(), err.getvalue()

    def test_exit_codes(self):
        code, out, _ = self.run_cli({"--from": OLD, "--to": NEW, "--inventory": inventory()}, "--strict")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["format"], update.FORMAT)
        self.assertEqual(self.run_cli({"--from": OLD, "--to": NEW})[0], 0)
        self.assertEqual(self.run_cli({"--from": OLD, "--to": NEW}, "--strict")[0], 3)
        self.assertEqual(self.run_cli({"--from": OLD, "--to": NEW, "--inventory": inventory(available=1)})[0], 1)

    def test_refusal_prints_no_assessment(self):
        for files in ({"--from": OLD, "--to": None}, {"--from": OLD, "--to": b"{}"},
                      {"--from": OLD, "--to": OLD_MANIFEST}):
            code, out, err = self.run_cli(files)
            self.assertEqual((code, out), (2, ""))
            self.assertIn("no assessment was produced", err)

    def test_malformed_manifest_control_prints_no_assessment(self):
        code, out, err = self.run_cli({"--from": OLD_MANIFEST,
                                       "--to": b"example\x0b all 1.0\n"})
        self.assertEqual((code, out), (2, ""))
        self.assertIn("no assessment was produced", err)

    def test_conflicting_common_path_prints_no_assessment(self):
        alpha = store("alpha", "a")
        before = export({alpha: entry([], 10, signatures=())})
        after = export({alpha: entry([], 11, signatures=())})
        code, out, err = self.run_cli({"--from": before, "--to": after})
        self.assertEqual((code, out), (2, ""))
        self.assertIn("no assessment was produced", err)
        self.assertNotIn(alpha, err)

    def test_published_example_matches(self):
        example = ROOT / "examples" / "update"
        result = update.assess_files(example / "current.json", example / "candidate.json",
                                     example / "inventory-before.json")
        self.assertEqual(json.loads((example / "assessment.json").read_text(encoding="utf-8")), result)
        self.assertEqual(validate(result, SCHEMA), [])


if __name__ == "__main__":
    unittest.main()
