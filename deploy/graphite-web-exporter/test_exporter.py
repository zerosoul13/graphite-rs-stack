import http.client
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import exporter


class StubGraphiteWeb(BaseHTTPRequestHandler):
    seen_accept_encoding: list[str | None] = []

    def do_GET(self) -> None:
        StubGraphiteWeb.seen_accept_encoding.append(self.headers.get("Accept-Encoding"))
        parsed = urlsplit(self.path)
        status = 404
        body = b"not found"
        if parsed.path == "/info":
            status = 200
            body = b'{"graphite":{"version":"stub"}}'
        elif parsed.path == "/version":
            status = 200
            body = b"<html>graphite-web stub</html>"
        elif parsed.path in ("/metrics", "/metrics/find"):
            status = 200
            body = b'[{"path":"example","name":"example","is_leaf":1}]'
        elif parsed.path == "/render":
            targets = parse_qs(parsed.query).get("target", [])
            if any("fail" in target for target in targets):
                status = 500
                body = b'{"error":"boom"}'
            else:
                status = 200
                body = b'[{"target":"alias","datapoints":[[1,1700000000]]}]'
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        return


def start_server(handler: type[BaseHTTPRequestHandler]) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    server.daemon_threads = True
    threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
    ).start()
    return server


def get(port: int, path: str) -> tuple[int, str]:
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    connection.request("GET", path)
    response = connection.getresponse()
    body = response.read().decode("utf-8")
    connection.close()
    return response.status, body


class ExporterTest(unittest.TestCase):
    def setUp(self) -> None:
        StubGraphiteWeb.seen_accept_encoding = []
        self.upstream = start_server(StubGraphiteWeb)
        upstream_url = f"http://127.0.0.1:{self.upstream.server_port}"
        self.exporter = exporter.Exporter(upstream_url, probe_interval=60)
        self.proxy = start_server(exporter.make_handler(self.exporter))
        self.metrics_server = start_server(
            exporter.make_handler(self.exporter, metrics_only=True)
        )

    def tearDown(self) -> None:
        self.exporter.stop()
        self.proxy.shutdown()
        self.proxy.server_close()
        self.metrics_server.shutdown()
        self.metrics_server.server_close()
        self.upstream.shutdown()
        self.upstream.server_close()

    def test_proxy_reports_http_function_and_latency_metrics(self) -> None:
        self.assertTrue(self.exporter.probe_once())

        status, body = get(
            self.proxy.server_port,
            "/render?target=alias(sumSeries(example.metric),%27x%27)&format=json",
        )
        self.assertEqual(status, 200)
        self.assertIn("datapoints", body)

        status, metrics = get(self.metrics_server.server_port, "/metrics")
        self.assertEqual(status, 200)
        self.assertIn("graphite_web_up 1\n", metrics)
        self.assertIn("graphite_web_probe_duration_seconds ", metrics)
        self.assertIn(
            'graphite_web_http_requests_total{method="GET",route="render",status="200"} 1',
            metrics,
        )
        self.assertIn(
            'graphite_web_function_requests_total{function="alias"} 1', metrics
        )
        self.assertIn(
            'graphite_web_function_requests_total{function="sumSeries"} 1', metrics
        )
        self.assertIn(
            'graphite_web_http_request_duration_seconds_count{method="GET",route="render"} 1',
            metrics,
        )
        self.assertIn(
            'graphite_web_http_request_duration_seconds_bucket{method="GET",route="render",le="+Inf"} 1',
            metrics,
        )
        self.assertIn('graphite_web_query_errors_total{route="render"} 0', metrics)

        # Scraping /metrics must not count as graphite-web traffic.
        _, metrics = get(self.metrics_server.server_port, "/metrics")
        self.assertIn(
            'graphite_web_http_requests_total{method="GET",route="render",status="200"} 1',
            metrics,
        )
        self.assertEqual(get(self.metrics_server.server_port, "/healthz")[0], 200)
        self.assertEqual(get(self.metrics_server.server_port, "/missing")[0], 404)

    def test_upstream_error_counts_as_query_error(self) -> None:
        status, _ = get(
            self.proxy.server_port, "/render?target=fail.metric&format=json"
        )
        self.assertEqual(status, 500)
        _, metrics = get(self.metrics_server.server_port, "/metrics")
        self.assertIn('graphite_web_query_errors_total{route="render"} 1', metrics)
        self.assertIn(
            'graphite_web_http_requests_total{method="GET",route="render",status="500"} 1',
            metrics,
        )

    def test_unreachable_upstream_returns_502_and_probe_reports_down(self) -> None:
        self.assertTrue(self.exporter.probe_once())
        self.upstream.shutdown()
        self.upstream.server_close()

        status, _ = get(self.proxy.server_port, "/render?target=alias(example.metric)")
        self.assertEqual(status, 502)
        self.assertFalse(self.exporter.probe_once())
        _, metrics = get(self.metrics_server.server_port, "/metrics")
        self.assertIn("graphite_web_up 0\n", metrics)
        self.assertIn(
            'graphite_web_query_errors_total{route="render"} 1', metrics
        )

    def test_proxy_forwards_graphite_metrics_discovery(self) -> None:
        status, body = get(self.proxy.server_port, "/metrics")
        self.assertEqual(status, 200)
        self.assertIn(b"example", body.encode("utf-8"))
        _, metrics = get(self.metrics_server.server_port, "/metrics")
        self.assertIn(
            'graphite_web_http_requests_total{method="GET",route="find",status="200"} 1',
            metrics,
        )

    def test_proxy_does_not_forward_gzip_accept_encoding(self) -> None:
        connection = http.client.HTTPConnection("127.0.0.1", self.proxy.server_port, timeout=5)
        connection.request(
            "GET",
            "/render?target=alias(example.metric)&format=json",
            headers={"Accept-Encoding": "gzip, deflate"},
        )
        response = connection.getresponse()
        body = response.read()
        connection.close()
        self.assertEqual(response.status, 200)
        self.assertTrue(body.startswith(b"["), body[:16])
        self.assertIsNotNone(StubGraphiteWeb.seen_accept_encoding)
        self.assertNotIn("gzip", StubGraphiteWeb.seen_accept_encoding[-1] or "")

    def test_route_classification(self) -> None:
        self.assertEqual(exporter.route_for("/metrics/find"), "find")
        self.assertEqual(exporter.route_for("/metrics/find/"), "find")
        self.assertEqual(exporter.route_for("/metrics/expand"), "expand")
        self.assertEqual(exporter.route_for("/metrics/index.json"), "index")
        self.assertEqual(exporter.route_for("/metrics"), "find")
        self.assertEqual(exporter.route_for("/render"), "render")
        self.assertEqual(exporter.route_for("/dashboard/load/example"), "dashboard")
        self.assertEqual(exporter.route_for("/events/get_data"), "events")
        self.assertEqual(exporter.route_for("/version"), "version")
        self.assertEqual(exporter.route_for("/"), "root")
        self.assertEqual(exporter.route_for("/unknown"), "other")

    def test_function_extraction_ignores_quoted_arguments(self) -> None:
        self.assertEqual(
            exporter.extract_functions("alias(scale(foo.bar, -1), 'sumSeries(')"),
            {"alias", "scale"},
        )
        self.assertEqual(
            exporter.extract_functions("customFunc(foo.bar)"), {"other"}
        )
        self.assertEqual(exporter.extract_functions("foo.bar"), set())


if __name__ == "__main__":
    unittest.main()
