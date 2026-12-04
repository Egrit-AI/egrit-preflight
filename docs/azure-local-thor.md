# Jetson AGX Thor on Azure Local

Last updated: 2026-12-04.

How to run Preflight on a Jetson AGX Thor developer kit that runs Microsoft's Azure Local small form factor image,
release 2610 (a preview). Nothing on this page has yet been run on such a device: it is written from Microsoft's
published pages, read on 2026-12-04 and listed under [Sources](#sources), and from what Preflight does elsewhere.
Read [Testing on a board you do not control](a-board-you-do-not-control.md) as well; everything there applies.

## What is known before you start

The record [`examples/target-azure-local-2610-agx-thor.json`](../examples/target-azure-local-2610-agx-thor.json)
holds what Microsoft states, graded `declared`: JetPack 7.2, the operating system as the release notes write it, and
UEFI firmware 39.2.x or later. Microsoft does not state the Jetson Linux release, CUDA or TensorRT on this image, so
those fields are `null` and listed under `not_established`. Do not fill them from NVIDIA's own JetPack 7.2 image
(`examples/target-agx-thor-jetpack-7.2.json`); that is a different image.

Microsoft also states, for this release:

- Docker is included in the base image, and from 2610 so is K3s; AKS can be deployed on the device.
- Just-in-time (JIT) SSH access does not give the JIT user the `render`, `video` and `docker` groups. Microsoft's
  workaround is one line: "Use `sudo` to `clouduser`". No exact command is given.

## Before you have the device

On your own machine or in CI, check an image against the record:

```bash
egrit-preflight doctor
egrit-preflight report --image your-image:tag@sha256:... --require-digest --target target-azure-local-2610-agx-thor.json --smoke --test arch -o report.json
```

Expect `target.l4t`, `runtime.cuda` and `runtime.tensorrt` to stay `UNKNOWN`: the record cannot say what Microsoft
has not said. That is not a failure.

## On the device

### 1. Record who you are first

Before any Preflight command, note the account and its groups:

```bash
id
```

If `render`, `video` or `docker` is missing, the GPU and container checks below will meet a permission limit, not a
hardware one. Microsoft's workaround is to use `sudo` to `clouduser`; one reading is `sudo -iu clouduser`, but the
command is `[not established]` and whether your account may run `sudo` is not stated. Record in your notes which
account ran each command and what `id` printed for it. Preflight never runs `sudo` itself.

### 2. Read the device

```bash
egrit-preflight device --inventory --container-readiness --json
```

The inventory tells a missing permission apart from a missing GPU:

- **GPU device nodes:** each expected node is reported as `openable`, `permission denied` or absent. `permission
  denied` means the device is there and this account may not open it: the group problem above. No nodes visible means
  they are not present in this environment.
- **Container daemon:** a socket reported as `permission denied` means Docker is there and this account is not in the
  `docker` group. `doctor` reports the same case as a `FAIL` with a remediation line.

Run the same commands again as the other account if you switch, and keep both outputs: their `environment` blocks
show whether they came from the same environment (#131).

### 3. Record the image's own versions

The record's three gaps close only from a reading on the device:

```bash
egrit-preflight device --observe
```

writes a record graded `observed` with the Jetson Linux release read from `/etc/nv_tegra_release`, if it is run on the
host and not inside a container; inside a container it refuses or writes a partial record, as the board guide
explains. The CUDA and TensorRT packages the inventory lists are the ones this environment has installed. Note the
Docker and K3s versions as well (`docker version`, `k3s --version`), since Microsoft states none.

### 4. Ask the GPU

`gpu-probe` and `smoke` need a container daemon this account can reach, so they depend on step 1:

```bash
egrit-preflight gpu-probe --image your-trusted-arm64-image@sha256:... --yes
```

### 5. Take the results off the device

Use `capture` and `capture --paste` as the board guide describes (#129), so the readings can be checked against what
the tool printed.

## What stays not established

- How a JIT SSH session reaches the groups it needs, beyond Microsoft's one-line workaround.
- Running Preflight as a K3s or AKS workload instead of from a shell. Preflight is not packaged for that, and how a
  pod on this image gets GPU access is not stated in the pages read.
- Anything about general availability, updates or security baselines: Microsoft states that updates and security
  baselines are not available on this platform in this release.

## Sources

Retrieved 2026-12-04:

- [Small form factor overview, 2610](https://learn.microsoft.com/en-us/azure/azure-local/small-form-factor/small-form-factor-overview?view=azloc-2610):
  Docker in the base image; AKS and K3s; the Thor's minimum UEFI firmware.
- [Small form factor release notes, 2610](https://learn.microsoft.com/en-us/azure/azure-local/small-form-factor/small-form-factor-release-notes?view=azloc-2610):
  JetPack 7.2 and the operating system; K3s in the base image from 2610; JIT SSH and the `render`, `video` and
  `docker` groups, with the `sudo` to `clouduser` workaround.
