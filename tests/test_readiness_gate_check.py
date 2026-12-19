from __future__ import annotations

import importlib.util
import json
import os
import re
import sys
import unittest
import urllib.parse
from pathlib import Path
from typing import Any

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


def _scenario_handler(
    gate,
    state: dict[str, Any],
    readyz_calls: dict[str, list[bool]],
    service: str,
    api_stays_green: bool,
):
    def handler(method, path, headers, body):
        parsed = urllib.parse.urlsplit(path)
        if parsed.path == "/readyz":
            readyz_calls[service].append(
                state["clickhouse"] == "running" and state["table_present"]
            )
            if service == "graphite_api" and api_stays_green:
                return 200, "ready"
            if state["clickhouse"] != "running":
                return 503, "not ready: ClickHouse unavailable: connection refused"
            if not state["table_present"]:
                return 503, "not ready: ClickHouse unavailable: Unknown table 'graphite.metrics'"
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
        if parsed.path == "/api/datasources/proxy/uid/graphite/tags/autoComplete/tags":
            return 200, ["host", "name", "region"]
        if parsed.path == "/api/datasources/proxy/uid/graphite/tags/autoComplete/values":
            prefix = urllib.parse.parse_qs(parsed.query).get("valuePrefix", [""])[0]
            return 200, [prefix] if prefix else []
        return 404, {"error": "not found"}

    return handler


