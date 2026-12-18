# BRO-26 Loadtest Showcase — Measured Results

Generated: `2026-12-18T00:28:14+00:00`

- Execution mode: `none`
- Stack commit: `c815569652d3e5f7d738a5ce71fe60503e45b86d`
- Run seed / anchor: `20261218` / `1797553200`
- Raw results: [`raw-results.json`](raw-results.json)
- Dashboard panel evidence: [`dashboard-panels.json`](dashboard-panels.json)

## Headline measurements

All values below are computed from this run's raw results. Same seed, same dataset, same query window; stacks run back-to-back on the same host.

| Metric | Rust + ClickHouse | Traditional Whisper | Source |
| --- | --- | --- | --- |
| Ingest offered rate (lines/s) | 5,000.00 | 5,000.00 | [raw-results.json](raw-results.json) |
| Ingest end-to-end measurement stored points/s | 4,676.39 | 4,873.92 | [raw-results.json](raw-results.json) |
| Ingest stored footprint | 100,000 / 100,000 | 100,000 / 100,000 | [raw-results.json](raw-results.json) |
| Ingest process CPU (µs/point) | 6.20 | 14.00 | Alloy process exporter ([raw-results.json](raw-results.json)) |
| Ingest process peak RSS (MB) | 109.22 | 98.32 | Alloy process exporter ([raw-results.json](raw-results.json)) |
| Query latency p50 / p95 / p99 (client, ms) | 16.21 / 21.42 / 24.03 | 58.45 / 116.44 / 147.04 | [raw-results.json](raw-results.json) |
| Query throughput (req/s) | 40.03 | 39.77 | [raw-results.json](raw-results.json) |
| Query error rate | 0.0000 | 0.0000 | [raw-results.json](raw-results.json) |
| Query process CPU (s) / peak RSS (MB) | 1.350 / 109.47 | 7.720 / 98.82 | Alloy process exporter ([raw-results.json](raw-results.json)) |
| Grafana Loadtest Showcase dashboard | [dashboard-panels.json](dashboard-panels.json) | [dashboard-panels.json](dashboard-panels.json) | provisioned `uid=loadtest-showcase` |

## Correctness cross-check

- Golden fixtures + 12 golden functions: **PASS**
  - Rust ClickHouse count: `80` / `80`; baseline Whisper count: `80` / `80`
- Showcase dataset (21,600 points) + 7 query targets: **PASS**
  - Rust ClickHouse count: `21600` / `21600`; baseline Whisper count: `21600` / `21600`

### Per-query parity

| Query | Target | Match | Points |
| --- | --- | --- | --- |
| `series` | `showcase.host01.cpu` | yes | 360 |
| `sumSeries` | `sumSeries(showcase.host*.cpu)` | yes | 360 |
| `averageSeries` | `averageSeries(showcase.host*.cpu)` | yes | 360 |
| `maxSeries` | `maxSeries(showcase.host*.cpu)` | yes | 360 |
| `movingAverage` | `movingAverage(showcase.host01.cpu,10)` | yes | 360 |
| `alias` | `alias(showcase.host01.cpu,'CPU')` | yes | 360 |
| `scale` | `scale(showcase.host01.cpu,2)` | yes | 360 |

## Observability

- Prometheus expected jobs up: **yes** (11 jobs)
- Alloy remote-write targets: `{'alloy-host': 1.0, 'alloy-processes': 1.0, 'alloy-containers': None, 'alloy-rust-stack': 1.0, 'alloy-whisper-stack': 1.0}`
- Grafana dashboard panels checked: 26; failed: 0
- Loki container log streams: `{'ok': True, 'labels': ['filename', 'job', 'service_name'], 'streams': 2, 'jobs': [{'job': 'alloy-file-logs', 'streams': 2, 'sample_stream_labels': {'detected_level': 'info', 'filename': '/paperclip/instances/default/workspaces/8d0b6e7b-a451-4015-a853-292945e7c461/graphite-rs-stack/.run/local/logs/loki.log', 'job': 'alloy-file-logs', 'service_name': 'alloy-file-logs'}}], 'errors': [], 'sample_stream_labels': {'detected_level': 'info', 'filename': '/paperclip/instances/default/workspaces/8d0b6e7b-a451-4015-a853-292945e7c461/graphite-rs-stack/.run/local/logs/loki.log', 'job': 'alloy-file-logs', 'service_name': 'alloy-file-logs'}}`
- Observability passed: **yes**

## Ingest detail

### rust

