"""Run one command and record what it used, with the instrument behind every figure (board kit).

    python3 measure.py --out DIR --label NAME -- COMMAND...

Writes DIR/NAME.log (the command's own output, unaltered) and DIR/NAME.json. Each figure in the JSON names where it
was read from; a figure with no instrument on this machine is null with the reason, never left out and never guessed.
Nothing is installed, no power mode or clock is changed, and nothing needs root: a reader that is refused is recorded
as refused.

These are readings from the machine the command ran on. On a board shared with other users they are indicative only;
the record says whether sharing is known. It is not a benchmark and not a hardware acceptance result.
"""

import argparse
import json
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time

FORMAT = "egrit-preflight.kit-measure/0"
RAIL = re.compile(r"\b([A-Z][A-Z0-9_]*) (\d+)mW/(\d+)mW")
RAM = re.compile(r"\bRAM (\d+)/(\d+)MB")
SWAP = re.compile(r"\bSWAP (\d+)/(\d+)MB")
GPU_LOAD = re.compile(r"\bGR3D_FREQ (\d+)%")
DECIMAL = r"([0-9]+(?:\.[0-9]*)?|\.[0-9]+)"
THROUGHPUT = re.compile(rf"Throughput: {DECIMAL} qps")
LATENCY = re.compile(rf"Latency: min = {DECIMAL} ms, max = {DECIMAL} ms, mean = {DECIMAL} ms, "
                     rf"median = {DECIMAL} ms, percentile\((\d+)%\) = {DECIMAL} ms")


def tree(pid, proc="/proc"):
    """PID and every descendant, from each process's stat file."""
    parents = {}
    for name in os.listdir(proc):
        if name.isdigit():
            try:
                with open(f"{proc}/{name}/stat", encoding="ascii", errors="replace") as handle:
                    parents[int(name)] = int(handle.read().rsplit(")", 1)[1].split()[1])
            except (OSError, IndexError, ValueError):
                continue
    found, grew = {pid}, True
    while grew:
        grew = False
        for child, parent in parents.items():
            if parent in found and child not in found:
                found.add(child)
                grew = True
    return found


def resident_kb(pids, proc="/proc"):
    """(kilobytes summed over the processes that could be read, how many could not).

    A process that ended between the listing and the read, or whose status file is refused or has no VmRSS line, adds
    nothing to the sum and is counted, so a sum with any unread process is known to be a lower bound.
    """
    total, unread = 0, 0
    for pid in pids:
        found = False
        try:
            with open(f"{proc}/{pid}/status", encoding="ascii", errors="replace") as handle:
                for line in handle:
                    if line.startswith("VmRSS:"):
                        total += int(line.split()[1])
                        found = True
        except (OSError, ValueError, IndexError):
            found = False
        if not found:
            unread += 1
    return total, unread


def resident_figure(samples, interval):
    """The highest sampled sum, said as what it is: a lower bound on the true peak, never the peak itself."""
    cadence = f"every {interval:g} s"
    instrument = f"VmRSS summed over the command and its children, sampled {cadence}; the highest sample"
    readable = [kb for kb, _unread in samples if kb]
    if not readable:
        return figure(None, "bytes", instrument,
                      "the command ended before one sample" if not samples
                      else "no sample could read any process's VmRSS")
    entry = figure(max(readable) * 1024, "bytes", instrument)
    partial = sum(1 for _kb, unread in samples if unread)
    entry.update({
        "bound": "lower",
        "samples": len(samples),
        "samples_with_an_unread_process": partial,
        "limits": "A sampled lower bound, not the full peak: memory used between two samples is not seen"
                  + (f", and in {partial} of {len(samples)} samples at least one process could not be read and "
                     "is left out of that sample's sum." if partial else "."),
    })
    return entry


def meminfo(proc="/proc"):
    values = {}
    try:
        with open(f"{proc}/meminfo", encoding="ascii", errors="replace") as handle:
            for line in handle:
                key, _, rest = line.partition(":")
                if key in ("MemAvailable", "SwapFree"):
                    values[key] = int(rest.split()[0])
    except (OSError, ValueError):
        pass
    return values


