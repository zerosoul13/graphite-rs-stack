# Nightly parity & conformance drift watch — 2026-12-17

- Overall: **regression**
- Regression: **yes**
- Pin mismatch: **no**
- Upstream drift: **no**
- Workflow run: https://github.com/zerosoul13/graphite-rs-stack/actions/runs/50170377080
- Commit: `e03fedad681117b0aa8a91bee847b892f0ca096a`

| Check | Status | Summary |
| --- | --- | --- |
| `reference-graphite` | passed | 15/16 passed, 0 failed, 0 errored, 1 skipped; exit 0 |
| `legacy-graphite-api` | passed | 14/16 passed, 0 failed, 0 errored, 2 skipped; exit 0 |
| `graphite-rs-stack` | passed | 16/16 passed, 0 failed, 0 errored, 0 skipped; exit 0 |
| `graphite-api-rs` | passed | 13/16 passed, 0 failed, 0 errored, 3 skipped; exit 0 |
| `go-carbon-parity` | missing | report not found |
| `carbon-relay-parity` | passed | exit 0 |
| `oracle-pins` | passed | errors=0, checks=12, upstream drift=0 |

## Details

### go-carbon v0.19.1 oracle parity (go-carbon-rs) — MISSING

- Error: `report not found`

## Report history and artifacts

- Per-job JSON reports and logs are uploaded as `nightly-*` workflow artifacts.
- Durable copies are committed to the `nightly-reports` branch under `nightly/2026-12-17/` (with `latest.json` at the branch root).
- Triage and pin-change steps: `docs/nightly-drift-watch.md`, `docs/oracle-matrix.md`.
