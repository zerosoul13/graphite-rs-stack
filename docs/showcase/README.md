# BRO-26 Loadtest Showcase — Rust + ClickHouse vs traditional Whisper

Side-by-side, seeded loadtest of the Brownfield Graphite stack against a
pinned traditional Whisper stack, with Prometheus, Grafana, and Grafana Alloy
observability. Every headline number below links to this run's raw JSON or
dashboard evidence; nothing is projected or modelled.

- **Run date:** 2026-12-18 (UTC), shared sandbox host
- **Generated results:** [`latest-results.md`](latest-results.md)
- **Raw results:** [`raw-results.json`](../../reports/showcase/latest/raw-results.json)
- **Dashboard panel evidence:** [`dashboard-panels.json`](../../reports/showcase/latest/dashboard-panels.json)
- **Dashboard capture:** [`captures/loadtest-showcase.png`](captures/loadtest-showcase.png)
- **Dashboard definition:** [`deploy/showcase/grafana/dashboards/loadtest-showcase.json`](../../deploy/showcase/grafana/dashboards/loadtest-showcase.json) (`uid: loadtest-showcase`)
- **Repeat run:** [`repeat/raw-results.json`](../../reports/showcase/repeat/raw-results.json)
- **Demo runbook:** [`demo-runbook.md`](demo-runbook.md)

> **Proof label:** the *measured numbers* below are **Tested** on the recorded
> native loopback host. The **containerized Compose showcase path is implemented
> and statically validated but not yet executed on a Compose-capable host in
> this sandbox** (`docker`/`podman` are unavailable here); treat that path as
> **Tested (proof pending)** until `make showcase` is run there. This showcase
> does not change any component's drop-in proof status, and it is not a
> production capacity plan (BRO-23) or an SLO claim.

## What was compared

| Side | Ingest path | Storage | Render API path |
| --- | --- | --- | --- |
| **Rust + ClickHouse** | Carbon plaintext TCP `:2003` → `carbon-relay-rs` → `go-carbon-rs`; Carbon pickle `:2004` direct to `go-carbon-rs` | ClickHouse `26.3.78.119`, `graphite.metrics` (`ReplacingMergeTree`) | `graphite-api-rs` (`/render`) → ClickHouse |
| **Traditional Whisper** | Carbon plaintext TCP `:12003` → `go-carbon` v0.19.1; Carbon pickle `:12004` direct | Whisper 1.1.10 files (`60s:24h`) | `graphite-web` 1.1.10 (`/render`, through `graphite-web-exporter` proxy for Prometheus capture) → Whisper |

Both stacks use the same `60s:24h` schema and receive the same generated
points, seed, query mix, and query window on identical host/network conditions,
run back-to-back (Rust first, baseline second) with the other side idle.

The existing `graphite-web` 1.2.1-pre2 bridge in the Rust stack is exercised by
the golden-signal correctness cross-check end to end; the query throughput and
latency benchmark measures each stack's render API directly (as in the BRO-19
component query baseline) so a single-threaded Python UI bridge does not mask
the storage/API comparison.

## Hardware, versions, and commits

- **Host:** AMD Ryzen 7 5700G, 16 CPUs, 31.5 GB RAM, Linux
  `6.18.58.1-microsoft-standard-WSL2` (shared sandbox VM; no CPU pinning).
- **Stack tree:** BRO-26 change on `graphite-rs-stack` main commit
  `029b38c` (pre-BRO-26 base tree; the measured working tree HEAD was
  `c815569`, which has the identical tree, plus the uncommitted BRO-26
  harness/overlay/docs added on branch `feat/bro-26-loadtest-showcase`).
- **Rust service pins** (from `docker/*.Dockerfile`):
  `carbon-relay-rs` `7911c981661b61afc435d70534a07199432699c9`,
  `go-carbon-rs` `359b554d99fb6353908508c08f5e5fd41afc682f`,
  `graphite-api-rs` `6d6d829b330051f73b4758966e71ad6b199f9474`.
- **Pinned oracles** (`oracles/pins.json`): `go-carbon` v0.19.1
  (`9a857e8fb988b2ca75d15669d789f617ab014328`), `graphite-web` 1.1.10
  (`6d5d845303eba9d1a2feeec58176420543374991`), `whisper` 1.1.10
  (`51f798fa5645cfff1f11c47d7a8adcead9177009`).
