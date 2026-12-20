# Prometheus Metrics Contract — Brownfield Graphite Stack

Status: **v1, Sunday milestone contract**. This file is the shared source of
truth for scrape targets, metric names, labels, units, histogram buckets, and
dashboard queries. `graphite-rs-stack` owns the contract, Prometheus scrape
configuration, Grafana provisioning/dashboard, and end-to-end verification.
Component repositories implement native `/metrics` endpoints against it.

Out of scope for this milestone: Prometheus high availability, long-term
retention, and external pager/on-call routing. Golden-signal alert rules and
local Alertmanager webhook defect triage are implemented in
`deploy/prometheus/alerts.yml` and `compose.alerts.yaml` (BRO-235); see
[always-on-regression.md](always-on-regression.md).

## 1. Conventions

- **Exposition:** HTTP `GET /metrics`, Prometheus text format `0.0.4`
  (`Content-Type: text/plain; version=0.0.4; charset=utf-8`).
- **Health:** each scraped service exposes a `200` liveness response at
  `/health` or `/healthz`. Health checks are not scraped as metrics.
- **Scrape cadence:** global `scrape_interval: 5s`, `scrape_timeout: 4s`,
  `evaluation_interval: 5s` in `deploy/prometheus/prometheus.yml`.
- **Types and units:**
  - Counters end in `_total` and are monotonically increasing.
  - Durations are seconds with `_seconds` suffix.
  - Sizes are bytes with `_bytes` suffix.
  - Queue, backlog, connection, and in-flight metrics are gauges.
- **Histogram buckets:** every application histogram uses the shared latency
  buckets `0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0`
  seconds plus `+Inf`, and exposes `_bucket{le="..."}`, `_sum`, and `_count`.
- **Counter initialization:** enumerated label sets (protocols, rejection
  reasons, drop reasons, destination error kinds, routes, starter functions)
  are initialized to `0` at startup so dashboards and verification see the
  series before the first event. Unknown/dynamic values collapse to `other` to
  bound cardinality.
- **Stable prefix across the BRO-3/BRO-4 swap-in:** the Rust ingestion and
  Graphite API metrics use the `brownfield_ingest_*` and
  `brownfield_graphite_api_*` prefixes originally published by the stack's
  interim slices. The go-carbon-rs and graphite-api-rs ports implement these
  exact names and labels so dashboards and verification survive the swap.
  This is an explicit Brownfield contract and **not** a promise of upstream
  go-carbon or graphite-api Prometheus metric-name parity.

### Label values

| Label | Allowed values |
| --- | --- |
| `protocol` (relay) | `plaintext`, `pickle` |
| `protocol` (ingest) | `tcp`, `udp` |
| `reason` (relay rejected) | `invalid`, `out_of_order` |
| `reason` (ingest rejected) | `parse`, `invalid`, `invalid_name`, `retention`, `queue_full` |
| `reason` (relay dropped) | `slow_conn`, `slow_spool`, `conn_down_no_spool`, `bad_pickle`, `spool_write`, `queue_full` |
| `kind` (relay destination error) | `connect`, `write`, `flush`, `truncated` |
| `method` | `GET`, `POST`, `HEAD`, `OPTIONS`, `other` |
| `route` | `render`, `find`, `expand`, `index`, `version`, `root`, `other` |
| `status` | three-digit HTTP status code as a string, e.g. `"200"`, `"500"` |
| `function` | Graphite function name from the known set, otherwise `other` |
| `destination` | relay destination key, bounded by the configured route set |

## 2. Expected targets and scrape jobs

Prometheus scrapes these Compose service names on the stack network. The
seven jobs below are the complete expected contract target set; the base stack
also monitors Grafana Alloy itself with an eighth job (`alloy`, BRO-189) and
accepts Alloy's remote-written series under `alloy-*` / `integrations/*` job
labels (section 8). `scripts/verify.sh` and `scripts/metric_smoke.py` require
all seven contract jobs plus `alloy`.

