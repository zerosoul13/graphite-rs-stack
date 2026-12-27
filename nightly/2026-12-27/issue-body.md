# Nightly parity & conformance drift watch — 2026-12-27

- Overall: **regression**
- Regression: **no**
- Pin mismatch: **yes**
- Upstream drift: **no**
- Workflow run: https://github.com/zerosoul13/graphite-rs-stack/actions/runs/52124219618
- Commit: `ba163ad08248bee68f85618c393ffa7fabde2c90`

| Check | Status | Summary |
| --- | --- | --- |
| `reference-graphite` | passed | 15/16 passed, 0 failed, 0 errored, 1 skipped; exit 0 |
| `legacy-graphite-api` | passed | 14/16 passed, 0 failed, 0 errored, 2 skipped; exit 0 |
| `graphite-rs-stack` | passed | 16/16 passed, 0 failed, 0 errored, 0 skipped; exit 0 |
| `graphite-api-rs` | passed | 13/16 passed, 0 failed, 0 errored, 3 skipped; exit 0 |
| `go-carbon-parity` | passed | 11/11 in-contract, 0 unexpected |
| `carbon-relay-parity` | passed | exit 0 |
| `oracle-pins` | passed | errors=0, checks=12, upstream drift=0 |
| `component-pins` | failed | errors=2, checks=3; go-carbon-rs: stale pin: docker/go-carbon-rs.Dockerfile:GO_CARBON_RS_REF=f81b7760a42d86b0d79a19d0144af453350cd799 is 1 commit(s) behind reviewed main (983c06069ed29cb71c192da774fb7284d7db83ce); upd... |
| `adversarial` | passed | checked=234, unexpected=0, tracked=27, deliberate=1 |

## Details

### Component pin freshness (reviewed component mains) — FAILED

- Error: `go-carbon-rs: stale pin: docker/go-carbon-rs.Dockerfile:GO_CARBON_RS_REF=f81b7760a42d86b0d79a19d0144af453350cd799 is 1 commit(s) behind reviewed main (983c06069ed29cb71c192da774fb7284d7db83ce); update the pin to 983c06069ed29cb71c192da774fb7284d7db83ce and refresh the proof wall; graphite-api-rs: stale pin: docker/graphite-api.Dockerfile:GRAPHITE_API_REF=8f09afba7fe1658564c8ed9ca5960e4519b44e4a is 1 commit(s) behind reviewed main (038621ecb93727bb2bc25cde72d809fa2088847e); update the pin to 038621ecb93727bb2bc25cde72d809fa2088847e and refresh the proof wall`
- go-carbon-rs: stale pin: docker/go-carbon-rs.Dockerfile:GO_CARBON_RS_REF=f81b7760a42d86b0d79a19d0144af453350cd799 is 1 commit(s) behind reviewed main (983c06069ed29cb71c192da774fb7284d7db83ce); update the pin to 983c06069ed29cb71c192da774fb7284d7db83ce and refresh the proof wall
- graphite-api-rs: stale pin: docker/graphite-api.Dockerfile:GRAPHITE_API_REF=8f09afba7fe1658564c8ed9ca5960e4519b44e4a is 1 commit(s) behind reviewed main (038621ecb93727bb2bc25cde72d809fa2088847e); update the pin to 038621ecb93727bb2bc25cde72d809fa2088847e and refresh the proof wall

## Report history and artifacts

- Per-job JSON reports and logs are uploaded as `nightly-*` workflow artifacts.
- Durable copies are committed to the `nightly-reports` branch under `nightly/2026-12-27/` (with `latest.json` at the branch root).
- Triage and pin-change steps: `docs/nightly-drift-watch.md`, `docs/oracle-matrix.md`.
