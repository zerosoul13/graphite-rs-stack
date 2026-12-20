from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import struct
import sys
import tempfile
import time
import unittest
import urllib.parse
from pathlib import Path
from typing import Any, Dict, List

from tests.helpers import TcpSink, serve_http

ROOT = Path(__file__).resolve().parents[1]


def _load_module(name: str):
    scripts_dir = str(ROOT / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    if name in sys.modules:
        return sys.modules[name]
    path = ROOT / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _prom_vector(result: List[Dict[str, Any]]) -> Dict[str, Any]:
    return {"status": "success", "data": {"resultType": "vector", "result": result}}


def _scalar(value: float) -> Dict[str, Any]:
    return _prom_vector([{"metric": {}, "value": [0, str(value)]}])


class WritePathProbeTests(unittest.TestCase):
    def _run_probe(self, *, inject: bool = False, force_ingest_rejections: bool = False):
        probe = _load_module("regression_write_path")
        relay = TcpSink()
        pickler = TcpSink()
        state = {"ingest_reject_calls": 0}

        def relay_messages() -> str:
            return b"".join(relay.messages).decode("utf-8", errors="replace")

        def relay_lines() -> List[str]:
            return [line for line in relay_messages().splitlines() if line]

        def relay_rejected() -> float:
            return float(
                sum(1 for line in relay_lines() if "injected-invalid-line" in line)
            )

        def pickle_invalid() -> float:
            bad = struct.pack("!L", 5) + b"hello"
            return float(sum(1 for message in pickler.messages if message == bad))

        def pickle_valid_points() -> float:
            valid = [
                message
                for message in pickler.messages
                if b"regression.write_path.pickle." in message
            ]
            return float(len(valid) * 2)

        def handler(method: str, path: str, headers: Dict[str, str], body: bytes):
            parsed = urllib.parse.urlsplit(path)
            if parsed.path == "/render":
                target = urllib.parse.parse_qs(parsed.query)["target"][0]
                if "plaintext" in target:
                    values = [11.5, 12.5]
                elif "pickle" in target:
                    values = [21.5, 22.5]
                else:
                    values = []
                return 200, [
                    {
                        "target": target,
                        "datapoints": [[value, 1000 + index] for index, value in enumerate(values)],
                    }
                ]
            if parsed.path == "/api/v1/query":
                expression = urllib.parse.parse_qs(parsed.query)["query"][0]
                if expression == "sum(carbon_relay_points_rejected_total{job=\"carbon-relay-rs\"})":
                    return 200, _scalar(relay_rejected())
                if expression == "sum(brownfield_ingest_points_rejected_total{job=\"go-carbon-rs\"})":
                    state["ingest_reject_calls"] += 1
                    if force_ingest_rejections and state["ingest_reject_calls"] > 1:
                        return 200, _scalar(1)
                    return 200, _scalar(pickle_invalid())
                if expression == "sum(carbon_relay_points_accepted_total{job=\"carbon-relay-rs\"})":
                    accepted = len(relay_lines()) - relay_rejected()
                    return 200, _scalar(accepted)
                if expression == "sum(brownfield_ingest_points_accepted_total{job=\"go-carbon-rs\"})":
                    accepted = (len(relay_lines()) - relay_rejected()) + pickle_valid_points()
                    return 200, _scalar(accepted)
                if expression == "sum(brownfield_ingest_clickhouse_rows_written_total{job=\"go-carbon-rs\"})":
                    rows = (len(relay_lines()) - relay_rejected()) + pickle_valid_points()
                    return 200, _scalar(rows)
                if expression == "sum(carbon_relay_points_sent_total{job=\"carbon-relay-rs\"})":
                    return 200, _scalar(len(relay_lines()) - relay_rejected())
                if expression == "carbon_relay_points_rejected_total{job=\"carbon-relay-rs\"}":
                    return 200, _prom_vector(
                        [
                            {
                                "metric": {"protocol": "plaintext", "reason": "invalid"},
                                "value": [0, str(relay_rejected())],
                            }
                        ]
                    )
                if expression == "brownfield_ingest_points_rejected_total{job=\"go-carbon-rs\"}":
                    return 200, _prom_vector(
                        [
                            {
                                "metric": {"reason": "parse"},
                                "value": [0, str(pickle_invalid())],
                            }
                        ]
                    )
                return 200, _scalar(0)
            return 404, {"error": "not found"}

        try:
            with serve_http(handler) as url, tempfile.TemporaryDirectory() as temp_dir:
                report_path = Path(temp_dir) / "write-path.json"
                args = [
                    "--prometheus",
                    url,
                    "--carbon-host",
                    "127.0.0.1",
                    "--carbon-port",
                    str(relay.port),
                    "--pickle-port",
                    str(pickler.port),
                    "--render-url",
                    f"{url}/render",
                    "--wait-seconds",
                    "3",
                    "--settle-seconds",
                    "0",
                    "--post-settle-seconds",
                    "0",
                    "--report",
                    str(report_path),
                ]
                if inject:
                    args.append("--inject-rejections")
                with contextlib.redirect_stdout(io.StringIO()):
                    code = probe.main(args)
                report = json.loads(report_path.read_text(encoding="utf-8"))
                return code, report, relay.messages, pickler.messages
        finally:
            relay.close()
            pickler.close()

    def test_green_write_path_has_zero_rejections_and_renders_both_protocols(self) -> None:
        code, report, relay_messages, pickle_messages = self._run_probe()
        self.assertEqual(code, 0, json.dumps(report, indent=2))
        self.assertEqual(report["status"], "passed")
        self.assertEqual(report["summary"]["failed"], 0)
        self.assertEqual(report["deltas"]["relay_rejected"], 0)
        self.assertEqual(report["deltas"]["ingest_rejected"], 0)
        self.assertGreaterEqual(report["deltas"]["ingest_accepted"], 4)
        self.assertGreaterEqual(report["deltas"]["rows_written"], 4)
        self.assertEqual(len(relay_messages), 1)
        self.assertIn(b"regression.write_path.plaintext.", relay_messages[0])
        self.assertEqual(len(pickle_messages), 1)
        self.assertIn(b"regression.write_path.pickle.", pickle_messages[0])
        ids = {check["id"] for check in report["checks"]}
        self.assertIn("write-path-relay-rejections", ids)
        self.assertIn("write-path-ingest-rejections", ids)
        self.assertIn("write-path-render-plaintext", ids)
        self.assertIn("write-path-render-pickle", ids)

    def test_injected_malformed_payloads_fail_with_real_rejection_deltas(self) -> None:
        code, report, relay_messages, pickle_messages = self._run_probe(inject=True)
        self.assertEqual(code, 1)
        self.assertEqual(report["status"], "failed")
        self.assertEqual(report["injected_fault"], "malformed-plaintext-and-pickle")
        self.assertEqual(report["deltas"]["relay_rejected"], 1)
        self.assertEqual(report["deltas"]["ingest_rejected"], 1)
        checks = {check["id"]: check for check in report["checks"]}
        self.assertEqual(checks["write-path-relay-rejections"]["status"], "failed")
        self.assertEqual(checks["write-path-ingest-rejections"]["status"], "failed")
        self.assertIn(b"injected-invalid-line", b"".join(relay_messages))
        bad_frame = struct.pack("!L", 5) + b"hello"
        self.assertIn(bad_frame, pickle_messages)

    def test_rejection_counter_movement_alone_turns_probe_red(self) -> None:
        code, report, _, _ = self._run_probe(force_ingest_rejections=True)
        self.assertEqual(code, 1)
        checks = {check["id"]: check for check in report["checks"]}
        self.assertEqual(checks["write-path-relay-rejections"]["status"], "passed")
        self.assertEqual(checks["write-path-ingest-rejections"]["status"], "failed")
        self.assertEqual(report["deltas"]["ingest_rejected"], 1)


class BroadQueryProbeTests(unittest.TestCase):
    def _run_probe(
        self,
        *,
        series_count: int = 5,
        budget: float = 5.0,
        render_series: int | None = None,
        render_delay: float = 0.0,
    ):
        probe = _load_module("regression_broad_query")
        sink = TcpSink()
        render_series = series_count if render_series is None else render_series
        state = {"render_requests": 0, "render_targets": []}

        def handler(method: str, path: str, headers: Dict[str, str], body: bytes):
            parsed = urllib.parse.urlsplit(path)
            if parsed.path in ("/", ""):
                total_lines = sum(
                    len(message.decode("utf-8", errors="replace").splitlines())
                    for message in sink.messages
                )
                return 200, str(total_lines)
            if parsed.path == "/render":
                state["render_requests"] += 1
                query = urllib.parse.parse_qs(parsed.query)
                state["render_targets"].append(query["target"][0])
                if render_delay:
                    time.sleep(render_delay)
                return 200, [
                    {
                        "target": f"series-{index}",
                        "datapoints": [[float(index), 1000], [float(index), 1060]],
                    }
                    for index in range(render_series)
                ]
            if parsed.path == "/api/v1/query":
                return 200, _prom_vector([])
            return 404, {"error": "not found"}

        try:
            with serve_http(handler) as url, tempfile.TemporaryDirectory() as temp_dir:
                report_path = Path(temp_dir) / "broad-query.json"
                with contextlib.redirect_stdout(io.StringIO()):
                    code = probe.main(
                        [
                            "--prometheus",
                            url,
                            "--clickhouse-url",
                            url,
                            "--carbon-host",
                            "127.0.0.1",
                            "--carbon-port",
                            str(sink.port),
                            "--render-url",
                            f"{url}/render",
                            "--series-count",
                            str(series_count),
                            "--budget-seconds",
                            str(budget),
                            "--wait-seconds",
                            "3",
                            "--trials",
                            "1",
                            "--report",
                            str(report_path),
                        ]
                    )
                report = json.loads(report_path.read_text(encoding="utf-8"))
                return code, report, state, sink.messages
        finally:
            sink.close()

    def test_broad_query_passes_inside_budget_with_every_series(self) -> None:
        code, report, state, messages = self._run_probe(series_count=5, budget=5.0)
        self.assertEqual(code, 0, json.dumps(report, indent=2))
        self.assertEqual(report["status"], "passed")
        self.assertEqual(report["summary"]["failed"], 0)
        self.assertEqual(report["attempts"][0]["series"], 5)
        self.assertLessEqual(report["max_duration_seconds"], 5.0)
        self.assertEqual(state["render_requests"], 1)
        self.assertIn("regression.broad.", state["render_targets"][0])
        self.assertTrue(state["render_targets"][0].endswith(".*.value"))
        lines = b"".join(messages).decode("utf-8").splitlines()
        self.assertEqual(len(lines), 10)
        self.assertTrue(all(line.startswith("regression.broad.") for line in lines))

    def test_slow_broad_query_exceeding_budget_fails(self) -> None:
        code, report, _, _ = self._run_probe(
            series_count=5, budget=0.05, render_delay=0.15
        )
        self.assertEqual(code, 1)
        checks = {check["id"]: check for check in report["checks"]}
        self.assertEqual(checks["broad-query-budget"]["status"], "failed")
        self.assertGreater(report["max_duration_seconds"], 0.05)

    def test_missing_series_fails_even_inside_budget(self) -> None:
        code, report, _, _ = self._run_probe(
            series_count=5, budget=5.0, render_series=3
        )
        self.assertEqual(code, 1)
        checks = {check["id"]: check for check in report["checks"]}
        self.assertEqual(checks["broad-query-series-count"]["status"], "failed")
        self.assertEqual(checks["broad-query-budget"]["status"], "passed")


if __name__ == "__main__":
    unittest.main()
