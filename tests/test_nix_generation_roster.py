"""Inert Nix generation directory fixtures; no real filesystem or Nix access."""
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from egrit_preflight import nix


def scan(names):
    root = Path("/synthetic")
    target = "/nix/store/" + "a" * 32 + "-synthetic"
    descriptors = [90, 91, 92, 93, 94]
    with patch.object(nix, "_open_space_directory",
                      side_effect=[(fd, None) for fd in descriptors]), \
            patch.object(nix.os, "scandir",
                         return_value=nullcontext(iter(SimpleNamespace(name=name) for name in names))) as scanner, \
            patch.object(nix.os, "readlink", return_value=target) as link, \
            patch.object(nix.os, "close") as close:
        # Treat the injected operations as supported as the real equivalents
        # are not called; this is the CPU-only path on any test host.
        with patch.object(nix.os, "supports_fd", {scanner}), \
                patch.object(nix.os, "supports_dir_fd", {nix.os.open, link}), \
                patch.object(nix.os, "O_DIRECTORY", 65536, create=True), \
                patch.object(nix.os, "O_NOFOLLOW", 131072, create=True):
            receipt = nix.inspect_system_generations(root)
    return receipt, [call.args[0] for call in link.call_args_list], [call.args[0] for call in close.call_args_list]


class GenerationRoster(unittest.TestCase):
    def test_repeated_generation_names_make_whole_roster_ambiguous(self):
        for names in (("system-1-link", "system-1-link"),
                      ("system-9-link", "system-1-link", "other-entry", "system-9-link"),
                      ("system-12-link", "system-5-link", "system-5-link", "system-1-link")):
            with self.subTest(names=names):
                receipt, reads, closed = scan(names)
                self.assertEqual(receipt, {"scope": "alternate-root-profile-links", "state": "ambiguous",
                                           "generations": None})
                self.assertEqual(reads, [])
                self.assertEqual(closed, [90, 94, 93, 92, 91])

    def test_distinct_generation_names_sort_numerically_despite_unrelated_names(self):
        receipt, reads, closed = scan(("system-10-link", "notes", "system-2-link", "notes"))
        self.assertEqual(receipt["state"], "observed")
        self.assertEqual([item["generation"] for item in receipt["generations"]], [2, 10])
        self.assertEqual(reads, ["system-2-link", "system-10-link"])
        self.assertEqual(closed, [90, 94, 93, 92, 91])

    def test_missing_roster_and_malformed_labels_remain_distinct(self):
        self.assertEqual(scan([])[0]["generations"], [])
        receipt, reads, _ = scan(("system-1-link", "system-01-link"))
        self.assertEqual(receipt["state"], "malformed")
        self.assertIsNone(receipt["generations"])
        self.assertEqual(reads, [])

    def test_selected_root_handle_closes_when_nix_child_cannot_be_opened(self):
        for state in ("missing", "denied", "ambiguous", "error"):
            with self.subTest(state=state), patch.object(nix, "_open_space_directory",
                     side_effect=[(90, None), (None, state)]) as opened, patch.object(nix.os, "close") as close:
                self.assertEqual(nix._open_nix_directory("/synthetic", 123), (None, state))
                self.assertEqual(opened.call_args_list[0].args, (Path("/synthetic"), 123))
                self.assertEqual(opened.call_args_list[1].args, ("nix", 123))
                self.assertEqual(opened.call_args_list[1].kwargs, {"dir_fd": 90})
                close.assert_called_once_with(90)
