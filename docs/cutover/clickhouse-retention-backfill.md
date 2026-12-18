# ClickHouse retention, rollups and backfill plan

This document maps an existing go-carbon Whisper installation onto the
ClickHouse schema used by `go-carbon-rs` and the `graphite-rs-stack` demo. It
is a **plan/runbook**; there is no automated Whisper-to-ClickHouse backfill
tool in this repository yet.

## 1. How `go-carbon-rs` uses `storage-schemas.conf`

`go-carbon-rs` reads `whisper.schemas-file` and validates
`whisper.aggregation-file` at startup (`-check-config` also opens them; the
config auditor does not). For each incoming metric it:

1. matches the metric name against the first matching `[section]` pattern
   (priority desc, then file order, matching `go-carbon-rs` / go-carbon);
2. picks the first retention archive whose `step * points` covers the point's
   age, and drops points outside every archive (too old) or outside the
   timestamp range;
3. aligns the timestamp to that archive's step (for example `60s`);
4. writes the raw aligned row `(metric, value, timestamp)` to ClickHouse.

It does **not** write Whisper files. For multi-archive schemas it parses
`storage-aggregation.conf` (`xFilesFactor`, `aggregationMethod` rules in file
order) and materializes go-whisper-compatible lower-archive values in
`<table>_rollups` keyed by `(metric, step, timestamp)` with
`ReplacingMergeTree(received_at)` and `FINAL` (`DROP-STO-03`); an empty
aggregation file uses the go-carbon default `average`/`0.5`. Query-time
aggregation over raw rows must agree with the materialized values for complete
intervals. The starter `60s:24h` schema has one archive, so it produces no
rollup rows; downsampling for long-range queries can use the materialized
table or query-time functions such as `summarize`.

The starter stack's schemas are:

```ini
[default]
pattern = .*
retentions = 60s:24h
```

So the ingest accepts points within the last 24 hours (aligned to 60 s) and
drops older/future points.

## 2. Align ClickHouse retention with your schemas

Two controls set how long ClickHouse keeps rows:

- `go-carbon-rs` `[clickhouse].ttl` (duration string, default `0s`): when
  `auto-migrate = true` (the default), `go-carbon-rs` creates
  `graphite.metrics` and, if TTL is non-zero, applies
  `ALTER TABLE ... MODIFY TTL timestamp + toIntervalSecond(N)`.
- The stack's schema file `deploy/clickhouse/init/001-schema.sql` creates a
  `ReplacingMergeTree(received_at)` table with
  `TTL toDateTime(timestamp) + INTERVAL 30 DAY DELETE` and
  `PARTITION BY toYYYYMM(timestamp)`, `ORDER BY (metric, timestamp)`.

**Known difference to resolve before production:** the demo schema has a
**30-day TTL** while `deploy/go-carbon/storage-schemas.conf` declares **24h**
retention. Ingest still rejects points older than 24h, but rows already stored
remain queryable for up to 30 days unless you align the TTL. Choose one
retention model and apply it before cutover:

- **Match ClickHouse TTL to schema retention** (e.g. set TTL to 24h or
  `clickhouse.ttl = "24h"` / edit `001-schema.sql`), or
- **Keep longer ClickHouse retention deliberately** (for example historical
  queries/backfill) and document that it is longer than the old Whisper schema.

Multi-archive schemas (for example `60s:1d,5m:30d,1h:1y`) need a decision:
ClickHouse has one table TTL. Pick the longest retention for the TTL so history
is not deleted early, and accept that fine-grained rows are kept for that full
period (storage cost), or use a rollup table. Per-metric/per-pattern TTLs are
not implemented by `go-carbon-rs`'s single-table migration.

Also account for:

- **Timezone:** all `timestamp`/`received_at` columns are UTC; go-carbon-rs
  parses timestamps as UTC epochs. Retention comparisons are age-based.
- **Duplicates:** `ReplacingMergeTree(received_at)` with
  `ORDER BY (metric, timestamp)` resolves duplicates on merge; use `FINAL` (or
  `argMax`) in queries if you need deterministic last-write-wins before merges
  complete.
