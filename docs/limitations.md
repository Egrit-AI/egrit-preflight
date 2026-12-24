# What Egrit-Preflight cannot verify

- **Jetson GPU, CUDA and TensorRT.** QEMU and Docker's ARM64 VM run user-space CPU instructions. They do not emulate the
  Jetson GPU, the NVIDIA driver or `/dev/nv*` device nodes. NVIDIA's Jetson containers rely on libraries and devices
  provided by the host, so even an `import` can fail off-device. An ARM64 `PASS` is not a Jetson `PASS`.
- **Performance.** Emulated timings say nothing about Jetson latency, memory or power.
- **An estimate of what an application needs.** A `pipeline` declaration may mark a required figure `estimated` and
  name the tool and version that predicted it. That shows where the figure came from and nothing more. Preflight
  runs no estimator and does not check the figure, the tool or the model file it was predicted from. An estimate is
  not a measurement: it says nothing about what the application uses on a Jetson, and two estimators can disagree
  on one model file (in the one small x86_64 trial recorded in
  [#267](https://github.com/Egrit-AI/egrit-preflight/issues/267) on 2026-12-23, by up to nearly a factor of two).
  `observed` on a requirement is the declaration's own word too, including whether the run was on the target. A
  grade never changes a `pipeline` outcome: an estimate that fits is still not evidence that the application fits.
- **JetPack / L4T compatibility rules.** Target records and image tags are declarations. The tool compares major
  versions and flags disagreement; it does not claim to know NVIDIA's full compatibility matrix.
- **Vendor-customised devices.** A product family name does not identify the installed software. A
  [vendor target profile](vendor-target-profile.md) records what sources declare about one configuration; it is not
  read by the CLI and is not evidence that the device has those versions installed or that an image works on it.
- **Installed versus in use.** The inventory's `software_stack` section marks package, release-file and device-tree
  values as declared. It does not show which libraries load, which BSP booted, or which driver an integrated Jetson GPU
  runs. A Nix closure list is checked for path presence only; a CUDA or TensorRT version read from its store
  names is a declaration about that closure, not about what the board has installed or loads.
- **Systems without dpkg.** CUDA, TensorRT, cuDNN and VPI versions then come from an opkg status file if the image
  kept one, or from library file names or CUDA's version file in fixed folders. An `rpm` database is not read. Versions can be
  partial, and nothing found does not mean nothing is installed. Planted files only; no Yocto image or board has been
  tested.
- **Update clients.** Markers (RAUC, SWUpdate, Mender) show files, not a working client or a bootable second slot.
- **Updates.** `update` compares declarations of a current and a candidate system. It does not fetch, stage or apply
  anything, verify a signature, or show that a rollback boots. See [update.md](update.md).
- **Execution receipts.** `receipt` reads what somebody recorded about a run with networking denied. It runs and
  observes nothing, and the receipt is not authenticated. See [receipt.md](receipt.md).
- **Peripherals.** Cameras, radios, buses and other device interfaces need the physical device.
- **Supply-chain assurance.** `image` reports which SBOM and provenance attestations a registry lists for the arm64 image.
  It does not read their contents, check a signature, or know who the publisher is. A digest fixes the content of an
  image; it does not say who built it or that it is safe.
- **Image safety.** The smoke test runs code from the image. A container is not a security boundary against a hostile
  image or a runtime bug; the isolation flags limit what a careless or merely curious image can do. See
  [security.md](security.md).
- **Mocked tests.** The unit tests use scripted Docker output. They exercise this tool's logic, not real hardware.
- **Flight or production qualification.** Out of scope.

Anything the tool cannot decide is reported `UNKNOWN` or `REQUIRES_HARDWARE`, never `PASS`.
