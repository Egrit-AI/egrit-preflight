# Execution receipt example

Last updated: 2026-12-24 (first version, #268)

Synthetic files only: no workload was run to make this receipt.

| Path | What it is |
|---|---|
| [receipt.json](receipt.json) | A receipt that did not record IPv6 routes. It names the [candidate export](../update/candidate.json) of the update example as its workload. |
| [assessment.json](assessment.json) | The result. Network denial is `UNKNOWN`, because one fact is missing; the other two checks pass as `declared`. |

```sh
egrit-preflight receipt examples/receipt/receipt.json --workload examples/update/candidate.json
```

It exits 0, or 3 with `--strict`. See [docs/receipt.md](../../docs/receipt.md).