- **Tags:** tagged metrics are normalized by `go-carbon-rs` at ingest when
  `[tags].enabled = true`; tagdb sync/update is not performed. Verify that
  normalized names match what your queries expect.

## 3. Backfill plan

There are two data sources to migrate: historical Whisper files and any Go
relay spool backlog.

### 3.1 Go relay spool

Drain or replay the Go relay spool **through the Rust relay / ingest path**
before cutover ([Go spool drain and replay](spool-drain-and-replay.md)). Those
Points then land in ClickHouse through normal ingestion and retention rules.
Do not import them twice (once through replay and once through backfill).

### 3.2 Whisper files

1. **Freeze/stop old writers** or copy a consistent snapshot of the Whisper
   data directory (`whisper.data-dir`).
2. **Inventory** `.wsp` files and match each metric to its schema/retention.
   Skip empty files, online-migration artifacts, and archives outside the
   retention you are migrating.
3. **Export** each archive's points for the migration window. Use your
   existing Whisper tooling (`whisper-dump`/`whisper-fetch` or a short script
   using `whisper` Python bindings) to emit rows:
   `{"metric": "...", "value": 1.23, "timestamp": 1700000000}` in UTC.
   Only export rows that satisfy the new ClickHouse retention/TTL (or widen
   TTL during load, then tighten after TTL catches up).
4. **Load** into ClickHouse in bounded batches, for example:

   ```sh
   clickhouse-client --query \
     "INSERT INTO graphite.metrics (metric, value, timestamp) FORMAT JSONEachRow" \
     < whisper-rows.jsonl
   ```

   Or HTTP:

   ```sh
   curl -fsS 'http://clickhouse:8123/?query=INSERT%20INTO%20graphite.metrics%20(metric%2C%20value%2C%20timestamp)%20FORMAT%20JSONEachRow' \
     --data-binary @whisper-rows.jsonl
   ```

   `go-carbon-rs` batches RowBinary inserts with the same row shape; either
   path is equivalent for data loading. Batching avoids oversized inserts.
   `ReplacingMergeTree` makes re-loads idempotent per `(metric, timestamp)`
   (latest `received_at` wins as the representative row).
5. **Validate** before switching reads:

   - row counts and min/max timestamps per metric/day against the source
     archive window;
   - spot-check values for representative metrics at aligned 60 s timestamps;
   - render the same dashboard targets through the old Graphite API and
     `graphite-api-rs` and compare series names, timestamps and values;
   - confirm tags/seriesByTag queries if you use tagged metrics.

### 3.3 Cutover gap

If you cannot dual-write, schedule the old-writes stop, final backfill
delta, and new-ingest start close together. Record the gap start/end and
verify that no timestamps in the gap are missing from queries. Running
`go-carbon` and `go-carbon-rs` in parallel (dual-write from the relay or a
mirror) avoids the gap; see
[Shadow traffic and rollback](shadow-and-rollback.md).

## 4. Rollback considerations

- During dual-write, keep the old Whisper path live and current so query
  rollback does not require re-exporting from ClickHouse.
- If Whisper stopped before cutover, restarting go-carbon resumes writing
  Whisper; points stored only in ClickHouse during the cutover window are not
  automatically copied back. Backfill ClickHouse → Whisper only if that path
  has been rehearsed; otherwise restore the old stack from its last Whisper
  snapshot plus the Go spool archive.

## 5. Status and limits

- The retention mapping above is documented against
  `go-carbon-rs` commit `4c77347` (`schemas.rs`, `pipeline.rs`,
  `clickhouse.rs`) and the stack schema in
  `deploy/clickhouse/init/001-schema.sql`.
- No automated backfill tool or per-schema ClickHouse TTL is implemented in
  this repository yet; those are planned work. Rollup materialization is
  implemented by go-carbon-rs in `<table>_rollups` for multi-archive schemas
  (`DROP-STO-03`), but this stack's starter schema is single-archive. Treat
  this document as the manual plan to execute and validate before cutover.