| Job (`job` label) | Compose service | Scrape target | Path | Coverage | Owner / status |
| --- | --- | --- | --- | --- | --- |
| `prometheus` | `prometheus` | `prometheus:9090` | `/metrics` | Native built-in | Stack / ready |
| `carbon-relay-rs` | `carbon-relay` | `carbon-relay:9110` | `/metrics` | Native `/metrics`, liveness `/health`, readiness `/readyz` | `carbon-relay-rs` / implemented |
| `go-carbon-rs` | `ingest` | `ingest:9100` | `/metrics` | Native go-carbon-rs port; contract-defined metrics | `go-carbon-rs` / wired (BRO-3) |
| `graphite-api-rs` | `graphite-api` | `graphite-api:9112` | `/metrics` | Native graphite-api-rs port; contract-defined metrics | `graphite-api-rs` / wired (BRO-4) |
| `clickhouse` | `clickhouse` | `clickhouse:9363` | `/metrics` | Native built-in | Stack / verified on 26.3.78.119 |
| `graphite-web` | `graphite-web-exporter` | `graphite-web-exporter:9113` | `/metrics` | Exporter reverse proxy + liveness probe | Stack / implemented |
| `grafana` | `grafana` | `grafana:3000` | `/metrics` | Native built-in | Stack / verified on 13.3.3 |
| `alloy` (stack monitoring, BRO-189) | `alloy` | `alloy:12345` | `/metrics` | Alloy admin/health + self metrics; `/-/ready` gates readiness | Stack / added in BRO-189 |

The `graphite-web` job scrapes the sidecar exporter because graphite-web has
no native Prometheus endpoint. The exporter's `graphite_web_up` gauge reports
upstream graphite-web liveness, so a scrape-target `up` of `1` combined with
`graphite_web_up == 1` proves the full graphite-web path.

Reference data path used by the stack:

```text
client -> carbon-relay:2003 -> ingest:2003 -> ClickHouse:8123
                                                ^
Grafana Graphite datasource -> graphite-web-exporter:8000 -> graphite-web:8000
                                  -> graphite-api:8080 -> ClickHouse:8123
```

UDP Carbon ingress (`:2003/udp`) is published directly to `ingest` because
`carbon-relay-rs` is TCP-only; TCP ingress goes through `carbon-relay`.

### Ports and local bindings

| Service | Internal ports | Local binding(s) |
| --- | --- | --- |
| `clickhouse` | `8123` HTTP, `9000` native, `9363` Prometheus | `127.0.0.1:8123`, `127.0.0.1:9363` |
| `ingest` | `2003` TCP plaintext, `2003` UDP, `9100` health + Prometheus | `127.0.0.1:2003/udp`, `127.0.0.1:9100` |
| `carbon-relay` | `2003` TCP plaintext, `9110` health + Prometheus | `127.0.0.1:2003`, `127.0.0.1:9110` |
| `graphite-api` | `8080` Graphite API, `9112` Prometheus | `127.0.0.1:8080`, `127.0.0.1:9112` |
| `graphite-web` | `8000` HTTP | internal only |
| `graphite-web-exporter` | `8000` proxy, `9113` Prometheus | `127.0.0.1:8000`, `127.0.0.1:9113` |
| `prometheus` | `9090` | `127.0.0.1:9090` |
| `grafana` | `3000` | `127.0.0.1:3000` |
| `alloy` | `12345` admin/health/Prometheus | `127.0.0.1:12345` |

## 3. Metric requirements by component

### 3.1 Prometheus self (`job="prometheus"`, built-in)

Required built-in series:

- `up` — target health (`1` up, `0` down).
- `prometheus_build_info` — build/version identity.
- `prometheus_tsdb_head_series` — active series count (gauge).
- `prometheus_tsdb_head_samples_appended_total` — samples appended (counter).
- Operational endpoints: `/-/healthy`, `/-/ready`, `/api/v1/targets`.

### 3.2 carbon-relay-rs (`job="carbon-relay-rs"`, native)

Enabled by `prometheus_addr = "0.0.0.0:9110"` in
`deploy/carbon-relay/relay.ini`. The endpoint is additive: legacy Graphite
counters keep upstream carbon-relay-ng names and values.

