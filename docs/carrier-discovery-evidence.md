# Interpreting carrier discovery

Last updated: 2026-12-09

Engineering note for [#179](https://github.com/Egrit-AI/egrit-preflight/issues/179). The carrier section of `device --inventory --json` describes what the collecting process can see.

## Why a carrier can be unknown

The [Antmicro board guide](https://github.com/antmicro/jetson-orin-baseboard/blob/34f0e7f5fbca441191e20ed55d93cf8614e12bed/doc/source/getting_started.md#L133-L179) uses a reference-board identifier in a BSP filename for its own baseboard. The [NVIDIA board configuration guide](https://docs.nvidia.com/jetson/archives/r36.4.4/DeveloperGuide/HR/JetsonModuleAdaptationAndBringUp/JetsonOrinNxNanoSeries.html#board-configuration) describes custom carrier configuration. The [source review on #179](https://github.com/Egrit-AI/egrit-preflight/issues/179#issuecomment-7520332463) records the resulting evidence rule. Treat module identity, BSP configuration, physical carrier identity and carrier revision as separate facts.

A recognised device-tree compatible yields a declared carrier. Conflicting recognised IDs or a module-only compatible leave carrier identity unknown. The collector reads visible EEPROM paths for presence only. Each enumeration count describes directory entries before filtering. A visible empty directory has count zero. Missing, denied and over-limit scans have an unknown count and a reason. Retain that metadata when consuming a device list.

## Checklist for an authorised physical session

| Step | Evidence to retain |
|---|---|
| Identify the session | Record the Preflight revision, collection time, boot/session reference and whether the collector saw the host or a container. |
| Identify the board independently | Record the module and carrier part numbers and revisions separately from a permitted board-label observation or asset record. Leave unreadable values unknown. Omit serial numbers from shared evidence. |
| Compare configuration | Compare the declared carrier with the independently identified board. Record any disagreement and keep both sources. |
| Compare peripherals | For each in-scope port, record which device was physically attached and which interface was visible during the same session. Record access restrictions and missing observations. |
| Record functionality | Link any separately authorised functional result to that port, target and session. A configured camera node alone establishes configuration only. |
| Review the handoff | Review the entire exported inventory for site identifiers before sharing. Keep the synthetic fixture results, hosted CI links and physical session record individually labelled. |

The checklist is unexecuted. Physical Orin and carrier-revision coverage await an authorised session.
