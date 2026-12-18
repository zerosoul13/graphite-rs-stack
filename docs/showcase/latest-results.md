# BRO-26 Loadtest Showcase — Measured Results

Generated: `2026-12-18T00:21:15+00:00`

- Execution mode: `none`
- Stack commit: `c815569652d3e5f7d738a5ce71fe60503e45b86d`
- Run seed / anchor: `20261218` / `1797553200`
- Raw results: [`raw-results.json`](../../reports/showcase/latest/raw-results.json)
- Dashboard panel evidence: [`dashboard-panels.json`](../../reports/showcase/latest/dashboard-panels.json)

## Headline measurements

All values below are computed from this run's raw results. Same seed, same dataset, same query window; stacks run back-to-back on the same host.

| Metric | Rust + ClickHouse | Traditional Whisper | Source |
| --- | --- | --- | --- |
| Ingest offered rate (lines/s) | 4,999.89 | 5,000.00 | [raw-results.json](../../reports/showcase/latest/raw-results.json) |
| Ingest end-to-end measurement stored points/s | 4,827.99 | 4,860.34 | [raw-results.json](../../reports/showcase/latest/raw-results.json) |
| Ingest stored footprint | 100,000 / 100,000 | 100,000 / 100,000 | [raw-results.json](../../reports/showcase/latest/raw-results.json) |
| Ingest process CPU (µs/point) | 5.30 | 15.10 | Alloy process exporter ([raw-results.json](../../reports/showcase/latest/raw-results.json)) |
| Ingest process peak RSS (MB) | 103.86 | 93.01 | Alloy process exporter ([raw-results.json](../../reports/showcase/latest/raw-results.json)) |
| Query latency p50 / p95 / p99 (client, ms) | 14.43 / 19.90 / 24.09 | 58.32 / 122.30 / 151.98 | [raw-results.json](../../reports/showcase/latest/raw-results.json) |
| Query throughput (req/s) | 40.03 | 39.98 | [raw-results.json](../../reports/showcase/latest/raw-results.json) |
| Query error rate | 0.0000 | 0.0000 | [raw-results.json](../../reports/showcase/latest/raw-results.json) |
| Query process CPU (s) / peak RSS (MB) | 1.440 / 105.27 | 11.120 / 98.79 | Alloy process exporter ([raw-results.json](../../reports/showcase/latest/raw-results.json)) |
| Grafana Loadtest Showcase dashboard | [dashboard-panels.json](../../reports/showcase/latest/dashboard-panels.json) | [dashboard-panels.json](../../reports/showcase/latest/dashboard-panels.json) | provisioned `uid=loadtest-showcase` |

## Correctness cross-check

- Golden fixtures + 12 golden functions: **PASS**
  - Rust ClickHouse count: `80` / `80`; baseline Whisper count: `80` / `80`
- Showcase dataset (21,600 points) + 7 query targets: **PASS**
  - Rust ClickHouse count: `21600` / `21600`; baseline Whisper count: `21600` / `21600`

### Per-query parity

| Query | Target | Match | Points |
| --- | --- | --- | --- |
| `alias` | `alias(showcase.host01.cpu,'CPU')` | yes | 360 |
| `averageSeries` | `averageSeries(showcase.host*.cpu)` | yes | 360 |
| `maxSeries` | `maxSeries(showcase.host*.cpu)` | yes | 360 |
| `movingAverage` | `movingAverage(showcase.host01.cpu,10)` | yes | 360 |
| `scale` | `scale(showcase.host01.cpu,2)` | yes | 360 |
| `series` | `showcase.host01.cpu` | yes | 360 |
| `sumSeries` | `sumSeries(showcase.host*.cpu)` | yes | 360 |

## Observability

- Prometheus expected jobs up: **yes** (11 jobs)
- Alloy remote-write targets: `{'alloy-host': 1.0, 'alloy-processes': 1.0, 'alloy-containers': None, 'alloy-rust-stack': 1.0, 'alloy-whisper-stack': 1.0}`
- Grafana dashboard panels checked: 26; failed: 0
- Loki container log streams: `{'ok': True, 'labels': ['filename', 'job', 'service_name'], 'streams': 3, 'jobs': [{'job': 'alloy-file-logs', 'streams': 3, 'sample_stream_labels': {'detected_level': 'info', 'filename': '/paperclip/instances/default/workspaces/8d0b6e7b-a451-4015-a853-292945e7c461/graphite-rs-stack/.run/local/logs/loki.log', 'job': 'alloy-file-logs', 'service_name': 'alloy-file-logs'}}], 'errors': [], 'sample_stream_labels': {'detected_level': 'info', 'filename': '/paperclip/instances/default/workspaces/8d0b6e7b-a451-4015-a853-292945e7c461/graphite-rs-stack/.run/local/logs/loki.log', 'job': 'alloy-file-logs', 'service_name': 'alloy-file-logs'}}`
- Observability passed: **yes**