- **Observability images:** ClickHouse `clickhouse/clickhouse-server:26.3.78.119`,
  Prometheus `prom/prometheus:v3.13.7`, Grafana `grafana/grafana:13.3.3`,
  Grafana Alloy `grafana/alloy:v1.23.0`, Loki `grafana/loki:3.7.11`.
- **Baseline images (Compose overlay):** `brownfield/go-carbon-baseline:0.19.1`,
  `brownfield/graphite-web-baseline:1.1.10`.

## Load parameters (this run)

| Parameter | Value |
| --- | --- |
| Seed / minute-aligned anchor | `20261218` / `1797553200` (2026-12-18 00:20:00 UTC) |
| Ingest offered rate | 5,000 lines/s (4 senders) |
| Ingest warmup / measurement | 5 s (+25,000 points) / 15 s (+75,000 points) |
| Ingest cardinality | 100 series (`showcase.ingest.s000..s099`), 100,000 unique minute slots |
| Protocol mix | 80% plaintext TCP ingress / 20% pickle `:2004` |
| Query mix | `series`, `sumSeries`, `averageSeries`, `maxSeries`, `movingAverage`, `alias`, `scale` over 20 hosts × 3 metrics × 360 one-minute slots (21,600 points) |
| Query rate / concurrency | 40 req/s offered, 8 clients, 3 s warmup / 15 s measurement (600 measured requests) |
| Query window | `(from, until]` over the 360-slot dataset (`showcase.host*`) |

## Headline results

Median values are the reported run; repeatability is covered below. Each source
cell links to the raw evidence in this repository.

| Metric | Rust + ClickHouse | Traditional Whisper | Evidence |
| --- | --- | --- | --- |
| Ingest offered rate | 4,999.89 lines/s | 5,000.00 lines/s | [`raw-results.json`](../../reports/showcase/latest/raw-results.json) → `ingest.*.send` |
| Ingest end-to-end measurement stored points/s | **4,827.99** | **4,860.34** | [`raw-results.json`](../../reports/showcase/latest/raw-results.json) → `ingest.*.storage.end_to_end_measure_rate` |
| Ingest stored footprint (correctness) | 100,000 / 100,000 | 100,000 / 100,000 | [`raw-results.json`](../../reports/showcase/latest/raw-results.json) → `ingest.*.storage.verification` |
| Ingest process CPU (µs / point, stack processes) | **5.30** | **15.10** | [`raw-results.json`](../../reports/showcase/latest/raw-results.json) → `ingest.*.metrics.process_summary` |
| Ingest process peak RSS (stack processes) | 103.86 MB | 93.01 MB | [`raw-results.json`](../../reports/showcase/latest/raw-results.json) → `ingest.*.metrics.process_summary` |
| Query latency p50 / p95 / p99 (client) | **14.43 / 19.90 / 24.09 ms** | **58.32 / 122.30 / 151.98 ms** | [`raw-results.json`](../../reports/showcase/latest/raw-results.json) → `query.*.latency_ms` |
| Query throughput | 40.03 req/s | 39.98 req/s | [`raw-results.json`](../../reports/showcase/latest/raw-results.json) → `query.*.requests` |
| Query error rate | 0.0000 | 0.0000 | [`raw-results.json`](../../reports/showcase/latest/raw-results.json) → `query.*.requests.error_rate` |
| Query process CPU / peak RSS | 1.44 s / 105.27 MB | 11.12 s / 98.79 MB | [`raw-results.json`](../../reports/showcase/latest/raw-results.json) → `query.*.metrics.process_summary` |
| ClickHouse insert / SELECT path | subject-only metrics in dashboard & raw results | n/a (in-process Whisper) | [`dashboard-panels.json`](../../reports/showcase/latest/dashboard-panels.json) |

**How to read these numbers honestly:**

- Ingest **end-to-end stored throughput** is effectively sender-limited at
  this 5,000 lines/s offered rate (both stacks stored all 100,000 points with
  zero send errors); the difference (4,828 vs 4,860 points/s) is within repeat
  noise and is not a throughput win either way. The ingest CPU/RSS difference
  reflects the storage-engine boundary: Whisper writes happen inside
  `go-carbon` (v0.19.1, pinned) while ClickHouse writes happen in a separate
  ClickHouse server process whose CPU/RSS is not included in the Rust stack's
  process numbers.
