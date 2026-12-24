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
THROUGHPUT = re.compile(r"Throughput: ([0-9.]+) qps")
LATENCY = re.compile(r"Latency: min = ([0-9.]+) ms, max = ([0-9.]+) ms, mean = ([0-9.]+) ms, "
                     r"median = ([0-9.]+) ms, percentile\((\d+)%\) = ([0-9.]+) ms")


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
    total = 0
    for pid in pids:
        try:
            with open(f"{proc}/{pid}/status", encoding="ascii", errors="replace") as handle:
                for line in handle:
                    if line.startswith("VmRSS:"):
                        total += int(line.split()[1])
        except (OSError, ValueError):
            continue
    return total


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
    """Peak and mean of what tegrastats printed. A field it did not print is absent, not zero."""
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
        summary["rails_milliwatts"] = {name: {"peak": max(v), "mean": round(sum(v) / len(v), 1)}
                                       for name, v in sorted(rails.items())}
    if ram:
        summary["ram_used_megabytes"] = {"peak": max(ram), "first": ram[0]}
    if swap:
        summary["swap_used_megabytes"] = {"peak": max(swap), "first": swap[0]}
    if load:
        summary["gpu_load_percent"] = {"peak": max(load), "mean": round(sum(load) / len(load), 1)}
    return summary


def parse_trtexec(text):
    """The summary lines trtexec prints, if it printed them. Their wording varies by TensorRT version."""
    found = {}
    match = THROUGHPUT.search(text)
    if match:
        found["throughput_qps"] = float(match.group(1))
    match = LATENCY.search(text)
    if match:
        keys = ("min", "max", "mean", "median")
        found["latency_milliseconds"] = {k: float(match.group(i + 1)) for i, k in enumerate(keys)}
        found["latency_milliseconds"][f"p{match.group(5)}"] = float(match.group(6))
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
    peak = max(resident) if resident else None
    rails = tegra_summary.get("rails_milliwatts")
    record = {
        "format": FORMAT,
        "label": label,
        "command": command,
        "exit": child.returncode,
        "started_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(started)),
        "wall_seconds": round(seconds, 1),
        "machine": {"architecture": os.uname().machine, "jetson_release": release,
                    "shared_with_other_users": "not established"},
        "figures": {
            "process_resident_peak": figure(peak * 1024 if peak else None, "bytes",
                                            "VmRSS summed over the command and its children, once a second",
                                            "the command ended before one sample"),
            "system_available_lowest": figure(lowest_available * 1024 if lowest_available is not None else None,
                                              "bytes", "MemAvailable in /proc/meminfo, once a second"),
            "swap_free_change": figure((after["SwapFree"] - before["SwapFree"]) * 1024
                                       if "SwapFree" in after and "SwapFree" in before else None,
                                       "bytes", "SwapFree in /proc/meminfo, after minus before"),
            "throughput": figure(printed.get("throughput_qps"), "queries per second",
                                 "the command's own Throughput line",
                                 "the command printed no Throughput line this reader knows"),
            "latency": figure(printed.get("latency_milliseconds"), "milliseconds",
                              "the command's own Latency line",
                              "the command printed no Latency line this reader knows"),
            "power_rails": figure(rails, "milliwatts", "tegrastats, each rail's instantaneous reading",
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