| Metric | Type | Labels | Unit | Notes |
| --- | --- | --- | --- | --- |
| `carbon_relay_build_info` | gauge | `version` | `1` | Always `1`. |
| `carbon_relay_points_received_total` | counter | `protocol` | points | Lines parsed, including invalid ones. |
| `carbon_relay_points_accepted_total` | counter | `protocol` | points | Validated and routed (including unroutable). |
| `carbon_relay_points_rejected_total` | counter | `protocol`, `reason` | points | `invalid` or `out_of_order`. |
| `carbon_relay_points_unroutable_total` | counter | `protocol` | points | Accepted but matched no route. |
| `carbon_relay_framing_errors_total` | counter | `protocol` | errors | Input framing errors. |
| `carbon_relay_points_sent_total` | counter | `destination` | points | Delivered to a destination. |
| `carbon_relay_points_dropped_total` | counter | `destination`, `reason` | points | Drop reason from the enum above. |
| `carbon_relay_destination_errors_total` | counter | `destination`, `kind` | errors | `connect`, `write`, `flush`, `truncated`. |
| `carbon_relay_destination_queue_depth` | gauge | `destination` | points | Worker inbox plus connection queue. |
| `carbon_relay_spool_live_depth` | gauge | `destination` | points | Spool intake plus redo queues. |
| `carbon_relay_destination_connected` | gauge | `destination` | `1`/`0` | TCP destination connection state. |
| `carbon_relay_destination_flush_duration_seconds` | histogram | `destination` | seconds | Shared latency buckets. |
| `carbon_relay_process_resident_memory_bytes` | gauge | — | bytes | Process RSS from `/proc`. |
| `carbon_relay_process_virtual_memory_bytes` | gauge | — | bytes | Process virtual memory from `/proc`. |

Health: `GET /health` or `/healthz` on `9110` is process liveness and returns `200 ok`
while the relay is serving, even during a destination outage. `GET /readyz` is readiness:
it returns `200 ok` only when every configured TCP destination currently has an open
connection (`carbon_relay_destination_connected == 1`). If any destination is
disconnected — initial dial pending or failed (`connect` error), a write or flush failure,
or a peer close — it returns `503 Service Unavailable` with a body such as
`not ready: storage_ingest_2003: destination disconnected` and returns `200` again once a
reconnect succeeds. A spooled outage does not mask the failure: `/readyz` stays `503`
while points spool. Compose gates `carbon-relay` container health on `/readyz` and the
readiness gate asserts it turns unhealthy when `ingest` stops and recovers when it
restarts.

### 3.3 go-carbon-rs (`job="go-carbon-rs"`, native)

The `go-carbon-rs` port implements this schema and serves `/metrics` and
`/readyz` on `0.0.0.0:9100` (configured by `[prometheus]` in
`deploy/go-carbon/go-carbon.conf`). This is a contract-owned metric set, **not**
a promise of upstream go-carbon metric-name parity.

| Metric | Type | Labels | Unit | Notes |
| --- | --- | --- | --- | --- |
| `brownfield_ingest_build_info` | gauge | `component`, `version` | `1` | Always `1`. |
| `brownfield_ingest_points_received_total` | counter | `protocol` | points | `tcp` and `udp` initialized to 0. |
| `brownfield_ingest_points_accepted_total` | counter | — | points | Validated and queued for ClickHouse: incremented after receiver parse and pipeline validation succeed and the point is inserted into the cache/write queue. Parse failures and pre-queue drops do not increment it. |
| `brownfield_ingest_points_rejected_total` | counter | `reason` | points | `parse`, `invalid`, `invalid_name`, `retention`, `queue_full`. Counts both pre-queue drops and points dropped after queueing during alignment or shutdown, by reason. `invalid_name` counts dropped metric names, including invalid UTF-8 bytes and names the oracle store refuses (NUL byte, over-long path/component). |
| `brownfield_ingest_queue_depth` | gauge | — | points | Points accepted but not yet written. |
| `brownfield_ingest_clickhouse_rows_written_total` | counter | — | rows | Rows successfully written. |
| `brownfield_ingest_clickhouse_write_errors_total` | counter | — | errors | Failed batch write attempts. |
| `brownfield_ingest_clickhouse_batches_written_total` | counter | — | batches | Successful ClickHouse batches. |
| `brownfield_ingest_clickhouse_write_duration_seconds` | histogram | — | seconds | Successful batch write latency, shared buckets. |

