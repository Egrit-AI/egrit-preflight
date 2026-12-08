# Docker troubleshooting

| Symptom | Likely cause | What to do |
|---|---|---|
| `docker.cli` FAIL | Docker not installed or not on PATH | Install Docker (see README). |
| `docker.daemon` FAIL, "Cannot connect" | Daemon not running | Linux: `sudo systemctl start docker`; macOS: open Docker Desktop. |
| `docker.daemon` FAIL, "permission denied" | User not in the `docker` group | Add the user to `docker`, log in again, or use rootless Docker. |
| `arm64.execution` FAIL on x86_64 Linux | No QEMU binfmt handler | See [linux.md](linux.md). The tool never installs it. |
| smoke FAIL, "exec format error" | arm64 not runnable here | `egrit-preflight doctor`. |
| smoke UNKNOWN, image not available | Image not pulled | `docker pull --platform linux/arm64` followed by your image reference, or pass `--pull`. |
| smoke FAIL, "Timed out" | Emulation is slow | Raise `--timeout`. |
| pull "429 Too Many Requests" | Registry rate limit | Log in with `docker login` or retry later. |
| `docker.buildx` UNKNOWN | Buildx plugin missing | Only needed for registry manifest inspection. https://docs.docker.com/build/install-buildx/ |

## CUDA driver probe diagnostics

These are the exact `reason` values in `gpu-probe --json` (`gpu-probe/1`), also shown in human output.
They describe the selected container and its GPU access, not the physical board's identity or
hardware verification. The probe still requires explicit consent and a trusted digest-pinned image.

| Reason | What to check, without changing the host |
|---|---|
| `CUDA driver library libcuda.so.1 could not be loaded.` | Is the driver library visible to the opted-in container through the chosen runtime route? |
| `CUDA driver library is missing a required symbol.` | Are the exposed driver library and container expectations compatible? |
| `CUDA driver initialisation failed.` | Does the chosen route expose the necessary devices and driver access? The probe did not reach the device query. |
| `CUDA device count query failed.` | The driver initialised but could not enumerate devices; review runtime configuration and access for the selected route. |
| `CUDA reported no visible compute devices.` | The query succeeded and returned zero; check which device the container was allowed to see. |

Timeouts are reported first. For container launch errors or incomplete, malformed or unexpected probe
results, a generic failure is retained rather than inferring a CUDA diagnosis from incidental output.
These cases do not change the existing outcome, exit code or evidence flags.