- Config: `{"cardinality_series": 100, "duration_seconds": 15.0, "measure_points": 75000, "pickle_ratio": 0.2, "rate_lines_per_second": 5000, "senders": 4, "total_unique_points": 100000, "warmup_points": 25000, "warmup_seconds": 5.0}`
- Send: `{"achieved_offered_rate": 5000.0, "error_samples": [], "measure_send_rate": 5000.02, "measure_send_span_seconds": 14.9999, "send_elapsed_seconds": 20.0, "send_errors": 0, "sent_measure": 75000, "sent_pickle": 20000, "sent_plaintext": 80000, "sent_total": 100000, "sent_warmup": 25000}`
- Storage: `{"end_to_end_measure_rate": 4676.39, "expected_points": 100000, "prefix": "showcase.ingest.", "verification": {"expected": 100000, "observed": 100000, "ok": true, "seconds": 1.038}, "window_end": 1797553200, "window_start": 1797493200}`
- Process metrics: `{"cpu_seconds": {"carbon-relay-rs": 0.29, "go-carbon-rs": 0.28, "graphite-api-rs": 0.04, "graphite-web-rs": 0.01}, "cpu_seconds_total": 0.62, "peak_rss_mb": {"carbon-relay-rs": 18.047, "go-carbon-rs": 6.418, "graphite-api-rs": 10.297, "graphite-web-rs": 74.453}, "peak_rss_mb_total": 109.215}`

### baseline

- Config: `{"cardinality_series": 100, "duration_seconds": 15.0, "measure_points": 75000, "pickle_ratio": 0.2, "rate_lines_per_second": 5000, "senders": 4, "total_unique_points": 100000, "warmup_points": 25000, "warmup_seconds": 5.0}`
- Send: `{"achieved_offered_rate": 5000.0, "error_samples": [], "measure_send_rate": 5000.02, "measure_send_span_seconds": 14.9999, "send_elapsed_seconds": 20.0, "send_errors": 0, "sent_measure": 75000, "sent_pickle": 20000, "sent_plaintext": 80000, "sent_total": 100000, "sent_warmup": 25000}`
- Storage: `{"end_to_end_measure_rate": 4873.92, "expected_points": 100000, "prefix": "showcase.ingest.", "verification": {"expected": 100000, "observed": 100000, "ok": true, "seconds": 0.388}, "window_end": 1797553200, "window_start": 1797493200}`
- Process metrics: `{"cpu_seconds": {"baseline-go-carbon": 1.38, "baseline-graphite-web": 0.02}, "cpu_seconds_total": 1.4, "peak_rss_mb": {"baseline-go-carbon": 28.051, "baseline-graphite-web": 70.273}, "peak_rss_mb_total": 98.324}`

## Query detail

### rust

- Config: `{"concurrency": 8, "duration_seconds": 15.0, "query_rate_per_second": 40.0, "warmup_seconds": 3.0, "window": {"first": 1797531660, "from": 1797531600, "last": 1797553200, "points": 360, "step": 60, "until": 1797553200}}`
- Requests: `{"achieved_measure_rate": 40.03, "completed_measure": 600, "completed_total": 720, "completed_warmup": 120, "error_rate": 0.0, "error_samples": [], "errors_measure": 0, "measure_span_seconds": 14.9883, "ok_measure": 600, "requested_measure": 600, "requested_total": 720, "requested_warmup": 120, "wall_seconds": 18.2387}`
- Latency: `{"count": 600, "max_ms": 25.5245, "mean_ms": 16.7159, "min_ms": 11.9107, "p50_ms": 16.2064, "p95_ms": 21.4158, "p99_ms": 24.0318}`
- Per-query p50/p95/p99 ms:
  - `series`: 14.35 / 17.59 / 18.70 (n=85, errors=0)
  - `sumSeries`: 19.06 / 22.14 / 23.89 (n=86, errors=0)
  - `averageSeries`: 19.27 / 22.97 / 25.17 (n=86, errors=0)
  - `maxSeries`: 19.40 / 22.33 / 24.79 (n=86, errors=0)
  - `movingAverage`: 14.74 / 17.01 / 18.86 (n=86, errors=0)
  - `alias`: 14.44 / 16.47 / 17.64 (n=86, errors=0)
  - `scale`: 14.19 / 16.67 / 17.88 (n=85, errors=0)
- Process metrics: `{"cpu_seconds": {"carbon-relay-rs": 0.01, "go-carbon-rs": 0.15, "graphite-api-rs": 1.18, "graphite-web-rs": 0.01}, "cpu_seconds_total": 1.35, "peak_rss_mb": {"carbon-relay-rs": 18.297, "go-carbon-rs": 6.418, "graphite-api-rs": 10.297, "graphite-web-rs": 74.453}, "peak_rss_mb_total": 109.465}`

### baseline

