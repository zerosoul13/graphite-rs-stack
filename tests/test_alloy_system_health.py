"""Static and unit checks for BRO-189 Alloy + system-health observability."""

from __future__ import annotations

import importlib.util
import json
import os
import re
import socket
import sys
import tempfile
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock

from tests.helpers import serve_http

ROOT = Path(__file__).resolve().parents[1]


def _load_script(name: str, filename: str):
    scripts_dir = str(ROOT / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    path = ROOT / "scripts" / filename
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _load_verify():
    return _load_script("stack_verify_alloy", "verify.py")


def _load_metric_smoke():
    return _load_script("metric_smoke_alloy", "metric_smoke.py")


class AlloyBaseStackConfigTests(unittest.TestCase):
    def setUp(self) -> None:
        self.compose = (ROOT / "compose.yaml").read_text(encoding="utf-8")
        self.alloy = (ROOT / "deploy/alloy/config.alloy").read_text(encoding="utf-8")
        self.prometheus = (ROOT / "deploy/prometheus/prometheus.yml").read_text(
            encoding="utf-8"
        )

    def test_compose_runs_pinned_localhost_bound_alloy(self) -> None:
        self.assertIn("  alloy:\n", self.compose)
        for token in (
            "image: docker.io/grafana/alloy:v1.23.0",
            '"127.0.0.1:12345:12345"',
            "--server.http.listen-addr=0.0.0.0:12345",
            "./deploy/alloy/config.alloy:/etc/alloy/config.alloy:ro,Z",
            "alloy-data:/var/lib/alloy/data",
            "/:/rootfs:ro",
            "/proc:/host/proc:ro",
            "/sys:/sys:ro",
            "/run:/run:ro",
            "CONTAINER_SOCKET: ${CONTAINER_SOCKET:-unix:///var/run/docker.sock}",
            "healthcheck:",
            "depends_on:",
        ):
            self.assertIn(token, self.compose)
        self.assertIn("\nvolumes:\n  alloy-data:\n", self.compose)

    def test_alloy_config_collects_host_process_container_and_stack(self) -> None:
        for token in (
            "prometheus.exporter.unix",
            'rootfs_path = "/rootfs"',
            'procfs_path = "/host/proc"',
            'sysfs_path  = "/sys"',
            "prometheus.exporter.process",
            "prometheus.exporter.cadvisor",
            'docker_host                = sys.env("CONTAINER_SOCKET")',
            "prometheus.remote_write",
            'url = "http://prometheus:9090/api/v1/write"',
            'job_name        = "alloy-host"',
            'job_name        = "alloy-processes"',
            'job_name        = "alloy-containers"',
            'job_name        = "alloy-rust-stack"',
            "carbon-relay:9110",
            "ingest:9100",
            "graphite-api:9112",
            "graphite-web-exporter:9113",
            "clickhouse:9363",
        ):
            self.assertIn(token, self.alloy)
        for group in (
            "go-carbon-rs",
            "carbon-relay-rs",
            "graphite-api-rs",
            "graphite-web",
            "graphite-web-exporter",
            "clickhouse",
            "prometheus",
            "grafana",
            "alloy",
        ):
            self.assertRegex(self.alloy, rf'name\s+=\s+"{re.escape(group)}"')
        self.assertNotIn("loki.", self.alloy)

    def test_prometheus_keeps_contract_jobs_and_adds_alloy_job(self) -> None:
        for job in (
            "prometheus",
            "carbon-relay-rs",
            "go-carbon-rs",
            "graphite-api-rs",
            "clickhouse",
            "graphite-web",
            "grafana",
        ):
            self.assertIn(f"  - job_name: {job}\n", self.prometheus)
        self.assertIn("  - job_name: alloy\n", self.prometheus)
        self.assertIn('targets: ["alloy:12345"]', self.prometheus)


class SystemHealthDashboardTests(unittest.TestCase):
    def setUp(self) -> None:
        self.verify = _load_verify()
        self.dashboard = json.loads(
            (ROOT / "deploy/grafana/dashboards/system-health.json").read_text(
                encoding="utf-8"
            )
        )

    def test_repository_dashboard_passes_validation(self) -> None:
        self.assertEqual(
            [], self.verify.system_health_dashboard_problems(self.dashboard)
        )
        self.assertEqual("system-health", self.dashboard["uid"])
        self.assertEqual("now-30m", self.dashboard["time"]["from"])
        self.assertEqual("10s", self.dashboard["refresh"])

    def test_datasource_variable_wiring_and_no_hardcoded_uid(self) -> None:
        serialized = json.dumps(self.dashboard)
        self.assertNotIn('"uid": "prometheus"', serialized)
        problems = self.verify.prometheus_datasource_wiring_problems(self.dashboard)
        self.assertEqual([], problems)
        hardcoded = json.loads(serialized)
        for panel in hardcoded["panels"]:
            if panel.get("targets"):
                panel["targets"][0]["datasource"]["uid"] = "prometheus"
                break
        self.assertTrue(
            self.verify.prometheus_datasource_wiring_problems(hardcoded)
        )
        missing_variable = json.loads(serialized)
        missing_variable["templating"]["list"] = []
        self.assertTrue(
            self.verify.prometheus_datasource_wiring_problems(missing_variable)
        )

    def test_container_panels_are_identifiable_for_honest_skips(self) -> None:
        container_panels = [
            panel
            for panel in self.dashboard["panels"]
            if self.verify.panel_uses_container_metrics(panel)
        ]
        self.assertEqual(2, len(container_panels))
        for panel in container_panels:
            self.assertIn("Container", panel["title"])

    def test_query_substitutes_resolved_prometheus_datasource_uid(self) -> None:
        captured: dict[str, object] = {}

        def handler(method, path, headers, body):
            captured["payload"] = json.loads(body.decode("utf-8"))
            return 200, {
                "results": {
                    "A": {
                        "status": 200,
                        "frames": [
                            {
                                "data": {
                                    "values": [[1], [1.0]],
                                }
                            }
                        ],
                    }
                }
            }

        panel = {
            "datasource": {"type": "prometheus", "uid": "${datasource}"},
            "targets": [
                {
                    "refId": "A",
                    "datasource": {"type": "prometheus", "uid": "${datasource}"},
                    "expr": 'up{job="alloy"}',
                }
            ],
        }
        with serve_http(handler) as url:
            problems = self.verify.query_grafana_panel(
                url,
                {},
                "prometheus",
                panel,
                "now-30m",
                "now",
                datasource_uid="prometheus",
            )
        self.assertEqual([], problems)
        query = captured["payload"]["queries"][0]  # type: ignore[index]
        self.assertEqual(
            {"type": "prometheus", "uid": "prometheus"}, query["datasource"]
        )

    def test_unresolved_datasource_reports_problem(self) -> None:
        panel = {
            "datasource": {"type": "prometheus", "uid": "${datasource}"},
            "targets": [
                {
                    "refId": "A",
                    "datasource": {"type": "prometheus", "uid": "${datasource}"},
                    "expr": 'up{job="alloy"}',
                }
            ],
        }
        problems = self.verify.query_grafana_panel(
            "http://127.0.0.1:1",
            {},
            "prometheus",
            panel,
            "now-30m",
            "now",
            datasource_uid=None,
        )
        self.assertTrue(problems)
        self.assertIn("unresolved", problems[0])


class AlloyVerificationConfigTests(unittest.TestCase):
    def test_verify_and_metric_smoke_expect_alloy(self) -> None:
        verify = _load_verify()
        self.assertEqual(
            (
                "prometheus",
                "carbon-relay-rs",
                "go-carbon-rs",
                "graphite-api-rs",
                "clickhouse",
                "graphite-web",
                "grafana",
                "alloy",
            ),
            verify.EXPECTED_PROMETHEUS_JOBS,
        )
        self.assertEqual(7, len(verify.CONTRACT_PROMETHEUS_JOBS))
        self.assertEqual("system-health", verify.SYSTEM_HEALTH_DASHBOARD_UID)
        smoke = _load_metric_smoke()
        self.assertIn("alloy", smoke.DEFAULT_EXPECTED_JOBS)
        self.assertEqual(7, len(smoke.DEFAULT_EXPECTED_JOBS) - 1)
        expressions = "\n".join(expr for _, expr in smoke.PRESENCE_QUERIES)
        for needle in (
            'up{job="alloy"}',
            "alloy-host",
            "alloy-processes",
            "alloy-containers",
            "alloy-rust-stack",
            "node_cpu_seconds_total",
            "namedprocess_namegroup_cpu_seconds_total",
            "namedprocess_namegroup_memory_bytes",
        ):
            self.assertIn(needle, expressions)
        target = json.loads(
            (ROOT / "targets/graphite-rs-stack.json").read_text(encoding="utf-8")
        )
        self.assertIn("alloy", target["prometheus"]["expected_jobs"])
        self.assertEqual(8, len(target["prometheus"]["expected_jobs"]))
        ready_urls = [entry.get("url") for entry in target["lifecycle"]["ready"]]
        self.assertIn("http://127.0.0.1:12345/-/ready", ready_urls)

    def test_ready_and_stacklib_include_alloy(self) -> None:
        stacklib = (ROOT / "scripts/stacklib.py").read_text(encoding="utf-8")
        ready = (ROOT / "scripts/ready.py").read_text(encoding="utf-8")
        self.assertIn('"alloy": env("ALLOY_URL", "http://127.0.0.1:12345")', stacklib)
        self.assertIn('urls["alloy"] + "/-/ready"', ready)

    def test_container_metrics_detection_honors_overrides_and_socket(self) -> None:
        verify = _load_verify()
        smoke = _load_metric_smoke()
        with mock.patch.dict(os.environ, {"ALLOY_CONTAINER_METRICS": "1"}):
            self.assertTrue(verify.alloy_container_metrics_expected())
            self.assertTrue(smoke.alloy_container_metrics_expected())
        with mock.patch.dict(os.environ, {"ALLOY_CONTAINER_METRICS": "0"}):
            self.assertFalse(verify.alloy_container_metrics_expected())
            self.assertFalse(smoke.alloy_container_metrics_expected())
        with tempfile.TemporaryDirectory() as tmp:
            sock_path = str(Path(tmp) / "container.sock")
            server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                server.bind(sock_path)
                env = {
                    "ALLOY_CONTAINER_METRICS": "",
                    "CONTAINER_SOCKET": f"unix://{sock_path}",
                    "XDG_RUNTIME_DIR": tmp,
                }
                with mock.patch.dict(os.environ, env):
                    self.assertTrue(verify.alloy_container_metrics_expected())
                    self.assertTrue(smoke.alloy_container_metrics_expected())
            finally:
                server.close()

    def test_workflows_wire_rootless_podman_socket_and_readbacks(self) -> None:
        rootless = (ROOT / ".github/workflows/rootless-podman.yml").read_text(
            encoding="utf-8"
        )
        conformance = (ROOT / ".github/workflows/conformance.yml").read_text(
            encoding="utf-8"
        )
        for token in (
            "podman system service --timeout 0",
            "CONTAINER_SOCKET=",
            "make up COMPOSE=\"podman-compose\"",
            "make verify",
            "make metric-smoke",
            "127.0.0.1:12345/-/ready",
        ):
            self.assertIn(token, rootless)
        self.assertIn("127.0.0.1:12345/-/ready", conformance)
        self.assertIn("make demo COMPOSE=\"docker compose\"", conformance)
        self.assertIn("make metric-smoke", conformance)


if __name__ == "__main__":
    unittest.main()
