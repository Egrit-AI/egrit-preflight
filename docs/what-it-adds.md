# What it does that typing the commands yourself does not

Nothing you could not do by hand. Egrit-Preflight has no special access: every fact it reports comes from a file or a
command you could read or run yourself, and its output can be checked that way. What it adds is around those reads:

1. **It knows which questions to ask.** Whether you are in a container, which Linux capabilities the process has,
   whether a Docker daemon is reachable, how large `/dev/shm` is, whether the GPU device nodes can be opened, what
   time zone the clock is in. Each of these has cost somebody an afternoon. `device --inventory` asks them in seconds.
2. **It says what an answer means.** `CapEff: 0000000000000000` is a fact. "This process has no Linux capabilities;
   that changes only if whoever starts this environment grants some" is something you can act on.
3. **It refuses to overstate.** A terminal will show you a version file without mentioning that you are inside a
   container and the file may not be the device's. Every fact here is marked `observed`, `declared` or unknown, and
   `device --observe` declines to write an observed record when it cannot be sure what it is reading.
4. **It compares with a sourced reference.** Reading a Jetson Linux version is easy. Knowing which JetPack, CUDA and
   TensorRT belong with it needs records; the bundled target records (see [Target record](commands.md#target-record)) carry them, each with its
   source and the date it was retrieved.
5. **It inspects an image without running it.** `image` reads the registry manifest and reports the architecture,
   whether the reference is pinned by digest, any SBOM or provenance listed, and the L4T release the image declares,
   against a target. Nothing is pulled.
6. **It leaves a record, not a screen.** `--json` gives structured, versioned output that another person or tool
   can check later. A terminal session is gone when it closes.
7. **It is the same every time.** Two people on two machines get answers that can be compared.
8. **It packages what it found for the next step.** `device --json` writes a target record that `image --target`
   takes as it is: a handoff from the device to the build machine. `report --json` writes a report that follows the
   published report v1
   [schema](https://github.com/Egrit-AI/egrit-preflight/blob/main/schema/report.schema.json). Not every `--json`
   output is a report: a target record is its own format, and `gpu-probe --json` emits a separate `gpu-probe/1`
   diagnostic outside report v1, so validate each against its own contract. The next layer, a CI job, a deployment
   tool or a reviewer, reads the same file you did, with each fact's source and status still attached, and nobody
   retypes a version number from a screen.
9. **It is safe to run on a machine that is not yours.** It installs nothing, starts nothing, needs no account and
   sends no telemetry, and it makes no network connections of its own unless you explicitly request `device --inventory --check-network` (Docker may, when you ask it to pull or
   inspect a registry). On a borrowed board or a hosted one, that is the difference between looking and leaving a
   mark.
10. **It tells you what would change the answer.** Every `[x]` line in the `device --inventory` summary carries its
    condition: a container runtime is unavailable, and "changes only if a running daemon's socket is made available
    to this process". A dead end becomes a request you can make to whoever runs the environment.
11. **It says what it cannot see.** The same summary ends with what is not visible from where it runs: the host's
    identity, whether access is exclusive, and what the provider keeps. A terminal never volunteers its blind spots.
12. **Its evidence ages.** A target record carries its source and retrieval date, and a pack of records past its
    expiry makes every target comparison `UNKNOWN`, not a stale pass. A version number you remembered from last year
    does not expire by itself.

So think of it as a careful colleague's checklist, with the judgement about what each answer does and does not prove
built in. That judgement is the point; the commands are free to anyone.