- Query latency/CPU compares complete render paths over different storage
  engines; the Rust stack's `graphite-api-rs` is a native binary with a native
  Prometheus histogram, while the baseline is `graphite-web` 1.1.10 through
  the lightweight exporter proxy (~sub-millisecond proxy overhead).
- Peak RSS is the sum of each stack's tracked processes; the Rust stack
  includes `graphite-web` 1.2.1-pre2 (73.7 MB) even though the throughput
  benchmark queries `graphite-api-rs` directly. Baseline RSS includes
  `go-carbon` + `graphite-web` 1.1.10.

### Per-query render latency (measured run)

| Query | Rust p50 / p95 / p99 (ms) | Whisper p50 / p95 / p99 (ms) | Match |
| --- | --- | --- | --- |
| `series` | 12.53 / 15.63 / 17.09 | 13.32 / 66.43 / 96.53 | yes |
| `sumSeries` | 17.55 / 21.15 / 25.42 | 46.76 / 95.58 / 125.34 | yes |
| `averageSeries` | 17.56 / 22.23 / 24.48 | 68.81 / 120.25 / 141.03 | yes |
| `maxSeries` | 17.50 / 23.32 / 26.38 | 89.53 / 143.64 / 172.20 | yes |
| `movingAverage` | 12.75 / 15.95 / 20.91 | 83.84 / 145.05 / 177.80 | yes |
| `alias` | 12.73 / 15.55 / 17.66 | 47.78 / 105.06 / 132.95 | yes |
| `scale` | 12.49 / 15.69 / 16.10 | 28.68 / 86.03 / 115.76 | yes |

Values and sample counts are in
[`raw-results.json`](../../reports/showcase/latest/raw-results.json) →
`query.*.per_query`.

## Correctness cross-check

Both cross-checks use the repository's existing golden-signal tooling
(`fixtures/golden/signals.json` and `fixtures/golden/functions.json`) plus
independent storage-footprint counts:

| Check | Rust + ClickHouse | Traditional Whisper | Result |
| --- | --- | --- | --- |
| Golden fixtures: 4 series × 20 points @ 60 s | 80/80 rows (ClickHouse `FINAL`) | 80/80 points (Whisper fetch) | **PASS** |
| Golden functions: 12 targets | 12/12 match expected values | 12/12 match expected values | **PASS** — cross-stack exact |
| Showcase dataset: 21,600 points (20 hosts × 3 metrics × 360 slots) | 21,600/21,600 rows | 21,600/21,600 points | **PASS** |
| Showcase query mix: 7 targets × 360 points | all match | all match | **PASS** — `max_abs_diff = 0.0` |

No ingest footprint or render-result differences were observed. Golden rows
are reset on both sides before each seed (ClickHouse `ALTER TABLE … DELETE`
with `mutations_sync=2`; baseline Whisper files removed through the mounted
`whisper_verify.py` helper) so `movingAverage` prefetch cannot read stale
points from earlier runs. The baseline `go-carbon.conf` disables tag DB usage
and hash-filenames (plain dotted Whisper paths) so footprint counting is
straightforward; this does not change Whisper storage semantics.

## Observability evidence

Run-time verification result: **PASS** ([`dashboard-panels.json`](../../reports/showcase/latest/dashboard-panels.json)).

- **Prometheus:** 11/11 expected jobs `up` (`prometheus`, `carbon-relay-rs`,
  `go-carbon-rs`, `graphite-api-rs`, `clickhouse`, `graphite-web`, `grafana`,
  `baseline-go-carbon`, `baseline-graphite-web`, `alloy`, `loki`).
- **Grafana Alloy:** scraping host metrics (unix exporter), per-process CPU/RSS
  (`prometheus.exporter.process`, including gunicorn workers), both stacks and
  ClickHouse via independent `alloy-rust-stack` / `alloy-whisper-stack` scrape
  jobs, and remote-writing to Prometheus. Remote-written `up` = 1 for
  `alloy-host`, `alloy-processes`, `alloy-rust-stack`, and
  `alloy-whisper-stack` in the native run. The Compose overlay additionally
  configures `prometheus.exporter.cadvisor` and `loki.source.docker` for
  container CPU/memory and container logs; those two paths require a container
  runtime and were not exercised in this native sandbox run.
