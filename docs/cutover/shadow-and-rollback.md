# Shadow traffic and rollback

Goal: prove the Rust components behave like the Go/Python pair on **your**
config and traffic before switching, and keep a tested way back. Nothing here
changes the production path until the switch step.

## 1. Preconditions

- `scripts/audit_config.py` reports zero `rejected` options for the relay and
  go-carbon configs and you have reviewed every `inert`/`mapped` row.
- The Go spool was drained or replayed
  ([Go spool drain and replay](spool-drain-and-replay.md)); the Rust relay gets
  its **own** `spool_dir`, never a live Go spool directory.
- Retention/TTL and backfill are planned or already dual-written
  ([ClickHouse retention and backfill](clickhouse-retention-backfill.md)).
- You have a shadow copy of the config with:
  - non-conflicting listeners (for example `127.0.0.1:12003` plaintext,
    `127.0.0.1:12013` pickle, `prometheus_addr = "127.0.0.1:19110"`),
  - its own `spool_dir` (for example `/var/spool/carbon-relay-rs-shadow`),
  - `instrumentation.graphite_addr` pointed at a shadow/metrics sink if you
    compare Graphite counters,
  - the same routes, matchers, validation levels and destination options as
    production.

Keep the production Go relay running with its original config and ports for the
entire shadow window.

## 2. Run both paths

There are two complementary shadow modes; run both if time permits.

### A. Live mirror (dual-run)

Run both relays against identical inputs and compare what reaches the
downstream.

1. Start the Rust relay with the shadow config.
2. Mirror ingress traffic to both relays. Since `carbon-relay-rs` has no
   built-in mirror, use one of:
   - a TCP proxy/tap in front of the Go relay that duplicates each connection
     (or a stream proxy that forwards to both) to the Go port and the Rust
     shadow port;
   - an application-side mirror (send every line twice, once to each port)
     for a bounded canary period;
   - a captured production sample replayed identically to both ports.

   Mirror **both** plaintext (`listen_addr`) and pickle (`pickle_addr`) ports;
   keep UDP in mind: `carbon-relay-rs` accepts plaintext over TCP, not UDP
   through this binary's config path in the stack (the stack sends UDP
   directly to ingest). If your production relay receives UDP, account for it
   separately.
3. Point the shadow relay at the same destinations (preferred: a duplicate set
   of stand-in sinks) or at a destination you can diff. If you use the real
   sinks, expect duplicates while both relays deliver; use shadow sinks for
   byte comparison.
4. Run for at least a full business cycle, plus a deliberate backend outage.

### B. Replay comparison (deterministic)

1. Build a corpus from the frozen fixtures (`fixtures/golden`, `signals/`) plus
   a production capture: valid plaintext, pickle (use the contract fixture),
   malformed lines, invalid names, tags/M20 metrics, timestamps around the
   retention boundary, and routing edge cases (prefix/notPrefix/sub/notSub/
   regex/notRegex, consistent-hashing collisions).
2. Send the identical corpus to the Go relay and the Rust relay, each with
   logging stand-in sinks.
3. Diff the normalized delivered lines per destination.

## 3. What to compare

| Signal | Go relay | Rust relay |
| --- | --- | --- |
| Delivered bytes | Sink capture / downstream log | Sink capture / downstream log |
| Accepted / rejected / unroutable | Graphite counters | Graphite counters (same names) and `carbon_relay_points_accepted_total`, `carbon_relay_points_rejected_total`, `carbon_relay_points_unroutable_total` |
| Delivered / drops by reason | `dest=<key>.unit=Metric.action=drop.reason=...` | Same Graphite names; Prometheus `carbon_relay_points_dropped_total{destination,reason}` |
| Destination errors | `dest=<key>.unit=Err.type=write/flush` | Same Graphite names; Prometheus `carbon_relay_destination_errors_total{kind}` |
| Spool and queue depth | Go spool depth / destination buffer stats | Prometheus `carbon_relay_spool_live_depth`, `carbon_relay_destination_queue_depth`, `carbon_relay_destination_connected` |
| Startup/validation errors | Process exits with error | Process exits with named error; no silent ignore |
| Graphite instrumentation | Counters + timers/histograms/gauges | Counters + two memory gauges; **timers/histograms/gauges are not emitted** (known gap) |

External checks:

- ClickHouse rows for the shadow ingest port (`graphite.metrics`, `FINAL`) for
  the same corpus.
