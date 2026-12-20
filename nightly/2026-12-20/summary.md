# Nightly parity & conformance drift watch — 2026-12-20

- Overall: **regression**
- Regression: **no**
- Pin mismatch: **yes**
- Upstream drift: **no**
- Workflow run: https://github.com/zerosoul13/graphite-rs-stack/actions/runs/50631528789
- Commit: `288f5bb121dcafa59b10f9b1547309d2bcfe6be9`

| Check | Status | Summary |
| --- | --- | --- |
| `reference-graphite` | passed | 15/16 passed, 0 failed, 0 errored, 1 skipped; exit 0 |
| `legacy-graphite-api` | passed | 14/16 passed, 0 failed, 0 errored, 2 skipped; exit 0 |
| `graphite-rs-stack` | passed | 16/16 passed, 0 failed, 0 errored, 0 skipped; exit 0 |
| `graphite-api-rs` | passed | 13/16 passed, 0 failed, 0 errored, 3 skipped; exit 0 |
| `go-carbon-parity` | passed | 11/11 in-contract, 0 unexpected |
| `carbon-relay-parity` | passed | exit 0 |
| `oracle-pins` | passed | errors=0, checks=12, upstream drift=0 |
| `component-pins` | failed | errors=2, checks=3; carbon-relay-rs: stale pin: docker/carbon-relay.Dockerfile:CARBON_RELAY_REF=6c124a942ebcc7c43e1881c81ce0abd3c94c5c6b is 3 commit(s) behind reviewed main (d4f1bf9cf33e599a177b3062fc5e4524d5ef9c2f); ... |
| `adversarial` | passed | checked=234, unexpected=0, tracked=27, deliberate=1 |

## Details

### Component pin freshness (reviewed component mains) — FAILED

- Error: `carbon-relay-rs: stale pin: docker/carbon-relay.Dockerfile:CARBON_RELAY_REF=6c124a942ebcc7c43e1881c81ce0abd3c94c5c6b is 3 commit(s) behind reviewed main (d4f1bf9cf33e599a177b3062fc5e4524d5ef9c2f); update the pin to d4f1bf9cf33e599a177b3062fc5e4524d5ef9c2f and refresh the proof wall; go-carbon-rs: stale pin: docker/go-carbon-rs.Dockerfile:GO_CARBON_RS_REF=f04446db42badd8ca1b1602763907fd29e3c05a7 is 3 commit(s) behind reviewed main (15ffb0eee43cff757da46c61ef0bfd30292b1cf2); update the pin to 15ffb0eee43cff757da46c61ef0bfd30292b1cf2 and refresh the proof wall`
- carbon-relay-rs: stale pin: docker/carbon-relay.Dockerfile:CARBON_RELAY_REF=6c124a942ebcc7c43e1881c81ce0abd3c94c5c6b is 3 commit(s) behind reviewed main (d4f1bf9cf33e599a177b3062fc5e4524d5ef9c2f); update the pin to d4f1bf9cf33e599a177b3062fc5e4524d5ef9c2f and refresh the proof wall
- go-carbon-rs: stale pin: docker/go-carbon-rs.Dockerfile:GO_CARBON_RS_REF=f04446db42badd8ca1b1602763907fd29e3c05a7 is 3 commit(s) behind reviewed main (15ffb0eee43cff757da46c61ef0bfd30292b1cf2); update the pin to 15ffb0eee43cff757da46c61ef0bfd30292b1cf2 and refresh the proof wall

## Report history and artifacts

- Per-job JSON reports and logs are uploaded as `nightly-*` workflow artifacts.
- Durable copies are committed to the `nightly-reports` branch under `nightly/2026-12-20/` (with `latest.json` at the branch root).
- Triage and pin-change steps: `docs/nightly-drift-watch.md`, `docs/oracle-matrix.md`.
