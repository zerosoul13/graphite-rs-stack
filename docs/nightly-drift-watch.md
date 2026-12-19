# Nightly Parity & Conformance Drift Watch

The drift watch detects regressions and pinned-oracle drift between releases.
It runs from `.github/workflows/nightly-drift-watch.yml` every day at
**07:17 UTC** (and on manual `workflow_dispatch`), records reports as artifacts
and on the `nightly-reports` branch, and opens a GitHub issue with the diff when
attention is required.

## What runs

| Job | What it checks | Pinned oracle / reference | Report file |
| --- | --- | --- | --- |
| `oracle-pins` | Manifest/contract/target/Dockerfile/component-script consistency and newer upstream stable tags | `oracles/pins.json` | `oracle-pins.json` |
| `reference-graphite-web` | Golden-signal conformance, `graphite-web` profile | go-carbon `v0.19.1`, Graphite-web `1.1.10`, Whisper `1.1.10` | `reference-graphite.json` |
| `legacy-graphite-api` | Golden-signal conformance, `graphite-api` profile | go-carbon `v0.19.1`, graphite-api `1.1.3`, Whisper `1.1.10` | `legacy-graphite-api.json` |
| `rust-stack-conformance` | Golden-signal conformance against the Graphite Rust stack Compose target | Component commits pinned in `docker/*.Dockerfile` | `graphite-rs-stack.json` |
| `component-carbon-relay-parity` | `carbon-relay-rs` black-box parity tests (`cargo test` with `PARITY_SUBJECT`) | carbon-relay-ng `v1.5.22` (`e1c18be`) | `carbon-relay-parity.json` + `.log` |
| `component-go-carbon-parity` | `go-carbon-rs` parity harness against ClickHouse and Whisper dumps | go-carbon `v0.19.1` (`9a857e8`) | `go-carbon-parity.json` + `.log` |
| `component-graphite-api-conformance` | Golden-signal conformance through current `go-carbon-rs` main (shipped ingest) -> ClickHouse -> current `graphite-api-rs` main, using the shipped ClickHouse schema | Reference Graphite oracle expected outputs | `graphite-api-rs.json` + service logs |
| `component-pins` | Component image pins in `docker/*.Dockerfile` match reviewed component mains/tags per `component-pins.json` | `component-pins.json` | `component-pins.json` + `.log` |
| `adversarial-corpus` | Full hostile adversarial corpus with pinned oracles, `--gate` failing on unexpected divergences and honoring explicit tracked/deliberate dispositions | Pinned oracles in `oracles/pins.json`; prerequisite setup in `adversarial/README.md` | `adversarial.json` + `.log` |
| `drift-report` | Merges reports, classifies drift/regressions, writes summary, retains history, opens/updates issue | — | `summary.json`, `summary.md` |

Conformance expectations on a clean run:

- `reference-graphite-web`: 15 passed, 1 skipped (`clickhouse-stored-values`).
- `legacy-graphite-api`: 14 passed, 2 skipped (`tags-normalization`,
  `clickhouse-stored-values`).
- `rust-stack-conformance` and `component-graphite-api-conformance`: 16 passed
  and 13 passed respectively when the applicable component capabilities are
  healthy.
- `component-go-carbon-parity`: 9/9 in-contract scenarios, 0 unexpected
  differences (the 4 documented deliberate differences are not regressions).
- `component-carbon-relay-parity`: parity tests exit `0` with the pinned oracle.
- `component-graphite-api-conformance`: golden-signal conformance passes through
  current `go-carbon-rs` main -> ClickHouse -> current `graphite-api-rs` main
  (no interim `brownfield-ingest`).
- `component-pins`: all component image pins equal their reviewed component
  main/tag commit (a stale pin fails the run and the drift issue).
- `adversarial-corpus`: zero unexpected divergences; only cases with explicit
  `tracked`/`out-of-scope`/`deliberate-out-of-scope` dispositions are accepted,
  and the `gate` section of `adversarial.json` reports `status: "passed"`.

## Report history

Every job uploads its report artifacts under `nightly-*` with 90-day retention.
The `drift-report` job also commits a copy of the merged reports to the
`nightly-reports` branch:

```text
nightly-reports/
  latest.json
  nightly/<YYYY-MM-DD>/
    summary.json
    summary.md
    reference-graphite.json
    legacy-graphite-api.json
    graphite-rs-stack.json
    graphite-api-rs.json
    go-carbon-parity.json
    carbon-relay-parity.json
    oracle-pins.json
    component-pins.json
    adversarial.json
    *.log
```