- `graphite-api-rs` renders for a representative set of production dashboards
  and functions (the Rust API implements the starter function/tag set, not the
  full Graphite catalog; verify every function your dashboards use).
- Startup with the exact production config copy: no `unsupported config` or
  `invalid ...` error.

## 4. Pass criteria

Pass the shadow window when all of these hold:

- **Zero unexpected rejections:** every `audit_config.py` rejection is either
  fixed or accepted as an out-of-scope difference, and both processes start.
- **Delivery:** every Point the Go relay delivered for the in-contract corpus
  was delivered by the Rust relay to the same destination (compare sets; allow
  extra copies only from at-least-once spool replay).
- **Accept/reject decisions:** counts for accepted, rejected and unroutable
  match on deterministic replay; under concurrent live mirror, validate drop
  reasons and the conservation rule (delivered + dropped == accepted) rather
  than exact sampling.
- **Outage:** stop a shadow destination, send a burst, restore it. Go may drop
  at its 10-slot intake; Rust buffers up to its 10,000-point intake and replays
  (ADR 0005). Confirm no Rust drops except explicit reasons and recovery
  delivers the buffered Points (duplicates allowed).
- **Counters:** Graphite counter names match; Rust counters are moving and
  reconcilable. Timers/histograms/gauges missing from Go Graphite reporting are
  accounted for by the known gap, not a surprise.
- **Query path:** ClickHouse + `graphite-api-rs` renders match the old
  Graphite API/graphite-web for every dashboard function in use; legacy
  `graphite-api.yaml` options have been translated to environment variables
  (the auditor lists them).
- **No spool format mixing:** Go and Rust spool directories are separate and
  no undrained Go metadata remains in the Rust directory.

Record the audit JSON, corpus, delivery diffs, counter snapshots and outage
results with the cutover decision.

## 5. Rollback procedure

Trigger rollback on: named startup error in production, unexpected drop reason,
missing Points, query/function regressions, ClickHouse insert failures beyond
the agreed threshold, or latency/error budgets breached.

1. **Stop sending new traffic to the Rust relay.** Switch ingress (load
   balancer, DNS, port forward, or `socat`/proxy target) back to the Go relay
   address. During shadow nothing is switched; during cutover this is the
   reverse of the switch step.
2. **Drain or preserve the Rust relay.**
   - Preferred: keep the Rust process running long enough to drain its
     destinations to the Go relay's downstream (or the destinations directly).
     Watch `carbon_relay_spool_live_depth`,
     `carbon_relay_destination_queue_depth` and
     `carbon_relay_points_dropped_total`; wait until live/queue depth reach
     zero and no drops are increasing.
   - Then send SIGTERM and wait for graceful shutdown (inputs drain,
     destinations flush). Confirm the process exited.
   - If you must stop immediately: preserve the Rust `spool_dir` and its
     segments; do **not** delete it. The Go relay cannot read it, and the Rust
     relay can replay it when restarted later.
3. **Start the Go relay** with its original config and original Go-format
   `spool_dir` (the one that was drained before cutover). Make sure its
   listeners bind the production ports and its spool is writable.
4. **Verify Go recovery:** accepted/rejected/delivered counters move, spool
   depth drains if it was offline, and a test line reaches the downstream.
5. **Storage/query rollback:**
   - If you cut over queries to ClickHouse only (not dual-write), switch
     Graphite API/graphite-web back to Whisper storage before rolling back
     ingestion, or keep the old stack running until dual-write is proven.
   - If ClickHouse was dual-written, the old Whisper path is still current;
     disabling `[clickhouse]`/the Rust ingest and starting `go-carbon` retains
     both copies. Do not backfill Whisper from ClickHouse as an emergency
     action unless that path was rehearsed.
6. **Keep evidence:** audit output, Rust spool directory, Go spool archive and
   logs from both processes for the post-incident review.

### Rollback rehearsal

Before the real switch, rehearse on the shadow pair:

- kill the Rust relay mid-outage, restart it, confirm existing spool recovery;
- switch a test client between the Go and Rust ports using the same procedure;
- start the Go relay with its original config/spool and confirm delivery
  resumes.

## Verification status

This runbook is procedure plus static/CI-tested tooling. The auditor and spool
tools are unit-tested in this repository; an automated live Go-vs-Rust shadow
harness and a containerized rollback rehearsal are **not yet in CI**. Follow
the rehearsal above and label the cutover evidence accordingly.
