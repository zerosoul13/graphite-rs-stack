from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import tempfile
import unittest
import urllib.parse
from pathlib import Path

from tests.helpers import TcpSink, serve_http

ROOT = Path(__file__).resolve().parents[1]


def _load_smoke_module():
    path = ROOT / "scripts" / "metric_smoke.py"
    spec = importlib.util.spec_from_file_location("metric_smoke", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class MetricSmokeUnitTests(unittest.TestCase):
    def test_parse_vector_sum_distinguishes_zero_from_missing(self) -> None:
        smoke = _load_smoke_module()
        self.assertIsNone(smoke.parse_vector_sum([]))
        self.assertEqual(
            smoke.parse_vector_sum([{"metric": {}, "value": [0, "0"]}]),
            0.0,
        )
        self.assertEqual(
            smoke.parse_vector_sum(
                [
                    {"metric": {}, "value": [0, "1.5"]},
                    {"metric": {}, "value": [0, "2.5"]},
                ]
            ),
            4.0,
        )


class MetricSmokeEndToEndTests(unittest.TestCase):
    def test_smoke_passes_when_targets_metrics_and_workload_counters_move(self) -> None:
        smoke = _load_smoke_module()
        sink = TcpSink()
        render_called = {"value": False}

        def accepted_points() -> int:
            text = b"".join(sink.messages).decode("utf-8", errors="replace")
            return sum(
                1
                for line in text.splitlines()
                if line.startswith("golden.metric_smoke.")
            )

        def handler(method, path, headers, body):
            parsed = urllib.parse.urlsplit(path)
            if parsed.path == "/render":
                render_called["value"] = True
                return 200, [{"target": "sumSeries(x)", "datapoints": [[10, 0]]}]
            if parsed.path == "/api/v1/targets":
                return 200, {
                    "status": "success",
                    "data": {
                        "activeTargets": [
                            {
                                "labels": {"job": job},
                                "health": "up",
                            }
                            for job in smoke.DEFAULT_EXPECTED_JOBS
                        ]
                    },
                }
            if parsed.path == "/api/v1/query":
                expression = urllib.parse.parse_qs(parsed.query)["query"][0]
                value = 1
                if expression == "brownfield_ingest_queue_depth":
                    value = 0
                elif expression == "sum(brownfield_ingest_points_accepted_total)":
                    value = accepted_points()
                elif expression == "sum(brownfield_ingest_clickhouse_rows_written_total)":
                    value = accepted_points()
                elif "route=\"render\"" in expression:
                    if not render_called["value"]:
                        return 200, {
                            "status": "success",
                            "data": {"resultType": "vector", "result": []},
                        }
                    value = 1 if render_called["value"] else 0
                elif expression == "sum(brownfield_graphite_api_clickhouse_queries_total)":
                    value = 1 if render_called["value"] else 0
                elif "function=\"sumSeries\"" in expression:
                    if not render_called["value"]:
                        return 200, {
                            "status": "success",
                            "data": {"resultType": "vector", "result": []},
                        }
                    value = 1 if render_called["value"] else 0
                return 200, {
                    "status": "success",
                    "data": {
                        "resultType": "vector",
                        "result": [{"metric": {}, "value": [0, str(value)]}],
                    },
                }
            return 404, {"error": "not found"}

        with tempfile.TemporaryDirectory() as temp_dir:
            report_path = Path(temp_dir) / "metric-smoke.json"
            with serve_http(handler) as url:
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    code = smoke.main(
                        [
                            "--prometheus",
                            url,
                            "--carbon-host",
                            "127.0.0.1",
                            "--carbon-port",
                            str(sink.port),
                            "--render-url",
                            f"{url}/render",
                            "--wait-seconds",
                            "3",
                            "--report",
                            str(report_path),
                        ]
                    )
            sink.close()
            self.assertEqual(code, 0, output.getvalue())
            report = json.loads(report_path.read_text(encoding="utf-8"))
            self.assertEqual(report["summary"]["failed"], 0)
            ids = {check["id"] for check in report["checks"]}
            self.assertIn("metric-ingest-queue-depth", ids)
            self.assertIn("ingest-counter-moved", ids)
            self.assertIn("clickhouse-rows-counter-moved", ids)
            self.assertIn("render-workload", ids)
            self.assertIn("render-request-counter-moved", ids)
            self.assertIn("render-function-counter-moved", ids)

    def test_smoke_fails_when_an_expected_target_is_down(self) -> None:
        smoke = _load_smoke_module()

        def handler(method, path, headers, body):
            parsed = urllib.parse.urlsplit(path)
            if parsed.path == "/api/v1/targets":
                return 200, {
                    "status": "success",
                    "data": {
                        "activeTargets": [
                            {
                                "labels": {"job": job},
                                "health": "down" if job == "grafana" else "up",
                                "lastError": "connection refused" if job == "grafana" else "",
                            }
                            for job in smoke.DEFAULT_EXPECTED_JOBS
                        ]
                    },
                }
            if parsed.path == "/api/v1/query":
                return 200, {
                    "status": "success",
                    "data": {"resultType": "vector", "result": [{"metric": {}, "value": [0, "1"]}]},
                }
            return 404, {"error": "not found"}

        with serve_http(handler) as url:
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                code = smoke.main(
                    [
                        "--prometheus",
                        url,
                        "--wait-seconds",
                        "0.1",
                        "--skip-workload",
                    ]
                )
        self.assertEqual(code, 1)
        self.assertIn("scrape-targets", output.getvalue())


if __name__ == "__main__":
    unittest.main()