**Accepted vs rejected accounting.** `brownfield_ingest_points_accepted_total`
counts points that passed receiver parsing and pipeline validation **and** were
inserted into the ingest cache/write queue for ClickHouse. Parse failures and
post-parse, pre-queue drops are excluded from accepted and appear only in
`brownfield_ingest_points_rejected_total{reason=...}`: `invalid_name` (invalid
UTF-8 bytes or names the oracle store refuses), `invalid` (tag-normalization
failure), and `queue_full` (cache overflow). Points that are validated and
queued but later dropped during rollup alignment or shutdown still count as
accepted, and are also counted in `rejected_total` by reason: `retention`
(out of retention), `no_schema` → `invalid` (no matching schema),
`timestamp_range` → `invalid` (timestamp outside `u32` or alignable range),
and `shutdown_unflushed` → `queue_full` (unflushed points discarded at
shutdown). Accepted and rejected counters therefore can overlap for those
post-queue drops. Rows actually persisted are measured by
`brownfield_ingest_clickhouse_rows_written_total`; dashboards should read
stored rows from that counter rather than subtracting rejected from accepted.

Health: `GET /readyz` on `9100` is a write-aware readiness probe. It returns
`200 ready` only when the ClickHouse schema was prepared at startup, the latest
ClickHouse batch write succeeded (or no batch has failed since it last
succeeded), and the configured `graphite.metrics` table is still reachable.
Otherwise it returns `503` with a `not ready: <reason>` body (`ClickHouse schema
not ready`, `ClickHouse writes failing`, or `ClickHouse unavailable`). A
`SELECT 1` ping alone is not sufficient: table loss, bad credentials, or
failing INSERTs must turn the container unhealthy. `/health` and `/healthz`
remain process liveness probes.

### 3.4 graphite-api-rs (`job="graphite-api-rs"`, native)

The Graphite API listener stays on `0.0.0.0:8080` and keeps Graphite paths
(`/render`, `/metrics/find`, `/metrics`, `/metrics/index.json`, `/readyz`),
where `/metrics` remains Graphite metric discovery (400 without `query`) rather
than Prometheus output. Prometheus is served on a dedicated listener
`0.0.0.0:9112` (`PROMETHEUS_ADDR`), so the Prometheus endpoint cannot collide
with Graphite discovery routes. graphite-api-rs implements these exact
names/labels.

| Metric | Type | Labels | Unit | Notes |
| --- | --- | --- | --- | --- |
| `brownfield_graphite_api_build_info` | gauge | `component`, `version` | `1` | Always `1`. |
| `brownfield_graphite_api_http_requests_total` | counter | `method`, `route`, `status` | requests | All API requests, including errors. |
| `brownfield_graphite_api_http_request_duration_seconds` | histogram | `method`, `route` | seconds | End-to-end API latency, shared buckets. |
| `brownfield_graphite_api_query_errors_total` | counter | `route` | requests | Responses with status `>= 400`; initialized to 0 per route. |
| `brownfield_graphite_api_http_errors_total` | counter | — | requests | Total 4xx/5xx responses (kept for compatibility). |
| `brownfield_graphite_api_render_function_requests_total` | counter | `function` | occurrences | Starter functions and `other` initialized to 0. |
| `brownfield_graphite_api_clickhouse_queries_total` | counter | — | queries | ClickHouse queries issued. |
| `brownfield_graphite_api_clickhouse_query_errors_total` | counter | — | errors | Failed ClickHouse queries. |
| `brownfield_graphite_api_clickhouse_query_rows_total` | counter | — | rows | Rows returned by ClickHouse. |
| `brownfield_graphite_api_clickhouse_query_duration_seconds` | histogram | — | seconds | ClickHouse query latency, shared buckets. |

Health: `GET /readyz` on `8080` checks ClickHouse; `GET /health` or `/healthz`
on `9112` returns `200`.

### 3.5 ClickHouse (`job="clickhouse"`, built-in)

Enabled in `deploy/clickhouse/config.d/prometheus.xml` on port `9363` with
`metrics`, `events`, `asynchronous_metrics`, and `errors` enabled. Verified
metric names on ClickHouse `26.3.78.119`:

