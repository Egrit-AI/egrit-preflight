# Update assessment example

Last updated: 2026-12-23 (first version, #268)

Synthetic files only: the store paths, sizes and key name are made up, and no board produced the inventory.

| Path | What it is |
|---|---|
| [current.json](current.json) | A three-path Nix export standing for what a board carries now. |
| [candidate.json](candidate.json) | The candidate: a new system root, a new application and a new kernel. |
| [inventory-before.json](inventory-before.json) | The Nix facts of an inventory record, cut down to the fields `update` reads. |
| [assessment.json](assessment.json) | The result. The added paths do not fit the observed space (`FAIL`), and the kernel change is `REQUIRES_HARDWARE`. |

```sh
egrit-preflight update --from examples/update/current.json --to examples/update/candidate.json --inventory examples/update/inventory-before.json
```

It exits 1 because of the space check. See [docs/update.md](../../docs/update.md) for each check.
