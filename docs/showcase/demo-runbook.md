# Loadtest Showcase — Demo Runbook

Short, replayable walkthrough for the BRO-26 side-by-side showcase. Target
runtime on a laptop/host with images cached: ~3 minutes for the seeded
workloads plus Grafana capture; first build takes longer.

## Prerequisites

- A Docker/Podman Compose runtime (`podman compose` or `docker compose`;
  override with `make showcase COMPOSE="docker compose"`).
- Python 3.9+ on the host (standard library only).
- Network access on first run for images/builds; ~4 GB RAM, ~5 GB disk.
- For dashboard captures only: Node + Playwright + Chromium (optional; the
  measurement run does not need Node).

## One-command run

```bash
make showcase
```

This will:

1. start the base stack plus `compose.showcase.yaml` (Whisper baseline
   `go-carbon` v0.19.1 + `graphite-web` 1.1.10 + exporter, Grafana Alloy, Loki),
   from clean storage (`compose down -v` first),
2. wait for both stacks, Prometheus (11 jobs), Grafana, Alloy, and Loki,
3. seed and cross-check the golden fixtures/functions into both stacks,
4. seed the 21,600-point showcase dataset and check 7-query parity,
5. run the same 100,000-line ingest workload (5,000 lines/s, 80% plaintext /
   20% pickle) and 720-request query workload (40 req/s, 7 Graphite functions)
   back-to-back against both stacks,
6. collect Prometheus/Alloy/process/host/ClickHouse samples and verify the
   dashboard panels and Loki logs,
7. write `reports/showcase/latest/raw-results.json`,
   `reports/showcase/latest/results.md`, and
   `docs/showcase/latest-results.md` (the stack stays up for Grafana).

Stop the stack with:

```bash
make showcase-down
```

## Open the dashboard

- Grafana: <http://localhost:3000> (`admin` / `admin` default)
- Folder **Brownfield** → **Loadtest Showcase — Rust + ClickHouse vs Whisper**
  (direct: `/d/loadtest-showcase/loadtest-showcase-rust-clickhouse-vs-whisper`)

For the live demo, set the time range to the measurement window shown in
`reports/showcase/latest/raw-results.json` (`metadata.workload.anchor` plus the
run timestamps in `ingest.*.started_at_epoch` / `ended_at_epoch`) or widen to
`Last 30 minutes`. The published capture is
[`captures/loadtest-showcase.png`](captures/loadtest-showcase.png).

Two-minute panel tour (left to right, top to bottom):

1. **Headline stats** — Prometheus targets up, Rust ingest accepted peak,
   Whisper plaintext TCP received peak, Rust query p95.
2. **Ingest throughput** — side-by-side Rust accepted/s vs Whisper plaintext
   received/s; Rust pipeline (relay received/sent, ingest accepted, ClickHouse
   rows written); ClickHouse inserts and ingest batch write latency
   (subject-only).
3. **Query latency p50/p95/p99** — Rust `graphite-api-rs` vs Whisper
   `graphite-web` 1.1.10 (shared client histogram buckets from the native API
   histogram / exporter proxy).
4. **Query throughput, function rates, errors** — 200-rate render requests,
   per-function rates, Graphite API → ClickHouse query path, zero error rates.
5. **CPU / RSS / disk I/O** — Alloy process exporter per stack group; container
   CPU/memory (Compose only); host disk I/O and CPU/memory from the Alloy unix
   exporter.
6. **Errors, queues, backlog, target health** — relay/ingest error counters,
   Rust queue/spool/ingest backlog, Alloy remote-write and Prometheus targets.
7. **Logs** — Grafana Alloy → Loki container logs (native file logs in the
   sandbox capture).

## Verify / inspect locally

```bash
# Raw run contents and per-query / per-function numbers:
python3 -m json.tool reports/showcase/latest/raw-results.json | less

# Human-readable headline tables and links:
less reports/showcase/latest/results.md

# Panel-by-panel evidence (26 panels; container panels skipped in native mode):
python3 -m json.tool reports/showcase/latest/dashboard-panels.json | less

# Ensure the promoted dashboard still matches the repo definition:
curl -s -u admin:admin \
  http://localhost:3000/api/dashboards/uid/loadtest-showcase | jq '.dashboard.title'
```

## Repeat a run / change load

```bash
# Re-run with the same seeded parameters (script resets prefixes and
# resets storage on a fresh Compose start):
make showcase SHOWCASE_ARGS="--seed 20261218"

# Lighter smoke parameters:
make showcase SHOWCASE_ARGS="--rate 1000 --duration 5 --warmup 2 --cardinality 30 --query-rate 10 --query-duration 5 --query-concurrency 4"
```

A fresh `make showcase` starts from clean volumes; pass `--reuse-stack` to
attach to an already-running stack (useful for the native loopback fallback
documented in [`README.md`](README.md)).

## Troubleshooting

- **Port conflicts:** the showcase exposes the base stack ports plus
  `12003/12004/12100` (baseline go-carbon), `18080` (baseline graphite-web),
  `18000/19113` (baseline exporter), `3100` (Loki), `12345` (Alloy). Stop
  conflicting local services or remap ports in `compose.showcase.yaml`.
- **Alloy container metrics/logs empty:** ensure the container socket exists
  and is readable by the Alloy container. Docker uses `/var/run/docker.sock`
  by default; for rootless Podman point `CONTAINER_SOCKET` at the Podman
  socket (e.g. `/run/user/$(id -u)/podman/podman.sock`) and verify
  `prometheus.exporter.cadvisor` / `discovery.docker` can reach it.
- **Dashboard panels blank:** wait ~10 s after `make showcase` finishes for the
  next Prometheus scrape + Grafana refresh, and set the dashboard time range
  to include the run window.
- **Golden cross-check fails:** confirm `baseline-graphite-web` is healthy
  (`/version` via the exporter proxy on `:18000`) and the mounted
  `whisper_verify.py` helper can read `/var/lib/graphite/whisper`; the script
  resets `golden.*` before seeding.
- **No container runtime locally:** use the native loopback workflow in
  [`README.md`](README.md) (`run_showcase.py --no-lifecycle` with endpoint
  overrides); the Compose path remains the supported demo path.
