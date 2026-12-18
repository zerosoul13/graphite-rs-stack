# Cutover kit: audit, drain, shadow and roll back

This kit is for an operator with a working `go-carbon` + `graphite-api` +
`carbon-relay-ng` deployment who wants to know **in minutes** what can move to
the Rust ports and ClickHouse, what cannot, and how to switch safely.

It covers the three components in this repository:

| Component | Existing config | Rust replacement |
| --- | --- | --- |
| Relay | `carbon-relay-ng.ini` (TOML) | `carbon-relay-rs` (`crates/relay`, ADR 0001/0002/0004/0005) |
| Ingest | `go-carbon.conf`, `storage-schemas.conf`, `storage-aggregation.conf` (TOML/INI) | `go-carbon-rs` (pinned commit `4c77347`) writing to ClickHouse |
| Query API | `/etc/graphite-api.yaml` or Python config (YAML/Python) | `graphite-api-rs` (pinned commit `ae8557b`), configured by environment variables |

> **Evidence scope for pin `7935366` (2026-12-18):** local re-run evidence in
> `reports/local/bro4-local-graphite-web.json` (`generated_at`
> `2026-12-18T19:17:00Z`) covers ClickHouse `80/80` golden rows and Rust
> Graphite API `12/12` golden targets only. graphite-web end-to-end,
> Prometheus/Grafana, and `metric_smoke.py` were not re-run at `7935366` and are
> unverified for that pin; the conformance report
> `reports/local/go-carbon-rs.json` (`16/16`) remains prior-run evidence measured
> at `6d6d829`.
>
> **Pin `ae8557b` (BRO-55 / DEF-002):** the stack pin advanced to `ae8557b`,
> which makes `/readyz` probe the configured ClickHouse table (readiness-only
> change). No native loopback golden or conformance run was repeated at
> `ae8557b`; containerized `rust-compose` CI verifies the stack end to end.

## Contents

| Document | Tool | What it answers |
| --- | --- | --- |
| [Config compatibility auditor](config-auditor.md) | `scripts/audit_config.py` | Which options are accepted, mapped, inert or rejected — with named errors — before you cut over? |
| [Go spool drain and replay](spool-drain-and-replay.md) | `scripts/go_spool.py` | How do I drain or replay a `carbon-relay-ng` disk spool so `carbon-relay-rs` can start (ADR 0002)? |
| [Shadow traffic and rollback](shadow-and-rollback.md) | — | How do I dual-run, compare and roll back without losing data? |
| [ClickHouse retention and backfill](clickhouse-retention-backfill.md) | — | How do `storage-schemas.conf` retentions, TTLs, rollups and backfill map to ClickHouse? |

Run the commands from the root of this repository.

## Quick start

```sh
# 1. Audit the starter configs in this repository (exit 0 = no rejected options).
python3 scripts/audit_config.py \
  deploy/carbon-relay/relay.ini \
  deploy/go-carbon/go-carbon.conf \
  signals/config-valid/go-carbon.conf

# 2. Audit your own configs (dialect is auto-detected; use --kind to force it).
python3 scripts/audit_config.py --kind relay /etc/carbon-relay-ng.ini
python3 scripts/audit_config.py --kind go-carbon /etc/go-carbon/go-carbon.conf
python3 scripts/audit_config.py --kind graphite-api /etc/graphite-api.yaml
python3 scripts/audit_config.py --json /etc/carbon-relay-ng.ini > audit.json

# 3. Inspect a carbon-relay-ng spool directory before starting the Rust relay.
python3 scripts/go_spool.py inspect /var/spool/carbon-relay-ng
```

`audit_config.py` exits `0` when every option is `accepted`, `mapped` or `inert`
and `1` when any option is `rejected` (including unknown options that the
target binary would otherwise ignore). `inert` and `mapped` options are shown in
the report and are known differences you must accept before switching.

## Cutover checklist

Use this as the gate before switching production traffic. Each item links to
the detail below or to the relevant component contract.

### 0. Inventory and audit

- [ ] List every config file in use: relay `.ini`, `go-carbon.conf`,
      `storage-schemas.conf`, `storage-aggregation.conf`, `graphite-api.yaml`
      (and any `GRAPHITE_API_CONFIG` / Python config), plus any environment
      overrides (`GO_CARBON_CLICKHOUSE_*`, `CLICKHOUSE_*`, `GRAPHITE_API_*`).
