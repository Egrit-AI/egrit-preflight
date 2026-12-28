import io
import json
import unittest
from dataclasses import replace
from unittest.mock import patch

from egrit_preflight import cli
from egrit_preflight.network import HOSTS, TIMEOUT, _PROBE, check_network_hosts
from sys import executable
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
                fact = check_network_hosts(lambda argv, timeout: replace(receipt, argv=list(argv)))
                self.assertEqual(set(fact["value"]), set(HOSTS))
                for finding in fact["value"].values():
                    self.assertIsNone(finding["http_status"])
                    reason = "request timed out" if receipt.timed_out is True else "HTTPS response not established"
                    self.assertEqual(finding["reason"], reason)

        for stdout, expected in (("200", 200), ("403\n", 403), ("503\r\n", 503)):
            with self.subTest(stdout=stdout):
                result = check_network_hosts(lambda argv, timeout: CmdResult(argv, 0, stdout))
                self.assertEqual([v["http_status"] for v in result["value"].values()], [expected] * len(HOSTS))

    def test_https_status_and_timeout_require_a_bound_request_receipt(self):
        cases = (
            "absent", "wrong_host", "wrong_executable", "wrong_script", "wrong_isolation", "extra_arg",
            "empty_args", "nontext_args", "mutation", "nontext_stderr", "timeout_wrong_host",
            "timeout_wrong_code", "timeout_truncated", "timeout_missing", "tuple", "success",
            "auth_denied", "server_error", "timeout", "ordinary_failure",
        )
        for variant in cases:
            with self.subTest(variant=variant):
                calls = []
                def runner(argv, timeout):
                    calls.append((tuple(argv), timeout))
                    host = argv[-1]
                    # Independent successful sibling statuses must survive the malformed first receipt.
                    status = "200\n" if host == HOSTS[0] else "204\n"
                    receipt = CmdResult(list(argv), 0, status)
                    if host != HOSTS[0]:
                        return receipt
                    if variant == "absent":
                        return None
                    if variant == "wrong_host":
                        receipt.argv[-1] = HOSTS[1]
                    elif variant == "wrong_executable":
                        receipt.argv[0] = "/unrelated"
                    elif variant == "wrong_script":
                        receipt.argv[3] = "unrelated synthetic script"
                    elif variant == "wrong_isolation":
                        receipt.argv[1] = "-O"
                    elif variant == "extra_arg":
                        receipt.argv.append("unrelated")
                    elif variant == "empty_args":
                        receipt.argv = []
                    elif variant == "nontext_args":
                        receipt.argv[-1] = None
                    elif variant == "mutation":
                        argv[-1] = HOSTS[1]
                        receipt.argv = argv
                    elif variant == "nontext_stderr":
                        receipt.stderr = b"unavailable"
                    elif variant.startswith("timeout"):
                        receipt = CmdResult(list(argv), 124, stderr="private diagnostic", timed_out=True)
                        if variant == "timeout_wrong_host":
                            receipt.argv[-1] = HOSTS[1]
                        elif variant == "timeout_wrong_code":
                            receipt.returncode = 0
                        elif variant == "timeout_truncated":
                            receipt.truncated = True
                        elif variant == "timeout_missing":
                            receipt.not_found = True
                    elif variant == "tuple":
                        receipt.argv = tuple(argv)
                    elif variant == "auth_denied":
                        receipt.stdout = "403\n"
                    elif variant == "server_error":
                        receipt.stdout = "503\r\n"
                    elif variant == "ordinary_failure":
                        receipt.returncode, receipt.stderr = 1, "private diagnostic"
                    return receipt

                fact = check_network_hosts(runner)
                expected = {"tuple": 200, "success": 200, "auth_denied": 403, "server_error": 503}.get(variant)
                reason = (None if expected is not None else "request timed out" if variant == "timeout"
                          else "HTTPS response not established")
                self.assertEqual(fact["value"][HOSTS[0]], {"http_status": expected, "reason": reason})
                self.assertEqual([fact["value"][host]["http_status"] for host in HOSTS[1:]], [204] * 3)
                self.assertEqual(calls, [((executable, "-I", "-c", _PROBE, host), TIMEOUT) for host in HOSTS])
                self.assertNotIn("private diagnostic", json.dumps(fact))
                self.assertNotIn("unrelated synthetic script", json.dumps(fact))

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
