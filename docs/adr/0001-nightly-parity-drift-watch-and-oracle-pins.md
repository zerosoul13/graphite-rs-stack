# ADR 0001: Nightly parity drift watch and explicit oracle pins

- Status: Accepted
- Date: 2026-12-17
- Owners: Graphite Engineer (BRO-18)
- Related: `docs/contract/drop-in.md`, `docs/oracle-matrix.md`, `oracles/pins.json`,
  `.github/workflows/nightly-drift-watch.yml`, `.github/workflows/conformance.yml`

## Context

The drop-in compatibility contract pins specific upstream oracle versions:
`carbon-relay-ng` v1.5.22 (`e1c18be`), `go-carbon` v0.19.1 (`9a857e8`),
Graphite-web `1.1.10`, `graphite-api` `1.1.3`, and Whisper `1.1.10`. Before this
change, those pins were repeated across the contract, target configs, reference
Dockerfiles, and component oracle build scripts, with no scheduled job verifying
them or detecting behavioural drift between releases. A silent pin edit or an
upstream release could go unnoticed until a manual release check, and a
conformance regression on the pinned stack was only caught on pull requests and
pushes to `main`.

`BRO-18` requires a scheduled job that runs golden-signal conformance and
component oracle parity against the pinned versions, retains report history, and
opens an issue/notification with the diff on regression or unexpected drift.
Oracle pin changes must stay explicit: contract review, ADR, and an updated
matrix, with no silent upgrades.

## Decision

1. **Single source of truth for pins.** `oracles/pins.json` records each pinned
   oracle's upstream repository, version, commit, artifact SHA-256 (where
   applicable), profile membership, and companion files. `docs/oracle-matrix.md`
   is the human-readable matrix and `docs/adr/` records pin decisions.
   `scripts/check_oracle_pins.py` verifies the manifest against the contract pin
   tables, target `oracles` metadata, reference Dockerfiles, the matrix, and the
   component oracle build scripts (`carbon-relay-rs` and `go-carbon-rs`
   `scripts/build-oracle.sh`). The check runs on pull requests and pushes in
   `.github/workflows/conformance.yml`, so inconsistent pins cannot merge
   silently.

2. **Nightly drift watch.** `.github/workflows/nightly-drift-watch.yml` runs
   daily at 07:17 UTC and on `workflow_dispatch`. Its jobs cover:
   - `oracle-pins`: local pin consistency plus upstream stable-tag drift
     detection through the GitHub API (pre-release tags are ignored).
   - `reference-graphite-web`: golden-signal conformance against the pinned
     `graphite-web` profile (go-carbon v0.19.1 + Graphite-web 1.1.10 + Whisper
     1.1.10).
   - `legacy-graphite-api`: golden-signal conformance against the pinned
     `graphite-api` profile (go-carbon v0.19.1 + graphite-api 1.1.3 + Whisper
     1.1.10) using the managed Compose oracle in
     `docker/reference/legacy-graphite-api/`.
   - `rust-stack-conformance`: golden-signal conformance against the Graphite
     Rust stack Compose target (`targets/graphite-rs-stack.json`) at the
     component commits pinned in this repository.
   - `component-carbon-relay-parity`: builds `carbon-relay-ng` v1.5.22 from the
     pin and runs `carbon-relay-rs`'s black-box parity tests (`cargo test` with
     `PARITY_SUBJECT`).
   - `component-go-carbon-parity`: builds go-carbon v0.19.1 and the Whisper dump
     helper and runs `go-carbon-rs`'s `go-carbon-parity` harness against
     ClickHouse.
   - `component-graphite-api-conformance`: builds current `go-carbon-rs` main
     (shipped ingest path) and current `graphite-api-rs` main, applies the
     shipped ClickHouse schema, and runs the golden-signal suite through
     go-carbon-rs -> ClickHouse -> graphite-api-rs. (Amended 2026-12-19,
     BRO-62 / DEF-010: retired the interim `brownfield-ingest` binary and
     hand-written schema.)

