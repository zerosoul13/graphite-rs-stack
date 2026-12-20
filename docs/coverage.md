# Prometheus Monitoring Coverage

This document records what is native, what is a built-in endpoint, what is an
exporter/probe, what was verified live, and what remains open for the Brownfield
Graphite stack. Metric names, labels, units and histogram buckets are defined in
[metrics-contract.md](metrics-contract.md).

Verification evidence below was captured on **2026-12-17 (UTC)** against local
native processes and, for the full Compose stack, in GitHub Actions CI
([green main run](https://github.com/zerosoul13/graphite-rs-stack/actions/runs/50169059541)); see [Known gaps and deviations](#known-gaps-and-deviations)
for the remaining local sandbox limitation.

> **Provenance note (2026-12-18):** `docker/graphite-api.Dockerfile` was
> refreshed to `graphite-api-rs` `7935366` (BRO-54) and then to `ae8557b`
> (BRO-55 / DEF-002, readiness-only `/readyz` table probe). For `7935366`, a
> local re-run on 2026-12-18 covered ClickHouse `80/80` golden rows and Rust
> Graphite API `12/12` golden targets only
> (`reports/local/bro4-local-graphite-web.json`, `generated_at`
> `2026-12-18T19:17:00Z`); graphite-web end-to-end, Prometheus, Grafana, and
> `metric_smoke.py` were not re-run for `7935366` and remain unverified for it,
> and no native loopback golden run was repeated at `ae8557b`. Historical run
> records below keep the pin they actually measured (`6d6d829` for the
> historical local runs, including `reports/local/go-carbon-rs.json` generated
> `2026-12-18T17:50:07Z`).

## Coverage matrix

| Component | Upstream baseline | Native Prometheus endpoint? | How this stack covers it | Status |
| --- | --- | --- | --- | --- |
| **Prometheus** | Self-monitoring built in | Yes (built-in) | Self-scrape job `prometheus` on `prometheus:9090` | Live verified |
| **carbon-relay-rs** | carbon-relay-ng v1.5.22 reports Graphite counters only; no native Prometheus endpoint | **Added** (additive, optional `prometheus_addr`) | Native `/metrics`, liveness `/health` and destination-aware readiness `/readyz` on `9110`; `/readyz` gates container health; job `carbon-relay-rs`; image built from pinned commit `4330fa6` (includes BRO-48 `f56f220` config parity) | Implemented; `/readyz` added in BRO-61 (PR #60), config-parity pin + built-image regression added in BRO-56, live container verification runs in stack CI |
| **go-carbon-rs** | Upstream go-carbon has an optional `[prometheus]` endpoint; metric names vary and include Go runtime/client metrics | **Contract-defined native** (not upstream name parity) | `ingest` runs the go-carbon-rs port (pinned `4c77347`) and serves `/metrics` on `9100`; job `go-carbon-rs` points at `ingest:9100` | Wired (BRO-3); metric smoke and 16/16 combined conformance verified locally and in containerized CI ([run](https://github.com/zerosoul13/graphite-rs-stack/actions/runs/50169059541)) |
| **graphite-api-rs** | Upstream graphite-api has no Prometheus endpoint; `/metrics` is Graphite metric discovery | **Contract-defined native** on a dedicated port | `graphite-api-rs` port (pinned `ae8557b`) serves Prometheus on `9112` and keeps Graphite discovery on `8080`; job `graphite-api-rs`; `/readyz` probes the configured ClickHouse table (BRO-55) | Wired (BRO-4); 13/13 and combined 16/16 conformance verified locally and in containerized CI at prior pin `6d6d829` ([run](https://github.com/zerosoul13/graphite-rs-stack/actions/runs/50169059541)); the `7935366` local re-run covers ClickHouse `80/80` and Rust Graphite API `12/12` only — graphite-web, Prometheus/Grafana and metric smoke unverified for `7935366` and not re-run at `ae8557b` |
| **ClickHouse** | Built-in Prometheus endpoint on `9363` | Yes (built-in) | `deploy/clickhouse/config.d/prometheus.xml` enables `/metrics` with metrics, events, asynchronous metrics and errors; job `clickhouse` | Live verified on 26.3.78.119 |
| **graphite-web** | graphite-web has no native Prometheus endpoint | **No** | `deploy/graphite-web-exporter/` sidecar: reverse proxy on `8000`, Prometheus `/metrics` and `/healthz` on `9113`, periodic upstream probe (`/version`); job `graphite-web` | Implemented, 7 unit tests pass, live verified |
| **Grafana** | Built-in `/metrics` endpoint on `3000` | Yes (built-in) | Scrape job `grafana` on `grafana:3000`; `GF_METRICS_ENABLED=true` in Compose | Live verified on 13.3.3 |
| **Grafana Alloy** (BRO-189, base-stack collector) | Not present in the base demo before BRO-189 | Yes (built-in `/metrics` on admin port `12345`) | Pinned `docker.io/grafana/alloy:v1.23.0` in `compose.yaml`; `deploy/alloy/config.alloy` collects host (`node_*`), per-process CPU/RSS, container cAdvisor metrics via `CONTAINER_SOCKET`, and an independent scrape of five stack endpoints; remote-writes to Prometheus with `alloy-*` / `integrations/*` job labels; job `alloy` scrapes `alloy:12345` and `/readyz`-style readiness is `/-/ready` | Wired in BRO-189; unit/static tests and containerized CI gates (`rust-compose`, `rootless-podman`); local BRO-189 sandbox had no Docker/Podman runtime, so live container execution is evidenced by CI read-back in the PR |

## Component repository audit (2026-12-17)

The shared contract is implemented from component repositories; this audit
records how their current code compares so the BRO-3/BRO-4 swap-in is explicit:

- **carbon-relay-rs:** merged on `main` as `7911c98` (PR #45). Exposes the
  `carbon_relay_*` contract on an optional `prometheus_addr` listener plus
  `/health` and `/healthz`. BRO-61 (commit `4330fa6`, PR #60) adds `/readyz`
  returning 503 while any configured TCP destination is disconnected
  (`not ready: <destination>: destination disconnected`) and 200 after
  reconnect; `/health` stays liveness-only. That pinned revision also includes
  the BRO-48 `f56f220` destination option config-parity fix. The stack now
  builds this pinned revision, gates the carbon-relay container healthcheck and
  readiness gate on `/readyz`, and carries an
  `org.opencontainers.image.revision` label for the pinned commit.
- **go-carbon-rs (BRO-3):** `main` at `4c77347` implements the
  `brownfield_ingest_*` names/labels, shared histogram buckets, `/metrics`,
  `/health`, `/healthz` and `/readyz`; `cargo test --workspace --locked` passes
  39 lib + 2 CLI tests. The stack Compose file now builds and runs
  `docker/go-carbon-rs.Dockerfile` pinned to `4c77347` with
  `deploy/go-carbon/go-carbon.conf` (`[prometheus] enabled = true`,
  `listen = "0.0.0.0:9100"`), pickle on `2004`, and UDP on `2003`. Combined
  local conformance with graphite-api-rs passed 16/16 starter signals.
- **graphite-api-rs (BRO-4):** pinned at `ae8557b` and implements the shared
  contract on the dedicated `PROMETHEUS_ADDR` listener `9112`:
  `brownfield_graphite_api_http_requests_total{method,route,status}`,
  `brownfield_graphite_api_http_request_duration_seconds{method,route}`,
  `brownfield_graphite_api_query_errors_total{route}` (initialized per route),
  `brownfield_graphite_api_http_errors_total`,
  `brownfield_graphite_api_render_function_requests_total{function}`
  (initialized for starter functions plus `other`, unknown functions collapse to
  `other`), and the ClickHouse query counters/histogram, with Graphite
  `/metrics` discovery kept on `8080` (400 without `query`). The stack now
  builds `graphite-api` from that pinned commit in
  `docker/graphite-api.Dockerfile`. Local conformance on 2026-12-17 (at prior
  pin `6d6d829`) passed 13/13 applicable signals (skips: `pickle-ingest`,
  `config-valid`, `config-invalid` — ingest/config capabilities not yet
  claimed), and the legacy `graphite-api` profile run passed 11/11 applicable
  signals including the pinned `movingAverage` override. The 2026-12-18 re-run
  at `7935366` covered ClickHouse `80/80` and Rust Graphite API `12/12` golden
  targets; graphite-web was not re-run for `7935366`. The pin was then advanced
  to `ae8557b` (readiness-only `/readyz` table probe) with no native loopback
  golden re-run.

## Component notes and deliberate decisions

### carbon-relay-rs

- The native endpoint is additive and disabled unless `prometheus_addr` is set;
  `deploy/carbon-relay/relay.ini` sets it to `0.0.0.0:9110`. Legacy
  carbon-relay-ng Graphite counters are unchanged.
- Metric names use the `carbon_relay_` prefix. No upstream Prometheus parity
  exists to preserve because carbon-relay-ng reports Graphite counters only.
- `destination` label values follow the relay's existing destination key
  (`<route>_<address with dots and colons replaced by underscores>`), bounding
  cardinality by the configured route set.
- Histograms cover destination flushes; point receive/accept/reject counters are
  per protocol; queue/spool depth and connection state are gauges.
- `/health` and `/healthz` are liveness-only. `/readyz` is ready only when every
  configured TCP destination has an open connection; connect failures,
  write/flush failures, peer closes and spooled outages keep it at 503 until
  reconnect. The companion `crates/relay/tests/readiness.rs` test covers an
  unreachable destination (503 while `/health` stays 200) and reconnect recovery
  (200 plus resumed delivery).
- Implementation was merged through
  [carbon-relay-rs PR #45](https://github.com/zerosoul13/carbon-relay-rs/pull/45)
  as commit `7911c981661b61afc435d70534a07199432699c9`. The stack's
  `docker/carbon-relay.Dockerfile` builds from pinned commit
  `4330fa6bdea54b99993404f17ed9f28d7ba3e1aa`, which includes the BRO-48
  `f56f220` destination option config-parity fix: empty destination matcher
  values (`prefix=`, `notPrefix=`, `sub=`, `notSub=`, `regex=`, `notRegex=`)
  fail startup like the pinned oracle's tokenizer, zero numeric destination
  options are accepted where the oracle accepts them, and `reconn=0` stays a
  fail-fast startup error. The image carries an `org.opencontainers.image.revision`
  label equal to the Dockerfile pin.
- `make relay-config-regression` (`scripts/relay_config_regression.py`) proves
  the built stack relay image against those config edges by launching a
  container per case and checking startup accept/reject plus the image revision
  label; unit tests live in `tests/test_relay_config_regression.py`, and the
  check runs in the containerized `rust-compose` and rootless Podman CI jobs.
- CI `gates` job passed on the PR (fmt, clippy, Go-oracle parity suite, release
  build, container smoke, benchmark, cargo-deny), along with GitGuardian.

### go-carbon-rs (BRO-3 seam)

- The contract deliberately does **not** promise upstream go-carbon metric
  names. Upstream Go metrics vary by version and include Go runtime/client
  collectors; the Brownfield contract is smaller and stable.
- Required coverage: accepted/rejected points, protocol framing errors,
  queue/backlog, ClickHouse batches/rows/errors/latency, build info and process
  memory. `go-carbon-rs` implements the `brownfield_ingest_*` series on port
  `9100` (`scripts/metric_smoke.py` checks required series/histogram bounds and
  live counter movement).
- The scrape job `go-carbon-rs` targets `ingest:9100`. The pinned port commit
  preserves these exact metric names/labels; `crates/ingest` and
  `crates/graphite-api` are retired from Compose, excluded from the root Cargo
  workspace, and retained only for historical reference (see
  `crates/README.md`).

### graphite-api-rs (BRO-4 seam)

- Upstream graphite-api keeps Graphite discovery at `/metrics` (equivalent to
  `/metrics/find`; without `query` it returns a 400). Serving Prometheus on the
  Graphite port would break compatibility, so Prometheus is on dedicated port
  `9112` (`PROMETHEUS_ADDR`), while `8080` keeps `/render`, `/metrics/find`,
  `/metrics/index.json`, `/readyz` and Graphite `/metrics` discovery.
- Required coverage: HTTP requests by method/route/status, HTTP latency,
  Graphite function requests, query errors, ClickHouse queries/errors/rows/
  latency, build info and process memory. graphite-api-rs implements the
  `brownfield_graphite_api_*` series on the dedicated `9112` listener.
- Function counting uses the starter function set plus `other` to bound
  cardinality, matching the graphite-web exporter approach.
- Verified behavior: `GET /metrics` on `8080` returns
  `{"error":"missing required query parameter"}` (HTTP 400) without `query`,
  Graphite discovery JSON with `query`, while `GET /metrics` on `9112` returns
  Prometheus text format.

### ClickHouse

- Built-in `/metrics` is enabled on port `9363` by
  `deploy/clickhouse/config.d/prometheus.xml` (mounted into
  `/etc/clickhouse-server/config.d/prometheus.xml`) with `metrics`, `events`,
  `asynchronous_metrics` and `errors` enabled.
- Verified metric names on ClickHouse 26.3.78.119 include
  `ClickHouse_Info`, `ClickHouseProfileEvents_InsertedRows`,
  `ClickHouseProfileEvents_InsertedBytes`, `ClickHouseProfileEvents_InsertQuery`,
  `ClickHouseProfileEvents_FailedInsertQuery`,
  `ClickHouseProfileEvents_InsertQueryTimeMicroseconds`,
  `ClickHouseProfileEvents_Query`, `ClickHouseProfileEvents_FailedQuery`,
  `ClickHouseMetrics_Query`, `ClickHouseMetrics_MemoryTracking`,
  `ClickHouseAsyncMetrics_MemoryResident`, `ClickHouseAsyncMetrics_DiskUsed_default`,
  `ClickHouseAsyncMetrics_DiskTotal_default`,
  `ClickHouseAsyncMetrics_DiskAvailable_default`,
  `ClickHouseAsyncMetrics_Uptime` and `ClickHouseAsyncMetrics_NumberOfTables`.
- Built-in metrics are process-wide: no per-table/per-signal labels and no
  native insert-latency histogram. Insert latency is derived from
  `rate(ClickHouseProfileEvents_InsertQueryTimeMicroseconds[1m]) /
  clamp_min(rate(ClickHouseProfileEvents_InsertQuery[1m]), 1e-9) / 1e6`.
  Per-table breakdown remains deferred; application-level write rows/errors/
  latency come from the ingest service.
- The `_default` disk suffix reflects the default disk name in the Compose
  config. Renaming the disk requires updating dashboards and verification.

### graphite-web exporter

- graphite-web has no native `/metrics` endpoint and its `/info` route is not
  present in 1.2.x, so the liveness probe defaults to `/version` (configurable
  with `PROBE_PATH`; `/metrics/find?query=*` can be used for a deeper probe).
- `deploy/graphite-web-exporter/exporter.py` runs two listeners: a transparent
  Graphite proxy on `8000` and a Prometheus/health listener on `9113`. Keeping
  them separate avoids shadowing Graphite's own `/metrics` discovery path.
- The proxy counts HTTP requests/status/latency and extracts Graphite functions
  from `target` parameters on `GET`/`POST` `/render`. Unknown functions collapse
  to `other`; quoted metric names are ignored.
- The proxy deliberately does **not** forward the client's `Accept-Encoding`
  header to graphite-web. It forwards response bodies verbatim and does not
  propagate upstream `Content-Encoding`; requesting identity encoding keeps
  responses plain JSON for Grafana (regression covered by
  `test_proxy_does_not_forward_gzip_accept_encoding`).
- Limits: instrumentation is at the proxy layer, so direct requests to internal
  `graphite-web:8000` bypass it. Internal graphite-web background work is not
  counted. Function counts reflect expressions seen by the proxy, not
  necessarily every function evaluated internally.
- Grafana's Graphite datasource points at `http://graphite-web-exporter:8000`
  so UI queries are measured.

### Grafana

- Grafana 13.3.3 exposes built-in `/metrics` on port `3000` (enabled through
  `GF_METRICS_ENABLED=true`). Verified series include `grafana_build_info`,
  `grafana_http_request_duration_seconds` (histogram with `handler`, `method`,
  `status_code`, `slo_group`, `status_source`), `grafana_http_request_in_flight`,
  `grafana_http_response_size_bytes` and `grafana_database_*`.
- Grafana 13.3.3 does **not** emit `grafana_http_requests_total`; request rate is
  derived from `grafana_http_request_duration_seconds_count`. Dashboards and
  verification use the actual exposed names.
- The Prometheus datasource (`uid: prometheus`) is provisioned with
  `isDefault: false`, sitting alongside the default Graphite datasource
  (`uid: graphite`).
- The **Brownfield System Health Overview** dashboard
  (`deploy/grafana/dashboards/system-health.json`, `uid: system-health`,
  32 query panels + 1 scope text panel, `now-30m` / 10s) is provisioned by the
  same provider. Every panel resolves the Prometheus datasource through a
  `datasource` template variable rather than a hardcoded uid. It combines
  direct scrape health for all eight targets (the seven contract jobs plus
  Alloy), Alloy host/process/container resource panels, the core pipeline
  signals, and Alloy self-scrape/remote-write target health. `scripts/verify.py`
  validates the datasource variable wiring and queries every panel through
  `/api/ds/query`; container panels are skipped with an explicit summary note
  only when no container socket is detected.

### Grafana Alloy base-stack collectors (BRO-189)

`compose.yaml` now runs `docker.io/grafana/alloy:v1.23.0` alongside Prometheus
for `make up`, `make demo`, and `make persist-up`. Prometheus keeps its seven
direct contract scrape jobs unchanged and adds job `alloy` on `alloy:12345`;
Alloy collects:

- **Host**: `prometheus.exporter.unix` (`/rootfs`, `/host/proc`, host `/sys`)
  remote-written as `alloy-host` / target job `integrations/unix` — `node_*`
  CPU, memory, disk, filesystem, network, and load series.
- **Processes**: `prometheus.exporter.process` over host `/host/proc` for
  go-carbon-rs, carbon-relay-rs, graphite-api-rs, graphite-web (gunicorn),
  graphite-web-exporter, ClickHouse, Prometheus, Grafana, and Alloy
  (`alloy-processes` / `integrations/process`).
- **Containers**: `prometheus.exporter.cadvisor` using `CONTAINER_SOCKET`
  (default `unix:///var/run/docker.sock` inside the container, backed by a
  read-only host `/run` mount) remote-written as `alloy-containers` /
  `integrations/cadvisor`. Rootless Podman requires the rootless API socket
  (`unix:///var/run/user/<uid>/podman/podman.sock`) and a running
  `podman system service`; `rootless-podman.yml` starts that service and
  exports `CONTAINER_SOCKET`. When no Docker-compatible socket is available
  (including Docker Desktop VM setups and rootless hosts without the service),
  cAdvisor reports no container series and Alloy's host, process, stack, and
  remote-write collectors keep running. The base stack does **not** mount
  `/var/lib/docker` or `/dev/disk` and does **not** ship container logs to Loki
  (Loki remains a BRO-26 showcase-only service); container disk/rootfs and log
  coverage are therefore unsupported in the base demo.
- **Independent stack scrape**: `alloy-rust-stack` scrapes the five stack
  metric endpoints with a `component` label and remote-writes the results to
  `http://prometheus:9090/api/v1/write`.

`scripts/verify.py` requires Alloy `/-/ready`, the direct `alloy` target,
every Alloy remote-write target (`alloy-host`, `alloy-processes`,
`alloy-containers`, `alloy-rust-stack`), host/process series (and container
series when a socket is detected or `ALLOY_CONTAINER_METRICS=1`), every panel
of `system-health`, and the unchanged seven contract targets.
`scripts/metric_smoke.py` requires the `alloy` job plus the Alloy remote-write
targets/series. `tests/test_alloy_system_health.py` covers the Compose, Alloy
config, Prometheus job, dashboard wiring, verification queries, and CI
workflow wiring statically. This observability work upgrades no proof or
capability status: VDC stays at 2.2% (1 of 46).

**BRO-189 verification evidence (PR
[#123](https://github.com/zerosoul13/graphite-rs-stack/pull/123), 2026-12-19 UTC).**
Every check passed on the PR head:

- **`rust-compose` CI** ([run](https://github.com/zerosoul13/graphite-rs-stack/actions/runs/50517015710),
  job `Graphite Rust stack (containerized end-to-end)`): `PASS Prometheus: 8/8
  scrape targets are up (7 contract + Alloy); Alloy host/process/container
  series are queryable`; `PASS Grafana: ... 32 system-health ... query panels;
  system-health ${datasource} resolved to prometheus`; `metric-smoke` 45/45
  passed including Alloy remote-write targets and container CPU/memory series;
  readiness gate `all 9 services healthy` with `brownfield-graphite-alloy-1`
  `Up (healthy)` and `Alloy is ready.` read-back; `promtool check config` valid.
- **`rootless-podman` CI** ([run](https://github.com/zerosoul13/graphite-rs-stack/actions/runs/50517015696),
  job `Rootless Podman 4.3.1 + podman-compose 1.0.6`): `make up` + `make
  verify` + `make metric-smoke` passed with the same 8/8 targets and 32
  system-health panels; Alloy cAdvisor registered the Docker-compatible factory
  against the rootless Podman API socket (`CONTAINER_SOCKET=unix:///run/user/1001/podman/podman.sock`)
  and container CPU/memory series were queryable.
- **Authoring sandbox (no Docker/Podman runtime)**: `promtool check config
  deploy/prometheus/prometheus.yml` passed; the real Alloy v1.23.0 binary
  accepted `deploy/alloy/config.alloy` via `alloy validate`; a local Alloy +
  Prometheus v3.13.7 run with an adapted config and an absent container socket
  confirmed Alloy stays ready when the socket is missing, remote-writes
  host/process series (including `alloy` group CPU/RSS) and reports `alloy`
  plus `alloy-*`/`integrations/*` targets up; the Python suite passed (284
  tests). Actual Compose/Podman container execution was verified by the two CI
  jobs above rather than locally.

## Deferred and out of scope

- External pager/on-call integrations. Golden-signal alert rules and local
  Alertmanager webhook defect triage are implemented by BRO-235
  (`deploy/prometheus/alerts.yml`, `compose.alerts.yaml`; see
  [always-on-regression.md](always-on-regression.md)).
- Prometheus HA, external/long-term remote write, and long-term retention
  (Compose uses a 6-hour local TSDB retention; Alloy's local remote-write to the
  stack's Prometheus receiver is in scope for BRO-189 but no external target is
  configured).
- Distributed tracing, log aggregation and profiling endpoints in the base
  stack (container log shipping remains BRO-26 showcase-only).
- Per-tenant, per-user or per-metric-name labels in Prometheus (cardinality
  risk; use Graphite/ClickHouse queries for per-series analysis).
- ClickHouse per-table/per-signal write breakdown and native insert-latency
  histograms (built-in limitations; ingest metrics cover aggregate write
  rows/errors/latency).
- Additional dashboards beyond stack health and the BRO-189 system-health
  overview; the Graphite Golden Signals and ClickHouse Incoming Data dashboards
  remain alongside them.
- SLOs, error budgets and synthetic end-to-end probes beyond the verification
  script.
- Lean 4: no drop-in compatibility claim is made for Prometheus metric names of
  go-carbon or graphite-api, and no Lean 4 proof is claimed by this workstream.

## Verification evidence

### Static, unit and syntax checks

Run in the stack repository unless noted:

| Command | Result |
| --- | --- |
| `cargo fmt --all -- --check` (historical crates, pre-retirement) | Passed; crates are now retired and excluded from the workspace (not validation gates) |
| `cargo clippy --workspace --all-targets -- -D warnings` (historical crates, pre-retirement) | Passed; crates are now retired and excluded from the workspace (not validation gates) |
| `cargo test --workspace` (historical crates, pre-retirement) | Historical run passed (12 graphite-api + 6 ingest tests); crates are now retired, excluded from the workspace, and not validation gates |
| `cargo build --release --bins` (historical crates, pre-retirement) | Historical binaries `brownfield-ingest`, `brownfield-graphite-api`; not deployed or gated |
| `cd deploy/graphite-web-exporter && python3 -m unittest -v test_exporter.py` | Passed: 7/7 |
| `/tmp/tools/prometheus/promtool check config deploy/prometheus/prometheus.yml` | `SUCCESS: ... is valid prometheus config file syntax` |
| `python3 -m py_compile scripts/*.py deploy/graphite-web-exporter/*.py` | Passed |
| `bash -n scripts/up.sh scripts/down.sh scripts/verify.sh` | Passed |
| JSON parse of `deploy/grafana/dashboards/stack-health.json` and `graphite-golden.json` | Passed |
| YAML parse of `compose.yaml`, `compose.persist.yaml`, Prometheus and Grafana provisioning YAML | Passed |
| carbon-relay-rs PR #45 CI (`gates` + GitGuardian) | Passed; PR squash-merged as `7911c98` |
| `cargo test -p carbon-relay` and `cargo clippy -p carbon-relay --all-targets -- -D warnings` in `carbon-relay-rs` | Passed: 33 unit + 1 Prometheus integration test |
| `python3 -m unittest discover -s tests` (conformance suite) | Passed: 39 tests |
| `python3 scripts/metric_smoke.py --prometheus ... --carbon-port ... --render-url ...` against the live stack | Passed: 35/35 checks (7/7 jobs up, required metrics present, workload counters moved) |

### Live integration proof (native processes, remapped ports)

Podman/Docker are not installed in the verification environment, so the stack
was run as native processes on loopback using the repository's configs and
binaries. Prometheus and Grafana configs were copied from the repo with only
service hostnames/ports remapped to `127.0.0.1:<port>`; application code and
filtering/query logic were unchanged.

| Component | Version / commit | Local port(s) |
| --- | --- | --- |
| ClickHouse | 26.3.78.119 | HTTP 28123, native 29000, Prometheus 29363 |
| carbon-relay-rs | `7911c98` | TCP 22003, Prometheus 29110 |
| ingest (interim) | local release build | TCP 22100, UDP 22101, HTTP/Prometheus 29100 |
| graphite-api (interim) | local release build | HTTP 28080, Prometheus 29112 |
| graphite-web | 1.2.0-dev local source | HTTP 28000 |
| graphite-web-exporter | repo `exporter.py` | proxy 28001, metrics 29113 |
| Prometheus | v3.13.7 | 29090 |
| Grafana | 13.3.3 | 23000 |

Commands (host URL overrides abbreviated in the block; full set is
`CLICKHOUSE_URL`, `CLICKHOUSE_USER`, `CLICKHOUSE_PASSWORD`,
`CLICKHOUSE_DATABASE`, `CLICKHOUSE_TABLE`, `INGEST_URL`, `CARBON_RELAY_URL`,
`GRAPHITE_API_URL`, `GRAPHITE_WEB_URL`, `GRAPHITE_WEB_METRICS_URL`,
`PROMETHEUS_URL`, `GRAFANA_URL`, `GRAFANA_ADMIN_USER`,
`GRAFANA_ADMIN_PASSWORD`, `CARBON_HOST`, `CARBON_PORT`):

```bash
python3 scripts/ready.py
python3 scripts/seed.py
bash scripts/verify.sh
```

Results:

```text
Waiting for stack services to become ready...
  ready: graphite-web-exporter
  ready: carbon-relay
  ready: prometheus
  ready: ClickHouse
  ready: grafana
  ready: ingest
  ready: graphite-api
  ready: graphite-web
All stack services are ready.
Seeded 80 golden points (4 metrics x 20) into `graphite`.`metrics` for 2026-12-17 20:19:00 UTC .. 2026-12-17 20:39:00 UTC.

PASS ClickHouse: 80/80 golden rows match fixtures in `graphite`.`metrics` for timestamps 1797538740..1797539940.
PASS Rust Graphite API: 12/12 golden function targets match; all 4 golden metrics are indexed and discoverable.
PASS graphite-web: 12/12 golden function targets match end to end through graphite-web.
PASS Prometheus: 7/7 scrape targets are up; all core ingestion, relay, ClickHouse, Graphite API, graphite-web, and Grafana metrics are reporting.
PASS Grafana: Graphite and Prometheus datasources are healthy; provisioned dashboards returned series for all 12 graphite-golden and 23 stack-health panels.
Verification passed.
```

Prometheus live values sampled during/after that run (queries via
`/api/v1/query`):

| Metric / check | Observed |
| --- | --- |
| `up` for all 7 jobs | `1` for `prometheus`, `carbon-relay-rs`, `go-carbon-rs`, `graphite-api-rs`, `clickhouse`, `graphite-web`, `grafana` |
| `sum(carbon_relay_points_accepted_total)` / `_sent_total` / `_rejected_total` | `80` / `80` / `0` |
| `carbon_relay_destination_queue_depth` / `carbon_relay_spool_live_depth` | `0` / `0` (destination `storage_127_0_0_1_22100`) |
| `sum(brownfield_ingest_points_accepted_total)` / `_rejected_total` | `80` / `0` |
| `brownfield_ingest_queue_depth` / `sum(brownfield_ingest_clickhouse_rows_written_total)` | `0` / `80` |
| `sum(brownfield_ingest_clickhouse_write_errors_total)` | `0` |
| `sum(brownfield_graphite_api_http_requests_total)` / `_render_function_requests_total` | `131` / `36` |
| `sum(brownfield_graphite_api_clickhouse_queries_total)` / `_query_rows_total` | `315` / `3980` |
| `sum(ClickHouseProfileEvents_InsertedRows)` / `InsertQuery` / `FailedInsertQuery` | `80` / `1` / `0` |
| `graphite_web_up` | `1` |
| `sum(graphite_web_http_requests_total)` / `_function_requests_total` | `80` / `108` |
| `grafana_build_info` / `sum(grafana_http_request_duration_seconds_count)` | version `13.3.3` / `253` |
| Grafana dashboards | `graphite-golden` 12 panels, `stack-health` 23 panels; both provisioned and all panels returned finite series |
| Grafana datasources | `graphite` (`isDefault: true`, via exporter proxy) and `prometheus` (`isDefault: false`) both healthy |

The sample showed `sum(brownfield_graphite_api_query_errors_total) = 1` because a
manual compatibility probe requested `/metrics` on `8080` without `query`,
which correctly returned HTTP 400 and incremented the error counter; the
counter series is present from startup for all routes.

### Negative verification tests

Both tests ran `scripts/verify.sh` against a throwaway Prometheus instance while
the rest of the stack remained healthy:

1. **Target down:** copied the scrape config with the `graphite-web` target
   changed to a closed port (`127.0.0.1:29999`). Result: exit code `1`, with
   `FAIL Prometheus: Prometheus targets are not healthy: graphite-web (down:
   Get "http://127.0.0.1:29999/metrics": dial tcp 127.0.0.1:29999: connect:
   connection refused)`.
2. **Core metric missing:** pointed the `carbon-relay-rs` job at a stub HTTP
   server that returned only `dummy_metric 1`. Result: exit code `1`, with
   `FAIL Prometheus: Prometheus has not scraped required metrics: relay build
   info; relay accepted points; relay rejected points; relay sent points; relay
   dropped points; relay destination queue depth; relay spool depth; relay flush
   latency; relay accepted 80 golden points; relay delivered 80 golden points`.

## Final monitoring verification — real ports (2026-12-17)

After BRO-3 and BRO-4 landed, the end-to-end monitoring checks were re-run
against the real ports (not the interim slices): `go-carbon-rs` at `4c77347`
(ingest, Prometheus `9100`), `graphite-api-rs` at `6d6d829` (Graphite API
`8080`, Prometheus `9112`), `carbon-relay-rs` `7911c98` (`9110`), the
graphite-web exporter (`8000`/`9113`), ClickHouse `26.3.78.119`
(`8123`-equivalent/`9363`), Prometheus `v3.13.7`, and Grafana `13.3.3`, all as
native loopback processes (Podman/Docker unavailable here).

```text
python3 scripts/ready.py    -> 8/8 services ready
python3 scripts/seed.py     -> 80 golden points
bash scripts/verify.sh      -> PASS 5/5:
  ClickHouse: 80/80 golden rows match
  Rust Graphite API: 12/12 golden function targets
  graphite-web: 12/12 golden function targets end to end
  Prometheus: 7/7 scrape targets up; all core metrics reporting
  Grafana: both datasources healthy; 12 graphite-golden + 23 stack-health panels returned series
python3 scripts/metric_smoke.py --carbon-port <relay> --render-url http://127.0.0.1:8080/render
                            -> 35/35 checks passed
```

This closes the BRO-5 verification gap that previously depended on BRO-3 and
BRO-4. The containerized `make up`, `verify`, conformance, and `metric-smoke`
path now passes in CI ([green main run](https://github.com/zerosoul13/graphite-rs-stack/actions/runs/50169059541): verify 5/5, conformance 16/16,
metric smoke 35/35), including Compose, Grafana, and the full container path.

## Containerized end-to-end CI verification (2026-12-17)

GitHub Actions `.github/workflows/conformance.yml` `rust-compose` job, green main
run [50169059541](https://github.com/zerosoul13/graphite-rs-stack/actions/runs/50169059541):

| Step | Result |
| --- | --- |
| `make up COMPOSE="docker compose"` | Built all Compose images; all eight services reached healthy; 80 golden rows seeded |
| `./scripts/verify.sh` | `5/5` checks passed: ClickHouse `80/80` rows, Rust Graphite API `12/12`, graphite-web `12/12`, Prometheus `7/7` targets up, Grafana `12` graphite-golden + `23` stack-health panels returned series |
| `python3 -m conformance run --target targets/graphite-rs-stack.json --no-lifecycle` | `16 passed, 0 failed, 0 errored, 0 skipped (16 total)`, exit `0` |
| `make metric-smoke` | `35/35` checks passed (presence + workload counter movement) |
| Teardown | `docker compose down -v --remove-orphans`; container logs captured before teardown |

The job uploads `reports/graphite-rs-stack.json`, `reports/metric-smoke.json`,
and `reports/ci/` (step logs, `container-logs.txt`, `compose-ps.txt`, and
`conformance-diffs.txt`) as the `graphite-rs-stack-e2e` artifact, including on
failure (inside the artifact the paths are `graphite-rs-stack.json`,
`metric-smoke.json`, and `ci/...`). Container execution exposed three items that local loopback evidence
could not: `docker/graphite-web.Dockerfile` now creates `/opt/graphite` before
unpacking the release; `deploy/carbon-relay/relay.ini` sets
`validate_order = false` so out-of-order and duplicate timestamps reach
`go-carbon-rs` for last-write-wins handling (the relay had been dropping them);
and `scripts/verify.py` primes Prometheus histogram counters with two workload
waves before querying Grafana panels so `rate()` windows cannot miss a single
seeded burst.

## Known gaps and deviations

1. **BRO-3 and BRO-4 ports are wired and verified in containerized CI.**
   `graphite-api-rs` preserves the `brownfield_graphite_api_*` names/labels on
   `9112`; the green `rust-compose` run cited below was measured at pinned
   commit `6d6d829` (the image pin was refreshed to `7935366` and then
   `ae8557b` on 2026-12-18; local evidence is limited to the `7935366` re-run
   covering ClickHouse `80/80` and Rust Graphite API `12/12`, while the
   required `rust-compose` job verifies the current `ae8557b` stack including
   the render and readiness regressions). `go-carbon-rs` runs from pinned
   commit `4c77347` and preserves the `brownfield_ingest_*` names/labels on
   `9100`. Both Compose images and the full container/Grafana path passed in
   the required `rust-compose` CI job at those 2026-12-17 pins ([green main
   run](https://github.com/zerosoul13/graphite-rs-stack/actions/runs/50169059541):
   verify `5/5`, conformance `16/16`, metric smoke `35/35`).
2. **The local sandbox still has no Docker/Podman runtime; container execution
   is verified in CI.** Compose DNS/service names, image builds
   (`docker/carbon-relay.Dockerfile`, `docker/go-carbon-rs.Dockerfile`,
   `docker/graphite-api.Dockerfile`, the graphite-web 1.2.1-pre2 image, and the
   exporter image), ClickHouse init-script mounting, and the `:Z` bind mounts
   are exercised by the `rust-compose` job on GitHub Actions Ubuntu runners
   ([run](https://github.com/zerosoul13/graphite-rs-stack/actions/runs/50169059541)). Contributors without a container runtime can still use the
   native loopback evidence above; `make up`/`make verify` require a Docker or
   Podman host locally.
3. **Version alignment:** the containerized run exercises the pinned Compose
   versions (ClickHouse 26.3.78.119, Grafana 13.3.3, Prometheus v3.13.7,
   graphite-web 1.2.1-pre2, carbon-relay-rs `7911c98`, go-carbon-rs `4c77347`,
   graphite-api-rs `6d6d829` — the 2026-12-17 pins) and passes the metric
   contract; the local native proof used graphite-web 1.2.0-dev from local
   source. The graphite-api-rs image pin was refreshed to `7935366` and then
   `ae8557b` on 2026-12-18; the carbon-relay-rs pin was refreshed to `4330fa6`
   (includes BRO-48 `f56f220` config parity and BRO-61 `/readyz`);
   containerized verification at the current pins runs in the required
   `rust-compose` job.
4. **graphite-web instrumentation is proxy-only** (direct access to the
   internal service bypasses the exporter) and **ClickHouse built-ins are
   process-wide** (no per-table breakdown).
5. **No drop-in claim / Lean 4:** this monitoring work is an additive
   observability contract, not a drop-in behavior or metric-name parity claim
   for upstream go-carbon or graphite-api. No Lean 4 proof is claimed here.

## BRO-4 graphite-api-rs local verification (2026-12-17)

Native loopback processes were used because Podman/Docker are unavailable in
this environment:

- ClickHouse `27.1.1.490` on `127.0.0.1:18123`, table `graphite.metrics` from
  `deploy/clickhouse/init/001-schema.sql`.
- Stack interim `brownfield-ingest` with `RETENTION_SECONDS=86400`,
  `FUTURE_SKEW_SECONDS=300` on Carbon `127.0.0.1:12003` / HTTP `127.0.0.1:19100`.
- `graphite-api-rs` commit `6d6d829` on `127.0.0.1:18080` (Graphite API) and
  `127.0.0.1:19112` (Prometheus); legacy profile instance on
  `127.0.0.1:18081` / `19113` with `GRAPHITE_API_PROFILE=graphite-api`. All
  2026-12-17 local results in this section were measured at `6d6d829`; the
  2026-12-18 `7935366` re-run covered only ClickHouse `80/80` and Rust Graphite
  API `12/12`, and graphite-web was not re-run at that pin.

Commands and results:

| Command | Result |
| --- | --- |
| `python3 -m conformance run --target /tmp/bro4-local/target.json --no-lifecycle` (profile `graphite-web`, capabilities `ingest.plaintext`, `render`, `tags`, `storage`) | `13 passed, 0 failed, 0 errored, 3 skipped (16 total)`, exit `0` — report at `reports/local/bro4-local-conformance.json` |
| Same suite with legacy target (`profile: graphite-api`, capabilities `ingest.plaintext`, `render`) | `11 passed, 0 failed, 0 errored, 5 skipped (16 total)`, exit `0` — report at `reports/local/bro4-local-legacy-conformance.json` |
| `python3 scripts/verify_live.py` (from `graphite-api-rs`) | 16 `PASS` lines, `Live verification passed.` including dedicated Prometheus listener and Graphite `/metrics` discovery |
| `scripts/seed.py` + `verify.check_clickhouse` / `verify.check_rust_api` / `verify.check_graphite_web` (with host URL overrides) | `80/80` stored golden rows; `12/12` golden function targets match and all 4 golden metrics indexed/discoverable using the contract `(from, until]` render window; `12/12` golden function targets match end to end through local graphite-web 1.2.1-pre2 |
| `promtool check metrics` on `graphite-api-rs` `/metrics` | exit `0` (valid Prometheus text exposition) |

A local graphite-web 1.2.1-pre2 process (`/tmp/native/gw-src`, `gw-venv`, port
18000) used the Rust API as its remote finder/fetcher. Its `RemoteReader`
expects grid-aligned raw series with leading nulls and evaluates functions
locally, so at the time `graphite-api-rs` padded leading nulls only for
requests carrying `local=1`/`noCache=1` and direct API/conformance requests
kept the older first-in-window-sample start. BRO-49/contract v0.3.0 aligned
every render response to the full grid, so the padding shim was removed (see
`graphite-api-rs` README). Evidence is in
`reports/local/bro4-local-graphite-web.json`; that file was refreshed on
2026-12-18 for pin `7935366` (ClickHouse and Rust Graphite API only, with
graphite-web marked unverified; the pin later advanced to `ae8557b` without
another native re-run), while the `12/12` graphite-web result above was
measured on 2026-12-17 at `6d6d829`.

Remaining non-BRO-4 skips and caveats at the time of the local BRO-4 run:
`pickle-ingest`, `config-valid`/`config-invalid` (go-carbon config check), and
full Compose + Grafana container execution. The containerized CI stack now
passes all 16 signals and the Grafana checks ([green main run](https://github.com/zerosoul13/graphite-rs-stack/actions/runs/50169059541)).

## BRO-3 go-carbon-rs local verification (2026-12-17)

Native loopback processes were used because Podman/Docker are unavailable in
this environment. The combined stack ran `go-carbon-rs` at `4c77347`
(`deploy/go-carbon/go-carbon.conf` schema `60s:24h`, ClickHouse `graphite.metrics`,
plaintext TCP/UDP and pickle listeners, Prometheus `9100`), `graphite-api-rs` at
`6d6d829` (`8080`/`9112`, default `graphite-web` profile; the pin of
`reports/local/go-carbon-rs.json`, generated `2026-12-18T17:50:07Z` and not
re-run at `7935366`), ClickHouse
`27.1.1.490`, and the conformance suite from this repository.

| Command | Result |
| --- | --- |
| `cargo fmt --all -- --check` and `cargo clippy --workspace --all-targets -- -D warnings` (`go-carbon-rs`) | Passed |
| `cargo test --workspace --locked` (`go-carbon-rs`) | Passed: 39 lib + 2 CLI tests |
| `target/debug/go-carbon-parity ... --report reports/parity-report.json` | 9/9 in-contract pass, 4 documented deliberate differences, 0 unexpected |
| `python3 scripts/metric_smoke.py --url http://127.0.0.1:9100/metrics --send 127.0.0.1:2003` (`go-carbon-rs`) | Passed: 7/7 checks |
| `python3 -m conformance run --target <local combined target> --no-lifecycle --report reports/local/go-carbon-rs.json` (this repo, profile `graphite-web`, all six capabilities) | `16 passed, 0 failed, 0 errored, 0 skipped (16 total)`, exit `0` |
| `lake build` in `proofs/lean` | Build completed successfully (9 jobs) |
| `cargo test --workspace --offline` (this repo; historical crates, pre-retirement) | Historical run passed; `crates/ingest` and `crates/graphite-api` are now retired, excluded from the Cargo workspace, and not validation gates |
| `python3 -m unittest discover -s tests -v` (this repo) | Passed: 39 tests |
| `python3 -m conformance list --target targets/graphite-rs-stack.json` | All 16 starter signals applicable |

Lean 4 model proofs are checked; implementation-refinement proofs are not
proven, so drop-in status remains **partial/unproven**. Container Compose build
and run (`docker/go-carbon-rs.Dockerfile`, `docker/graphite-api.Dockerfile`,
`compose.yaml`) are verified in CI ([green main run](https://github.com/zerosoul13/graphite-rs-stack/actions/runs/50169059541)).
