"""The board kit on a board you do not control: every command has a block, measurements name their instrument, and
the results leave as one verifiable file. Off a Jetson, with stand-ins for trtexec and tegrastats. Not hardware."""

import contextlib
import http.server
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import unittest
from pathlib import Path

from egrit_preflight import cli

ROOT = Path(__file__).resolve().parent.parent
KIT = ROOT / "examples/kit"
SCRIPT = ROOT / "scripts/run-kit.sh"


def load(name):
    spec = importlib.util.spec_from_file_location("kit_" + name, ROOT / "scripts" / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


measure, offers, transfer = load("measure"), load("board_offers"), load("kit_transfer")
LINUX = sys.platform.startswith("linux")


class UpdateSamples(unittest.TestCase):
    def test_the_kit_copies_are_the_update_example_bytes(self):
        # The kit's sample inputs live in examples/kit; these three are copies of the update example and must not drift.
        for kit_name, source in (("update-current.json", "current.json"), ("update-candidate.json", "candidate.json"),
                                 ("update-inventory-before.json", "inventory-before.json")):
            self.assertEqual((KIT / kit_name).read_bytes(), (ROOT / "examples/update" / source).read_bytes(), kit_name)


class EveryCommandHasABlock(unittest.TestCase):
    def test_each_cli_command_is_called_by_a_block(self):
        parser = cli.build_parser() if hasattr(cli, "build_parser") else None
        text = SCRIPT.read_text()
        called = set(re.findall(r'"\$\{P\[@\]\}" ([a-z][a-z-]+)', text))
        called.update(re.findall(r'"\\\$@\\" ([a-z][a-z-]+)', text))
        if parser is not None:
            commands = set()
            for action in parser._actions:  # noqa: SLF001 - argparse has no public way to list subcommands
                if getattr(action, "choices", None) and isinstance(action.choices, dict):
                    commands.update(action.choices)
        else:
            out = io.StringIO()
            with contextlib.suppress(SystemExit), contextlib.redirect_stdout(out):
                cli.main(["--help"])
            commands = set(re.search(r"\{([a-z,-]+)\}", out.getvalue()).group(1).split(","))
        self.assertGreaterEqual(len(commands), 14)
        self.assertEqual(commands - called, set(), "a Preflight command has no block in run-kit.sh")
        self.assertIn('"${P[@]}" --version', text)


class BoardOffers(unittest.TestCase):
    def test_reports_absent_present_and_unreadable_without_importing_anything(self):
        with tempfile.TemporaryDirectory() as root:
            (Path(root) / "etc").mkdir()
            (Path(root) / "etc/nv_tegra_release").write_text("# R36 (release), REVISION: 4.7\n")
            (Path(root) / "proc").mkdir()
            (Path(root) / "proc/meminfo").write_text("MemTotal:  8000000 kB\nMemAvailable: 100 kB\n")
            lines = offers.offers(root=root, which=lambda tool: "/x/" + tool if tool == "trtexec" else None,
                                  find_spec=lambda name: object() if name == "numpy" else None)
        self.assertIn("tool trtexec: yes (/x/trtexec)", lines)
        self.assertIn("tool tegrastats: no", lines)
        self.assertIn("module numpy: yes", lines)
        self.assertIn("module tensorrt: no", lines)
        self.assertIn("path /etc/nv_tegra_release: readable", lines)
        self.assertIn("path /dev/nvhost-gpu: absent", lines)
        self.assertIn("meminfo MemTotal: 8000000 kB", lines)

    def test_a_module_lookup_that_raises_is_a_plain_no(self):
        def broken(name):
            raise ValueError(name)
        self.assertIn("module numpy: no", offers.offers(find_spec=broken))

    def test_memory_lines_require_unique_well_formed_kib_observations(self):
        with tempfile.TemporaryDirectory() as root:
            proc = Path(root) / "proc"
            proc.mkdir()
            for unusable in (
                "MemTotal: 7000000 kB\nMemTotal: 8000000 kB\n",
                "MemTotal: unavailable\nMemTotal: 8000000 kB\n",
                "MemTotal: 8000000 MB\n",
                "MemTotal: -8000000 kB\n",
                "MemTotal: ８００００００ kB\n",
            ):
                with self.subTest(unusable=unusable):
                    (proc / "meminfo").write_text(unusable + "MemAvailable:   100 kB\nSwapTotal:\t0 kB\n",
                                                  encoding="utf-8")
                    lines = offers.offers(root=root, which=lambda name: None, find_spec=lambda name: None)
                    self.assertEqual([line for line in lines if line.startswith("meminfo ")],
                                     ["meminfo MemAvailable: 100 kB", "meminfo SwapTotal: 0 kB"])


class MeasureParsing(unittest.TestCase):
    TEGRA = ("12-23-2026 16:00:00 RAM 2511/7620MB (lfb 4x4MB) SWAP 12/3810MB (cached 0MB) CPU [1%@1510,0%@1510] "
             "GR3D_FREQ 37% cpu@47.6C VDD_IN 5329mW/5100mW VDD_CPU_GPU_CV 1200mW/1100mW VDD_SOC 1500mW/1490mW")

    def test_tegrastats_fields_are_read_and_a_missing_field_is_absent_not_zero(self):
        second = self.TEGRA.replace("2511/", "2600/").replace("37%", "63%").replace("5329mW", "7000mW")
        got = measure.parse_tegrastats([self.TEGRA, second])
        self.assertEqual(got["rails_milliwatts"]["VDD_IN"], {"highest_sample": 7000, "mean": 6164.5})
        self.assertEqual(got["ram_used_megabytes"], {"highest_sample": 2600, "first": 2511})
        self.assertEqual(got["gpu_load_percent"], {"highest_sample": 63, "mean": 50.0})
        bare = measure.parse_tegrastats(["RAM 10/20MB"])
        self.assertNotIn("rails_milliwatts", bare)
        self.assertNotIn("gpu_load_percent", bare)

    def test_trtexec_summary_lines_are_read_only_when_printed(self):
        text = ("[I] Throughput: 512.25 qps\n[I] Latency: min = 1.5 ms, max = 4.0 ms, mean = 1.9 ms, "
                "median = 1.8 ms, percentile(95%) = 2.6 ms\n")
        got = measure.parse_trtexec(text)
        self.assertEqual(got["throughput_qps"], 512.25)
        self.assertEqual(got["latency_milliseconds"], {"min": 1.5, "max": 4.0, "mean": 1.9, "median": 1.8, "p95": 2.6})
        self.assertEqual(measure.parse_trtexec("engine built\n"), {})


class ResidentSamples(unittest.TestCase):
    """A missing or partly readable sample is ordinary on a board: a child ends mid-read, or a status file is refused."""

    def proc(self, root, statuses):
        for pid, text in statuses.items():
            (root / str(pid)).mkdir()
            if text is not None:
                (root / str(pid) / "status").write_text(text)

    def test_an_unreadable_process_is_counted_and_left_out_of_the_sum(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            self.proc(root, {10: "Name:\ta\nVmRSS:\t  2048 kB\n", 11: None, 12: "Name:\tkernel thread\n",
                             13: "VmRSS:\tnot-a-number kB\n"})
            self.assertEqual(measure.resident_kb([10, 11, 12, 13, 99], proc=d), (2048, 4))
            self.assertEqual(measure.resident_kb([10], proc=d), (2048, 0))
            self.assertEqual(measure.resident_kb([], proc=d), (0, 0))

    def test_the_figure_is_a_lower_bound_and_says_how_many_samples_were_partial(self):
        whole = measure.resident_figure([(1000, 0), (3000, 0), (2000, 0)], 1.0)
        self.assertEqual((whole["value"], whole["bound"], whole["samples"]), (3000 * 1024, "lower", 3))
        self.assertEqual(whole["samples_with_an_unread_process"], 0)
        self.assertIn("not the full peak", whole["limits"])
        self.assertIn("sampled every 1 s", whole["instrument"])
        partial = measure.resident_figure([(1000, 0), (500, 2), (0, 1)], 0.5)
        self.assertEqual((partial["value"], partial["samples"]), (1000 * 1024, 3))
        self.assertEqual(partial["samples_with_an_unread_process"], 2)
        self.assertIn("in 2 of 3 samples at least one process could not be read", partial["limits"])

    def test_no_sample_and_no_readable_sample_are_unknown_with_different_reasons(self):
        none = measure.resident_figure([], 1.0)
        self.assertIsNone(none["value"])
        self.assertEqual(none["reason"], "the command ended before one sample")
        self.assertNotIn("bound", none)
        unread = measure.resident_figure([(0, 1), (0, 3)], 1.0)
        self.assertIsNone(unread["value"])
        self.assertEqual(unread["reason"], "no sample could read any process's VmRSS")


@unittest.skipUnless(LINUX, "reads /proc")
class MeasureRun(unittest.TestCase):
    def run_measured(self, body, tegrastats=None):
        with tempfile.TemporaryDirectory() as d:
            record = measure.measure([sys.executable, "-c", body], d, "demo", interval=0.2, tegrastats=tegrastats,
                                     readers=False)
            return record, (Path(d) / "demo.log").read_text(), json.loads((Path(d) / "demo.json").read_text())

    def test_every_figure_names_its_instrument_and_an_absent_one_says_why(self):
        body = ("import time\nb=bytearray(30<<20)\nfor i in range(0,len(b),4096): b[i]=1\ntime.sleep(1)\n"
                "print('Throughput: 10.5 qps')")
        record, log, saved = self.run_measured(body, tegrastats="")
        self.assertEqual(record, saved)
        self.assertEqual(record["exit"], 0)
        self.assertIn("Throughput: 10.5 qps", log)
        figures = record["figures"]
        resident = figures["process_resident_highest_sample"]
        self.assertGreater(resident["value"], 30 << 20)
        self.assertEqual(resident["bound"], "lower")
        self.assertIn("not the full peak", resident["limits"])
        self.assertGreaterEqual(resident["samples"], 1)
        self.assertNotIn("wall_seconds", record)
        self.assertEqual(record["observer"]["sample_interval_seconds"], 0.2)
        self.assertEqual(record["observer"]["samples"], resident["samples"])
        self.assertIn("at most one interval", record["observer"]["limits"])
        self.assertEqual(figures["throughput"]["value"], 10.5)
        for name, entry in figures.items():
            self.assertTrue(entry["instrument"], name)
            if entry["value"] is None:
                self.assertTrue(entry["reason"], name)
        self.assertIsNone(figures["power_rails"]["value"])
        self.assertEqual(figures["power_rails"]["reason"], "tegrastats is not installed")
        self.assertIsNone(figures["latency"]["value"])
        self.assertEqual(record["machine"]["shared_with_other_users"], "not established")

    def test_a_failing_command_keeps_its_exit_and_its_output(self):
        record, log, _ = self.run_measured("import sys\nprint('no engine')\nsys.exit(7)", tegrastats="")
        self.assertEqual(record["exit"], 7)
        self.assertIn("no engine", log)
        self.assertIsNone(record["figures"]["throughput"]["value"])

    def test_power_and_load_come_from_tegrastats_when_it_answers(self):
        with tempfile.TemporaryDirectory() as d:
            fake = Path(d) / "tegrastats"
            fake.write_text("#!/bin/sh\nwhile :; do echo '" + MeasureParsing.TEGRA + "'; sleep 0.1; done\n")
            fake.chmod(0o755)
            record, _, _ = self.run_measured("import time; time.sleep(1)", tegrastats=str(fake))
        self.assertEqual(record["figures"]["power_rails"]["value"]["VDD_IN"]["highest_sample"], 5329)
        self.assertEqual(record["figures"]["gpu_load"]["value"]["highest_sample"], 37)
        self.assertGreater(record["tegrastats_samples"], 1)


class Transfer(unittest.TestCase):
    def results(self, root, sealed=True):
        results = Path(root) / "kit-results"
        (results / "capture").mkdir(parents=True)
        (results / "measure").mkdir()
        body = "KIT_MODE only= offline=0\n=== doctor (limit 60s) t\n$ x\nexit 1\n=== observe (limit 30s) t\n$ y\n" \
               "SKIPPED: needs a Jetson\n=== build (limit 9s) t\n$ z\nTIMED OUT after 9s\n"
        seal = f"sha256 {transfer.sha256(body.encode())} (of every line above this one)\n" if sealed else ""
        (results / "results.txt").write_text(body + seal)
        (results / "device.json").write_text("{}")
        (results / "capture/manifest.json").write_text("{}")
        (results / "measure/run.json").write_text("{}")
        (results / "model.onnx").write_bytes(b"x" * 100)
        (results / "measure/big.engine").write_bytes(b"x" * 100)
        return results

    def test_bundle_holds_the_small_files_only_and_is_reproducible(self):
        with tempfile.TemporaryDirectory() as d:
            results = self.results(d)
            path, digest, size, names = transfer.bundle(str(results))
            again = transfer.bundle(str(results))
            self.assertEqual(digest, again[1])
            self.assertEqual(names, ["capture/manifest.json", "device.json", "measure/run.json", "results.txt"])
            with tarfile.open(path) as tar:
                self.assertEqual(tar.getnames()[0], "SHA256SUMS")
                self.assertNotIn("model.onnx", tar.getnames())

    def test_receive_verifies_and_summarises_every_block(self):
        with tempfile.TemporaryDirectory() as d:
            path, digest, _, _ = transfer.bundle(str(self.results(d)))
            state, outcomes, names = transfer.receive(path, os.path.join(d, "got"), digest)
            self.assertEqual(state, "sealed and intact")
            self.assertEqual(outcomes, [("doctor", "exit 1"), ("observe", "SKIPPED: needs a Jetson"),
                                        ("build", "TIMED OUT after 9s")])
            self.assertTrue((Path(d) / "got/capture/manifest.json").is_file())
            with self.assertRaises(SystemExit):
                transfer.receive(path, os.path.join(d, "got"), digest)  # never into an existing directory
            with self.assertRaises(SystemExit):
                transfer.receive(path, os.path.join(d, "other"), "0" * 64)

    def test_an_unsealed_log_is_received_and_called_partial(self):
        with tempfile.TemporaryDirectory() as d:
            path, digest, _, _ = transfer.bundle(str(self.results(d, sealed=False)))
            state, _, _ = transfer.receive(path, os.path.join(d, "got"), digest)
            self.assertIn("NOT SEALED", state)

    def tampered(self, path, change):
        raw = io.BytesIO()
        with tarfile.open(path) as source, tarfile.open(fileobj=raw, mode="w") as out:
            for info in source:
                data = source.extractfile(info).read()
                info, data = change(info, data)
                info.size = len(data)
                out.addfile(info, io.BytesIO(data))
        Path(path).write_bytes(raw.getvalue())
        return transfer.sha256(raw.getvalue())

    def test_a_changed_member_an_unsafe_path_and_a_broken_seal_are_refused(self):
        def edit_device(info, data):
            return info, (b'{"x":1}' if info.name == "device.json" else data)

        def escape(info, data):
            if info.name == "device.json":
                info.name = "../device.json"
            return info, data
        for change in (edit_device, escape):
            with tempfile.TemporaryDirectory() as d:
                path, _, _, _ = transfer.bundle(str(self.results(d)))
                digest = self.tampered(path, change)
                with self.assertRaises(SystemExit):
                    transfer.receive(path, os.path.join(d, "got"), digest)
                self.assertFalse(os.path.exists(os.path.join(d, "got")))
        with tempfile.TemporaryDirectory() as d:
            results = self.results(d)
            log = results / "results.txt"
            log.write_text(log.read_text().replace("exit 1", "exit 0"))
            path, digest, _, _ = transfer.bundle(str(results))
            with self.assertRaises(SystemExit):
                transfer.receive(path, os.path.join(d, "got"), digest)

    def test_text_form_round_trips_and_a_damaged_paste_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            path, digest, _, _ = transfer.bundle(str(self.results(d)))
            text = transfer.as_text(path)
            self.assertEqual(transfer.sha256(transfer.restore("console noise\n" + text + "$ prompt\n")), digest)
            lines = text.splitlines()
            with self.assertRaises(SystemExit):
                transfer.restore("\n".join(lines[:5] + lines[6:]) + "\n")
            with self.assertRaises(SystemExit):
                transfer.restore(text.replace(transfer.END, ""))

    def test_upload_is_one_put_of_the_bundle_and_never_prints_the_address(self):
        seen = {}

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_PUT(self):  # noqa: N802
                seen["path"] = self.path
                seen["body"] = self.rfile.read(int(self.headers["Content-Length"]))
                self.send_response(403 if "deny" in self.path else 201)
                self.end_headers()

            def log_message(self, *args):
                pass
        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            with tempfile.TemporaryDirectory() as d:
                path, digest, _, _ = transfer.bundle(str(self.results(d)))
                url = f"http://127.0.0.1:{server.server_port}/drop/results.tar?sig=SECRETPERMISSION"
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    self.assertEqual(transfer.upload(path, url), 0)
                self.assertEqual(transfer.sha256(seen["body"]), digest)
                self.assertIn(digest, out.getvalue())
                self.assertNotIn("SECRETPERMISSION", out.getvalue())
                with contextlib.redirect_stdout(out):
                    self.assertEqual(transfer.upload(path, url.replace("drop", "deny")), 1)
                self.assertIn("REFUSED by the server, HTTP 403", out.getvalue())
                self.assertNotIn("SECRETPERMISSION", out.getvalue())
                with self.assertRaises(SystemExit):
                    transfer.upload(path, "http://example.com/x")
        finally:
            server.shutdown()
            server.server_close()


@unittest.skipUnless(LINUX and shutil.which("bash") and shutil.which("timeout") and shutil.which("tac"),
                     "run-kit.sh is for Linux boards")
class KitLeavesOneFile(unittest.TestCase):
    def test_a_run_ends_with_a_bundle_that_a_receiver_accepts(self):
        with tempfile.TemporaryDirectory() as d:
            home, work = Path(d) / "home", Path(d) / "work"
            home.mkdir()
            work.mkdir()
            env = {"HOME": str(home), "PATH": "/usr/bin:/bin", "KIT_INPUTS": str(KIT), "KIT_OFFLINE": "1",
                   "DOCKER_HOST": "unix://" + str(Path(d) / "no-such.sock"), "LANG": "C.UTF-8",
                   "EGRIT_PREFLIGHT": f"{sys.executable} -m egrit_preflight", "PYTHONPATH": str(ROOT / "src"),
                   "KIT_UPLOAD_URL": "https://example.invalid/never-used?sig=SECRETPERMISSION"}
            done = subprocess.run(["bash", str(SCRIPT)], cwd=work, env=env, capture_output=True, text=True,
                                  timeout=600)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertIn("Not uploaded", done.stdout)  # offline wins over an upload address
            digest = re.search(r"SHA-256 ([0-9a-f]{64})", done.stdout).group(1)
            state, outcomes, names = transfer.receive(str(work / "kit-results/egrit-kit-results.tar"),
                                                      str(Path(d) / "got"), digest)
            self.assertEqual(state, "sealed and intact")
            ran = dict(outcomes)
            for block in ("offers", "version", "target-list", "pipeline", "report", "validate-report", "smoke",
                          "capture", "validate-capture"):
                self.assertRegex(ran[block], r"^exit \d+$", block)
            for block in ("measure-run", "measure-build-resnet50", "measure-run-resnet50"):
                self.assertIn("SKIPPED", ran[block], block)
            self.assertNotIn("NO OUTCOME RECORDED", ran.values())
            self.assertIn("capture/manifest.json", names)
            everything = "".join(p.read_text(errors="replace") for p in (work / "kit-results").rglob("*")
                                 if p.is_file() and p.suffix != ".tar")
            self.assertNotIn("SECRETPERMISSION", everything)
            self.assertEqual(subprocess.run(["bash", str(SCRIPT), "--clean"], cwd=work, env=env,
                                            capture_output=True).returncode, 0)
            self.assertFalse((work / "kit-results").exists())

    def test_a_named_block_can_be_left_out_and_says_so(self):
        with tempfile.TemporaryDirectory() as d:
            home, work = Path(d) / "home", Path(d) / "work"
            home.mkdir()
            work.mkdir()
            env = {"HOME": str(home), "PATH": "/usr/bin:/bin", "KIT_INPUTS": str(KIT), "KIT_OFFLINE": "1",
                   "DOCKER_HOST": "unix://" + str(Path(d) / "no-such.sock"), "LANG": "C.UTF-8",
                   "EGRIT_PREFLIGHT": f"{sys.executable} -m egrit_preflight", "PYTHONPATH": str(ROOT / "src"),
                   "KIT_SKIP": "runc-gpu,pipeline"}
            done = subprocess.run(["bash", str(SCRIPT)], cwd=work, env=env, capture_output=True, text=True,
                                  timeout=600)
            self.assertEqual(done.returncode, 0, done.stderr)
            log = (work / "kit-results/results.txt").read_text()
            self.assertEqual(log.splitlines()[0], "KIT_MODE only= offline=1 skip=runc-gpu,pipeline")
            ran = dict(transfer.blocks(log.encode()))
            self.assertEqual(ran["runc-gpu"], "SKIPPED: left out by KIT_SKIP")
            self.assertEqual(ran["pipeline"], "SKIPPED: left out by KIT_SKIP")
            self.assertRegex(ran["runc"], "SKIPPED: (?!left out)")  # a near name is not matched
            self.assertRegex(ran["version"], r"^exit 0$")
            # A different selection cannot resume this checkpoint.
            other = subprocess.run(["bash", str(SCRIPT)], cwd=work, env={**env, "KIT_SKIP": "runc-gpu"},
                                   capture_output=True, text=True, timeout=600)
            self.assertEqual(other.returncode, 2)


if __name__ == "__main__":
    unittest.main()