- Config: `{"concurrency": 8, "duration_seconds": 15.0, "query_rate_per_second": 40.0, "warmup_seconds": 3.0, "window": {"first": 1797531660, "from": 1797531600, "last": 1797553200, "points": 360, "step": 60, "until": 1797553200}}`
- Requests: `{"achieved_measure_rate": 39.77, "completed_measure": 600, "completed_total": 720, "completed_warmup": 120, "error_rate": 0.0, "error_samples": [], "errors_measure": 0, "measure_span_seconds": 15.0851, "ok_measure": 600, "requested_measure": 600, "requested_total": 720, "requested_warmup": 120, "wall_seconds": 18.3354}`
- Latency: `{"count": 600, "max_ms": 170.5832, "mean_ms": 56.8128, "min_ms": 6.1594, "p50_ms": 58.4453, "p95_ms": 116.4435, "p99_ms": 147.0356}`
- Per-query p50/p95/p99 ms:
  - `series`: 8.42 / 61.66 / 80.90 (n=85, errors=0)
  - `sumSeries`: 45.52 / 91.97 / 108.13 (n=86, errors=0)
  - `averageSeries`: 63.78 / 111.56 / 129.17 (n=86, errors=0)
  - `maxSeries`: 82.22 / 140.47 / 158.65 (n=86, errors=0)
  - `movingAverage`: 73.79 / 141.40 / 161.33 (n=86, errors=0)
  - `alias`: 40.32 / 103.14 / 118.65 (n=86, errors=0)
  - `scale`: 20.24 / 80.80 / 99.85 (n=85, errors=0)
- Process metrics: `{"cpu_seconds": {"baseline-go-carbon": 0.07, "baseline-graphite-web": 7.65}, "cpu_seconds_total": 7.72, "peak_rss_mb": {"baseline-go-carbon": 28.301, "baseline-graphite-web": 70.523}, "peak_rss_mb_total": 98.824}`

## Environment and versions

- Environment: `{"cpu_count": 16, "cpu_model": "AMD Ryzen 7 5700G with Radeon Graphics", "docker_runtime_available": false, "hostname": "8a7c80c8c0db", "kernel": "6.18.58.1-microsoft-standard-WSL2", "machine": "x86_64", "memory_total_bytes": 31486492672, "platform": "Linux-6.18.58.1-microsoft-standard-WSL2-x86_64-with-glibc2.41", "python": "3.13.5"}`
- Versions: `{"images": {"alloy": "grafana/alloy:v1.23.0", "baseline-go-carbon": "brownfield/go-carbon-baseline:0.19.1", "baseline-graphite-web": "brownfield/graphite-web-baseline:1.1.10", "clickhouse": "clickhouse/clickhouse-server:26.3.78.119", "grafana": "grafana/grafana:13.3.3", "loki": "grafana/loki:3.7.11", "prometheus": "prom/prometheus:v3.13.7"}, "oracle_pins": {"carbon-relay-ng": {"commit": "e1c18bebf9f7c59ee2d092e34e6d8d3252fc4478", "version": "v1.5.22"}, "go-carbon": {"commit": "9a857e8fb988b2ca75d15669d789f617ab014328", "version": "v0.19.1"}, "graphite-api": {"commit": "00a0e5bae2c03b9b824b6e22341525ef7ee0a91c", "version": "1.1.3"}, "graphite-web": {"commit": "6d5d845303eba9d1a2feeec58176420543374991", "version": "1.1.10"}, "whisper": {"commit": "51f798fa5645cfff1f11c47d7a8adcead9177009", "version": "1.1.10"}}, "service_pins": {"carbon-relay-rs": "7911c981661b61afc435d70534a07199432699c9", "go-carbon-rs": "359b554d99fb6353908508c08f5e5fd41afc682f", "graphite-api-rs": "6d6d829b330051f73b4758966e71ad6b199f9474"}, "stack_git_head": "c815569652d3e5f7d738a5ce71fe60503e45b86d"}`

## Limitations

- Local sandbox run used native loopback processes instead of Compose containers because no Docker/Podman runtime is available on this host; container resource isolation and cgroup metrics are not exercised here.
- Shared sandbox host (see environment); values are evidence for this host and run, not a production SLA or capacity plan.
- The baseline persists to Whisper inside go-carbon while the Rust stack writes ClickHouse over HTTP; end-to-end storage throughput includes different storage engines, and ClickHouse write/query metrics are subject-only.
- Query latency compares each stack's render API path (graphite-api-rs -> ClickHouse vs graphite-web 1.1.10 -> Whisper through the lightweight graphite-web-exporter proxy for metric capture) without CPU pinning or legacy graphite-api 1.1.3 profiling; the graphite-web 1.2.1-pre2 UI bridge is exercised by the correctness cross-check, not the throughput benchmark.
- Baseline go-carbon v0.19.1 exposes no queue-depth Prometheus gauge; the queue/backlog panel covers the Rust stack plus baseline TCP receive rate.
