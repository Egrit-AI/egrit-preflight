# Compare a TensorRT engine build with a saved device inventory

Export a target record with `device --inventory --json`. Alongside the engine, record the build machine's exact device-tree model and runtime versions. Example build record (replace the placeholders):

    {"engine_sha256":"sha256:<64 hex digits>","module":"<device-tree model>","jetpack":"6.2","l4t":"36.4.3","tensorrt":"10.3.0.30"}

    egrit-preflight engine --engine detector.engine --build-record build.json --target inventory.json --strict --json

A digest mismatch fails. Missing build facts remain unknown. Exact recorded field matches describe the supplied configuration. The next bench check is to load this candidate and run representative inference on the intended hardware.

A synthetic regression example for republished image tags is in `tests/test_packages.py`: the same tag at two different digests declares CUDA 12.6, while the first package database contains 12.2 and the replacement contains 12.6. A registry-only report can establish declarations, while installed package evidence requires the local layers.
