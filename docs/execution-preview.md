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

This preview covers the `report` command only. It does not preview
`capture` or replace the report JSON contract.
