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

## Runtime package evidence diagnostics

`image --json` and `report --json` can include an optional failure code at
`detail.not_established_codes.observed_in_image` on `runtime.cuda` or
`runtime.tensorrt`. Use this code, not the neighbouring free-text reason, in
scripts. The existing text in `detail.not_established.observed_in_image`
remains for operators and may include local command or path details. The
report's check outcomes, evidence grades and hardware flags are unchanged.

| Code | What prevented a package version from being established |
|---|---|
| `architecture_unknown` | No supported package architecture was established for the image. |
| `stream_unavailable` | The runner could not stream the local image export. |
| `export_timeout` | The export or archive read reached its time limit. |
| `export_failed` | The local export failed; the code does not infer permissions from Docker stderr. |
| `archive_unreadable` | The exported tar archive was unreadable. |
| `manifest_unusable` | The export had no usable description of a single image and its layers. |
| `layer_unavailable` | A selected layer was missing or was not recognised as a readable layer. |
| `layer_unreadable` | A selected layer had an unsupported encoding or could not be read as tar. |
| `archive_limit` | The existing archive reader's metadata retention limits were reached. |
| `database_unreadable` | A Debian package database path could not be read as the expected file or directory. |
| `database_removed_by_whiteout` | A selected image layer's whiteout or opaque-directory marker removed a retained database entry, and no database files remained after applying all layers. |
| `package_version_inconsistent` | A recognised package's version did not agree with its name. |
| `package_versions_ambiguous` | More than one installed version remained and none was selected. |

A whiteout marker with nothing to remove is not evidence of a deletion.
If later layers leave a database in place, it is read as usual. The removal
code does not establish which packages, if any, were installed.

Ordinary absence of the database or a recognised package keeps the existing
human-only report detail. A caller of the lower-level package reader can also
receive `database_absent` or `package_absent` for those cases. Metadata-only
(`report --local-only`) and non-local images do not acquire codes pretending
that an image export ran. These diagnostics do not alter retries, fetch or
pull layers, run an image, or verify compatibility or a device.
