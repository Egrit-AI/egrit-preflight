# Interpreting carrier discovery

Last updated: 2026-12-13

Engineering note for [#179](https://github.com/Egrit-AI/egrit-preflight/issues/179). The carrier section of `device --inventory --json` describes what the collecting process can see.

## Why a carrier can be unknown

The [Antmicro board guide](https://github.com/antmicro/jetson-orin-baseboard/blob/34f0e7f5fbca441191e20ed55d93cf8614e12bed/doc/source/getting_started.md#L133-L179) uses a reference-board identifier in a BSP filename for its own baseboard. The [NVIDIA board configuration guide](https://docs.nvidia.com/jetson/archives/r36.4.4/DeveloperGuide/HR/JetsonModuleAdaptationAndBringUp/JetsonOrinNxNanoSeries.html#board-configuration) describes custom carrier configuration. The [source review on #179](https://github.com/Egrit-AI/egrit-preflight/issues/179#issuecomment-7520332463) records the resulting evidence rule. Treat module identity, BSP configuration, physical carrier identity and carrier revision as separate facts.

A recognised device-tree compatible yields a declared carrier. Conflicting recognised IDs or a module-only compatible leave carrier identity unknown. When neither device-tree compatible source yields entries, the carrier fact records the read failure and its source. A readable fallback can still supply a declaration. An unrecognised ID means the collector actually read compatible entries. The collector reads visible EEPROM paths for presence only. Each enumeration count describes directory entries before filtering. A visible empty directory has count zero. Missing, denied and over-limit scans have an unknown count and a reason. Retain that metadata when consuming a device list.

Network rows retain short numbered `eth`, `wlan`, `can` and `usb` names. Other interface names are exported as `null` because they can contain site labels or MAC addresses. A row with a hidden name still represents a visible interface. Unrecognised operational states are also `null`.

PCI and USB identifier fields retain their expected hexadecimal spelling. Other values are exported as `null`. Device-tree status rows retain common bus and peripheral node names with an optional hexadecimal unit address. Other names and unrecognised statuses are exported as `null`; a board-specific `fail-*` reason is exported as `fail`. The row remains visible when a field is withheld.

The carrier section keeps conventional PCI slots, USB bus paths, I²C client paths, block device names and video device numbers. Other entry names appear as `null` while the device row and enumeration count remain available. In a full inventory, also review `inventory.facts.model.value`: the device tree can supply a site-specific model label.

## Synthetic profile and discovery example

Use the existing [complete vendor profile fixture](../tests/fixtures/profiles/valid/complete-declared.json) with the [vendor profile reader](vendor-target-profile.md). From a repository checkout with the CLI installed, run:

```sh
egrit-preflight target --from-profile tests/fixtures/profiles/valid/complete-declared.json
```

The fixture declares an Orin NX module and lists CSI camera and GPU requirements. The exported target carries `status: declared`. Its hardware revision belongs to the vendor's identified configuration. It cannot fill a missing observation of the physical carrier revision.

For a separate synthetic inventory containing only the module compatible `nvidia,p3767-0005` and no video directory, the carrier object inside the carrier discovery section is:

```json
{
  "value": null,
  "source": "/proc/device-tree/compatible",
  "status": "unknown",
  "reason": "no recognised carrier ID in device-tree compatible"
}
```

In the same fixture, `enumeration.video` reports an unknown count from `/sys/class/video4linux` with reason `unavailable or unreadable`. An application comparing the two records should retain the declared camera requirement and the unknown camera evidence independently. No physical session was used for this example.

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