3. **Report history.** Every job uploads its JSON report and logs as GitHub
   Actions artifacts (`nightly-*`, 90-day retention). The `drift-report` job
   merges them into `summary.json`/`summary.md` and commits the reports under
   `nightly/<YYYY-MM-DD>/` on the `nightly-reports` branch (plus `latest.json`),
   giving durable history longer than artifact retention.

4. **Alerting.** `scripts/drift_watch.py` classifies each report:
   - conformance `failed`/`errored` signals or non-zero exit → regression,
   - go-carbon parity `unexpected_differences`/failed in-contract scenarios →
     regression,
   - non-zero carbon-relay parity test exit or missing report → regression,
   - pin manifest inconsistency → `pin_mismatch`,
   - newer stable upstream tag → `upstream_drift`.

   On any attention condition the workflow creates a deduplicated GitHub issue
   labelled `drift-watch` (plus `oracle-drift` for upstream pin drift) with the
   summary and diff excerpts; if an open `drift-watch` issue already exists, it
   comments on it instead of opening a duplicate. Regressions and pin
   mismatches fail the workflow run so watchers receive the normal Actions
   failure notification; upstream-pin drift alone opens the issue without
   failing the conformance run. The alert path and triage procedure are
   documented in `docs/nightly-drift-watch.md`.

5. **Explicit pin changes.** A pin change requires contract review, a new or
   updated ADR, and simultaneous updates to `oracles/pins.json`,
   `docs/oracle-matrix.md`, the contract pin tables, targets, Dockerfiles, and
   component build scripts. CI fails if those drift apart.

## Consequences

- Regressions in the pinned stack, legacy profile, Rust stack, or component
  parity harnesses are detected on a nightly schedule and produce a diff-bearing
  issue plus retained report history.
- Upstream releases are surfaced for explicit review; the workflow never edits
  pins or upgrades dependencies on its own.
- The legacy `graphite-api` oracle is now containerized and managed by the
  conformance runner, so its `graphite-api` profile is exercised regularly
  instead of relying only on local evidence. Because `graphite-api` 1.1.3 is
  old, its Python dependencies are pinned (`Flask==2.0.3` keeps the pre-2.1
  `request.json` behaviour on GET requests, and `tzlocal==2.1` retains the
  `.zone` attribute expected by the pinned source).
- Nightly runtime is heavier than PR CI: it builds component repos and oracle
  binaries. Jobs are independent and timeout-bounded; report artifacts are
  retained for 90 days while the `nightly-reports` branch keeps long-term
  history.
- Alerting is GitHub Issues + Actions notifications; no external pager/webhook
  is configured. If an on-call channel is added later, it can subscribe to the
  `drift-watch` label without changing the checks.


## Amendment (2026-12-19, BRO-62 / DEF-010)

QA Report 3 found CI green while component image pins drifted, the nightly
graphite-api job still used the retired interim `brownfield-ingest`, and the
adversarial corpus never ran in CI. The decision is amended to add:

- `component-pins` in PR (`conformance.yml`) and nightly
  (`nightly-drift-watch.yml`): `scripts/check_component_pins.py` enforces that
  every `ARG *_REF` in `docker/*.Dockerfile` matches the reviewed component
  `main` or release tag named in `component-pins.json`; stale/diverged/unknown/
  uncovered pins fail. Policy and procedure: `docs/component-pin-freshness.md`.
- `component-graphite-api-conformance` now builds current `go-carbon-rs` main
  and current `graphite-api-rs` main and exercises the shipped ingest path
  through ClickHouse and render using the shipped schema.
- `adversarial-corpus` nightly job runs `adversarial/run.py --components all
  --gate`, exits non-zero on unexpected divergences while honoring explicit
  `tracked`/`out-of-scope`/`deliberate-out-of-scope` dispositions, and uploads
  `reports/nightly/adversarial.json` (+ log) as `nightly-adversarial`. Oracle
  prerequisites for API/stack (pinned Graphite-web Python 3.9, legacy
  graphite-api Python 3.11, pinned oracle binaries) are documented in
  `adversarial/README.md`.

`scripts/drift_watch.py` classifies a failed `component-pins` report as
`pin_mismatch` and a failed `adversarial` gate as `regression`.
