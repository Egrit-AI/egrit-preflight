# Compare a TensorRT engine build with a saved device inventory

Export a target record with `device --inventory --json`. On the machine that built the engine, write its build record with:

    egrit-preflight engine --record detector.engine -o build.json

It hashes the engine file (the engine is never loaded or run) and fills `module`, `jetpack`, `l4t` and `tensorrt` from the same readers `device --inventory` uses (TensorRT from the package record only), each under `facts` with its source. A fact it cannot read is `null` with the reason, and the comparison grades it `UNKNOWN`. The record carries `recorded_at` and a `scope` saying that the facts were read on that machine at that time; it does not prove the engine was built there. It never overwrites an existing file; without `-o` it prints the record. `--strict` exits 3 if any fact is `null`.

A record written by hand still works. Its form, with the placeholders replaced:

    {"engine_sha256":"sha256:<64 hex digits>","module":"<device-tree model>","jetpack":"6.2","l4t":"36.4.3","tensorrt":"10.3.0.30"}

A hand-written record is a declared one: a typing slip gives a false mismatch or, worse, a false match. Prefer `--record`.

    egrit-preflight engine --engine detector.engine --build-record build.json --target inventory.json --strict --json

Omit `--json` to see each value alongside its source. Here the build records TensorRT 10.3.0.30 and the target inventory reports 10.2.0.19. The command exits 1.

    [FAIL] engine.tensorrt: Build tensorrt='10.3.0.30', target runtimes.tensorrt='10.2.0.19'.

A digest mismatch also gives exit code 1. All four environment comparisons stay `UNKNOWN` because the record describes different engine bytes. A missing digest or comparison field gives exit code 3 with `--strict` when there are no failures. When the digest and all four fields match, the command exits 0. The next bench check is to load this engine and run representative inference on the intended hardware. It remains `REQUIRES_HARDWARE` in every offline comparison.

### Reading the CUDA evidence for a republished image tag

These synthetic reports use the same JetPack image tag and a target declaring CUDA 12.6. The digest abbreviations identify the two test fixtures.

| Image inspected | Digest | CUDA declared in image config | CUDA in local package database | CUDA check |
| --- | --- | --- | --- | --- |
| First build | `sha256:aaaa…` | 12.6 | 12.2 | `UNKNOWN` (sources disagree) |
| Replacement | `sha256:bbbb…` | 12.6 | 12.6 | `REQUIRES_HARDWARE` (sources agree) |
| First build, registry metadata only | `sha256:aaaa…` | 12.6 | Unavailable | `REQUIRES_HARDWARE` (declaration only) |

In the image report, inspect `runtime.cuda.detail.observed_in_image` before relying on a package version. It is null in the registry-only case.