- **Grafana:** provisioned dashboard `uid: loadtest-showcase` (26 panels:
  Prometheus comparison panels plus a Loki log panel, with the 2 container-only
  panels skipped in native mode). All checked panels returned numeric series;
  capture at [`captures/loadtest-showcase.png`](captures/loadtest-showcase.png).
  Before capturing, the dashboard time range is pinned to the measured run
  window (`from = run start - 30 s`, `to = run end + 20 s`) so rate panels and
  headline stats show the measured workload rather than an idle tail.
- **Loki:** Alloy shipped native log files to Loki; 2 streams queried
  successfully. In Compose, Alloy tails the stack containers through the
  container socket (`CONTAINER_SOCKET`, default `/var/run/docker.sock`).
- **Host metrics:** Alloy unix exporter supplies host CPU, memory, and disk I/O
  panels; ClickHouse metrics are scraped directly (`job="clickhouse"`) and via
  Alloy.

## Repeatability

The published run was repeated with the same seed, anchor, parameters, and
clean prefix reset ([`repeat/raw-results.json`](../../reports/showcase/repeat/raw-results.json)):

| Metric | Run 1 | Repeat | Delta |
| --- | --- | --- | --- |
| Rust ingest stored points/s | 4,827.99 | 4,676.39 | −3.1% |
| Whisper ingest stored points/s | 4,860.34 | 4,873.92 | +0.3% |
| Rust query p50 / p95 (ms) | 14.43 / 19.90 | 16.21 / 21.42 | +12.3% / +7.6% |
| Whisper query p50 / p95 (ms) | 58.32 / 122.30 | 58.45 / 116.44 | +0.2% / −4.8% |
| Rust ingest CPU (µs/point) | 5.30 | 6.20 | +17.0% |
| Whisper ingest CPU (µs/point) | 15.10 | 14.00 | −7.3% |
| Rust / Whisper query process CPU (s) | 1.44 / 11.12 | 1.35 / 7.72 | −6.2% / −30.6% |

**Stated repeat tolerance for this host:** stored throughput within ±5%,
query p50/p95 within ±15%, process CPU within ±35% (5 s scrape cadence and
1 s rate windows on a shared sandbox make CPU counters noisy), RSS within
±10%, and correctness/parity exact. Treat anything outside those bands as a
real change or an environmental disturbance to investigate.

## Reproduction

### Compose (the intended one-command path)

```bash
# Bring up base stack + Whisper baseline + Alloy + Loki, run the seeded
# workloads, write reports/showcase/latest/raw-results.json + results.md,
# publish docs/showcase/latest-results.md, and leave Grafana up.
make showcase

# Tear down the showcase stack (keeps named volumes unless you add -v manually):
make showcase-down

# Run the showcase unit/config checks:
make showcase-test

# Optional dashboard capture (requires Playwright + Chromium):
npx --yes --package playwright node scripts/showcase/capture_dashboard.cjs \
  "http://127.0.0.1:3000/d/loadtest-showcase/loadtest-showcase-rust-clickhouse-vs-whisper?orgId=1&from=${FROM_MS}&to=${TO_MS}&kiosk" \
  docs/showcase/captures/loadtest-showcase.png
```

`make showcase` uses `COMPOSE_CMD` / `COMPOSE_FILES` defaults from the
Makefile (`podman compose`, `-f compose.yaml -f compose.showcase.yaml`) and
starts from clean storage (`compose down -v` before `up -d --build`) unless
`--reuse-stack` is passed. The fresh start is what makes repeated runs
deterministic; the script also resets `golden.*`, `showcase.host.*`, and
`showcase.ingest.*` prefixes on both stores before seeding.

The equivalent explicit Compose invocation is:

```bash
PROMETHEUS_CONFIG=./deploy/showcase/prometheus/prometheus.yml \
GRAFANA_PROVISIONING_DIR=./deploy/showcase/grafana/provisioning \
GRAFANA_SHOWCASE_DASHBOARDS=./deploy/showcase/grafana/dashboards \
  podman compose -f compose.yaml -f compose.showcase.yaml up -d --build
python3 scripts/showcase/run_showcase.py --lifecycle none   # attach to running stack
```

### Native loopback fallback (what produced the published numbers)