def read_once(command, limit=10):
    """Run one reader and keep what it said, a refusal included."""
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=limit, check=False)
        return {"command": command, "exit": done.returncode, "output": (done.stdout + done.stderr)[:4000]}
    except FileNotFoundError:
        return {"command": command, "exit": None, "output": "not found"}
    except subprocess.TimeoutExpired:
        return {"command": command, "exit": None, "output": f"no answer in {limit} s"}
    except OSError as error:
        return {"command": command, "exit": None, "output": type(error).__name__}


def parse_tegrastats(lines):
    """Highest sample and mean of what tegrastats printed; a reading between two samples is not seen. A field it did not print is absent, not zero."""
    rails, ram, swap, load = {}, [], [], []
    for line in lines:
        for name, now, _average in RAIL.findall(line):
            rails.setdefault(name, []).append(int(now))
        for pattern, bucket in ((RAM, ram), (SWAP, swap), (GPU_LOAD, load)):
            match = pattern.search(line)
            if match:
                bucket.append(int(match.group(1)))
    summary = {"samples": len(lines)}
    if rails:
        summary["rails_milliwatts"] = {name: {"highest_sample": max(v), "mean": round(sum(v) / len(v), 1)}
                                       for name, v in sorted(rails.items())}
    if ram:
        summary["ram_used_megabytes"] = {"highest_sample": max(ram), "first": ram[0]}
    if swap:
        summary["swap_used_megabytes"] = {"highest_sample": max(swap), "first": swap[0]}
    if load:
        summary["gpu_load_percent"] = {"highest_sample": max(load), "mean": round(sum(load) / len(load), 1)}
    return summary


def parse_trtexec(text):
    """The summary lines trtexec prints, if it printed them. Their wording varies by TensorRT version."""
    found = {}
    match = THROUGHPUT.search(text)
    if match:
        throughput = float(match.group(1))
        if math.isfinite(throughput):
            found["throughput_qps"] = throughput
    match = LATENCY.search(text)
    if match:
        keys = ("min", "max", "mean", "median")
        latency = {key: float(value) for key, value in zip(keys, match.group(1, 2, 3, 4))}
        latency[f"p{match.group(5)}"] = float(match.group(6))
        if all(math.isfinite(value) for value in latency.values()):
            found["latency_milliseconds"] = latency
    return found


def figure(value, unit, instrument, reason=None):
    entry = {"value": value, "unit": unit, "instrument": instrument}
    if value is None:
        entry["reason"] = reason or "no reading"
    return entry


