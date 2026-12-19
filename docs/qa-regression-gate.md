# QA defect-regression gate (containerized CI)

The authoritative Compose-hosted regression gate is the `rust-compose` job in
[`.github/workflows/conformance.yml`](../.github/workflows/conformance.yml)
(`Graphite Rust stack (containerized end-to-end)`). It builds the Compose
images, starts the full stack, runs every defect assertion below in one run,
and uploads the `graphite-rs-stack-e2e` artifact with a 30-day retention window.
QA can verify each defect from that artifact and the workflow logs without a
local Docker/Podman/make installation.

## How to read the artifact

`actions/upload-artifact` strips the common `reports/` root, so repository paths
`reports/X` appear as artifact member `X`, and `reports/ci/X` appears as
`ci/X`. The diagnostic step runs with `if: always()`, so reports and logs exist
even when a regression fails. A failed regression step also exits non-zero
(`set -o pipefail`), and the job status is red; no regression step is
`continue-on-error` or conditionally skipped.

Download and inspect (replace `<run-id>` with the green `workflow_dispatch` run
on `main`):

```bash
gh run download <run-id> -R zerosoul13/graphite-rs-stack \
  -n graphite-rs-stack-e2e -D /tmp/e2e
ls /tmp/e2e /tmp/e2e/ci
```

## Defect -> assertion -> artifact map