This sandbox has no Docker/Podman runtime, so the published run started the
pinned binaries as native loopback processes (ClickHouse
`26.3.78.119`, `go-carbon` v0.19.1, `graphite-web` 1.1.10, `go-carbon-rs`
`359b554`, `carbon-relay-rs` `7911c98`, `graphite-api-rs` `6d6d829`,
`graphite-web` 1.2.1-pre2, Prometheus, Grafana, Alloy, Loki) and attached the
harness with `--no-lifecycle`:

```bash
python3 scripts/showcase/run_showcase.py --no-lifecycle \
  --rate 5000 --duration 15 --warmup 5 --cardinality 100 \
  --query-rate 40 --query-duration 15 --query-warmup 3 --query-concurrency 8 \
  --output-dir reports/showcase/latest
```

Endpoint overrides are `SHOWCASE_RUST_*`, `SHOWCASE_BASELINE_*`,
`CLICKHOUSE_URL`, `PROMETHEUS_URL`, `GRAFANA_URL`, `SHOWCASE_ALLOY_URL`,
`SHOWCASE_LOKI_URL`, `SHOWCASE_BASELINE_WHISPER_DIR`, and
`SHOWCASE_BASELINE_PYTHON`. In native mode Alloy uses file log sources
(`alloy-file-logs`) instead of `loki.source.docker`, and cAdvisor container
metrics are unavailable; everything else (Prometheus scrapes, host/process
metrics, ClickHouse metrics, remote write, dashboard panels, Loki) is the
same configuration as the Compose overlay.

## Limitations and caveats

- **No containerized showcase run yet:** Docker/Podman is unavailable in this
  sandbox, so the Compose overlay, Alloy Docker/cAdvisor/log sources, and
  containerized `make showcase` were not executed here. YAML/JSON/Alloy config
  validation and unit tests pass; run `make showcase` on a Compose-capable host
  before treating the container path as final.
- **Shared sandbox host:** AMD Ryzen 7 5700G shared VM, no CPU pinning or
  affinity isolation; numbers are evidence for this host and run, not a
  production SLA or capacity plan (BRO-23 owns that).
- **Storage boundary:** the baseline persists to Whisper inside `go-carbon`;
  the Rust stack writes ClickHouse over HTTP in a separate process. Ingest
  end-to-end throughput includes both storage engines; ClickHouse write and
  query metrics are subject-only, and ClickHouse server CPU/RSS is not part of
  the Rust stack process totals.
- **Query path:** the benchmark hits `graphite-api-rs` directly vs
  `graphite-web` 1.1.10 via the exporter proxy; it does not include the
  `graphite-web` 1.2.1-pre2 bridge in the latency comparison, and it does not
  profile legacy `graphite-api` 1.1.3. The golden correctness cross-check does
  exercise the full Rust front-end path (`graphite-web` 1.2.1-pre2 →
  `graphite-api-rs`).
- **Container metrics/logs panels:** the cAdvisor container CPU/memory panels
  show "No data" in the native capture; they require the Compose overlay's
  container runtime. The logs panel in the capture shows native file logs
  shipped through Alloy to Loki.
- **Queue/backlog coverage:** baseline `go-carbon` v0.19.1 exposes no
  queue-depth Prometheus gauge, so the queue/backlog panel covers the Rust
  relay queue/spool + ingest queue; baseline visibility is its TCP receive
  rate (and the stored-footprint drain check). `metrics_received_tcp_total`
  counts plaintext TCP only, not pickle.
- **Dataset geometry:** 60-second aligned points, 100 series / 100,000 ingest
  points at 5,000 lines/s and 20 hosts / 21,600 query points. This is a
  repeatable demo workload, not a saturation sweep; ClickHouse async insert
  settings (`async_insert=1`, `wait_for_async_insert=1`,
  `async_insert_busy_timeout_min_ms=50` on the pinned image) and
  `go-carbon-rs` batch size 500/flush 500 ms shape write latency.
- **Config adjustments for verification:** baseline `go-carbon.conf` uses
  `metric-interval = "1s"` so its Prometheus receiver counter updates at
  dashboard cadence, `hash-filenames = false` so Whisper paths map directly to
  metric names, and disabled tags/carbonserver (not used by the workload).
- **Native process RSS:** peak RSS is the sum of tracked process groups from
  Alloy's process exporter; Ruby-free gunicorn workers are tracked via their
  full command line, and `graphite-web` 1.2.1-pre2/1.1.10 are included in
  their stack totals.
