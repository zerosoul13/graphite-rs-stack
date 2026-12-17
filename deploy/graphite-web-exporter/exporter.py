#!/usr/bin/env python3
"""Small Prometheus exporter and reverse proxy for graphite-web.

graphite-web has no native Prometheus endpoint. This sidecar proxies Graphite HTTP
requests to graphite-web, measures status/latency and Graphite function usage, and
periodically probes graphite-web so the stack can assert that it is reachable.
"""

from __future__ import annotations

import http.client
import os
import signal
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

LATENCY_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0)

KNOWN_ROUTES = (
    "render",
    "find",
    "expand",
    "index",
    "dashboard",
    "events",
    "version",
    "root",
    "other",
)

# Longest prefixes first so /metrics/expand and /metrics/index.json do not collapse to find.
ROUTE_PREFIXES = (
    ("/metrics/expand", "expand"),
    ("/metrics/index.json", "index"),
    ("/metrics/find", "find"),
    ("/metrics", "find"),
    ("/render", "render"),
    ("/dashboard", "dashboard"),
    ("/events", "events"),
    ("/version", "version"),
)

# Common Graphite functions; unknown names collapse to "other" to bound label cardinality.
FUNCTION_NAMES = {
    name.lower(): name
    for name in (
        "absolute", "aggregate", "alias", "aliasByMetric", "aliasByNode", "aliasByTags",
        "aliasSub", "alpha", "areaBetween", "asPercent", "averageAbove", "averageBelow",
        "averageSeries", "averageSeriesWithWildcards", "cactiStyle", "changed", "color",
        "consolidateBy", "constantLine", "countSeries", "cumulative", "currentAbove",
        "currentBelow", "dashed", "delay", "derivative", "diffSeries", "divideSeries",
        "divideSeriesLists", "drawAsInfinite", "events", "exclude", "exponentialMovingAverage",
        "fallbackSeries", "filterSeries", "group", "groupByNode", "groupByNodes", "grep",
        "highestAverage", "highestCurrent", "highestMax", "hitcount", "holtWintersAberration",
        "holtWintersConfidenceArea", "holtWintersConfidenceBands", "holtWintersForecast",
        "identity", "integral", "integralByInterval", "interpolate", "invert", "isNotNull",
        "keepLastValue", "legendValue", "limit", "linearRegression", "linearRegressionAnalysis",
        "lineWidth", "logarithm", "lowestAverage", "lowestCurrent", "lowestMax", "maxSeries",
        "maximumAbove", "maximumBelow", "minMax", "minimumAbove", "minimumBelow", "minSeries",
        "mostDeviant", "movingAverage", "movingMax", "movingMedian", "movingMin", "movingSum",
        "multiplySeries", "nonNegativeDerivative", "offset", "offsetToZero", "perSecond",
        "percentileOfSeries", "pieAverage", "pieMaximum", "pieMinimum", "pow", "powSeries",
        "randomWalk", "rangeOfSeries", "reduceSeries", "removeAbovePercentile", "removeAboveValue",
        "removeBelowPercentile", "removeBelowValue", "round", "scale", "scaleToSeconds",
        "secondYAxis", "seriesByTag", "setXFilesFactor", "sigmoid", "sinFunction",
        "smartSummarize", "sortByMaxima", "sortByMinima", "sortByName", "sortByTotal",
        "squareRoot", "stacked", "stddevSeries", "stdev", "substr", "sum", "summarize",
        "sumSeries", "sumSeriesWithWildcards", "threshold", "timeFunction", "timeShift",
        "timeSlice", "transformNull", "unique", "useSeriesAbove", "verticalLine",
        "weightedAverage", "xFilesFactor", "zoom",
    )
}


