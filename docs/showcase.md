# What you get today — Graphite modernization showcase

> **One command.** `make demo` builds the whole Rust + ClickHouse Graphite stack, seeds
> real metrics through it, proves every hop end to end, and leaves Grafana open on
> <http://localhost:3000> with four dashboards (including the Alloy+Prometheus system-health
> overview). The whole run takes about two minutes.

This is the honest "what you get today" story for the Graphite modernization: what is
parity-tested, what is measured, and — just as important — what is **not** done yet. Every
number below links to the benchmark or report that produced it.

---

## The north star

We are not rewriting Graphite for its own sake. The one metric that matters is:

> **The share of an existing Graphite deployment's surface that can move to the
> Rust + ClickHouse stack *unmodified*, with behaviour parity-tested against the
> pinned Go/Python oracle.**

Every capability is labelled **Tested (proof pending)** (parity-tested),
**Partial**, **Gap**, or **Out of scope**, and the proof status is published on each
component's README. This showcase is the story that metric tells today.

---

## Before → After

### Before — Whisper + Go

```
               Carbon plaintext / pickle
                          |
                          v
   +------------------------------+     +---------------------------+
   | carbon-relay-ng (Go)         |---->| go-carbon (Go)            |
   | route / shard / fan-out      |     | cache + write .wsp files  |
   +------------------------------+     | (Whisper on local disk)   |
                                        +------------+--------------+
                                                     | file reads
                                                     v
                          +---------------------------+   +-----------------+
                          | graphite-web + graphite-api|   | Grafana         |
                          | (Python)                   |-->| (Graphite DS)   |
                          +---------------------------+   +-----------------+
```

Storage is **Whisper** — one fixed-schema `.wsp` file per metric, with rolling
aggregation archives. Ingestion and querying run through **Go** (`carbon-relay-ng`,
`go-carbon`) and **Python** (`graphite-web`, `graphite-api`).

### After — ClickHouse + Rust

```
                       Carbon plaintext (TCP :2003)
                                    |
                                    v
   +------------------------------+     plaintext TCP        +---------------------------+
   | carbon-relay-rs (Rust)       |------------------------->| go-carbon-rs (Rust ingest) |
   | :2003  :9110/metrics         |                          | TCP/UDP :2003  pickle :2004|
   +------------------------------+                          | :9100/metrics             |
                                                             +-------------+-------------+
                                                                           | JSONEachRow
                                                                           v
                                                            +---------------------------+
                                                            | ClickHouse                |
                                                            | graphite.metrics          |
                                                            | HTTP :8123  :9363/metrics |
                                                            +-------------+-------------+
                                                                          | SQL reads
                                                                          v
                                                            +---------------------------+
                                                            | graphite-api-rs (Rust)    |
                                                            | /render /metrics/find     |
                                                            | :8080  :9112/metrics      |
                                                            +-------------+-------------+
                                                                          | msgpack
                                                                          v
                          +---------------------------+   +---------------------------+
                          | graphite-web (thin UI)    |-->| Grafana (Graphite DS)     |
                          | via exporter proxy :8000  |   | :3000                     |
                          +---------------------------+   +---------------------------+

        all seven targets --------- scrape ----------> Prometheus :9090  (stack-health dashboard)
```

Storage is **ClickHouse** — raw rows in a columnar table, plain SQL on top. Ingestion
and querying run through **Rust** (`carbon-relay-rs`, `go-carbon-rs`, `graphite-api-rs`).
`graphite-web` stays, but only as a thin front end over the Rust API. Every Rust service
exports **native Prometheus metrics**.

---

## Measured wins

The relay benchmark runs the Go oracle and the Rust relay **side by side on the same
two-CPU budget**, alternates run order, and checks delivery on every run. Numbers are
medians over three repeats on one workstation (Ryzen 7 5700G, 16 CPUs).

