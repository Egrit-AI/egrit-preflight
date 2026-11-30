# Examples

Last updated: 2026-11-30 (the Azure Local 2610 image on Thor, declared) · 2026-11-26 (declared Thor and JetPack 7.2 records) · 2026-11-11 (the Orin Nano record names its module, `module_id`) · 2026-10-30

| Path | What it is |
|---|---|
| [targets/](targets/README.md) | Declared target records for recent JetPack releases, each citing NVIDIA's page and the date it was read. |
| [target-agx-thor-jetpack-7.2.json](target-agx-thor-jetpack-7.2.json) | JetPack 7.2 named for the Jetson AGX Thor developer kit, `module_id` `jetson-agx-thor-devkit`. NVIDIA's declared release values, not a device or Azure Local image reading. |
| [target-azure-local-2610-agx-thor.json](target-azure-local-2610-agx-thor.json) | The Azure Local 2610 small form factor image on the Jetson AGX Thor developer kit, as Microsoft's preview documentation declares it: JetPack 7.2, minimum UEFI 39.2.x and its documented limitations. Jetson Linux, CUDA and TensorRT are not stated by Microsoft and stay `null`, so those comparisons read `UNKNOWN`. Not a device reading. |
| [target-orin-nano-jetpack-6.2.json](target-orin-nano-jetpack-6.2.json) | The same JetPack 6.2 release as `targets/jetpack-6.2.json`, named for one module (Orin Nano 8GB developer kit, `module_id` `jetson-orin-nano-8gb-devkit`), as a worked example of a record you make your own. |
