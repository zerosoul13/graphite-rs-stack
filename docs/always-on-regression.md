# Always-on regression and alert-driven defect triage (BRO-235)

Status: Sequencing A of the approved automated-testing plan.

This stack owns "does it still work": a scheduled full-stack regression run
produces one red/green artifact, a red run auto-files a defect, and Prometheus
alert rules over the golden signals auto-file defects with severity and
routing.

## Always-on regression

Workflow: [`.github/workflows/always-on-regression.yml`](../.github/workflows/always-on-regression.yml)

Triggers:

- `schedule`: daily at **06:37 UTC** (ahead of the 07:17 UTC nightly drift
  watch), and
- `workflow_dispatch` for an on-demand run, optional fault injection, dry run,
  or live alert selftest, and
- `pull_request` when files in this automation surface change (used to
  validate the workflow before merge).

Stages in one run:

| Stage | What it runs | Pass condition |
| --- | --- | --- |
| `golden-signals` | `python3 -m conformance run --target targets/graphite-rs-stack.json --no-lifecycle` against the Compose stack | 0 failed, 0 errored, exit 0, every golden signal applies |
| `write-path` | `scripts/regression_write_path.py`: sends valid plaintext over TCP 2003 (relay) and pickle protocol 2 over TCP 2004 (ingest) | relay and ingest rejection counter deltas are **0**; accepted/rows-written move; both series render with the sent values |
| `broad-query` | `scripts/regression_broad_query.py`: seeds 200 series and times `regression.broad.<ts>.*.value` render queries | HTTP 200, all 200 series returned, max trial duration within the 10s budget (configurable) |
| `oracle-parity` | `python3 -m conformance run --target targets/reference-graphite.json` (pinned go-carbon `v0.19.1` + Graphite-web `1.1.10` + Whisper `1.1.10`) compared signal-for-signal with the stack report | pinned oracle report passes and every signal that passed on the oracle passed on the stack |

The workflow uploads one red/green artifact named **`always-on-regression`**
containing:

- `regression.json` — machine-readable artifact (`status: "green" | "red"`,
  `color`, `run`, `checks[]`, `stages`, `defect` when red, exact stage
  commands),
- `regression.md` — the same red/green summary rendered for humans and the
  workflow step summary,
- `issue-title.txt` / `issue-body.md` when red,
- the raw stage reports, logs, exit codes, and container/Prometheus
  diagnostics (`diagnostics/`),
- `defects/<fingerprint>.json` and `defect-filing.json` from the auto-file
  step.

The packet also includes separate artifacts `regression-stack` and
`regression-oracle` for the raw stage outputs.

### Local commands

Run the probes against a started stack (`make up`):

```bash
python3 scripts/regression_write_path.py --wait-seconds 30 \
  --report reports/regression/write-path.json
python3 scripts/regression_broad_query.py --budget-seconds 10 \
  --report reports/regression/broad-query.json
python3 scripts/always_on_regression.py collect \
  --reports-dir reports/regression --out-dir reports/regression \
  --reference-target targets/reference-graphite.json
python3 scripts/always_on_regression.py gate \
  --artifact reports/regression/regression.json
```

`make regression-write-path`, `make regression-broad-query`, and
`make regression-report` wrap those commands.

### Red run auto-files a defect

When the collected artifact is red, the workflow runs:

```bash
python3 scripts/always_on_regression.py file-defect \
  --artifact reports/regression/regression.json \
  --repo "$GITHUB_REPOSITORY" \
  --sink-dir reports/regression/defects
```

The defect is filed as a deduplicated GitHub issue (open issues are searched
for the stable `<!-- defect-fingerprint: ... -->` marker; a recurrence comments
on the existing issue instead of opening another):

| Field | Rule |
| --- | --- |
| Severity | Most severe failed stage: `write-path` rejections are **S1** (data loss); missing reports and other stage failures are **S2** |
| Routing | **S1/S2** -> `route:fix-task` + `status:todo` (straight to the fix queue); **S3/S4** -> `route:triage` |
| Labels | `defect`, `severity:Sx`, `route:fix-task|route:triage`, `source:always-on-regression`, `component:...`, plus `status:todo` for S1/S2 |
| Body | Exact expected vs actual, stage report paths, commit, workflow run URL, structured evidence, lifecycle |
| Fallback | Without `GITHUB_TOKEN`/repo (local runs), the same record is written to the `--sink-dir` |

Auto-filing runs on `schedule`, `workflow_dispatch` (unless `dry_run=true`), and
same-repository pull requests labelled `qa:demo-red`. Fork pull requests do not
receive a write token and cannot file issues.

### Demonstrating the red path (fault injection)

The red path can be demonstrated without editing production data:

- `workflow_dispatch` with `inject_failure: write-path-rejections`: the
  write-path probe additionally sends one malformed plaintext line through the
  relay and one malformed pickle frame directly to ingest, so **real**
  rejection counters move and the run is red; or
- `inject_failure: broad-query-budget` with a zero-second budget: the real
  query latency exceeds the budget and the run is red; or
- on a same-repository PR in this workflow's path filter, adding the
  `qa:demo-red` label runs the `write-path-rejections` injection and files the
  defect.

Injected defects automatically receive the `qa:fault-injection` label and
record the injected payloads in their evidence. A green run files nothing.

