# ADR 0003: Bump the carbon-relay-ng oracle pin to v1.5.23

- Status: Accepted
- Date: 2026-12-31
- Owner: Carbon Engineer (BRO-437)
- Related: `docs/adr/0001-nightly-parity-drift-watch-and-oracle-pins.md`,
  `docs/oracle-matrix.md`, `oracles/pins.json`,
  `docs/contract/drop-in.md` Section 9, `zerosoul13/graphite-rs-stack#201`

## Context

The nightly drift watch on 2026-12-30 and 2026-12-31 was otherwise green
(no conformance regression, no pin mismatch, `carbon-relay-parity` passed
against the pinned v1.5.22 oracle) but reported upstream drift:
`grafana/carbon-relay-ng` published stable tag `v1.5.23` on 2026-12-30, newer
than the pinned `v1.5.22` (`e1c18be`).

Upstream comparison `v1.5.22...v1.5.23` (`1ac54054569d3841f43c2d0ec4db324de522523b`)
contains four commits and touches only `CHANGELOG.md`, `go.mod`, and `go.sum`:

- `go.opentelemetry.io/otel` (and `otel/log`, `otel/metric`, `otel/trace`)
  v1.44.0 -> v1.47.0 (security fixes), plus transitive `go-logr/logr`
  v1.4.3 -> v1.4.4.
- No source files under the relay, routing, matcher, aggregation, spool, input
  (plaintext/pickle), or destination packages changed.
- The v1.5.23 release notes body is empty; the CHANGELOG entry records the
  OpenTelemetry security update.

This is a pin change under `docs/contract/drop-in.md` Section 9 and therefore
requires contract review, an ADR, a coordinated manifest/matrix/proof-wall/
component-script update, and parity evidence.

## Decision

Bump the pinned `carbon-relay-ng` oracle from `v1.5.22` (`e1c18be`) to
`v1.5.23` (`1ac54054569d3841f43c2d0ec4db324de522523b`) in
`oracles/pins.json`, and update all current pin references together:

- `docs/oracle-matrix.md` and `docs/proof-wall.json` (including the
  adversarial oracle metadata and the relay `readme_ref` pointing at the
  merged `carbon-relay-rs` main commit `f23fd4cad48bcb56b4582b41ac0bf899a5970b33`
  that carries the companion oracle-pin update);
- stack README/docs/workflow labels and `scripts/drift_watch.py`
  component-parity labels;
- the companion `carbon-relay-rs` change (`scripts/build-oracle.sh`,
  README/contract/scorecard pin references).

Contract review: Section 9 defines an oracle pin change as change-control
relevant, but this bump does not alter any profile pin table, clause,
expected observation, or signal in `docs/contract/drop-in.md`; the
`carbon-relay-ng` pin is a component-parity oracle only (not a profile
oracle), and upstream behaviour relevant to the contract is unchanged. No
contract version bump or expected-output change is needed.

## Evidence

- Release/diff review:
  `gh api repos/grafana/carbon-relay-ng/compare/v1.5.22...v1.5.23` — 4 commits,
  files `CHANGELOG.md`, `go.mod`, `go.sum`; tag commit
  `1ac54054569d3841f43c2d0ec4db324de522523b`.
- Oracle build: `carbon-relay-ng` v1.5.23 built with Go 1.26.12
  (`go build ./cmd/carbon-relay-ng`, CGO disabled).
- Parity run against `carbon-relay-rs` main (`f23fd4c`, identical tree to the
  verified PR #85 head `c3edc1a`):
  `PARITY_SUBJECT=<carbon-relay-rs>/target/release/carbon-relay cargo test --locked`
  with the v1.5.23 oracle — **76 passed, 0 failed, 0 ignored** across 13
  compiled test binaries plus the parity doc-tests group (14 test-result
  groups: `carbon-relay` unit tests, `prometheus`, `readiness`, `parity`
  unit tests, `backpressure`, `criteria`, `differential`,
  `drop_in_contract`, `grafananet`, `instrumentation`, `outage`, `pickle`,
  `routing`, and parity doc-tests).
- `python3 scripts/check_oracle_pins.py` — manifest/matrix/contract/targets/
  Dockerfiles consistent.
- `python3 scripts/check_component_pins.py` — component image pins match
  reviewed component mains, including `CARBON_RELAY_REF` refreshed to
  `carbon-relay-rs` main `f23fd4cad48bcb56b4582b41ac0bf899a5970b33` after
  PR #85 merged.

## Consequences

- The nightly parity and adversarial jobs build carbon-relay-ng v1.5.23; the
  drift watch clears the `carbon-relay-ng` upstream-drift entry once the next
  nightly run runs on `main`.
- Behavioural oracle claims are unchanged: the only upstream change is a Go
  dependency security refresh. No capability status or proof claim is
  upgraded by this ADR.
- The `carbon-relay-rs` companion change updates its oracle build script and
  pin references; the stack's component image pin (`CARBON_RELAY_REF`) is
  refreshed to the merged `carbon-relay-rs` main commit
  `f23fd4cad48bcb56b4582b41ac0bf899a5970b33` per the component-pin freshness
  procedure.