- Evidence: [`carbon-relay-rs/bench/results/latest.md`](https://github.com/zerosoul13/carbon-relay-rs/blob/main/bench/results/latest.md)
- Methodology: [`carbon-relay-rs/bench/README.md`](https://github.com/zerosoul13/carbon-relay-rs/blob/main/bench/README.md)
- Reproduce: `cargo build --locked --release -p carbon-relay && python3 bench/loadtest.py --runs 3`
- Review trail: [benchmark PR #37](https://github.com/zerosoul13/carbon-relay-rs/pull/37)

### Headline

| Claim | Measured | Source |
| --- | --- | --- |
| **2.67× saturated throughput** | 819,542 vs 307,152 lines/s (median) under the same CPU budget | [`throughput` scenario](https://github.com/zerosoul13/carbon-relay-rs/blob/main/bench/results/latest.md#throughput) |
| **32–61% lower CPU per line** | 54% lower steady, 61% lower saturated, 32% lower under outage | [steady](https://github.com/zerosoul13/carbon-relay-rs/blob/main/bench/results/latest.md#steady), [throughput](https://github.com/zerosoul13/carbon-relay-rs/blob/main/bench/results/latest.md#throughput), [outage](https://github.com/zerosoul13/carbon-relay-rs/blob/main/bench/results/latest.md#outage) |
| **75–98% lower peak RSS** | 95% lower steady, 98% lower saturated, 75% lower under outage | [same scenarios](https://github.com/zerosoul13/carbon-relay-rs/blob/main/bench/results/latest.md) |
| **No data lost through an outage** | Rust delivers all 150,000 lines (0 missing); Go drops 6 | [`outage` scenario](https://github.com/zerosoul13/carbon-relay-rs/blob/main/bench/results/latest.md#outage) |
| **~140× faster spool drain** | 0.02 s vs 2.83 s to drain after a backend returns | [`outage` scenario](https://github.com/zerosoul13/carbon-relay-rs/blob/main/bench/results/latest.md#outage) |

### Honesty note on the benchmark

These are **single-machine, three-repeat** numbers, not a multi-machine or cloud
benchmark, and the relay has **not yet** been run against real Grafana Cloud or
production traffic — shadow the Go relay before cutover. The throughput win is partly
the Rust relay's design (bounded channels, thread-per-connection) and partly that the
Go oracle pins `GOMAXPROCS` to the two-CPU budget the test hands it. That is the fair,
like-for-like comparison: the same CPU budget, the same load, the same config.

---

## What's parity-tested today

### 1. The relay is parity-tested against the Go oracle

[`carbon-relay-rs`](https://github.com/zerosoul13/carbon-relay-rs) replaces
`carbon-relay-ng` v1.5.22 for the ingestion and delivery path, with proof status
published in the README. Its
[compatibility matrix](https://github.com/zerosoul13/carbon-relay-rs#compatibility-matrix)
shows parity-tested coverage for plaintext and pickle inputs, `sendAllMatch` /
`sendFirstMatch` / consistent-hashing / `grafanaNet` routing, matchers, validation,
variable expansion, destination options, outage replay and `kill -9` recovery. Parity
is tested by running both binaries side by side and comparing the bytes delivered
(`crates/parity`).

### 2. The ingestion + query path passes 16/16 starter signals

Against the combined `go-carbon-rs` + `graphite-api-rs` + ClickHouse stack, the
conformance suite passes **16/16 starter signals** — plaintext and pickle ingest,
render, tags/`seriesByTag`, ClickHouse storage, and config checks. Evidence:
[`reports/local/go-carbon-rs.json`](../reports/local/go-carbon-rs.json).

The golden end-to-end check is equally concrete: **80/80 rows land in ClickHouse**,
and **12/12 Graphite function targets** return the expected series and values through
both the Rust API and `graphite-web` (`scripts/verify.py`).

### 3. Native Prometheus metrics on every Rust service

| Service | Port | Metric prefix |
| --- | --- | --- |
| `carbon-relay-rs` | `9110` | `carbon_relay_*` |
| `go-carbon-rs` (ingest) | `9100` | `brownfield_ingest_*` |
| `graphite-api-rs` | `9112` | `brownfield_graphite_api_*` |
| ClickHouse (built-in) | `9363` | `ClickHouseMetrics_*` |
| graphite-web exporter | `9113` | `graphite_web_*` |

The shared contract is [`docs/metrics-contract.md`](metrics-contract.md); live
verification results are in [`docs/coverage.md`](coverage.md). Prometheus scrapes all
seven direct contract targets plus Alloy and feeds the 23-panel **Stack Health** dashboard,
the Alloy+Prometheus 32-panel **System Health Overview**, and the ClickHouse incoming-data dashboard.

### 4. ClickHouse raw rows + plain SQL

Metrics are stored as raw rows — no Whisper fixed-size archives — in one table:

```sql
CREATE TABLE graphite.metrics (
  metric String,
  value Float64,
  timestamp DateTime('UTC'),
  received_at DateTime64(3, 'UTC') DEFAULT now64(3)
) ENGINE = ReplacingMergeTree(received_at)
PARTITION BY toYYYYMM(timestamp)
ORDER BY (metric, timestamp)
TTL toDateTime(timestamp) + INTERVAL 30 DAY DELETE;
```

Query the raw rows directly over HTTP:

```sh
curl -s 'http://localhost:8123/' --data-binary \
  "SELECT metric, value, timestamp FROM graphite.metrics WHERE metric = 'golden.gauge.cpu' ORDER BY timestamp DESC LIMIT 5"
```

#### ClickHouse Incoming Data dashboard — live SQL, honest wins

Open <http://localhost:3000/d/clickhouse-incoming/clickhouse-incoming-data>
(`uid: clickhouse-incoming`, provisioned and deployed into Grafana by the stack from
`deploy/grafana/dashboards/clickhouse-incoming.json`). Every panel and query target
resolves its datasource through the dashboard's `datasource` template variable
(label **ClickHouse datasource**, type `datasource`, plugin
`grafana-clickhouse-datasource`), which lists all provisioned ClickHouse datasources
and auto-selects the one available; the dashboard JSON contains no hardcoded
ClickHouse datasource uid or name. The stack provisions a read-only ClickHouse
datasource (`type: grafana-clickhouse-datasource`): the Grafana image pins plugin
`4.26.0` at build time in `deploy/grafana/Dockerfile`, and
`deploy/clickhouse/init/002-grafana-user.sh` creates the ClickHouse user `grafana`
with `SELECT` on `graphite.*`, `system.parts`, and `system.tables` only.

What the 20 panels show (19 live SQL queries plus a cover/caveat text panel; default
`now-6h`, refresh `10s`):

- **Win highlights (live):** compression ratio, on-disk bytes, and uncompressed bytes
  from `system.parts`; unique `(metric, timestamp)` points, raw rows, and distinct
  metrics in the selected window.
- **Freshness/lag:** `now() - max(received_at)` ingest lag, latest `received_at`,
  latest timestamp age, and latest metric timestamp.
- **Volume/cardinality:** rows received per second by `received_at`, unique points per
  minute by `timestamp`, active metrics, and new metrics (first seen in the selected
  window within a bounded 30-day lookback).
- **Tables and storage health:** top 15 metrics by points, 50 recent rows, a
  case-insensitive metric lookup/search driven by the `metric_filter` text box, live
  storage/parts metadata from `system.parts`, and table definition/30-day TTL from
  `system.tables`.

**What each win proves — and does not.** These panels are a *showcase capability*, not a
new drop-in contract claim. They demonstrate that raw incoming rows, per-window totals,
freshness, cardinality, and storage metadata are directly queryable from one columnar
SQL table instead of a Whisper file-per-metric tree, and that the 30-day TTL is
declarative and visible from metadata. Every number is computed by live SQL over the
read-only datasource — nothing is hard-coded. The dashboard states its own caveats:

- The demo stack is **single-node with a tiny seeded dataset** (80 golden points);
  compression ratios on tiny parts can be **below 1×** and are live observations, not a
  benchmark. The host-specific Rust+ClickHouse vs Whisper measurements are in the
  "Measured wins" section above, with their own methodology and honesty note.
- `ReplacingMergeTree(received_at)` does **not** guarantee exact read-time
  deduplication: duplicate `(metric, timestamp)` rows may exist until background merges
  collapse them. `count()` counts stored rows; `uniqExact(metric, timestamp)` counts
  unique points; wide scans here avoid `FINAL`.
- "New metrics" is bounded to the retained 30-day window, not all history.

**Verification:** `make verify` checks the ClickHouse datasource health, asserts the
dashboard's `datasource` variable wiring with zero hardcoded datasource refs, resolves
the variable against Grafana's ClickHouse datasource list, and executes every
`clickhouse-incoming` panel through Grafana `/api/ds/query`. `make
clickhouse-dashboard-smoke` runs `scripts/clickhouse_dashboard_smoke.py`, which validates
the variable/provisioning/plugin/init wiring, discovers ClickHouse datasources via
Grafana `/api/datasources` and resolves `${datasource}` to them, executes all 19 SQL
panels on seeded data, proves the `grafana` user cannot `CREATE TABLE`, then reruns
every query against a temporary empty table to prove the empty state returns HTTP 200
without errors. Unit tests cover renamed and multiple ClickHouse datasources to prove
resolution never depends on the literal `clickhouse` uid. Unit tests are in
`tests/test_clickhouse_dashboard.py`; both CI stack jobs run the smoke target against the
live provisioned stack.

### 5. A cutover kit for moving a real deployment over

When you're ready to move an existing Graphite deployment, the
[cutover kit](cutover/README.md) walks the switch end to end:

- **Config audit** — [`scripts/audit_config.py`](../scripts/audit_config.py) classifies
  every option in your Go configs as accepted, mapped, inert or rejected, with named
  errors ([guide](cutover/config-auditor.md)).
- **Go spool drain** — [`scripts/go_spool.py`](../scripts/go_spool.py) inspects, drains
  and replays a `carbon-relay-ng` disk spool, since the Rust spool format is
  deliberately different ([guide](cutover/spool-drain-and-replay.md)).
- **Shadow and rollback** — dual-run the Rust path beside the Go path, compare, and
  roll back without losing data ([runbook](cutover/shadow-and-rollback.md)).
- **Retention and backfill** — map `storage-schemas.conf` retentions, TTLs and rollups
  to ClickHouse ([guide](cutover/clickhouse-retention-backfill.md)).

---

## One-command demo

From a clean checkout of this repository:

```bash
make demo
```

That is `make up && make verify`:

1. `make up` auto-detects the Compose command (preferring `podman compose`, falling
   back to `docker compose`, `podman-compose`, or `docker-compose`) and runs
   `-f compose.yaml up -d --build` — builds and starts all eight services
   (ClickHouse, ingest, relay, Graphite API, graphite-web, exporter, Prometheus, Grafana).
2. `scripts/ready.py` — waits for every health endpoint.
3. `scripts/seed.py` — sends 80 Carbon lines through the relay into ClickHouse.
4. `scripts/verify.py` — passes only when all six checks pass: ClickHouse rows, Rust
   API functions, graphite-web end to end, Prometheus targets/metrics, Grafana
   dashboards/datasources (including the ClickHouse incoming-data dashboard), and live
   ingestion.

**Prerequisites:** Podman with a `podman compose` provider (or `make demo COMPOSE="docker compose"`),
`python3`, network access for the first build, and ~4 GB RAM / ~5 GB disk. See the
[README](../README.md) for the full list.

**CI coverage:** every pull request and push to `main` runs the literal `make demo`
target from a clean checkout in the `rust-compose` job of
`.github/workflows/conformance.yml`; it asserts the selected Compose line, all six
`PASS` sections, and `Verification passed.`, then tears down with `make down`.

The Podman-default stack is **not** run in CI. GitHub-hosted `ubuntu-24.04` runners
ship Podman 4.9.3, and `podman compose version` succeeds there only because Podman
delegates to the Docker Compose plugin; with no rootless Podman service socket running,
an actual `podman compose` call fails (`Cannot connect to the Docker daemon at
unix:///run/user/1001/podman/podman.sock`). CI therefore passes
`COMPOSE="docker compose"` as the explicit Docker Compose proxy for the quickstart,
and records the runner's provider versions in `reports/ci/compose-providers.txt`.
The Podman path stays manual, while the provider auto-detection order (prefer
`podman compose` when it works, then fall back) is covered by
[`tests/test_compose_selection.py`](../tests/test_compose_selection.py) in the unit
job.

### The two-minute walkthrough

1. **`make demo`** — watch it build, start, seed, and print `Verification passed.`
   (one `PASS` line per section).
2. **Open Grafana** at <http://localhost:3000> (`admin` / `admin`).
   - *Graphite Golden Signals* — the 12 starter functions rendered over the seeded `golden.*` fixture data only (not live traffic; see *ClickHouse Incoming Data* for live rows).
   - *Brownfield Stack Health* — 23 panels of live Prometheus metrics from every component.
   - *Brownfield System Health Overview* (`uid: system-health`) — 32 panels of
     Alloy + Prometheus system health: component up/down scrape health, host CPU/
     memory/disk/network/filesystem/load, per-process and per-container CPU/RSS,
     core pipeline signals, and Alloy self-scrape/remote-write targets.
   - *ClickHouse Incoming Data* — 20 panels (19 live SQL + cover/caveats text) over `graphite.metrics`:
     incoming volume, freshness/lag, active/new metrics, top/recent rows, metric lookup,
     and live storage/compression/TTL metadata, with honest wins and caveats.
3. **See the Rust path answer a query**:
   <http://localhost:8080/render?target=sumSeries(golden.gauge.*)&from=-30min&format=json>
4. **See raw rows in ClickHouse** (command above).
5. **See the relay's own metrics** at <http://localhost:9110/metrics>.
6. **`make down`** — stop and remove containers (volumes are kept unless you say
   `make down-volumes`).

---

## Not yet

The point of the north star is an honest map, so here is what is **not** done:

- **Relay** (`carbon-relay-rs`): no admin/HTTP interfaces; only counters are reported to
  Graphite (timers/histograms/meters are pending); aggregation, rewriters, blocklists,
  AMQP and Kafka/Pub/Sub/CloudWatch routes are refused at startup; the on-disk spool
  format is deliberately different, so the Go spool must drain before cutover (the
  [cutover kit](cutover/README.md) ships that drain). **Not yet run on production
  traffic.** See the
  [compatibility matrix and callouts](https://github.com/zerosoul13/carbon-relay-rs#compatibility-matrix).
- **Ingest** (`go-carbon-rs`): a slice, not a full replacement — it writes ClickHouse
  instead of Whisper, does not serve `[carbonserver]`, does not apply Whisper rollups or
  aggregation, and lacks carbonlink/gRPC/protobuf/msgpack inputs and Whisper migration.
  The implementation-refinement proof is still open, so the port stays labelled
  partial/unproven. See its README matrix.
- **Query** (`graphite-api-rs`): the approved starter function/tag set, not the full
  Graphite function catalog; requests are capped by `MAX_RANGE_SECONDS` and 100,000 data
  points; legacy graphite-api YAML/Python config is rejected; graph image rendering is
  not part of the verified path.
- **Demo** (`graphite-rs-stack`): local single-node only, with default credentials and
  loopback bindings — a showcase, not a production deployment.

Each of these is tracked as an issue with an explicit proof status published in its
README, so the "not yet" list shrinks as issues close.

---

## Where the proof lives

| Component | Repo | Proof |
| --- | --- | --- |
| Relay | [zerosoul13/carbon-relay-rs](https://github.com/zerosoul13/carbon-relay-rs) | parity tests, `bench/results/latest.md` |
| Ingest | [zerosoul13/go-carbon-rs](https://github.com/zerosoul13/go-carbon-rs) | oracle parity report, conformance signals |
| Query API | [zerosoul13/graphite-api-rs](https://github.com/zerosoul13/graphite-api-rs) | golden-function reports, conformance signals |
| Stack | [zerosoul13/graphite-rs-stack](https://github.com/zerosoul13/graphite-rs-stack) | `reports/local/*.json`, `scripts/verify.py` |

See also: the shareable [release announcement](announcement.md) draft.