def measure(command, out, label, interval=1.0, tegrastats=None, readers=True):
    os.makedirs(out, exist_ok=True)
    log_path = os.path.join(out, label + ".log")
    tegra_lines, tegra, tegra_note = [], None, None
    tegrastats = tegrastats if tegrastats is not None else shutil.which("tegrastats")
    if tegrastats:
        try:
            tegra = subprocess.Popen([tegrastats, "--interval", str(int(interval * 1000))], stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT, text=True, start_new_session=True)
            threading.Thread(target=lambda: tegra_lines.extend(line.rstrip("\n") for line in tegra.stdout),
                             daemon=True).start()
        except OSError as error:
            tegra_note = f"tegrastats could not start ({type(error).__name__})"
    else:
        tegra_note = "tegrastats is not installed"
    before = meminfo()
    started = time.time()
    with open(log_path, "wb") as log:
        child = subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)

    def stop(_signal, _frame):
        for process in (child, tegra):
            if process and process.poll() is None:
                try:
                    os.killpg(process.pid, signal.SIGTERM)
                except OSError:
                    pass
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)

    resident, lowest_available, gpu_readers, ticks = [], None, None, 0
    while child.poll() is None:
        resident.append(resident_kb(tree(child.pid)))
        available = meminfo().get("MemAvailable")
        if available is not None:
            lowest_available = available if lowest_available is None else min(lowest_available, available)
        ticks += 1
        if readers and gpu_readers is None and ticks >= 3:
            gpu_readers = {
                "nvidia-smi": read_once(["nvidia-smi", "--query-compute-apps=pid,used_memory", "--format=csv"]),
                "nvmap": read_once(["cat", "/sys/kernel/debug/nvmap/iovmm/clients"]),
            }
        time.sleep(interval)
    seconds = time.time() - started
    after = meminfo()
    if tegra:
        try:
            os.killpg(tegra.pid, signal.SIGTERM)
            tegra.wait(timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            pass
        time.sleep(0.2)
    with open(log_path, encoding="utf-8", errors="replace") as handle:
        text = handle.read()
    tegra_summary = parse_tegrastats(tegra_lines)
    if tegra and not tegra_lines:
        tegra_note = "tegrastats started but printed nothing"
    printed = parse_trtexec(text)
    release = None
    try:
        with open("/etc/nv_tegra_release", encoding="ascii", errors="replace") as handle:
            release = handle.readline().strip()
    except OSError:
        pass
    rails = tegra_summary.get("rails_milliwatts")
    record = {
        "format": FORMAT,
        "label": label,
        "command": command,
        "exit": child.returncode,
        "started_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(started)),
        "observer": {
            "elapsed_seconds": round(seconds, 1),
            "sample_interval_seconds": interval,
            "samples": ticks,
            "limits": "Timed by this observer, which looks once per interval: the command ended at most one interval "
                      "before the elapsed time shown. Not the command's own timing; use the figures it printed.",
        },
        "machine": {"architecture": os.uname().machine, "jetson_release": release,
                    "shared_with_other_users": "not established"},
        "figures": {
            "process_resident_highest_sample": resident_figure(resident, interval),
            "system_available_lowest": figure(lowest_available * 1024 if lowest_available is not None else None,
                                              "bytes", f"MemAvailable in /proc/meminfo, sampled every {interval:g} s; the lowest sample"),
            "swap_free_change": figure((after["SwapFree"] - before["SwapFree"]) * 1024
                                       if "SwapFree" in after and "SwapFree" in before else None,
                                       "bytes", "SwapFree in /proc/meminfo, after minus before"),
            "throughput": figure(printed.get("throughput_qps"), "queries per second",
                                 "the command's own Throughput line",
                                 "the command printed no Throughput line this reader knows"),
            "latency": figure(printed.get("latency_milliseconds"), "milliseconds",
                              "the command's own Latency line",
                              "the command printed no Latency line this reader knows"),
            "power_rails": figure(rails, "milliwatts", f"tegrastats, each rail's instantaneous reading every {interval:g} s; highest sample and mean",
                                  tegra_note or "tegrastats printed no power rail"),
            "gpu_load": figure(tegra_summary.get("gpu_load_percent"), "percent", "tegrastats GR3D_FREQ",
                               tegra_note or "tegrastats printed no GR3D_FREQ"),
            "board_ram_used": figure(tegra_summary.get("ram_used_megabytes"), "megabytes", "tegrastats RAM",
                                     tegra_note or "tegrastats printed no RAM field"),
        },
        "per_process_gpu_memory_readers": gpu_readers or "not asked: the command ended within three samples",
        "tegrastats_samples": tegra_summary.get("samples", 0),
        "note": "Readings from the machine the command ran on. Indicative only where the board may be shared. "
                "Not a benchmark and not a hardware acceptance result.",
    }
    with open(os.path.join(out, label + ".json"), "w", encoding="utf-8") as handle:
        json.dump(record, handle, indent=2, sort_keys=True)
        handle.write("\n")
    if tegra_lines:
        with open(os.path.join(out, label + ".tegrastats.txt"), "w", encoding="utf-8") as handle:
            handle.write("\n".join(tegra_lines) + "\n")
    return record


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--out", required=True)
    parser.add_argument("--label", required=True)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command or not re.fullmatch(r"[a-z0-9-]+", args.label):
        parser.error("give a label of lower-case letters, digits and hyphens, then -- and a command")
    record = measure(command, args.out, args.label)
    for name, entry in record["figures"].items():
        shown = entry["value"] if entry["value"] is not None else "unknown: " + entry["reason"]
        print(f"{name}: {shown} [{entry['instrument']}]")
    print(f"record: {os.path.join(args.out, args.label + '.json')}")
    return record["exit"] if isinstance(record["exit"], int) and record["exit"] >= 0 else 1


if __name__ == "__main__":
    sys.exit(main())
