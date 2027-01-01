"""Offline controls for the board kit's trtexec summary reader."""

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from tests.test_kit_hosted import measure


LATENCY = ("[I] Latency: min = 1.5 ms, max = 4.0 ms, mean = 1.9 ms, "
           "median = 1.8 ms, percentile(95%) = 2.6 ms\n")


class MeasureSummary(unittest.TestCase):
    def test_an_unusable_throughput_line_keeps_independent_latency(self):
        report = measure.parse_trtexec("[I] Throughput: 1..5 qps\n" + LATENCY)
        self.assertEqual(report, {
            "latency_milliseconds": {"min": 1.5, "max": 4.0, "mean": 1.9, "median": 1.8, "p95": 2.6},
        })

    def test_an_unusable_latency_line_keeps_independent_throughput(self):
        report = measure.parse_trtexec("[I] Throughput: .5 qps\n" + LATENCY.replace("mean = 1.9", "mean = ."))
        self.assertEqual(report, {"throughput_qps": 0.5})
        self.assertEqual(measure.parse_trtexec("Throughput: 0. qps\n"), {"throughput_qps": 0.0})

    def test_metrics_outside_float_range_are_unavailable(self):
        oversized = "9" * 310
        report = measure.parse_trtexec(f"Throughput: {oversized} qps\n" + LATENCY.replace("1.5", oversized))
        self.assertEqual(report, {})

    @unittest.skipUnless(sys.platform.startswith("linux"), "samples /proc")
    def test_malformed_summary_keeps_the_child_exit_log_and_record(self):
        log = "Throughput: . qps\n" + LATENCY.replace("1.5 ms", "1..5 ms")
        child = [sys.executable, "-c", f"import sys; print({log!r}, end=''); sys.exit(7)"]
        with tempfile.TemporaryDirectory() as temp, patch.object(measure.shutil, "which", return_value=None):
            result = measure.measure(child, temp, "fixture", interval=0.02, readers=False)
            self.assertEqual((Path(temp) / "fixture.log").read_text(), log)
            self.assertEqual(json.loads((Path(temp) / "fixture.json").read_text()), result)
        self.assertEqual(result["exit"], 7)
        self.assertIsNone(result["figures"]["throughput"]["value"])
        self.assertIsNone(result["figures"]["latency"]["value"])
