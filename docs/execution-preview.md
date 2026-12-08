# Previewing a report

`report --dry-run` describes the ordered checks a live run would request from
the supplied arguments. It prints text by default or a separate
`egrit-preflight.report-plan/1` object with `--json`. It does not run commands,
inspect the machine, contact Docker or a registry, read the target input,
or create or check an output path. It is not report evidence. A preview exit
of 0 means the plan was printed, not that any check passed.

```sh
egrit-preflight report --dry-run
egrit-preflight report --dry-run --image ubuntu:24.04 --json -o next-report.json
```

- A report always plans **doctor**, then **image** if an image was given, then
  **smoke** if requested. The live run uses the same check order. Report
  assembly can read a requested target file; a preview never reads it. The
  planned `-o` destination is displayed, not tested for writability.
- Ordinary live runs use the configured Docker endpoint, which could be
  remote. Image inspection may query registry metadata and stream a local
  image, but it never requests a Docker pull or runs image code. A live
  `--local-only` report requires a digest-pinned image, uses the Linux system
  Docker socket, and limits the image step to local metadata. The live client
  can create temporary configuration; this mode does not establish that the
  daemon has no network access.
- **Smoke** requires an image and explicit `--yes`, even when previewing the
  arguments for a future live run. Only this step can pull an image, and only
  if `--pull` is specified and smoke's own argument and daemon checks allow
  it. The earlier doctor and image results do not gate this step. An invalid
  image reference, invalid import module, or unapproved mutable tag disables
  smoke actions in the plan and records a reason. Otherwise the container run
  and its cleanup depend on smoke's own runtime checks and outcomes. Smoke
  is a CPU-only test;
  no preview establishes whether it can run or whether Jetson GPU
  compatibility is verified. Do not run an untrusted image.
- Live preconditions such as the output file, runtime and host settings
  (including a valid `SOURCE_DATE_EPOCH`, if set) are evaluated only on a
  real run. The plan does not grant execution authority, test images, or
  promise a writable destination, a successful pull or a result.

The preview does not replace the report JSON contract.

# Previewing a capture

`capture --dry-run` prints the ordered steps a live capture would select.
Use `--json` with `--dry-run` to receive a separate
`egrit-preflight.capture-plan/1` object. The plan does not read capture inputs
or inspect the host, workspace, Docker, or capture environment; it does not
check the destination, write a bundle, or produce paste lines. Exit 0 means
the plan was printed. No result, hardware or readiness is verified.

```sh
egrit-preflight capture --dry-run
egrit-preflight capture --dry-run --json --directory next-capture --paste
```

- Capture selects inventory, then container readiness. They use the
  configured Docker endpoint, which might be remote.
- The optional image step is selected only for a valid, digest-pinned
  reference. It inspects metadata from the Linux system Docker socket only;
  no registry metadata request, pull, image streaming or container run is
  planned. A live image check can create and clean up temporary local client
  configuration. None of this establishes host or daemon network isolation.
- An engine comparison needs `--engine`, `--build-record` and
  `--engine-target` together. Workload assessment needs `--workload` and
  `--assess-target` together and reads a version 2 workload in a live run.
  Partial groups are refused before capture. Selected steps can still fail
  or be skipped when executed; paths and runtime availability are not tested.
- `--directory` is shown as intent only. If omitted, the plan prints the
  template `preflight-capture-<UTC time>` without reading a clock. `--paste`
  records intent to print the bundle as paste-safe lines after a successful
  write; the preview never prints a paste block.
- `--restore` is not supported in preview. Ordinary capture and restore keep
  their existing output and bundle formats; `capture --json` alone is refused.
