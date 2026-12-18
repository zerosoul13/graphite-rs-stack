from __future__ import annotations

import importlib.util
import json
import os
import re
import sys
import unittest
import urllib.parse
from pathlib import Path

from tests.helpers import TcpSink, serve_http

ROOT = Path(__file__).resolve().parents[1]


def _load_gate_module():
    scripts_dir = str(ROOT / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    path = ROOT / "scripts" / "readiness_gate_check.py"
    spec = importlib.util.spec_from_file_location("readiness_gate_check", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class ReadinessGateUnitTests(unittest.TestCase):
    def test_expected_services_match_compose_services(self) -> None:
        gate = _load_gate_module()
        services = []
        in_services = False
        for line in (ROOT / "compose.yaml").read_text(encoding="utf-8").splitlines():
            if line.strip() == "services:":
                in_services = True
                continue
            if not in_services:
                continue
            if line and not line.startswith((" ", "#")):
                break
            match = re.match(r"^  ([A-Za-z0-9_-]+):\s*$", line)
            if match:
                services.append(match.group(1))
        self.assertEqual(set(services), set(gate.EXPECTED_SERVICES))

    def test_parse_compose_ps_json_accepts_array_and_json_lines(self) -> None:
        gate = _load_gate_module()
        array_text = json.dumps(
            [
                {"Service": "ingest", "Health": "healthy"},
                {"Service": "clickhouse", "Health": "unhealthy"},
            ]
        )
        self.assertEqual(
            gate.parse_compose_ps_json(array_text),
            [
                {"Service": "ingest", "Health": "healthy"},
                {"Service": "clickhouse", "Health": "unhealthy"},
            ],
        )
        lines_text = "\n".join(
            [
                json.dumps({"Service": "ingest", "Health": "healthy"}),
                json.dumps({"Service": "clickhouse", "Health": "starting"}),
            ]
        )
        parsed = gate.parse_compose_ps_json(lines_text)
        self.assertEqual([item["Service"] for item in parsed], ["ingest", "clickhouse"])
        self.assertEqual(gate.parse_compose_ps_json(""), [])

    def test_compose_health_normalizes_service_health_values(self) -> None:
        gate = _load_gate_module()
        result = gate.subprocess.CompletedProcess(
            args=[],
            returncode=0,
            stdout=json.dumps(
                [{"Service": "ingest", "Health": "Healthy"}]
            ),
            stderr="",
        )
        original = gate.compose_run
        gate.compose_run = lambda *args, **kwargs: result
        try:
            self.assertEqual(
                gate.compose_health("docker compose", "-f compose.yaml"),
                {"ingest": "healthy"},
            )
        finally:
            gate.compose_run = original

    def test_gate_simulates_outage_table_loss_and_recovery(self) -> None:
        gate = _load_gate_module()
        sink = TcpSink()
        state = {
            "clickhouse": "running",
            "table_present": True,
            "ingest_running": True,
        }
        compose_events: list[tuple[str, ...]] = []

        def handler(method, path, headers, body):
            parsed = urllib.parse.urlsplit(path)
            if parsed.path == "/readyz":
                if state["clickhouse"] != "running":
                    return 503, "not ready: ClickHouse unavailable: connection refused"
                if not state["table_present"]:
                    return 503, "not ready: ClickHouse unavailable: Unknown table 'graphite.metrics'"
                if not state["ingest_running"]:
                    return 503, "not ready: ingest stopped"
                return 200, "ready"
            if parsed.path in ("/", ""):
                sql = body.decode("utf-8", errors="replace")
                if sql.startswith("RENAME TABLE"):
                    state["table_present"] = "TO `graphite`.`metrics`" in sql
                    return 200, "Ok.\n"
                if not state["table_present"]:
                    return 404, "Code: 60. Unknown table 'graphite.metrics'"
                match = re.search(r"metric = '([^']+)'", sql)
                if not match:
                    return 200, ""
                bounds = [int(value) for value in re.findall(r"toDateTime\((\d+)\)", sql)]
                lo = bounds[0]
                rows = [
                    {"ts": lo + 60, "value": 11.0},
                    {"ts": lo + 120, "value": 22.0},
                    {"ts": lo + 180, "value": 33.5},
                ]
                return 200, "".join(json.dumps(row) + "\n" for row in rows)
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
            return 404, {"error": "not found"}

        def relay_handler(method, path, headers, body):
            parsed = urllib.parse.urlsplit(path)
            if parsed.path == "/readyz":
                if not state["ingest_running"]:
                    return 503, "not ready: storage_ingest_2003: destination disconnected"
                return 200, "ok"
            if parsed.path in ("/health", "/healthz"):
                return 200, "ok"
            return 404, "not found"

        def fake_compose_run(compose_cmd, compose_files, args, timeout=120.0):
            compose_events.append(tuple(args))
            if args == ["stop", "clickhouse"]:
                state["clickhouse"] = "stopped"
                return gate.subprocess.CompletedProcess(args, 0, "", "")
            if args == ["start", "clickhouse"]:
                state["clickhouse"] = "running"
                return gate.subprocess.CompletedProcess(args, 0, "", "")
            if args == ["stop", "ingest"]:
                state["ingest_running"] = False
                return gate.subprocess.CompletedProcess(args, 0, "", "")
            if args == ["start", "ingest"]:
                state["ingest_running"] = True
                return gate.subprocess.CompletedProcess(args, 0, "", "")
            if args == ["ps", "--format", "json"]:
                clickhouse_ok = state["clickhouse"] == "running"
                ingest_ok = (
                    clickhouse_ok
                    and state["table_present"]
                    and state["ingest_running"]
                )
                entries = []
                for service in gate.EXPECTED_SERVICES:
                    if service == "clickhouse":
                        health = "healthy" if clickhouse_ok else ""
                    elif service == "ingest":
                        if not state["ingest_running"]:
                            health = ""
                        else:
                            health = "healthy" if ingest_ok else "unhealthy"
                    elif service == "carbon-relay":
                        health = "healthy" if state["ingest_running"] else "unhealthy"
                    elif service in ("graphite-api", "graphite-web"):
                        health = (
                            "healthy"
                            if clickhouse_ok and state["table_present"]
                            else "unhealthy"
                        )
                    else:
                        health = "healthy"
                    entries.append({"Service": service, "Health": health})
                return gate.subprocess.CompletedProcess(
                    args, 0, json.dumps(entries), ""
                )
            return gate.subprocess.CompletedProcess(args, 0, "", "")

        env = {
            "CLICKHOUSE_URL": "URL",
            "INGEST_URL": "URL",
            "CARBON_RELAY_URL": "URL",
            "GRAPHITE_API_URL": "URL",
            "GRAFANA_URL": "URL",
            "CLICKHOUSE_DATABASE": "graphite",
            "CLICKHOUSE_TABLE": "metrics",
            "CARBON_HOST": "127.0.0.1",
            "CARBON_PORT": str(sink.port),
        }
        previous = {key: os.environ.get(key) for key in env}
        original_compose_run = gate.compose_run
        try:
            with serve_http(handler) as url, serve_http(relay_handler) as relay_url:
                os.environ.update(
                    {
                        key: url
                        for key in env
                        if key.endswith("_URL") and key != "CARBON_RELAY_URL"
                    }
                )
                os.environ.update(
                    {
                        "CARBON_RELAY_URL": relay_url,
                        "CLICKHOUSE_DATABASE": "graphite",
                        "CLICKHOUSE_TABLE": "metrics",
                        "CARBON_HOST": "127.0.0.1",
                        "CARBON_PORT": str(sink.port),
                    }
                )
                gate.compose_run = fake_compose_run
                checks: list[dict[str, object]] = []
                result = gate.execute_gate(
                    "docker compose", "-f compose.yaml", 5.0, True, checks
                )
        finally:
            gate.compose_run = original_compose_run
            sink.close()
            for key, value in previous.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value

        self.assertIsNone(result)
        ids = [check["id"] for check in checks]
        self.assertEqual(
            ids,
            [
                "baseline-healthy",
                "clickhouse-outage-unhealthy",
                "clickhouse-outage-recovery",
                "write-path-unhealthy",
                "write-path-recovery",
                "relay-destination-outage-unhealthy",
                "relay-destination-outage-recovery",
                "recovery-ingestion",
                "recovery-all-healthy",
            ],
        )
        self.assertTrue(all(check["status"] == "passed" for check in checks))
        self.assertIn(("stop", "clickhouse"), compose_events)
        self.assertIn(("start", "clickhouse"), compose_events)
        self.assertIn(("stop", "ingest"), compose_events)
        self.assertIn(("start", "ingest"), compose_events)
        self.assertEqual(len(sink.messages), 1)


if __name__ == "__main__":
    unittest.main()
