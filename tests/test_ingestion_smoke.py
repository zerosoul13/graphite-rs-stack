from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import re
import sys
import tempfile
import unittest
import urllib.parse
from pathlib import Path

from tests.helpers import TcpSink, serve_http

ROOT = Path(__file__).resolve().parents[1]


def _load_ingestion_smoke_module():
    scripts_dir = str(ROOT / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    path = ROOT / "scripts" / "ingestion_smoke.py"
    spec = importlib.util.spec_from_file_location("ingestion_smoke", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class IngestionSmokeTests(unittest.TestCase):
    def _base_handler(self, *, store_rows: bool, ready_status: int = 200):
        def handler(method, path, headers, body):
            parsed = urllib.parse.urlsplit(path)
            if parsed.path in ("/", ""):
                sql = body.decode("utf-8", errors="replace")
                if not store_rows:
                    return 200, ""
                match = re.search(r"metric = '([^']+)'", sql)
                if not match or "toDateTime" not in sql:
                    return 200, ""
                # The smoke query bounds are base-180 .. base+60; the three
                # real points sit at base-120, base-60, and base.
                bounds = [int(value) for value in re.findall(r"toDateTime\((\d+)\)", sql)]
                lo = bounds[0]
                rows = [
                    {"ts": lo + 60, "value": 11.0},
                    {"ts": lo + 120, "value": 22.0},
                    {"ts": lo + 180, "value": 33.5},
                ]
                return 200, "".join(
                    json.dumps(row) + "\n" for row in rows
                )
            if parsed.path == "/render":
                return 200, [
                    {
                        "target": urllib.parse.parse_qs(parsed.query)["target"][0],
                        "datapoints": [[11.0, 1000], [22.0, 1060], [33.5, 1120]],
                    }
                ]
            if parsed.path == "/api/health":
                return 200, {"database": "ok"}
            if parsed.path == "/api/ds/query":
                return 200, {
                    "results": {
                        "A": {
                            "status": 200,
                            "frames": [
                                {"data": {"values": [[1000, 1060, 1120], [11.0, 22.0, 33.5]]}}
                            ],
                        }
                    }
                }
            if parsed.path == "/api/datasources/proxy/uid/graphite/tags/autoComplete/tags":
                return 200, ["host", "name", "region"]
            if parsed.path == "/api/datasources/proxy/uid/graphite/tags/autoComplete/values":
                prefix = urllib.parse.parse_qs(parsed.query).get("valuePrefix", [""])[0]
                return 200, [prefix] if prefix else []
            if parsed.path == "/readyz":
                body_text = "ready" if ready_status == 200 else "not ready: ClickHouse writes failing: injected"
                return ready_status, body_text
            return 404, {"error": "not found"}

        return handler

    def _env(self, url: str) -> dict[str, str]:
        return {
            "CLICKHOUSE_URL": url,
            "GRAPHITE_API_URL": url,
            "GRAFANA_URL": url,
            "INGEST_URL": url,
            "CLICKHOUSE_DATABASE": "graphite",
            "CLICKHOUSE_TABLE": "metrics",
        }

    def _run_with_env(self, url: str, callback):
        previous = {key: os.environ.get(key) for key in self._env(url)}
        os.environ.update(self._env(url))
        try:
            return callback()
        finally:
            for key, value in previous.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value

    def test_smoke_retries_transient_render_and_grafana_failures(self) -> None:
        smoke = _load_ingestion_smoke_module()
        base_handler = self._base_handler(store_rows=True)
        failures = {"render": 1, "grafana": 1}

        def handler(method, path, headers, body):
            parsed = urllib.parse.urlsplit(path)
            if parsed.path == "/render" and failures["render"] > 0:
                failures["render"] -= 1
                return 503, {"error": "Network Error: timed out reading response"}
            if parsed.path == "/api/ds/query" and failures["grafana"] > 0:
                failures["grafana"] -= 1
                return 503, {"error": "temporary grafana query failure"}
            return base_handler(method, path, headers, body)

        sink = TcpSink()
        try:
            with serve_http(handler) as url:
                checks, _ = self._run_with_env(
                    url,
                    lambda: smoke.execute_smoke("127.0.0.1", sink.port, 3.0),
                )
        finally:
            sink.close()
        failed = [check for check in checks if check["status"] != "passed"]
        self.assertEqual(failed, [], json.dumps(checks, indent=2))
        self.assertEqual(failures, {"render": 0, "grafana": 0})

    def test_smoke_passes_when_a_fresh_metric_reaches_clickhouse_api_and_grafana(self) -> None:
        smoke = _load_ingestion_smoke_module()
        sink = TcpSink()
        try:
            with serve_http(self._base_handler(store_rows=True)) as url:
                checks, context = self._run_with_env(
                    url,
                    lambda: smoke.execute_smoke("127.0.0.1", sink.port, 3.0),
                )
        finally:
            sink.close()

        failed = [check for check in checks if check["status"] != "passed"]
        self.assertEqual(failed, [], json.dumps(checks, indent=2))
        ids = {check["id"] for check in checks}
        self.assertEqual(
            ids,
            {
                "carbon-send",
                "clickhouse-rows",
                "graphite-api-render",
                "grafana-query",
                "grafana-tags",
            },
        )
        self.assertTrue(context["metric"].startswith("brownfield.ingest_smoke."))
        self.assertEqual(len(sink.messages), 1)
        lines = sink.messages[0].decode("utf-8").strip().splitlines()
        self.assertEqual(len(lines), 3)
        for line in lines:
            self.assertTrue(line.startswith("brownfield.ingest_smoke."))

    def test_smoke_fails_when_grafana_graphite_tag_fetch_404s(self) -> None:
        smoke = _load_ingestion_smoke_module()
        base_handler = self._base_handler(store_rows=True)

        def handler(method, path, headers, body):
            parsed = urllib.parse.urlsplit(path)
            if parsed.path.startswith(
                "/api/datasources/proxy/uid/graphite/tags/autoComplete/"
            ):
                return 404, {"error": "not found"}
            return base_handler(method, path, headers, body)

        sink = TcpSink()
        try:
            with serve_http(handler) as url:
                checks, _ = self._run_with_env(
                    url,
                    lambda: smoke.execute_smoke("127.0.0.1", sink.port, 0.3),
                )
        finally:
            sink.close()

        by_id = {check["id"]: check for check in checks}
        self.assertEqual(by_id["grafana-tags"]["status"], "failed")
        self.assertIn(
            "tag fetch returned HTTP 404", by_id["grafana-tags"]["detail"]
        )

    def test_smoke_fails_loudly_when_healthy_containers_store_zero_points(self) -> None:
        smoke = _load_ingestion_smoke_module()
        sink = TcpSink()
        try:
            with serve_http(self._base_handler(store_rows=False, ready_status=503)) as url:
                checks, _ = self._run_with_env(
                    url,
                    lambda: smoke.execute_smoke("127.0.0.1", sink.port, 0.3),
                )
        finally:
            sink.close()

        statuses = {check["id"]: check["status"] for check in checks}
        self.assertEqual(statuses["carbon-send"], "passed")
        self.assertEqual(statuses["clickhouse-rows"], "failed")
        detail = next(check["detail"] for check in checks if check["id"] == "clickhouse-rows")
        self.assertIn("Containers may all report healthy", detail)
        self.assertIn("ingest /readyz -> HTTP 503", detail)

    def test_cli_writes_report_and_exits_nonzero_on_zero_rows(self) -> None:
        smoke = _load_ingestion_smoke_module()
        sink = TcpSink()
        try:
            with serve_http(self._base_handler(store_rows=False, ready_status=503)) as url:
                with tempfile.TemporaryDirectory() as temp_dir:
                    report_path = Path(temp_dir) / "ingestion-smoke.json"
                    stdout = io.StringIO()
                    stderr = io.StringIO()

                    def run():
                        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                            return smoke.main(
                                [
                                    "--carbon-host",
                                    "127.0.0.1",
                                    "--carbon-port",
                                    str(sink.port),
                                    "--wait-seconds",
                                    "0.3",
                                    "--report",
                                    str(report_path),
                                ]
                            )

                    code = self._run_with_env(url, run)
                    report = json.loads(report_path.read_text(encoding="utf-8"))
        finally:
            sink.close()
        self.assertEqual(code, 1)
        self.assertGreaterEqual(report["summary"]["failed"], 1)
        self.assertIn("FAIL ingestion-smoke", stderr.getvalue())
        self.assertIn("clickhouse-rows", stdout.getvalue())


if __name__ == "__main__":
    unittest.main()
