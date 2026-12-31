# Nightly parity & conformance drift watch — 2026-12-31

- Overall: **drift**
- Regression: **no**
- Pin mismatch: **no**
- Upstream drift: **yes**
- Workflow run: https://github.com/zerosoul13/graphite-rs-stack/actions/runs/52990443247
- Commit: `1faf801a88b965eaa7dceff8e88fb069e9ad2946`

| Check | Status | Summary |
| --- | --- | --- |
| `reference-graphite` | passed | 15/16 passed, 0 failed, 0 errored, 1 skipped; exit 0 |
| `legacy-graphite-api` | passed | 14/16 passed, 0 failed, 0 errored, 2 skipped; exit 0 |
| `graphite-rs-stack` | passed | 16/16 passed, 0 failed, 0 errored, 0 skipped; exit 0 |
| `graphite-api-rs` | passed | 13/16 passed, 0 failed, 0 errored, 3 skipped; exit 0 |
| `go-carbon-parity` | passed | 11/11 in-contract, 0 unexpected |
| `carbon-relay-parity` | passed | exit 0 |
| `oracle-pins` | passed | errors=0, checks=12, upstream drift=1 |
| `component-pins` | passed | errors=0, checks=3 |
| `adversarial` | passed | checked=234, unexpected=0, tracked=27, deliberate=1 |

## Details

### Oracle pin consistency and upstream drift — PASSED


Upstream drift requiring explicit pin review:

| Oracle | Pinned | Latest | Detail |
| --- | --- | --- | --- |
| `carbon-relay-ng` | `v1.5.22` | `v1.5.23` | upstream has newer stable tag v1.5.23 (pinned v1.5.22) |

## Report history and artifacts

- Per-job JSON reports and logs are uploaded as `nightly-*` workflow artifacts.
- Durable copies are committed to the `nightly-reports` branch under `nightly/2026-12-31/` (with `latest.json` at the branch root).
- Triage and pin-change steps: `docs/nightly-drift-watch.md`, `docs/oracle-matrix.md`.
