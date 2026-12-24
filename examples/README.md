# Examples

Last updated: 2026-12-23 (the public accuracy example; a synthetic update assessment example) · 2026-12-03 (a declared Jetson AGX Orin 64GB module record) · 2026-11-30 (the Azure Local 2610 image on Thor, declared) · 2026-11-26 (declared Thor and JetPack 7.2 records) · 2026-11-11 (the Orin Nano record names its module, `module_id`) · 2026-10-30

| Path | What it is |
|---|---|
| [Jetson AI design shorts](jetson-design-shorts.md) | Three five-minute worked exercises on model selection, latency and fine-tuning, with a reusable comparison worksheet. |
| [public-accuracy/](public-accuracy/README.md) | Five scripts for an accuracy and repeat-build check of one public model on a Jetson you do not control: public material only, every output kept for checking elsewhere. Rehearsed off a Jetson; not run on a board. Not part of the wheel or the kit. |
| [update/](update/README.md) | A synthetic Nix update assessed offline with `update`: two exports, an inventory record and the result (#268). |
| [targets/](targets/README.md) | Declared target records for recent JetPack releases, each citing NVIDIA's page and the date it was read. |
| [target-agx-orin-64gb-jetpack-6.2.3.json](target-agx-orin-64gb-jetpack-6.2.3.json) | JetPack 6.2.3 named for the Jetson AGX Orin 64GB module, `module_id` `jetson-agx-orin-64gb`: the same release as `targets/jetpack-6.2.3.json`, with NVIDIA's pages re-read on 2026-12-03. NVIDIA's declared release values, not a device reading. NVIDIA's JetPack archive also lists the Jetson Orin family under JetPack 7.2.x; that is a different release and would be a different record. |
| [target-agx-thor-jetpack-7.2.json](target-agx-thor-jetpack-7.2.json) | JetPack 7.2 named for the Jetson AGX Thor developer kit, `module_id` `jetson-agx-thor-devkit`. NVIDIA's declared release values, not a device or Azure Local image reading. |
| [target-azure-local-2610-agx-thor.json](target-azure-local-2610-agx-thor.json) | The Azure Local 2610 small form factor image on the Jetson AGX Thor developer kit, as Microsoft's preview documentation declares it: JetPack 7.2, minimum UEFI 39.2.x and its documented limitations. Jetson Linux, CUDA and TensorRT are not stated by Microsoft and stay `null`, so those comparisons read `UNKNOWN`. Not a device reading. |
| [target-orin-nano-jetpack-6.2.json](target-orin-nano-jetpack-6.2.json) | The same JetPack 6.2 release as `targets/jetpack-6.2.json`, named for one module (Orin Nano 8GB developer kit, `module_id` `jetson-orin-nano-8gb-devkit`), as a worked example of a record you make your own. |
