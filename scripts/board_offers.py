"""What this board offers a test, read without changing anything (board kit).

Prints one line per item: a tool on PATH, a Python module that could be imported, a file that can be read. Nothing is
imported, installed, written or run beyond `command -v` style lookups, so a missing item is a plain "no" and never an
error. The later kit blocks say SKIPPED for what is missing; this block says why in one place.
"""

import importlib.util
import os
import platform
import shutil
import sys

TOOLS = ("trtexec", "tegrastats", "nvidia-smi", "nvpmodel", "runc", "ctr", "docker", "unshare", "curl", "tar",
         "sha256sum", "base64", "timeout", "gst-inspect-1.0")
MODULES = ("numpy", "tensorrt", "pycuda", "cv2", "onnxruntime", "torch", "venv", "pip")
FILES = ("/etc/nv_tegra_release", "/proc/device-tree/model", "/sys/kernel/debug/nvmap/iovmm/clients",
         "/dev/nvhost-gpu", "/dev/nvidia0", "/etc/cdi", "/usr/src/tensorrt/bin/trtexec", "/usr/src/tensorrt/samples",
         "/usr/local/cuda/samples", "/.dockerenv", "/run/.containerenv")
MEMINFO_FIELDS = {"MemTotal", "MemAvailable", "SwapTotal"}


def offers(root="/", which=shutil.which, find_spec=importlib.util.find_spec):
    lines = [f"python: {platform.python_version()} ({platform.machine()})"]
    for tool in TOOLS:
        path = which(tool)
        lines.append(f"tool {tool}: {'yes (' + path + ')' if path else 'no'}")
    for module in MODULES:
        try:
            found = find_spec(module) is not None
        except (ImportError, ValueError):
            found = False
        lines.append(f"module {module}: {'yes' if found else 'no'}")
    for name in FILES:
        path = os.path.join(root, name.lstrip("/"))
        if not os.path.lexists(path):
            state = "absent"
        elif os.access(path, os.R_OK):
            state = "readable"
        else:
            state = "present, not readable by this user"
        lines.append(f"path {name}: {state}")
    try:
        with open(os.path.join(root, "proc/meminfo"), encoding="ascii", errors="replace") as handle:
            observed = {}
            for line in handle:
                name, separator, value = line.partition(":")
                if not separator or name not in MEMINFO_FIELDS:
                    continue
                fields = value.split()
                if (name in observed or len(fields) != 2 or fields[1] != "kB"
                        or not fields[0].isascii() or not fields[0].isdecimal()):
                    observed[name] = None
                else:
                    observed[name] = fields[0]
        lines.extend(f"meminfo {name}: {value} kB" for name, value in observed.items() if value is not None)
    except OSError as error:
        lines.append(f"meminfo: not readable ({type(error).__name__})")
    try:
        usage = shutil.disk_usage(os.getcwd())
        lines.append(f"disk free here: {usage.free // (1 << 20)} MiB")
    except OSError as error:
        lines.append(f"disk free here: not readable ({type(error).__name__})")
    return lines


if __name__ == "__main__":
    print("\n".join(offers()))
    sys.exit(0)
