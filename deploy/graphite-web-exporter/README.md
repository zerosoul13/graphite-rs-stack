# graphite-web exporter

Small Python-stdlib reverse proxy and Prometheus exporter for graphite-web.
graphite-web has no native Prometheus endpoint, so this sidecar:

- proxies all Graphite HTTP paths on `LISTEN_ADDR` (default `0.0.0.0:8000`) to
  `GRAPHITE_WEB_URL` (default `http://graphite-web:8000`);
- serves Prometheus metrics and `/healthz` on `METRICS_LISTEN_ADDR` (default
  `0.0.0.0:9113`);
- periodically probes the upstream (`PROBE_PATH`, default `/version`) to expose
  `graphite_web_up` and `graphite_web_probe_duration_seconds`;
- measures HTTP requests, status codes and latency, extracts Graphite function
  usage from `/render` targets, and counts query errors.

Keeping Prometheus on a separate port means Graphite's own `/metrics/find` and
`/metrics/index.json` discovery paths are still proxied transparently. Point
Grafana's Graphite datasource at the proxy (`http://graphite-web-exporter:8000`)
so requests are measured.

Environment variables:

| Variable | Default | Meaning |
| --- | --- | --- |
| `GRAPHITE_WEB_URL` | `http://graphite-web:8000` | Upstream graphite-web base URL. |
| `LISTEN_ADDR` | `0.0.0.0:8000` | Transparent proxy listener. |
| `METRICS_LISTEN_ADDR` | `0.0.0.0:9113` | Prometheus `/metrics` and `/healthz` listener. |
| `PROBE_PATH` | `/version` | Upstream liveness path. Use `/metrics/find?query=*` for a deeper probe. |
| `PROBE_INTERVAL_SECONDS` | `10` | Seconds between liveness probes. |
| `PROBE_TIMEOUT_SECONDS` | `3` | Liveness probe timeout. |

Run tests:

```bash
cd deploy/graphite-web-exporter
python3 -m unittest -v test_exporter.py
```

Metric names, labels and buckets follow
[`docs/metrics-contract.md`](../../docs/metrics-contract.md).