def escape_label(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def labels_text(labels: dict[str, str]) -> str:
    return ",".join(f'{key}="{escape_label(value)}"' for key, value in sorted(labels.items()))


def route_for(path: str) -> str:
    normalized = path.rstrip("/") or "/"
    if normalized == "/":
        return "root"
    for prefix, route in ROUTE_PREFIXES:
        if normalized == prefix or normalized.startswith(prefix + "/"):
            return route
    return "other"


def normalize_method(method: str) -> str:
    return method if method in ("GET", "POST", "HEAD", "OPTIONS") else "other"


def extract_functions(target: str) -> set[str]:
    """Returns recognized Graphite functions referenced by one target expression."""
    found: set[str] = set()
    # Metric names may be quoted; skip quoted spans so their contents are not treated as functions.
    index = 0
    length = len(target)
    while index < length:
        char = target[index]
        if char in ("'", '"'):
            quote = char
            index += 1
            while index < length and target[index] != quote:
                if target[index] == "\\":
                    index += 1
                index += 1
            index += 1
            continue
        if char.isalpha() or char == "_":
            start = index
            index += 1
            while index < length and (target[index].isalnum() or target[index] == "_"):
                index += 1
            cursor = index
            while cursor < length and target[cursor].isspace():
                cursor += 1
            if cursor < length and target[cursor] == "(":
                name = target[start:index]
                found.add(FUNCTION_NAMES.get(name.lower(), "other"))
            continue
        index += 1
    return found


class Metrics:
    """Thread-safe Prometheus text exposition registry with fixed metric families."""

    HELP = {
        "graphite_web_up": ("gauge", "Whether the graphite-web probe last succeeded (1) or failed (0)."),
        "graphite_web_probe_duration_seconds": ("gauge", "Duration of the last graphite-web health probe."),
        "graphite_web_http_requests_total": ("counter", "Proxied graphite-web HTTP requests by method, route and status."),
        "graphite_web_http_request_duration_seconds": ("histogram", "Duration of proxied graphite-web HTTP requests by method and route."),
        "graphite_web_function_requests_total": ("counter", "Graphite function occurrences in proxied render requests."),
        "graphite_web_query_errors_total": ("counter", "Proxied graphite-web requests that failed or returned status >= 400."),
    }

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counters: dict[tuple[str, str], int] = {}
        self._gauges: dict[tuple[str, str], float] = {}
        self._histograms: dict[tuple[str, str], dict[str, object]] = {}
        self._gauges[("graphite_web_up", "")] = 0.0
        self._gauges[("graphite_web_probe_duration_seconds", "")] = 0.0
        for route in KNOWN_ROUTES:
            self._counters[
                ("graphite_web_query_errors_total", labels_text({"route": route}))
            ] = 0

    def inc_counter(self, name: str, labels: dict[str, str], amount: int = 1) -> None:
        key = (name, labels_text(labels))
        with self._lock:
            self._counters[key] = self._counters.get(key, 0) + amount

    def set_gauge(self, name: str, labels: dict[str, str], value: float) -> None:
        key = (name, labels_text(labels))
        with self._lock:
            self._gauges[key] = value

    def observe(self, name: str, labels: dict[str, str], seconds: float) -> None:
        seconds = seconds if seconds >= 0 else 0.0
        key = (name, labels_text(labels))
        with self._lock:
            state = self._histograms.get(key)
            if state is None:
                state = {
                    "buckets": [0] * len(LATENCY_BUCKETS),
                    "sum": 0.0,
                    "count": 0,
                }
                self._histograms[key] = state
            buckets = state["buckets"]
            for index, bound in enumerate(LATENCY_BUCKETS):
                if seconds <= bound:
                    buckets[index] += 1
            state["sum"] += seconds
            state["count"] += 1

    def render(self) -> str:
        with self._lock:
            counters = dict(self._counters)
            gauges = dict(self._gauges)
            histograms = {
                key: {
                    "buckets": list(value["buckets"]),
                    "sum": value["sum"],
                    "count": value["count"],
                }
                for key, value in self._histograms.items()
            }
        lines: list[str] = []
        for name in sorted(self.HELP):
            kind, help_text = self.HELP[name]
            lines.append(f"# HELP {name} {help_text}")
            lines.append(f"# TYPE {name} {kind}")
            if kind == "counter":
                for (metric, labels), value in sorted(counters.items()):
                    if metric == name:
                        lines.append(self._sample(metric, labels, value))
            elif kind == "gauge":
                for (metric, labels), value in sorted(gauges.items()):
                    if metric == name:
                        lines.append(self._sample(metric, labels, value))
            elif kind == "histogram":
                for (metric, labels), state in sorted(histograms.items()):
                    if metric != name:
                        continue
                    for index, bound in enumerate(LATENCY_BUCKETS):
                        le = labels_text({"le": str(bound)})
                        combined = f"{labels},{le}" if labels else le
                        lines.append(f"{metric}_bucket{{{combined}}} {state['buckets'][index]}")
                    infinity = labels_text({"le": "+Inf"})
                    combined = f"{labels},{infinity}" if labels else infinity
                    lines.append(f"{metric}_bucket{{{combined}}} {state['count']}")
                    lines.append(self._sample(f"{metric}_sum", labels, float(state["sum"])))
                    lines.append(self._sample(f"{metric}_count", labels, state["count"]))
        return "\n".join(lines) + "\n"

    @staticmethod
    def _sample(name: str, labels: str, value: float | int) -> str:
        if isinstance(value, float) and value.is_integer():
            value = int(value)
        if labels:
            return f"{name}{{{labels}}} {value}"
        return f"{name} {value}"


class Exporter:
    def __init__(
        self,
        upstream_url: str,
        probe_path: str = "/info",
        probe_interval: float = 10.0,
        probe_timeout: float = 3.0,
        proxy_timeout: float = 30.0,
    ) -> None:
        upstream = urlsplit(upstream_url)
        if upstream.scheme not in ("http", "https") or not upstream.hostname:
            raise ValueError(f"invalid GRAPHITE_WEB_URL: {upstream_url!r}")
        self.upstream_url = upstream_url
        self.upstream_scheme = upstream.scheme
        self.upstream_host = upstream.hostname
        self.upstream_port = upstream.port or (443 if upstream.scheme == "https" else 80)
        self.base_path = upstream.path.rstrip("/")
        self.probe_path = probe_path
        self.probe_interval = probe_interval
        self.probe_timeout = probe_timeout
        self.proxy_timeout = proxy_timeout
        self.metrics = Metrics()
        self._stop = threading.Event()

    def connection(self, timeout: float) -> http.client.HTTPConnection:
        if self.upstream_scheme == "https":
            return http.client.HTTPSConnection(self.upstream_host, self.upstream_port, timeout=timeout)
        return http.client.HTTPConnection(self.upstream_host, self.upstream_port, timeout=timeout)

    def probe_once(self) -> bool:
        started = time.perf_counter()
        healthy = False
        try:
            connection = self.connection(self.probe_timeout)
            connection.request("GET", self.base_path + self.probe_path)
            response = connection.getresponse()
            response.read()
            healthy = 200 <= response.status < 400
            connection.close()
        except (OSError, http.client.HTTPException):
            healthy = False
        elapsed = time.perf_counter() - started
        self.metrics.set_gauge("graphite_web_up", {}, 1.0 if healthy else 0.0)
        self.metrics.set_gauge("graphite_web_probe_duration_seconds", {}, elapsed)
        return healthy

    def probe_loop(self) -> None:
        while not self._stop.is_set():
            self.probe_once()
            self._stop.wait(self.probe_interval)

    def start_probing(self) -> threading.Thread:
        thread = threading.Thread(target=self.probe_loop, name="graphite-web-probe", daemon=True)
        thread.start()
        return thread

    def stop(self) -> None:
        self._stop.set()


class Handler(BaseHTTPRequestHandler):
    server_version = "graphite-web-exporter/1.0"
    protocol_version = "HTTP/1.1"
    metrics_only = False

    def do_GET(self) -> None:
        self._handle("GET")

    def do_POST(self) -> None:
        self._handle("POST")

    def do_HEAD(self) -> None:
        self._handle("HEAD")

    def do_OPTIONS(self) -> None:
        self._handle("OPTIONS")

    def log_message(self, format: str, *args: object) -> None:
        return

    def _handle(self, method: str) -> None:
        parsed = urlsplit(self.path)
        if self.metrics_only:
            if parsed.path == "/metrics":
                if method in ("GET", "HEAD"):
                    self._respond(
                        200,
                        "text/plain; version=0.0.4; charset=utf-8",
                        self.exporter.metrics.render().encode("utf-8"),
                        head=(method == "HEAD"),
                    )
                else:
                    self._respond(405, "text/plain; charset=utf-8", b"method not allowed\n", head=False)
                return
            if parsed.path == "/healthz":
                if method in ("GET", "HEAD"):
                    self._respond(200, "application/json", b'{"status":"ok"}\n', head=(method == "HEAD"))
                else:
                    self._respond(405, "text/plain; charset=utf-8", b"method not allowed\n", head=False)
                return
            self._respond(404, "text/plain; charset=utf-8", b"not found\n", head=(method == "HEAD"))
            return

        route = route_for(parsed.path)
        started = time.perf_counter()
        request_body = b""
        content_length = self.headers.get("Content-Length")
        if content_length:
            try:
                request_body = self.rfile.read(int(content_length))
            except ValueError:
                request_body = b""
        forwarded_headers = {}
        # Request identity encoding: the proxy forwards the body verbatim and does not
        # propagate upstream Content-Encoding, so asking for gzip would hand Grafana
        # compressed bytes labelled as plain JSON.
        for name in ("Accept", "Content-Type", "Authorization", "Cookie", "User-Agent"):
            value = self.headers.get(name)
            if value:
                forwarded_headers[name] = value
        target = self.exporter.base_path + parsed.path
        if parsed.query:
            target += "?" + parsed.query

        status = 502
        response_body = b""
        content_type = "text/plain; charset=utf-8"
        try:
            connection = self.exporter.connection(self.exporter.proxy_timeout)
            connection.request(method, target, body=request_body if request_body else None, headers=forwarded_headers)
            response = connection.getresponse()
            status = response.status
            response_body = response.read()
            content_type = response.getheader("Content-Type") or content_type
            connection.close()
        except (OSError, http.client.HTTPException) as error:
            status = 502
            response_body = f"graphite-web unavailable: {error}\n".encode("utf-8")
        elapsed = time.perf_counter() - started

        if parsed.path.rstrip("/") == "/render" and method in ("GET", "POST"):
            targets = parse_qs(parsed.query).get("target", [])
            if method == "POST" and request_body:
                targets = targets + parse_qs(request_body.decode("utf-8", "replace")).get("target", [])
            functions: set[str] = set()
            for target_expression in targets:
                functions.update(extract_functions(target_expression))
            for function in functions:
                self.exporter.metrics.inc_counter("graphite_web_function_requests_total", {"function": function})

        normalized_method = normalize_method(method)
        self.exporter.metrics.inc_counter(
            "graphite_web_http_requests_total",
            {"method": normalized_method, "route": route, "status": str(status)},
        )
        self.exporter.metrics.observe(
            "graphite_web_http_request_duration_seconds",
            {"method": normalized_method, "route": route},
            elapsed,
        )
        if status >= 400:
            self.exporter.metrics.inc_counter("graphite_web_query_errors_total", {"route": route})
        self._respond(status, content_type, response_body, head=(method == "HEAD"))

    def _respond(self, status: int, content_type: str, body: bytes, head: bool) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        if not head and body:
            self.wfile.write(body)
        self.close_connection = True


def make_handler(exporter: Exporter, metrics_only: bool = False) -> type[Handler]:
    class BoundHandler(Handler):
        def __init__(self, *args: object, **kwargs: object) -> None:
            self.exporter = exporter
            super().__init__(*args, **kwargs)

    BoundHandler.metrics_only = metrics_only
    return BoundHandler


def parse_listen(value: str) -> tuple[str, int]:
    host, separator, port = value.rpartition(":")
    if not separator:
        raise ValueError(f"LISTEN_ADDR must be host:port, got {value!r}")
    return host or "0.0.0.0", int(port)


def main() -> int:
    upstream_url = os.environ.get("GRAPHITE_WEB_URL", "http://graphite-web:8000")
    listen = os.environ.get("LISTEN_ADDR", "0.0.0.0:8000")
    metrics_listen = os.environ.get("METRICS_LISTEN_ADDR", "0.0.0.0:9113")
    probe_path = os.environ.get("PROBE_PATH", "/version")
    probe_interval = float(os.environ.get("PROBE_INTERVAL_SECONDS", "10"))
    probe_timeout = float(os.environ.get("PROBE_TIMEOUT_SECONDS", "3"))
    host, port = parse_listen(listen)
    metrics_host, metrics_port = parse_listen(metrics_listen)
    exporter = Exporter(upstream_url, probe_path=probe_path, probe_interval=probe_interval, probe_timeout=probe_timeout)
    exporter.start_probing()
    server = ThreadingHTTPServer((host, port), make_handler(exporter))
    server.daemon_threads = True
    metrics_server = ThreadingHTTPServer(
        (metrics_host, metrics_port), make_handler(exporter, metrics_only=True)
    )
    metrics_server.daemon_threads = True
    metrics_thread = threading.Thread(
        target=metrics_server.serve_forever,
        kwargs={"poll_interval": 0.5},
        name="graphite-web-exporter-metrics",
        daemon=True,
    )
    metrics_thread.start()

    def shutdown(_signum: int, _frame: object) -> None:
        exporter.stop()
        threading.Thread(target=server.shutdown, daemon=True).start()
        threading.Thread(target=metrics_server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    print(
        f"graphite-web exporter proxy on {host}:{port}, metrics on {metrics_host}:{metrics_port}, upstream {upstream_url}",
        file=sys.stderr,
        flush=True,
    )
    try:
        server.serve_forever(poll_interval=0.5)
    finally:
        exporter.stop()
        metrics_server.shutdown()
        metrics_server.server_close()
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