- [ ] Run `scripts/audit_config.py --json` on every config. Fix every
      `rejected` option or record an explicit exclusion decision. Keep the JSON
      report with the cutover record.
- [ ] Review every `inert` option: the Rust component starts, but the setting
      has no effect. Do not assume it is preserved.
- [ ] Review every `mapped` option: the setting is provided by a different
      mechanism (for example Go-carbon `[carbonserver]` → `graphite-api`,
      legacy `graphite-api` keys → environment variables). Apply the mapping.
- [ ] Run the component's own config check as a second gate:
      `go-carbon-rs -config ... -check-config` (the auditor is static and does
      not open `schemas-file` / `aggregation-file`) and start the Rust relay
      against a copy of the config before pointing traffic at it.
- [ ] Remove or rewrite configs that use out-of-scope features: aggregation,
      rewriters, blocklists, AMQP, Kafka/PubSub/CloudWatch routes
      (`carbon-relay-rs` fails closed with a named error), and graphite-api
      finders/functions/cache/statsd/CORS/custom plugins.

### 1. Storage, retention and backfill

- [ ] Map `storage-schemas.conf` retentions to the ClickHouse table TTL and
      `clickhouse.ttl`; confirm the effective retention window
      ([ClickHouse retention and backfill](clickhouse-retention-backfill.md)).
      The demo stack has a deliberate mismatch to resolve before production:
      `storage-schemas.conf` is `60s:24h` while
      `deploy/clickhouse/init/001-schema.sql` sets a 30-day TTL.
- [ ] Confirm the rollup story: `go-carbon-rs` applies
      `storage-aggregation.conf` and materializes go-whisper-compatible
      lower-archive rows in `<table>_rollups` (`DROP-STO-03`) for multi-archive
      schemas. Decide whether long-range queries read that table or compute at
      query time from raw rows; the values must match for complete intervals.
- [ ] Backfill or dual-write historical data and verify row counts, time
      ranges and a sample of rendered series against the old stack.
- [ ] Confirm `[clickhouse]` connection settings (`url`, `database`, `table`,
      user/password) and `auto-migrate`; credentials must be supplied by
      clickhouse.user/password, not embedded in the URL.

### 2. Drain the Go relay spool

- [ ] Let the Go relay drain every destination spool to depth `0` before
      stopping it, **or** replay the Go spool with `scripts/go_spool.py`
      ([Go spool drain and replay](spool-drain-and-replay.md)).
- [ ] Run `python3 scripts/go_spool.py inspect <spool_dir> --strict`; confirm
      `rust refuses start: no` for every queue, no depth mismatch, no orphan
      data files and no unindexed crash tail (or replay the tail explicitly).
- [ ] Archive or move the drained Go spool files out of the `spool_dir` you
      will give `carbon-relay-rs`. The Rust relay refuses to start when a
      `spool_*.diskqueue.meta.dat` still reports a non-zero depth (ADR 0002).
- [ ] Do not point `carbon-relay-rs` at a spool directory that another relay
      process is still writing.

### 3. Shadow / dual-run

- [ ] Start the Rust relay with a **separate** `spool_dir` and a copy of the
      relay config pointed at shadow destinations; keep the Go relay serving
      production.
- [ ] Mirror or replay a representative workload (plaintext, pickle, invalid
      lines, routing edge cases, an outage) through both and compare delivered
      bytes and counters ([Shadow traffic and rollback](shadow-and-rollback.md)).