## Prometheus alert rules and auto-filed defects

Rules: [`deploy/prometheus/alerts.yml`](../deploy/prometheus/alerts.yml),
evaluated by Prometheus every 15s (`rule_files: /etc/prometheus/alerts.yml`,
mounted by `compose.yaml`).

| Alert | Golden signal | Expression (summary) | Severity | Routing |
| --- | --- | --- | --- | --- |
| `GraphiteQueueFull` | `queue_full` | `sum(rate(brownfield_ingest_points_rejected_total{reason="queue_full"}[5m])) > 0` for 15s | S2 | `fix-task` |
| `GraphiteIngestRejections` | ingest rejections | `sum(rate(brownfield_ingest_points_rejected_total{reason!="queue_full"}[5m])) > 0` for 15s | S2 | `fix-task` |
| `GraphiteQueryP95High` | query p95 | 5m p95 of `brownfield_graphite_api_http_request_duration_seconds_bucket{route="render"}` > 2.5s for 1m | S2 | `fix-task` |
| `GraphiteRelayRejections` | relay rejections | `sum(rate(carbon_relay_points_rejected_total[5m])) > 0` for 15s | S3 | `triage` |

`GraphiteIngestRejections` and `GraphiteQueueFull` are the alert form of the
DEF-017 class (write-side drops); `GraphiteQueryP95High` covers the BRO-212
broad-wildcard read-path class. Every rule filters on the direct contract scrape
job (`job="go-carbon-rs"`, `job="graphite-api-rs"`, `job="carbon-relay-rs"`) so
Alloy's remote-written copies of the same series cannot double-count rates.

Alertmanager config and the Compose overlay:

- `deploy/alertmanager/alertmanager.yml` routes every alert to
  `http://defect-triage:9119/webhook` (`group_wait: 5s`, `repeat_interval: 4h`,
  resolved notifications disabled).
- `compose.alerts.yaml` adds pinned `prom/alertmanager:v0.35.1` and the
  stdlib-only `scripts/alert_triage.py` webhook on `127.0.0.1:9119` (mounted
  from `scripts/`, writing evidence under `./reports`).
- Start it with:

  ```bash
  DEFECT_TRIAGE_GITHUB_TOKEN=... DEFECT_TRIAGE_REPO=owner/repo \
    make alerts-up COMPOSE="docker compose"
  make alerts-down COMPOSE="docker compose"
  ```

  Without a token, defects are recorded under `reports/defects/` instead of
  opening GitHub issues.

`scripts/alert_triage.py` reads the rule labels: severity is normalised to
`S1`..`S4`, **S1/S2 are forced to `route:fix-task` + `status:todo`**, and
`S3/S4` keep `route:triage`. Each firing alert files a deduplicated defect
with the same GitHub issue shape and fingerprint (`alert:<alertname>:<component>`)
as the regression path. Source label: `source:prometheus-alert`.

### Rule and triage tests

```bash
python3 -m unittest tests.test_alert_triage tests.test_always_on_regression \
  tests.test_regression_probes -v
promtool check rules deploy/prometheus/alerts.yml
promtool test rules deploy/prometheus/alerts.test.yml
```

CI runs the same promtool commands inside the pinned
`prom/prometheus:v3.13.7` image in the `alert-rule-tests` job.

### Live alert pipeline selftest

The `alert-demo` job runs only for a same-repository PR labelled
`qa:demo-red` or a `workflow_dispatch` with `run_alert_demo=true`. It:

1. starts the stack with `compose.alerts.yaml`;
2. waits for Alertmanager, defect-triage, and the loaded alert rules;
3. injects one malformed pickle frame to TCP 2004;
4. waits for `GraphiteIngestRejections` to fire in Prometheus and for
   Alertmanager -> defect-triage to file a GitHub issue with
   `severity:S2` and `route:fix-task`;
5. verifies the issue labels through the GitHub API and uploads evidence as
   artifact `alert-triage-live` (`evidence.json` includes the Prometheus
   alert, triage result, GitHub issue labels, and Alertmanager alerts).

The resulting demo issue is annotated with `qa:fault-injection` and a comment
explaining the injection. The standalone command is:

```bash
python3 scripts/alert_pipeline_selftest.py \
  --prometheus http://127.0.0.1:9090 \
  --alertmanager http://127.0.0.1:9093 \
  --sink-dir reports/defects \
  --report reports/alert-demo/evidence.json
```

## Scope and honest limits

- The broad-query probe uses 200 seeded series, not the founder's ~352k-series
  production load; it catches wildcard expansion/query regressions and budget
  drift at regression scale, while the BRO-212 load reproduction remains the
  large-scale test.
- Oracle parity compares the stack's conformance report with a separate run of
  the pinned reference oracle against the same fixtures; it is not a live
  side-by-side process diff.
- Alertmanager routing is local webhook -> GitHub issue (or sink). There is no
  external pager/on-call integration; GitHub issue notifications remain the
  alert path, same as the nightly drift watch.
- The alerting overlay is opt-in (`compose.alerts.yaml`); the base demo stack
  evaluates the rules in Prometheus but does not start Alertmanager.
- Automated defect filing creates GitHub issues; syncing to the internal
  Obsidian vault defect log remains a human/Product Owner step.