| Metric | Type | Unit | Notes |
| --- | --- | --- | --- |
| `ClickHouse_Info` | gauge | — | Always `1`; carries server version labels. |
| `ClickHouseProfileEvents_InsertedRows` | counter | rows | Rows INSERTed to all tables. |
| `ClickHouseProfileEvents_InsertedBytes` | counter | bytes | Uncompressed bytes inserted. |
| `ClickHouseProfileEvents_InsertQuery` | counter | queries | INSERT queries. |
| `ClickHouseProfileEvents_FailedInsertQuery` | counter | queries | Failed INSERT queries. |
| `ClickHouseProfileEvents_InsertQueryTimeMicroseconds` | counter | microseconds | Total INSERT query time. |
| `ClickHouseProfileEvents_Query` | counter | queries | All queries. |
| `ClickHouseProfileEvents_FailedQuery` | counter | queries | Failed queries. |
| `ClickHouseMetrics_Query` | gauge | queries | Currently running queries. |
| `ClickHouseMetrics_MemoryTracking` | gauge | bytes | Tracked memory allocation. |
| `ClickHouseAsyncMetrics_MemoryResident` | gauge | bytes | Process RSS. |
| `ClickHouseAsyncMetrics_DiskUsed_default` | gauge | bytes | Used bytes on the default disk. |
| `ClickHouseAsyncMetrics_DiskTotal_default` | gauge | bytes | Total bytes on the default disk. |
| `ClickHouseAsyncMetrics_DiskAvailable_default` | gauge | bytes | Available bytes on the default disk. |
| `ClickHouseAsyncMetrics_Uptime` | gauge | seconds | Server uptime. |
| `ClickHouseAsyncMetrics_NumberOfTables` | gauge | tables | MergeTree-family tables. |

Coverage limits: ClickHouse built-in metrics are process-wide, have no
per-table or per-signal labels, and have no native insert-latency histogram.
Insert latency is derived from
`rate(ClickHouseProfileEvents_InsertQueryTimeMicroseconds[1m]) /
clamp_min(rate(ClickHouseProfileEvents_InsertQuery[1m]), 1e-9) / 1e6`.
Application-level write rows/errors/latency come from `brownfield_ingest_*`.

### 3.6 graphite-web exporter (`job="graphite-web"`, exporter/proxy)

graphite-web has no native Prometheus endpoint. The sidecar in
`deploy/graphite-web-exporter/` proxies Graphite HTTP on `8000`, probes
`PROBE_PATH=/version` upstream every 5 seconds, and serves Prometheus metrics
on `9113`. The proxy measures Grafana and verification traffic; direct requests
to `graphite-web:8000` bypass it.

| Metric | Type | Labels | Unit | Notes |
| --- | --- | --- | --- | --- |
| `graphite_web_up` | gauge | — | `1`/`0` | Result of the last upstream probe. |
| `graphite_web_probe_duration_seconds` | gauge | — | seconds | Last probe duration. |
| `graphite_web_http_requests_total` | counter | `method`, `route`, `status` | requests | Proxied requests. |
| `graphite_web_http_request_duration_seconds` | histogram | `method`, `route` | seconds | Proxy latency, shared buckets. |
| `graphite_web_function_requests_total` | counter | `function` | occurrences | Graphite functions seen in proxied `/render` targets. |
| `graphite_web_query_errors_total` | counter | `route` | requests | Proxied requests that failed or returned status `>= 400`; initialized to 0 per route. |

Health: `GET /healthz` on `9113` returns `200`. `/metrics` on the proxy port
(`8000`) is forwarded to graphite-web discovery; the exporter's own metrics
are only on `9113`.

### 3.7 Grafana (`job="grafana"`, built-in)

Grafana 13.3.3 exposes `/metrics` on port `3000` (built-in, anonymously
readable in the default stack configuration):