## Ingest detail

### rust

- Config: `{"cardinality_series": 100, "duration_seconds": 15.0, "measure_points": 75000, "pickle_ratio": 0.2, "rate_lines_per_second": 5000, "senders": 4, "total_unique_points": 100000, "warmup_points": 25000, "warmup_seconds": 5.0}`
- Send: `{"achieved_offered_rate": 4999.89, "error_samples": [], "measure_send_rate": 4999.94, "measure_send_span_seconds": 15.0002, "send_elapsed_seconds": 20.0004, "send_errors": 0, "sent_measure": 75000, "sent_pickle": 20000, "sent_plaintext": 80000, "sent_total": 100000, "sent_warmup": 25000}`
- Storage: `{"end_to_end_measure_rate": 4827.99, "expected_points": 100000, "prefix": "showcase.ingest.", "verification": {"expected": 100000, "observed": 100000, "ok": true, "seconds": 0.534}, "window_end": 1797553200, "window_start": 1797493200}`
- Process metrics: `{"cpu_seconds": {"carbon-relay-rs": 0.26, "go-carbon-rs": 0.24, "graphite-api-rs": 0.02, "graphite-web-rs": 0.01}, "cpu_seconds_total": 0.53, "peak_rss_mb": {"carbon-relay-rs": 14.359, "go-carbon-rs": 6.043, "graphite-api-rs": 9.797, "graphite-web-rs": 73.66}, "peak_rss_mb_total": 103.859}`

### baseline

- Config: `{"cardinality_series": 100, "duration_seconds": 15.0, "measure_points": 75000, "pickle_ratio": 0.2, "rate_lines_per_second": 5000, "senders": 4, "total_unique_points": 100000, "warmup_points": 25000, "warmup_seconds": 5.0}`
- Send: `{"achieved_offered_rate": 5000.0, "error_samples": [], "measure_send_rate": 5000.03, "measure_send_span_seconds": 14.9999, "send_elapsed_seconds": 20.0, "send_errors": 0, "sent_measure": 75000, "sent_pickle": 20000, "sent_plaintext": 80000, "sent_total": 100000, "sent_warmup": 25000}`
- Storage: `{"end_to_end_measure_rate": 4860.34, "expected_points": 100000, "prefix": "showcase.ingest.", "verification": {"expected": 100000, "observed": 100000, "ok": true, "seconds": 0.431}, "window_end": 1797553200, "window_start": 1797493200}`
- Process metrics: `{"cpu_seconds": {"baseline-go-carbon": 1.49, "baseline-graphite-web": 0.02}, "cpu_seconds_total": 1.51, "peak_rss_mb": {"baseline-go-carbon": 28.734, "baseline-graphite-web": 64.273}, "peak_rss_mb_total": 93.008}`

## Query detail

### rust

- Config: `{"concurrency": 8, "duration_seconds": 15.0, "query_rate_per_second": 40.0, "warmup_seconds": 3.0, "window": {"first": 1797531660, "from": 1797531600, "last": 1797553200, "points": 360, "step": 60, "until": 1797553200}}`
- Requests: `{"achieved_measure_rate": 40.03, "completed_measure": 600, "completed_total": 720, "completed_warmup": 120, "error_rate": 0.0, "error_samples": [], "errors_measure": 0, "measure_span_seconds": 14.9879, "ok_measure": 600, "requested_measure": 600, "requested_total": 720, "requested_warmup": 120, "wall_seconds": 18.2382}`
- Latency: `{"count": 600, "max_ms": 38.3789, "mean_ms": 15.1252, "min_ms": 10.7613, "p50_ms": 14.4258, "p95_ms": 19.9042, "p99_ms": 24.0938}`
- Per-query p50/p95/p99 ms:
  - `alias`: 12.73 / 15.55 / 17.66 (n=86, errors=0)
  - `averageSeries`: 17.56 / 22.23 / 24.48 (n=86, errors=0)
  - `maxSeries`: 17.50 / 23.32 / 26.38 (n=86, errors=0)
  - `movingAverage`: 12.75 / 15.95 / 20.91 (n=86, errors=0)
  - `scale`: 12.49 / 15.69 / 16.10 (n=85, errors=0)
  - `series`: 12.53 / 15.63 / 17.09 (n=85, errors=0)
  - `sumSeries`: 17.55 / 21.15 / 25.42 (n=86, errors=0)
- Process metrics: `{"cpu_seconds": {"carbon-relay-rs": 0.03, "go-carbon-rs": 0.16, "graphite-api-rs": 1.23, "graphite-web-rs": 0.02}, "cpu_seconds_total": 1.44, "peak_rss_mb": {"carbon-relay-rs": 15.398, "go-carbon-rs": 6.043, "graphite-api-rs": 10.172, "graphite-web-rs": 73.66}, "peak_rss_mb_total": 105.273}`

### baseline

