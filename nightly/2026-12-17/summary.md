# Nightly parity & conformance drift watch — 2026-12-17

- Overall: **regression**
- Regression: **yes**
- Pin mismatch: **no**
- Upstream drift: **no**
- Workflow run: https://github.com/zerosoul13/graphite-rs-stack/actions/runs/50167754373
- Commit: `3b4ea23820b112024343a35b1b74285d75227ab9`

| Check | Status | Summary |
| --- | --- | --- |
| `reference-graphite` | passed | 15/16 passed, 0 failed, 0 errored, 1 skipped; exit 0 |
| `legacy-graphite-api` | passed | 14/16 passed, 0 failed, 0 errored, 2 skipped; exit 0 |
| `graphite-rs-stack` | missing | report not found |
| `graphite-api-rs` | passed | 13/16 passed, 0 failed, 0 errored, 3 skipped; exit 0 |
| `go-carbon-parity` | missing | report not found |
| `carbon-relay-parity` | failed | exit 101; cargo test exited 101 |
| `oracle-pins` | passed | errors=0, checks=12, upstream drift=0 |

## Details

### Golden-signal conformance (Graphite Rust stack) — MISSING

- Error: `report not found`

### go-carbon v0.19.1 oracle parity (go-carbon-rs) — MISSING

- Error: `report not found`

### carbon-relay-ng v1.5.22 oracle parity (carbon-relay-rs) — FAILED

- Error: `cargo test exited 101`
```text
test result: ok. 33 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 2.10s
test result: ok. 1 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.10s
test result: ok. 0 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s
test result: ok. 1 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 14.14s
test result: ok. 3 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 78.45s
test result: ok. 2 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 71.55s
test witness_connection_thread_scaling_differs ... FAILED
test witness_outage_burst_intake_differs ... ok
failures:
---- witness_connection_thread_scaling_differs stdout ----
thread 'witness_connection_thread_scaling_differs' (15446) panicked at crates/parity/tests/drop_in_contract.rs:405:9:
assertion failed: wait_port(listen, Duration::from_secs(3))
failures:
    witness_connection_thread_scaling_differs
test result: FAILED. 5 passed; 1 failed; 0 ignored; 0 measured; 0 filtered out; finished in 17.45s
error: test failed, to rerun pass `-p parity --test drop_in_contract`
```

## Report history and artifacts

- Per-job JSON reports and logs are uploaded as `nightly-*` workflow artifacts.
- Durable copies are committed to the `nightly-reports` branch under `nightly/2026-12-17/` (with `latest.json` at the branch root).
- Triage and pin-change steps: `docs/nightly-drift-watch.md`, `docs/oracle-matrix.md`.