History is appended per calendar date (UTC) and pushed with the workflow token;
the branch is not used by runtime code and never touches `main`. The workflow
run page also includes the summary in its step summary.

## Alert path

`drift-report` treats these conditions as attention-worthy:

| Condition | `summary.json` field | Workflow result |
| --- | --- | --- |
| Any conformance signal `failed`/`errored`, non-zero report exit code, go-carbon parity `unexpected_differences`/failed in-contract scenario, non-zero carbon-relay parity tests, adversarial gate `failed`/unexpected divergence, or a missing expected report | `regression: true` | Issue opened/updated; job fails |
| Oracle pin check errors/inconsistent pin files, or stale/diverged/unknown/uncovered component image pins in `docker/*.Dockerfile` | `pin_mismatch: true` | Issue opened/updated; job fails |
| A newer stable upstream tag exists for a pinned oracle | `upstream_drift: true` | Issue opened/updated; job stays green |

Issue behaviour:

1. The workflow ensures the `drift-watch` and `oracle-drift` labels exist.
2. It looks for an existing open issue labelled `drift-watch`.
3. If none exists, it creates one with the summary and diff excerpts in the
   body and labels `drift-watch` (plus `oracle-drift` when the only/all cause is
   upstream pin drift).
4. If one exists, it adds a dated comment with the new summary and diff
   excerpts, keeping one tracking issue instead of spamming new issues nightly.

The alert path is GitHub Issues plus the normal GitHub Actions failure
notification to repository watchers. There is no external pager or webhook
configured; route the `drift-watch` label through GitHub notification settings
or add a label-triggered integration if an on-call channel is needed. A
`workflow_dispatch` with `dry_run=true` runs every check and writes reports
without opening issues, pushing history, or failing the run.

## Triage checklist

1. Open the issue and follow the workflow-run link for full reports/artifacts.
2. For a conformance regression, inspect `signals[].observations[].diffs` in the
   report and reproduce locally:

   ```bash
   python3 -m conformance run \
     --target targets/reference-graphite.json \
     --report reports/reference-graphite.json
   ```

   or, for the legacy profile:

   ```bash
   python3 -m conformance run \
     --target targets/legacy-graphite-api.json \
     --report reports/legacy-graphite-api.json
   ```

3. For component parity, rerun the component repository's own oracle parity
   command with its pinned oracle; the nightly log is attached to the run and in
   `nightly-reports/nightly/<date>/`.
4. For `upstream_drift`, review the new upstream release and decide whether to
   keep the pin or propose a change. Do **not** edit pins directly: follow the
   pin change procedure in `docs/oracle-matrix.md` (contract review + ADR +
   updated matrix + manifest/Dockerfile/target/script updates) and run
   `python3 scripts/check_oracle_pins.py --check-upstream`.
5. Close the `drift-watch` issue after the fix lands and the next nightly run is
   green or the pin change ADR is merged.

## Manual checks and local commands

```bash
# Fast pin consistency check (also runs in pull-request CI)
python3 scripts/check_oracle_pins.py

# Component image pin freshness against reviewed component mains (PR + nightly CI)
python3 scripts/check_component_pins.py

# Gate an existing adversarial evidence artifact against dispositions
python3 adversarial/run.py --gate-only reports/adversarial.json

# Include upstream stable-tag drift detection (needs network / optional GITHUB_TOKEN)
GITHUB_TOKEN=... python3 scripts/check_oracle_pins.py --check-upstream \
  --json-report reports/nightly/oracle-pins.json

# Check a component checkout's oracle build script against the manifest
python3 scripts/check_oracle_pins.py \
  --component-dir carbon-relay-rs=../carbon-relay-rs \
  --component-dir go-carbon-rs=../go-carbon-rs

# Rebuild a drift summary from downloaded nightly reports
python3 scripts/drift_watch.py \
  --reports-dir reports/nightly \
  --out-dir reports/nightly \
  --manifest oracles/pins.json \
  --run-url https://github.com/zerosoul13/graphite-rs-stack/actions/runs/<id> \
  --run-id <id> --commit <sha> --date 2026-12-17
```

## Oracle pin changes

Pins are explicit. A pin change requires:

1. Contract review under `docs/contract/drop-in.md` Section 9.
2. An ADR under `docs/adr/` describing the change and evidence.
3. Updated `oracles/pins.json`, `docs/oracle-matrix.md`, contract pin tables,
   target `oracles` metadata, reference Dockerfiles/ARGs, and component oracle
   build scripts.
4. Passing `python3 scripts/check_oracle_pins.py --check-upstream` plus the
   conformance and parity checks.

No automated process upgrades a pinned oracle; upstream drift only opens an
issue for review.