| Defect | CI step / assertion ID | Artifact members (repo paths) | Expected pass output | Failure behavior / negative evidence |
| --- | --- | --- | --- | --- |
| **DEF-001** (render non-finite + empty window + `tags.name`) | Step: `Prove stored +Inf renders 200 and empty windows return the aligned null grid (DEF-001)` -> `make render-regression`. Assertions: `carbon-send`, `clickhouse-nonfinite-row`, `render-inf-normalized`, `render-empty-window-grid`, `render-tags-name` | `render-regression.json` (`reports/render-regression.json`), `ci/render-regression.log` (`reports/ci/render-regression.log`), `ci/graphite-api.Dockerfile` (pin `ae8557b`) | Header `Summary: 5 passed, 0 failed (5 total)`; `PASSED render-inf-normalized: HTTP 200; +Inf ... normalized to null, finite point preserved`; `PASSED render-empty-window-grid: HTTP 200; 4 aligned null grid points ...`; `PASSED render-tags-name: both render responses include tags.name='...'`; report `summary.passed == 5`, `summary.failed == 0` | Any failed check prints `FAILED ...`, exits non-zero, and writes `failed > 0`. Negative evidence: PR #42 native run at old pin `6d6d829` was **2 passed / 3 failed** (HTTP 503 non-finite error, empty window `[]`, missing `tags.name`); unit tests `test_render_regression.py::test_regression_fails_on_stale_pin_responses`, `::test_missing_tags_name_fails`, and `::test_cli_writes_report_and_exits_nonzero_on_stale_pin` |
| **DEF-003** (stale carbon-relay pin / BRO-48 config parity; render path traverses relay) | Same DEF-001 render path plus conformance and readiness steps; the unique metric is sent on host `2003` -> `carbon-relay` -> `go-carbon-rs` -> ClickHouse. Relay image pin is recorded in `ci/carbon-relay.Dockerfile` (`CARBON_RELAY_REF=4330fa6`, includes BRO-48 config-parity fix `f56f220` and BRO-61 `/readyz`). Conformance config signals `config-valid`/`config-invalid` exercise the configured config checks | `ci/carbon-relay.Dockerfile` (pin `4330fa6`), `ci/render-regression.log` (`PASSED carbon-send: sent ... to 127.0.0.1:2003` and two ClickHouse rows), `ci/verify.log` (stack health), `graphite-rs-stack.json` (`config-valid`, `config-invalid` passed), `ci/readiness-gate.log` (`baseline-healthy` all 8 services healthy, including `carbon-relay`) | `PASSED carbon-send`; `PASSED clickhouse-nonfinite-row: 2 rows stored ...`; `graphite-rs-stack.json` `summary.passed == 16`, `failed == 0`; `ci/readiness-gate.log` baseline includes `carbon-relay /readyz HTTP 200`; `ci/carbon-relay.Dockerfile` shows relay pin `4330fa6` | If the relay pin is stale or the relay is absent/misconfigured, `render-regression` fails at `carbon-send`/`clickhouse-nonfinite-row` or `make up` health wait fails; the readiness gate raises `GateError` when `carbon-relay /readyz` does not return 200 at baseline. Pin ancestry was verified with `gh api repos/zerosoul13/carbon-relay-rs/compare/f56f220...4330fa6` (`status: ahead`, 2 commits: BRO-49 docs + BRO-61 `/readyz`) |
| **DEF-002** (graphite-api `/readyz` false-green during metrics-table fault) | Step: `Prove ingest, graphite-api, and carbon-relay readiness fail on outage, table loss, and relay destination outage, then recover (DEF-002/DEF-009)` -> `scripts/readiness_gate_check.py --require-container-health`. Assertions: `baseline-graphite-api-ready`, `write-path-api-unhealthy`, `write-path-api-recovery` | `ci/readiness-gate.json` (`reports/ci/readiness-gate.json`), `ci/readiness-gate.log`, `ci/compose.yaml` (graphite-api healthcheck uses `/readyz`), `ci/graphite-api.Dockerfile` (pin `ae8557b`, table-probe `/readyz`) | `ci/readiness-gate.log` has `PASSED baseline-graphite-api-ready: graphite-api /readyz HTTP 200 'ready'`; `PASSED write-path-api-unhealthy: graphite-api /readyz HTTP 503 ... with metrics renamed ...; container health unhealthy`; `PASSED write-path-api-recovery: graphite-api /readyz HTTP 200 ...; container health healthy`; JSON checks all `status: "passed"` and `summary.failed == 0` | A false-green API blocks the gate with `FAILED error: graphite-api /readyz did not return HTTP 503 within ... (last: HTTP 200 'ready')`, exits non-zero, writes an error in `ci/readiness-gate.json`. Negative unit test: `tests/test_readiness_gate_check.py::ReadinessGateUnitTests::test_gate_fails_if_graphite_api_readyz_stays_green_during_table_fault` (injects a green API during table fault and asserts the expected error) |
| **DEF-009** (carbon-relay `/readyz` destination-outage readiness + `/health` liveness + healthcheck switch) | Same readiness step. Assertions: `baseline-healthy` (includes `carbon-relay /readyz HTTP 200`), `relay-destination-outage-unhealthy`, `relay-destination-outage-recovery` | `ci/readiness-gate.json`, `ci/readiness-gate.log`, `ci/compose.yaml` (`carbon-relay` healthcheck uses `http://127.0.0.1:9110/readyz`), `ci/carbon-relay.Dockerfile` (pin `4330fa6`) | `PASSED relay-destination-outage-unhealthy: carbon-relay /readyz HTTP 503 'not ready: storage_ingest_2003: destination disconnected' after ingest stop; /health HTTP 200 'ok'; container health unhealthy`; `PASSED relay-destination-outage-recovery: carbon-relay /readyz HTTP 200 'ok' after ingest restart; ingest /readyz HTTP 200 'ready'; container health healthy` | A relay `/readyz` that stays green, a `/health` that turns non-200, or a non-`/readyz` healthcheck fails the gate (`FAILED error: carbon-relay /readyz did not return HTTP 503 ...` or `/health liveness did not stay 200 ...`) with non-zero exit. Negative unit test: `tests/test_readiness_gate_check.py::ReadinessGateUnitTests::test_gate_fails_if_relay_readyz_stays_green_during_destination_outage` |
| **DEF-010** (stale component pins, retired interim ingest in nightly, adversarial corpus not in CI; BRO-62) | PR job `component-pins` -> `scripts/check_component_pins.py`; nightly job `component-graphite-api-conformance` (current `go-carbon-rs` main -> ClickHouse -> current `graphite-api-rs` main via shipped schema); nightly job `adversarial-corpus` -> `adversarial/run.py --gate`; unit fixtures `tests/test_component_pins.py`, `tests/test_adversarial.py`, `tests/test_drift_watch.py` | `component-pin-freshness` (PR: `component-pins.json`, `ci/component-pins.log`), `nightly-component-pins` (`component-pins.json`/`.log`), `nightly-graphite-api-rs` (`graphite-api-rs.json`, `go-carbon-rs-main.log`, `graphite-api-rs-main.log`), `nightly-adversarial` (`adversarial.json`, `adversarial.log`) | Pin job: `component pin freshness check ok (3 component pins fresh)` and `[ok] ... matches reviewed main (...)`; nightly graphite-api report `summary.passed == 13`, `failed == 0` with no `brownfield-ingest`; adversarial report `gate.status == "passed"`, `checked == 233`, `unexpected_count == 0`, accepted tracked/out-of-scope/deliberate counts; drift summary `pin_mismatch == false`, `regression == false` | A stale pin fails with `stale pin: ... is N commit(s) behind reviewed main (...)` (DEF-001/DEF-003 negative fixture `tests/fixtures/component_pins/def001_003/`); an unexpected adversarial divergence or a regression of a `fixed` case fails with `UNEXPECTED <key> [divergence/...]: ...` (fixture `tests/fixtures/adversarial/unexpected_divergence.json`); missing/retired ingest fails the nightly conformance job. Drift watch sets `pin_mismatch`/`regression` and fails. |
| **DEF-004** (numeric fractional timestamps accepted and truncated/aligned) | Step: `Run golden-signal conformance against the Compose stack` -> `python3 -m conformance run --target targets/graphite-rs-stack.json --no-lifecycle --report reports/graphite-rs-stack.json`. Signal `malformed-lines`, observation `fractional-timestamp-series` (fixture line `gold.malformed.floatts 5 {base-60}.9`) | `graphite-rs-stack.json` (`reports/graphite-rs-stack.json`), `ci/conformance.log` (`reports/ci/conformance.log`), `ci/conformance-diffs.txt` (diagnostics) | `ci/conformance.log` contains `PASS  malformed-lines (...)` and `Summary: 16 passed, 0 failed, 0 errored, 0 skipped (16 total)`; `graphite-rs-stack.json` signal `malformed-lines` `status == "passed"`, observation `fractional-timestamp-series` `status == "passed"` with `diffs == []` and expected/actual points `[[-60, 5], [0, null]]` | If the fractional timestamp is rejected, the render observation has no `gold.malformed.floatts` series and the runner fails with a `missing_series` diff in `ci/conformance-diffs.txt`, exits non-zero. Negative evidence: `tests/test_malformed_lines_signal.py` injects a reject-style empty-series observation against the fixture expectation and asserts the `missing_series` diff (and asserts the fixture carries the `{base-60}.9` line and stored point) |

## Local verification commands

Run before relying on CI artifacts (unit and repository gates):

```bash
python3 -m unittest discover -s tests -q
python3 scripts/proof_freshness.py
python3 scripts/check_oracle_pins.py
python3 scripts/check_component_pins.py
python3 adversarial/run.py --gate-only reports/adversarial.json
```

Negative evidence targeted commands (all should pass):

```bash
python3 -m unittest \
  tests.test_render_regression.RenderRegressionTests.test_regression_fails_on_stale_pin_responses -v
python3 -m unittest \
  tests.test_readiness_gate_check.ReadinessGateUnitTests.test_gate_fails_if_graphite_api_readyz_stays_green_during_table_fault -v
python3 -m unittest \
  tests.test_readiness_gate_check.ReadinessGateUnitTests.test_gate_fails_if_relay_readyz_stays_green_during_destination_outage -v
python3 -m unittest tests.test_malformed_lines_signal -v
python3 -m unittest tests.test_component_pins tests.test_adversarial tests.test_drift_watch -q
```

The `rust-compose` job is the authoritative end-to-end run because it is the
only environment that builds and starts the Compose stack with Docker; the
fix tasks' local unit tests and the negative fixtures above prove the
assertions fail loudly when a defect is present.