- [ ] Check the known differences:

      | Known difference | Where it surfaces | Required decision |
      | --- | --- | --- |
      | Go relay spool format is not readable by Rust (`nsqd.DiskQueue` vs segment files) | `audit_config.py` documents spool options; `go_spool.py inspect`; startup refusal | Drain/replay before cutover; never start Rust on a non-empty Go spool |
      | Out-of-scope features refuse startup | `audit_config.py` `rejected` rows (blocklist, aggregation, rewriter, AMQP, Kafka/PubSub/CloudWatch) | Remove/replace or stay on Go |
      | `admin_addr`, `http_addr` missing; telnet admin/HTTP UI unavailable | `audit_config.py` `inert` rows | Move monitoring to Graphite counters or native Prometheus `/metrics` (`prometheus_addr`) |
      | `log_level`, `pid_file`, `max_procs`, `bad_metrics_max_age` parsed but inert | `audit_config.py` `inert` rows (open gaps) | Supervisor handles PID/logging; bad metrics are not stored |
      | Internal timers, histograms, meters and most gauges not reported to Graphite | README compatibility matrix; instrumentation witness test | Keep Go if dashboards depend on them, or consume native Prometheus metrics |
      | Spool intake 10-slot (Go) vs 10,000-point (Rust); replay is at-least-once | ADR 0005; outage shadow test | Expect fewer drops and possible duplicates |
      | `kill -9` loses in-flight Points not yet on disk; thread-per-connection; upstream bug fixes | ADR 0004/0005; README callouts | Size OS threads/limits; accept duplicate risk |
      | GrafanaNet `spool=true` accepted and ignored | `audit_config.py` `inert` row; README matrix | Same as upstream; do not rely on spooling |
      | CLI profiling flags / pprof absent | README matrix | Use OS profiling/Prometheus |
      | `graphite-api` legacy YAML/Python config is rejected; fixed starter function set; UTC; request caps | `audit_config.py` (`mapped` env vars, `rejected` unsupported keys) | Translate to environment variables; verify every dashboard function |
      | `go-carbon-rs` is an ingestion slice: ClickHouse replaces Whisper; no `[carbonserver]`/tagdb sync/dump/restore/carbonlink/gRPC/compressed TCP/config reload; multi-archive rollups are materialized in `<table>_rollups` instead of Whisper files. `[carbonlink] enabled = true` fails startup (`carbonlink.enabled`); dashboards read recent points through `graphite-api-rs` directly from ClickHouse, bounded by `[clickhouse] flush-interval` (default 1s) | `audit_config.py` (`mapped`/`inert`/`rejected` rows); go-carbon-rs README and ADR 0001 | Keep `graphite-api` for queries; adjust retention/backfill; accept slice limits |
      | ClickHouse retention/TTL vs `storage-schemas.conf`; rollups materialized in `metrics_rollups` per `storage-aggregation.conf` | `deploy/clickhouse/init/001-schema.sql`; [retention and backfill](clickhouse-retention-backfill.md) | Align TTL/retention and backfill; read rollups or query-time aggregates consistently |
- [ ] Record shadow evidence: delivery diff, counter comparison, outage test,
      startup logs with no named errors, and the audit JSON.

### 4. Switch

- [ ] Freeze config changes; re-run the auditor and `-check-config` on the
      exact files to be deployed.
- [ ] Switch ingress (port/DNS/load balancer) from the Go relay to
      `carbon-relay-rs`; keep the old relay binary, config and spool archive
      untouched for rollback.
- [ ] Watch accepted/rejected/dropped/delivered counters, destination queue
      and spool depth, ClickHouse insert lag/errors, Graphite API latency and
      query errors for the agreed soak window.

### 5. Rollback

- [ ] Stop new traffic to the Rust relay and switch ingress back to the Go
      relay (see [Shadow traffic and rollback](shadow-and-rollback.md) for the
      exact order).
- [ ] Let the Rust relay drain before stopping it: check
      `carbon_relay_spool_live_depth`, destination queue depth and
      `carbon_relay_points_dropped_total` until drained, or preserve its
      `spool_dir` if you must stop early. **Do not hand a Rust spool directory
      to the Go relay**; the Go relay cannot read the Rust segment format.
- [ ] Start the Go relay with its original config and original (Go-format)
      spool directory. Confirm the Go relay's spool/queue counters move and
      deliveries resume.
- [ ] If ClickHouse was the primary query store, restore the old
      Whisper/graphite-web path before rolling back reads; dual-write until
      both paths are verified if rapid rollback is required.

## Limits of this kit

- The auditor is a **static** check of the documented Rust config contract.
  It does not execute the binary, open referenced schema/aggregation files,
  compile regexes, or test network reachability. Pair it with
  `go-carbon-rs -check-config` and a startup smoke test.
- `go_spool.py` implements the `nsqd.DiskQueue` format from
  `carbon-relay-ng` v1.5.22 (`e1c18be`, `nsqd/diskqueue.go`) and is tested
  against synthetic spools (multi-file, crash tail, torn records, archive).
  A live Go-relay spool round trip is not yet part of CI; label that path
  **tested against format fixtures, live verification pending**.
- The ClickHouse retention/backfill document is a runbook and plan; no
  automated Whisper-to-ClickHouse backfill tool is included in this repository
  yet.
- Nothing here is a Lean-proven drop-in claim. Component status stays as shown
  on each README (partial / tested, proof pending); see the
  [`carbon-relay-rs` contract](https://github.com/zerosoul13/carbon-relay-rs/blob/main/docs/contract/drop-in.md).
