# Board kit inputs

Sample inputs for every command, so the kit (#122) can try each one on a board without bringing anything of your own.
Everything here is public, made for this purpose and safe to leave on a machine someone else controls.

- `workload.json`: a version 2 workload for `assess` (the same as `tests/fixtures/serval-v2/eurosat-cpu.workload.json`).
- `update-current.json`, `update-candidate.json` and `update-inventory-before.json`: the synthetic Nix update from
  `examples/update`, copied unchanged, for the kit's `update` block.
- `execution-receipt.json`: the synthetic receipt from `examples/receipt`, copied unchanged, for the kit's `receipt`
  block.
- `sample-pack.json` and `test-trust-roots.json`: a target-record pack holding the bundled JetPack 6.2.1 record, signed
  on 2026-12-04 with a **test key**. The private half of that key was discarded when the pack was signed. The trust
  roots name only that test key: never add them to a trust-roots file you use for anything real.
- `build-record.template.json`: an engine build record with every field unknown, for `engine`; fill it in when you
  build an engine on the board.
- `pinned-references.json`: the image digests the kit uses, and the files it fetches (Ubuntu Base 22.04.5 for arm64
  and amd64, a small public ONNX model, and the public ResNet-50 for the measurement blocks), each with its public address, size and SHA-256 and the date it was read.
  The kit keeps a fetched file only if its hash is the one here. Recheck them when the kit is built.

Each file is used by `tests/test_kit.py`, so it cannot drift from the formats the commands read.