- Config: `{"concurrency": 8, "duration_seconds": 15.0, "query_rate_per_second": 40.0, "warmup_seconds": 3.0, "window": {"first": 1797531660, "from": 1797531600, "last": 1797553200, "points": 360, "step": 60, "until": 1797553200}}`
- Requests: `{"achieved_measure_rate": 39.98, "completed_measure": 600, "completed_total": 720, "completed_warmup": 120, "error_rate": 0.0, "error_samples": [], "errors_measure": 0, "measure_span_seconds": 15.0058, "ok_measure": 600, "requested_measure": 600, "requested_total": 720, "requested_warmup": 120, "wall_seconds": 18.2561}`
- Latency: `{"count": 600, "max_ms": 186.9848, "mean_ms": 59.5138, "min_ms": 6.3067, "p50_ms": 58.3157, "p95_ms": 122.3044, "p99_ms": 151.9757}`
- Per-query p50/p95/p99 ms:
  - `alias`: 47.78 / 105.06 / 132.95 (n=86, errors=0)
  - `averageSeries`: 68.81 / 120.25 / 141.03 (n=86, errors=0)
  - `maxSeries`: 89.53 / 143.64 / 172.20 (n=86, errors=0)
  - `movingAverage`: 83.84 / 145.05 / 177.80 (n=86, errors=0)
  - `scale`: 28.68 / 86.03 / 115.76 (n=85, errors=0)
  - `series`: 13.32 / 66.43 / 96.53 (n=85, errors=0)
  - `sumSeries`: 46.76 / 95.58 / 125.34 (n=86, errors=0)
- Process metrics: `{"cpu_seconds": {"baseline-go-carbon": 0.09, "baseline-graphite-web": 11.03}, "cpu_seconds_total": 11.12, "peak_rss_mb": {"baseline-go-carbon": 28.52, "baseline-graphite-web": 70.273}, "peak_rss_mb_total": 98.793}`

## Environment and versions

- Environment: `{"cpu_count": 16, "cpu_model": "AMD Ryzen 7 5700G with Radeon Graphics", "docker_runtime_available": false, "hostname": "8a7c80c8c0db", "kernel": "6.18.58.1-microsoft-standard-WSL2", "machine": "x86_64", "memory_total_bytes": 31486492672, "platform": "Linux-6.18.58.1-microsoft-standard-WSL2-x86_64-with-glibc2.41", "python": "3.13.5"}`
- Versions: `{"images": {"alloy": "grafana/alloy:v1.23.0", "baseline-go-carbon": "brownfield/go-carbon-baseline:0.19.1", "baseline-graphite-web": "brownfield/graphite-web-baseline:1.1.10", "clickhouse": "clickhouse/clickhouse-server:26.3.78.119", "grafana": "grafana/grafana:13.3.3", "loki": "grafana/loki:3.7.11", "prometheus": "prom/prometheus:v3.13.7"}, "oracle_pins": {"carbon-relay-ng": {"commit": "e1c18bebf9f7c59ee2d092e34e6d8d3252fc4478", "version": "v1.5.22"}, "go-carbon": {"commit": "9a857e8fb988b2ca75d15669d789f617ab014328", "version": "v0.19.1"}, "graphite-api": {"commit": "00a0e5bae2c03b9b824b6e22341525ef7ee0a91c", "version": "1.1.3"}, "graphite-web": {"commit": "6d5d845303eba9d1a2feeec58176420543374991", "version": "1.1.10"}, "whisper": {"commit": "51f798fa5645cfff1f11c47d7a8adcead9177009", "version": "1.1.10"}}, "service_pins": {"carbon-relay-rs": "7911c981661b61afc435d70534a07199432699c9", "go-carbon-rs": "359b554d99fb6353908508c08f5e5fd41afc682f", "graphite-api-rs": "6d6d829b330051f73b4758966e71ad6b199f9474"}, "stack_git_head": "c815569652d3e5f7d738a5ce71fe60503e45b86d"}`

## Limitations

- Local sandbox run used native loopback processes instead of Compose containers because no Docker/Podman runtime is available on this host; container resource isolation and cgroup metrics are not exercised here.
- Shared sandbox host (see environment); values are evidence for this host and run, not a production SLA or capacity plan.
- The baseline persists to Whisper inside go-carbon while the Rust stack writes ClickHouse over HTTP; end-to-end storage throughput includes different storage engines, and ClickHouse write/query metrics are subject-only.
- Query latency compares each stack's render API path (graphite-api-rs -> ClickHouse vs graphite-web 1.1.10 -> Whisper through the lightweight graphite-web-exporter proxy for metric capture) without CPU pinning or legacy graphite-api 1.1.3 profiling; the graphite-web 1.2.1-pre2 UI bridge is exercised by the correctness cross-check, not the throughput benchmark.
- Baseline go-carbon v0.19.1 exposes no queue-depth Prometheus gauge; the queue/backlog panel covers the Rust stack plus baseline TCP receive rate.