| Metric | Type | Labels | Unit | Notes |
| --- | --- | --- | --- | --- |
| `grafana_build_info` | gauge | `version`, `revision`, `branch`, `goversion`, `edition` | `1` | Always `1`. |
| `grafana_http_request_duration_seconds` | histogram | `handler`, `method`, `status_code`, `slo_group`, `status_source` | seconds | HTTP latency. |
| `grafana_http_request_in_flight` | gauge | — | requests | Currently served requests. |
| `grafana_http_response_size_bytes` | histogram | `handler`, `method`, `status_code` | bytes | Response size. |
| `grafana_database_*` | gauges/counters | — | mixed | SQL store health. |

Grafana 13.3.3 does **not** emit `grafana_http_requests_total`; request rate
is derived from `grafana_http_request_duration_seconds_count`. Operational
health: `GET /api/health` returns `database: "ok"`.

## 4. Grafana provisioning and dashboard

- Graphite datasource (`uid: graphite`) points at
  `http://graphite-web-exporter:8000` so Grafana queries are measured by the
  exporter. It remains the default datasource.
- Prometheus datasource (`uid: prometheus`) points at `http://prometheus:9090`
  with `isDefault: false`, so it sits alongside the Graphite datasource.
- Dashboard provider `deploy/grafana/provisioning/dashboards/dashboards.yml`
  loads `deploy/grafana/dashboards/`.
- Stack-health dashboard: `deploy/grafana/dashboards/stack-health.json`
  (`uid: stack-health`, title **Brownfield Stack Health**, 23 panels) covers
  scrape/target health, ingestion accepted/rejected, relay delivery and
  drops, queue/spool backlog, ingest ClickHouse writes/latency, ClickHouse
  inserts/latency/storage/memory, Graphite API and graphite-web HTTP traffic,
  latency, function requests and query errors, graphite-web liveness, and
  Grafana HTTP traffic/latency.
- System-health overview dashboard:
  `deploy/grafana/dashboards/system-health.json` (`uid: system-health`, title
  **Brownfield System Health Overview**, 32 query panels plus a scope text
  panel, range `now-30m`, refresh `10s`, UTC) covers every component's direct
  scrape health (Prometheus, Alloy, carbon-relay-rs, go-carbon-rs/`ingest`,
  graphite-api-rs, ClickHouse, graphite-web/exporter, Grafana), Alloy host
  CPU/memory/disk/network/filesystem/load, per-process CPU/RSS and container
  CPU/memory, the core ingest→relay→ClickHouse→query pipeline, and Alloy
  self-scrape/remote-write target health. Every panel and target resolves the
  provisioned Prometheus datasource through the dashboard's `datasource`
  template variable (`type: datasource`, plugin query `prometheus`); the
  dashboard JSON contains no hardcoded datasource uid.
- The Graphite datasource dashboard
  `deploy/grafana/dashboards/graphite-golden.json` (`uid: graphite-golden`)
  remains provisioned alongside stack health. Its 12 panels query only the fixed
  `golden.counter.requests`, `golden.gauge.cpu`, and `golden.gauge.memory` series
  seeded once by `scripts/seed.py`; it is a golden-function showcase, not a live
  ingest/load-test view (live incoming traffic is on `uid: clickhouse-incoming`,
  live ingest/query throughput on `uid: stack-health`).
- Golden-signal alert rules live in `deploy/prometheus/alerts.yml` and are
  loaded by Prometheus (`rule_files: /etc/prometheus/alerts.yml`). Alertmanager
  and the webhook defect-triage service are provided by the opt-in
  `compose.alerts.yaml` overlay; there is no external pager or on-call
  integration (see [always-on-regression.md](always-on-regression.md)).

## 5. Headless verification contract

`./scripts/verify.sh` (also `make verify`) runs `scripts/verify.py` and exits
non-zero if any check fails.

Required checks:

1. **Golden data path:** ClickHouse contains the exact 80 golden rows, the
   Rust Graphite API and graphite-web return all 12 golden function targets
   and metric discovery.
2. **Target health:** every one of the seven contract jobs in section 2 plus
   the `alloy` monitoring job has at least one active Prometheus target and
   every target for that job is `up == 1`; Alloy `/-/ready` returns HTTP 200.
3. **Core series presence:** after the seed and query flow, Prometheus reports
   accepted/rejected points, relay delivery/drops/queue/spool, ClickHouse
   write rows/errors/latency, Graphite API and graphite-web function requests,
   HTTP traffic/latency and query errors, ClickHouse built-in inserts/storage,
   Grafana metrics, `graphite_web_up == 1`, Alloy self-scrape/remote-write
   targets up, and Alloy host/process (plus container where a container socket
   is available) series.