def _run_gate_scenario(
    gate,
    *,
    api_stays_green: bool = False,
    relay_stays_green: bool = False,
    timeout: float = 4.0,
) -> dict[str, Any]:
    sink = TcpSink()
    state = {
        "clickhouse": "running",
        "table_present": True,
        "ingest_running": True,
    }
    compose_events: list[tuple[str, ...]] = []
    readyz_calls: dict[str, list[bool]] = {"ingest": [], "graphite_api": []}

    def relay_handler(method, path, headers, body):
        parsed = urllib.parse.urlsplit(path)
        if parsed.path == "/readyz":
            if state["ingest_running"] or relay_stays_green:
                return 200, "ok"
            return 503, "not ready: storage_ingest_2003: destination disconnected"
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
            healthy = clickhouse_ok and state["table_present"]
            entries = []
            for service in gate.EXPECTED_SERVICES:
                if service == "clickhouse":
                    health = "healthy" if clickhouse_ok else ""
                elif service == "ingest":
                    if not state["ingest_running"]:
                        health = ""
                    else:
                        health = "healthy" if healthy else "unhealthy"
                elif service == "carbon-relay":
                    health = "healthy" if state["ingest_running"] else "unhealthy"
                elif service in ("graphite-api", "graphite-web"):
                    health = "healthy" if healthy else "unhealthy"
                else:
                    health = "healthy"
                entries.append({"Service": service, "Health": health})
            return gate.subprocess.CompletedProcess(
                args, 0, json.dumps(entries), ""
            )
        return gate.subprocess.CompletedProcess(args, 0, "", "")

    env_keys = (
        "CLICKHOUSE_URL",
        "INGEST_URL",
        "CARBON_RELAY_URL",
        "GRAPHITE_API_URL",
        "GRAFANA_URL",
        "CLICKHOUSE_DATABASE",
        "CLICKHOUSE_TABLE",
        "CARBON_HOST",
        "CARBON_PORT",
    )
    previous = {key: os.environ.get(key) for key in env_keys}
    original_compose_run = gate.compose_run
    result = None
    error: Exception | None = None
    checks: list[dict[str, object]] = []
    try:
        with serve_http(
            _scenario_handler(gate, state, readyz_calls, "ingest", False)
        ) as ingest_url:
            with serve_http(
                _scenario_handler(
                    gate, state, readyz_calls, "graphite_api", api_stays_green
                )
            ) as api_url:
                with serve_http(relay_handler) as relay_url:
                    os.environ.update(
                        {
                            "CLICKHOUSE_URL": ingest_url,
                            "INGEST_URL": ingest_url,
                            "CARBON_RELAY_URL": relay_url,
                            "GRAPHITE_API_URL": api_url,
                            "GRAFANA_URL": api_url,
                            "CLICKHOUSE_DATABASE": "graphite",
                            "CLICKHOUSE_TABLE": "metrics",
                            "CARBON_HOST": "127.0.0.1",
                            "CARBON_PORT": str(sink.port),
                        }
                    )
                    gate.compose_run = fake_compose_run
                    try:
                        result = gate.execute_gate(
                            "docker compose", "-f compose.yaml", timeout, True, checks
                        )
                    except gate.GateError as exc:
                        error = exc
    finally:
        gate.compose_run = original_compose_run
        sink.close()
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    return {
        "result": result,
        "error": error,
        "checks": checks,
        "compose_events": compose_events,
        "readyz_calls": readyz_calls,
        "sink_messages": len(sink.messages),
    }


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
        scenario = _run_gate_scenario(gate)

        self.assertIsNone(scenario["result"])
        self.assertIsNone(scenario["error"])
        checks = scenario["checks"]
        ids = [check["id"] for check in checks]
        self.assertEqual(
            ids,
            [
                "baseline-healthy",
                "baseline-graphite-api-ready",
                "clickhouse-outage-unhealthy",
                "clickhouse-outage-recovery",
                "write-path-unhealthy",
                "write-path-api-unhealthy",
                "write-path-recovery",
                "write-path-api-recovery",
                "relay-destination-outage-unhealthy",
                "relay-destination-outage-recovery",
                "recovery-ingestion",
                "recovery-all-healthy",
            ],
        )
        self.assertTrue(all(check["status"] == "passed" for check in checks))
        checks_by_id = {check["id"]: check for check in checks}
        self.assertIn(
            "container health unhealthy",
            checks_by_id["write-path-api-unhealthy"]["detail"],
        )
        self.assertIn(
            "container health healthy",
            checks_by_id["write-path-api-recovery"]["detail"],
        )
        self.assertIn(
            "carbon-relay /readyz HTTP 503",
            checks_by_id["relay-destination-outage-unhealthy"]["detail"],
        )
        self.assertIn(
            "container health unhealthy",
            checks_by_id["relay-destination-outage-unhealthy"]["detail"],
        )
        self.assertIn(
            "container health healthy",
            checks_by_id["relay-destination-outage-recovery"]["detail"],
        )
        # Both readiness endpoints must be observed ready at baseline, failing
        # during the metrics-table fault, and ready again after recovery.
        for service in ("ingest", "graphite_api"):
            calls = scenario["readyz_calls"][service]
            self.assertIn(True, calls, f"{service} never observed ready")
            self.assertIn(False, calls, f"{service} never observed not-ready")
            self.assertTrue(calls[-1], f"{service} not re-probed ready after recovery")
        self.assertIn(("stop", "clickhouse"), scenario["compose_events"])
        self.assertIn(("start", "clickhouse"), scenario["compose_events"])
        self.assertIn(("stop", "ingest"), scenario["compose_events"])
        self.assertIn(("start", "ingest"), scenario["compose_events"])
        self.assertEqual(scenario["sink_messages"], 1)

    def test_gate_fails_if_graphite_api_readyz_stays_green_during_table_fault(self) -> None:
        gate = _load_gate_module()
        scenario = _run_gate_scenario(gate, api_stays_green=True, timeout=0.2)

        self.assertIsNone(scenario["result"])
        error = scenario["error"]
        self.assertIsNotNone(error)
        self.assertIn("graphite-api /readyz did not return HTTP 503", str(error))

    def test_gate_fails_if_relay_readyz_stays_green_during_destination_outage(self) -> None:
        gate = _load_gate_module()
        scenario = _run_gate_scenario(gate, relay_stays_green=True, timeout=0.2)

        self.assertIsNone(scenario["result"])
        error = scenario["error"]
        self.assertIsNotNone(error)
        self.assertIn("carbon-relay /readyz did not return HTTP 503", str(error))


if __name__ == "__main__":
    unittest.main()
