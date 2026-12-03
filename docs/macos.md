# macOS setup

Install Docker Desktop: https://docs.docker.com/desktop/setup/install/mac-install/ and start it.

- **Apple Silicon:** `linux/arm64` containers run natively in Docker's Linux VM. No x86 emulation is involved. This is
  still not a Jetson: no NVIDIA GPU, driver or device nodes.
- **Intel Mac:** Docker Desktop can emulate `linux/arm64` with QEMU. `doctor` reports the emulation route as
  `UNKNOWN`: it does not run a container. A separate smoke test with an approved, digest-pinned image can show
  that the image's ARM64 CPU code runs. In a combined report, read `smoke.arch` separately from the doctor's
  `arm64.execution` result. A passing CPU smoke test does not verify a Jetson GPU.