4. **Pipeline progress:** relay accepted/delivered points are `>= 80`,
   ingest accepted and ClickHouse rows written are `>= 80`, and ClickHouse
   inserted rows and Graphite API/graphite-web query counters are non-zero.
5. **Grafana:** `/api/health` is ok; both datasources report `OK`; all four
   dashboards are provisioned from files; every panel query returns at least
   one finite numeric series through `/api/ds/query`. The system-health
   dashboard's `${datasource}` variable must resolve to the provisioned
   Prometheus datasource and its container panels are skipped (with an honest
   summary note) only when no container socket is available.

The verifier fails if an expected target is down or if any required metric is
missing or stalled. It supports host overrides for `CLICKHOUSE_URL`,
`INGEST_URL`, `CARBON_RELAY_URL`, `GRAPHITE_API_URL`,
`GRAPHITE_API_METRICS_URL`, `GRAPHITE_WEB_URL`, `GRAPHITE_WEB_METRICS_URL`,
`PROMETHEUS_URL`, `GRAFANA_URL`, `GRAFANA_ADMIN_USER`, and
`GRAFANA_ADMIN_PASSWORD`. It never prints credentials.

## 6. Change control

Metric names, label values, and histogram buckets are a shared interface.
Changes require updating this file, `deploy/prometheus/prometheus.yml`,
`deploy/grafana/dashboards/stack-health.json`, and `scripts/verify.py` in the
same change.

## 7. BRO-26 Loadtest Showcase extension

The side-by-side showcase is an additive overlay (`compose.showcase.yaml` +
`deploy/showcase/`) and does not change the seven-job core contract above.

- **Additional Prometheus jobs** (`deploy/showcase/prometheus/prometheus.yml`):
  `baseline-go-carbon` (`baseline-go-carbon:9100`, pinned go-carbon v0.19.1),
  `baseline-graphite-web` (`baseline-graphite-web-exporter:9113`, reusing the
  `graphite_web_*` exporter metric families with job-scoped labels), `alloy`
  (`alloy:12345`), and `loki` (`loki:3100`). Prometheus runs with
  `--web.enable-remote-write-receiver`.
- **Grafana Alloy** (`deploy/showcase/alloy/config.alloy`) is the showcase
  telemetry collection layer:
  - `prometheus.exporter.unix` → `node_*` host CPU/memory/disk/network metrics
    (remote-written job `alloy-host` / target job `integrations/unix`).
  - `prometheus.exporter.process` → `namedprocess_namegroup_cpu_seconds_total`
    and `namedprocess_namegroup_memory_bytes{memtype="resident"}` per process
    group (`go-carbon-rs`, `carbon-relay-rs`, `graphite-api-rs`,
    `graphite-web-rs`, `baseline-go-carbon`, `baseline-graphite-web`,
    `clickhouse`).
  - `prometheus.exporter.cadvisor` → `container_cpu_usage_seconds_total`,
    `container_memory_working_set_bytes`, etc. from the container runtime
    (Compose only).
  - Independent `prometheus.scrape` jobs `alloy-rust-stack` and
    `alloy-whisper-stack` for both stacks + ClickHouse, remote-written to
    Prometheus alongside the direct jobs.
  - `loki.source.docker` → `loki.write` to Loki with
    `job="alloy-container-logs"`; the native sandbox fallback uses
    `loki.source.file` with `job="alloy-file-logs"`.
- **Grafana provisioning** (`deploy/showcase/grafana/provisioning/`): adds the
  Loki datasource (`uid: loki`) and a second dashboard provider for
  `deploy/showcase/grafana/dashboards/loadtest-showcase.json`
  (`uid: loadtest-showcase`, 26 panels). Core Graphite/Prometheus datasources
  and the two existing dashboards are unchanged.
- **Verification:** `scripts/showcase/run_showcase.py` checks all 11
  Prometheus jobs, Alloy remote-written `up` targets, Grafana datasource
  health, every showcase dashboard Prometheus panel through
  `/api/ds/query`, and Loki log streams, writing
  `reports/showcase/latest/dashboard-panels.json`.
