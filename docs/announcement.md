# Draft release announcement — Graphite modernization showcase

> **Status: draft for review.** Do not publish until Sillyon and the user have
> reviewed it. Every claim links to a benchmark or evidence report.

---

## Subject

Graphite, rebuilt on Rust and ClickHouse — same metrics, 2.67× the throughput, 98% less memory

## Body

The Graphite stack you know — Whisper files, Go relays, Python query code — now has a
modern, drop-in path. **`carbon-relay-rs`**, **`go-carbon-rs`**, and **`graphite-api-rs`**
replace the Go/Python ingestion and query layers with Rust, backed by ClickHouse instead
of Whisper, with behaviour parity-tested against the pinned Go/Python oracle.

What that buys you, measured on the same CPU budget as the Go relay:

- **2.67× saturated throughput** — 819k vs 307k lines/s
- **32–61% lower CPU per line** — steady, saturated, and under outage
- **75–98% lower peak RSS** — 8–21 MB instead of 84–511 MB
- **Zero data loss through a backend outage** — the Go relay drops lines; the Rust relay
  delivers all 150,000
- **Native Prometheus metrics on every Rust service**, and raw ClickHouse rows you can
  query with plain SQL

It's parity-tested, not promised: the relay is parity-tested against `carbon-relay-ng` v1.5.22
byte-for-byte, and the combined ingestion + query path passes 16/16 conformance signals —
proof status published in the README.

**Try it in one command:**

```bash
git clone https://github.com/zerosoul13/graphite-rs-stack && cd graphite-rs-stack
make demo
```

Two minutes later, Grafana is open with live dashboards — golden Graphite functions and
a 23-panel stack-health view — over real seeded data.

The full story, with the benchmark and every claim linked: [What you get today](showcase.md).

**And what it is not yet:** this is a slice, not a wholesale rewrite. Aggregation,
rewriters, blocklists, AMQP/Kafka routes, the admin UI, and Whisper file migration are
not done, and the relay has not yet been run on production traffic. We're publishing the
honest map — what's parity-tested, what's partial, what's still a gap — because the goal is to
move real Graphite deployments over safely, not to impress with benchmarks.

- Relay compatibility matrix: <https://github.com/zerosoul13/carbon-relay-rs#compatibility-matrix>
- Conformance evidence: <https://github.com/zerosoul13/graphite-rs-stack/blob/main/reports/local/go-carbon-rs.json>
- Benchmark: <https://github.com/zerosoul13/carbon-relay-rs/blob/main/bench/results/latest.md>

---
*Derived from carbon-relay-ng and the Graphite project. Not affiliated with Grafana Labs.*
