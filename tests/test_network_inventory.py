import io
import json
import unittest
from unittest.mock import patch

from egrit_preflight import cli
from egrit_preflight.network import HOSTS, check_network_hosts
from egrit_preflight.runner import CmdResult
from egrit_preflight.inventory import collect_inventory
from tests.test_context import ContainerCase, hooks_2026_12_04
from tests.fakes import FakeRunner


class NetworkTests(unittest.TestCase):
    def test_bounded_fixed_hosts_and_redacted_results(self):
        calls = []
        def runner(argv, timeout):
            calls.append((argv, timeout))
            return {
                HOSTS[0]: CmdResult(argv, 0, "200\n"),
                HOSTS[1]: CmdResult(argv, 0, "403\n"),
                HOSTS[2]: CmdResult(argv, 124, timed_out=True),
                HOSTS[3]: CmdResult(argv, 1, stderr="private error"),
            }[argv[-1]]
        fact = check_network_hosts(runner)
        self.assertEqual([argv[-1] for argv, _ in calls], list(HOSTS))
        self.assertTrue(all(timeout == 5 and argv[1:3] == ["-I", "-c"] for argv, timeout in calls))
        self.assertEqual([v["http_status"] for v in fact["value"].values()], [200, 403, None, None])
        self.assertNotIn("private error", str(fact))

    def test_only_complete_exact_https_status_receipts_are_observed(self):
        bad_receipts = (
            CmdResult([], 0, "200\n", not_found=True),
            CmdResult([], False, "200\n"),
            CmdResult([], 0.0, "200\n"),
            CmdResult([], 0, "200\n", timed_out=None),
            CmdResult([], 0, "200\n", truncated=None),
            CmdResult([], 0, "200\n", not_found=0),
            CmdResult([], 0, " 200\n"),
            CmdResult([], 0, "200 \n"),
            CmdResult([], 0, "200\v"),
            CmdResult([], 0, "\n200\n"),
            CmdResult([], 0, "200\n\n"),
            CmdResult([], 0, None),
            CmdResult([], 0, b"200\n"),
            CmdResult([], 0, "200\n", truncated=True),
            CmdResult([], 124, "200\n", timed_out=True),
        )
        for receipt in bad_receipts:
            with self.subTest(receipt=receipt):
                fact = check_network_hosts(lambda argv, timeout: receipt)
                self.assertEqual(set(fact["value"]), set(HOSTS))
                for finding in fact["value"].values():
                    self.assertIsNone(finding["http_status"])
                    reason = "request timed out" if receipt.timed_out is True else "HTTPS response not established"
                    self.assertEqual(finding["reason"], reason)

        for stdout, expected in (("200", 200), ("403\n", 403), ("503\r\n", 503)):
            with self.subTest(stdout=stdout):
                result = check_network_hosts(lambda argv, timeout: CmdResult(argv, 0, stdout))
                self.assertEqual([v["http_status"] for v in result["value"].values()], [expected] * len(HOSTS))

    def test_inventory_default_never_invokes_probe(self):
        with ContainerCase() as root, patch("egrit_preflight.inventory.check_network_hosts") as probe:
            facts = collect_inventory(FakeRunner([]), root, context_hooks=hooks_2026_12_04())["inventory"]["facts"]
            probe.assert_not_called()
            self.assertNotIn("network", facts)

    def test_inventory_opt_in(self):
        with ContainerCase() as root, patch("egrit_preflight.inventory.check_network_hosts", wraps=check_network_hosts) as probe:
            facts = collect_inventory(FakeRunner([]), root, check_network=True,
                                      context_hooks=hooks_2026_12_04())["inventory"]["facts"]
            probe.assert_called_once()
            self.assertEqual(facts["network"]["scope"], "environment")
            self.assertEqual(set(facts["network"]["value"]), set(HOSTS))

    def test_cli_default_and_invalid_combinations_never_probe(self):
        runner = FakeRunner([])
        with patch("egrit_preflight.inventory.check_network_hosts",
                   side_effect=AssertionError("unexpected network probe")) as probe:
            out = io.StringIO()
            self.assertEqual(cli.main(["device", "--inventory", "--json"], out=out, runner=runner), 0)
            self.assertNotIn("network", json.loads(out.getvalue())["inventory"]["facts"])
            for args in (["device", "--check-network"],
                         ["device", "--observe", "--check-network"],
                         ["device", "--observe", "--inventory", "--check-network"]):
                with self.subTest(args=args):
                    self.assertEqual(cli.main(args, out=io.StringIO(), err=io.StringIO(), runner=runner), 2)
            probe.assert_not_called()

    def test_cli_opt_in_uses_only_fixed_hosts(self):
        runner = FakeRunner([])
        out = io.StringIO()
        self.assertEqual(cli.main(["device", "--inventory", "--check-network", "--json"],
                                  out=out, runner=runner), 0)
        self.assertEqual(set(json.loads(out.getvalue())["inventory"]["facts"]["network"]["value"]), set(HOSTS))
        self.assertEqual([call[-1] for call in runner.calls if call[1:3] == ["-I", "-c"]], list(HOSTS))