- **Baseline config deltas** (`deploy/showcase/baseline/`):
  `metric-interval = "1s"` for dashboard-cadence receiver counters,
  `hash-filenames = false` for direct Whisper footprint verification, and tags
  / carbonserver disabled (unused by the showcase workload).

## 8. Base-stack Grafana Alloy observability (BRO-189)

The default `make up` / `make demo` stack (and `make persist-up`) runs pinned
`docker.io/grafana/alloy:v1.23.0` alongside Prometheus. Config lives in
`deploy/alloy/config.alloy`; the admin/health listener is published only on
`127.0.0.1:12345` and Prometheus scrapes it as job `alloy` (section 2).

- **Host metrics** — `prometheus.exporter.unix` reads `/rootfs`, `/host/proc`,
  and host `/sys` (read-only mounts) and emits `node_*` CPU, memory, disk I/O,
  filesystem, network, and load metrics. Remote-written job `alloy-host`
  (exporter target job `integrations/unix`).
- **Per-process CPU / RSS** — `prometheus.exporter.process` reads host
  `/host/proc` and groups `go-carbon-rs`, `carbon-relay-rs`, `graphite-api-rs`,
  `graphite-web` (gunicorn), `graphite-web-exporter`, `clickhouse`,
  `prometheus`, `grafana`, and `alloy`, emitting
  `namedprocess_namegroup_cpu_seconds_total` and
  `namedprocess_namegroup_memory_bytes`. Remote-written job `alloy-processes`
  (exporter target job `integrations/process`).
- **Container CPU / memory** — `prometheus.exporter.cadvisor` talks to a
  Docker-compatible API endpoint read from `CONTAINER_SOCKET` (default
  `unix:///var/run/docker.sock` inside the Alloy container; the host `/run` is
  mounted read-only). Remote-written job `alloy-containers` (exporter target
  job `integrations/cadvisor`). On Docker this collects per-container CPU and
  working-set memory using the host's `/sys` mount. Rootless Podman can expose
  its rootless API socket by setting `CONTAINER_SOCKET=unix:///var/run/user/<uid>/podman/podman.sock`
  and starting `podman system service` (CI does this in the `rootless-podman`
  job). `/var/lib/docker`, `/dev/disk`, and container log shipping are not
  mounted in the base stack; cAdvisor container disk-I/O/rootfs metrics and
  logs are therefore not part of the base coverage. When the socket is absent
  (for example Docker Desktop VM or a rootless host without the service),
  cAdvisor reports no container series and Alloy keeps running; docs and
  `scripts/verify.py` report that container metrics were skipped rather than
  silently dropping expected series.
- **Independent stack scrape** — `prometheus.scrape` job `alloy-rust-stack`
  scrapes `carbon-relay:9110`, `ingest:9100`, `graphite-api:9112`,
  `graphite-web-exporter:9113`, and `clickhouse:9363` with a `component` label
  and remote-writes the results. Prometheus's seven direct contract jobs are
  unchanged; `alloy-*` / `integrations/*` labels keep Alloy's copies distinct.
- **Remote write** — `prometheus.remote_write` sends all collector series to
  `http://prometheus:9090/api/v1/write`, which the base Prometheus already
  exposes (`--web.enable-remote-write-receiver`). No external or long-term
  remote-write target is configured.
- **Dashboard** — `uid: system-health` (section 4) is the single live
  system-health overview. `scripts/verify.py` checks Alloy readiness, the
  `alloy` direct target, every Alloy remote-write job (`alloy-host`,
  `alloy-processes`, `alloy-containers`, `alloy-rust-stack`), host/process
  series (plus container series when a socket is detected), and every panel of
  the dashboard through Grafana `/api/ds/query`. `scripts/metric_smoke.py`
  requires the `alloy` target and the Alloy remote-write targets/series.
  `ALLOY_CONTAINER_METRICS=1` / `=0` overrides container-metric auto-detection.
- **Honesty** — this is operational observability only. It adds no proof or
  capability claim and does not change VDC (2.2%, 1 of 46 in-scope
  capabilities).
