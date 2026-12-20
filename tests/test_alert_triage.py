from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List

from tests.helpers import serve_http

ROOT = Path(__file__).resolve().parents[1]


def _load_scripts_module(name: str):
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


def _alertmanager_payload(alerts: List[Dict[str, Any]]) -> Dict[str, Any]:
    return {
        "version": "4",
        "groupKey": "{}:{alertname=\"GraphiteIngestRejections\"}",
        "truncatedAlerts": 0,
        "status": "firing",
        "receiver": "defect-triage",
        "groupLabels": {"alertname": "GraphiteIngestRejections"},
        "commonLabels": {},
        "commonAnnotations": {},
        "externalURL": "http://alertmanager:9093",
        "alerts": alerts,
    }


def _firing_alert(
    alertname: str = "GraphiteIngestRejections",
    severity: str = "S2",
    route: str = "fix-task",
    component: str = "go-carbon-rs",
    summary: str = "go-carbon-rs is rejecting ingest points",
) -> Dict[str, Any]:
    return {
        "status": "firing",
        "labels": {
            "alertname": alertname,
            "severity": severity,
            "route": route,
            "component": component,
            "signal": "ingest_rejections",
        },
        "annotations": {
            "summary": summary,
            "description": "brownfield_ingest_points_rejected_total is increasing",
            "expected": "ingest rejection rate is 0 on the golden path",
            "value": "0.0033333333333333335 points/s",
        },
        "startsAt": "2026-12-20T14:00:00Z",
        "endsAt": "0001-01-01T00:00:00Z",
        "generatorURL": "http://prometheus:9090/graph?g0.expr=up",
        "fingerprint": "abc123",
    }


class FakeGitHub:
    def __init__(self) -> None:
        self.labels: List[Dict[str, Any]] = []
        self.issues: List[Dict[str, Any]] = []
        self.comments: List[Dict[str, Any]] = []
        self.requests: List[Dict[str, Any]] = []

    def handler(self, method: str, path: str, headers: Dict[str, str], body: bytes):
        parsed = path.split("?", 1)[0]
        payload: Any = None
        if body:
            try:
                payload = json.loads(body.decode("utf-8"))
            except json.JSONDecodeError:
                payload = body.decode("utf-8", errors="replace")
        self.requests.append({"method": method, "path": path, "payload": payload})
        if method == "GET" and parsed.endswith("/labels"):
            return 200, self.labels
        if method == "POST" and parsed.endswith("/labels"):
            label = dict(payload)
            label.setdefault("color", "ededed")
            self.labels.append(label)
            return 201, label
        if method == "GET" and parsed.endswith("/issues"):
            return 200, self.issues
        if method == "POST" and parsed.endswith("/issues"):
            number = len(self.issues) + 1
            issue = {
                "number": number,
                "title": payload["title"],
                "body": payload["body"],
                "labels": [{"name": name} for name in payload.get("labels", [])],
                "html_url": f"https://github.example/zerosoul13/graphite-rs-stack/issues/{number}",
                "state": "open",
            }
            self.issues.append(issue)
            return 201, issue
        if method == "POST" and "/issues/" in parsed and parsed.endswith("/comments"):
            number = int(parsed.rsplit("/", 2)[-2])
            comment = {"issue": number, "body": payload["body"]}
            self.comments.append(comment)
            return 201, {"id": len(self.comments), "body": payload["body"]}
        return 404, {"message": f"unhandled {method} {path}"}


class AlertRuleConfigTests(unittest.TestCase):
    def test_alert_rules_cover_golden_signals_with_severity_and_routing(self) -> None:
        text = (ROOT / "deploy" / "prometheus" / "alerts.yml").read_text(encoding="utf-8")
        self.assertIn("- alert: GraphiteQueueFull", text)
        self.assertIn("- alert: GraphiteIngestRejections", text)
        self.assertIn("- alert: GraphiteQueryP95High", text)
        self.assertIn('reason="queue_full"', text)
        self.assertIn("brownfield_ingest_points_rejected_total", text)
        self.assertIn("histogram_quantile(0.95", text)
        self.assertIn("brownfield_graphite_api_http_request_duration_seconds_bucket", text)
        # Match only the direct contract scrape job so Alloy remote-write
        # copies of the same series cannot double-count alert values.
        self.assertIn('job="go-carbon-rs"', text)
        self.assertIn('job="graphite-api-rs"', text)
        self.assertIn('job="carbon-relay-rs"', text)
        graph = (ROOT / "deploy" / "prometheus" / "prometheus.yml").read_text(encoding="utf-8")
        self.assertIn("rule_files:", graph)
        self.assertIn("/etc/prometheus/alerts.yml", graph)
        self.assertIn("alertmanager:9093", graph)
        compose = (ROOT / "compose.yaml").read_text(encoding="utf-8")
        self.assertIn("deploy/prometheus/alerts.yml:/etc/prometheus/alerts.yml", compose)
        alert_compose = (ROOT / "compose.alerts.yaml").read_text(encoding="utf-8")
        self.assertIn("alertmanager:", alert_compose)
        self.assertIn("defect-triage:", alert_compose)
        alertmanager = (
            ROOT / "deploy" / "alertmanager" / "alertmanager.yml"
        ).read_text(encoding="utf-8")
        self.assertIn("http://defect-triage:9119/webhook", alertmanager)
        self.assertIn("defect-triage", alertmanager)


class AlertTriageTests(unittest.TestCase):
    def test_s1_s2_alerts_route_to_fix_task_and_s3_to_triage(self) -> None:
        alert_triage = _load_scripts_module("alert_triage")
        payload = _alertmanager_payload(
            [
                _firing_alert(alertname="GraphiteQueueFull", severity="S2", route="triage"),
                _firing_alert(alertname="GraphiteQueryP95High", severity="S1", route="triage"),
                _firing_alert(alertname="GraphiteRelayRejections", severity="S3", route="triage"),
            ]
        )
        defects = alert_triage.extract_defects(payload)
        self.assertEqual([defect.severity for defect in defects], ["S2", "S1", "S3"])
        self.assertEqual(
            [defect.routing for defect in defects],
            ["fix-task", "fix-task", "triage"],
        )
        self.assertIn(
            "route:fix-task", defects[0].labels, defects[0].labels
        )
        self.assertIn("status:todo", defects[0].labels)
        self.assertIn("route:fix-task", defects[1].labels)
        self.assertNotIn("status:todo", defects[2].labels)
        self.assertIn("route:triage", defects[2].labels)

    def test_resolved_alerts_are_not_filed(self) -> None:
        alert_triage = _load_scripts_module("alert_triage")
        resolved = _firing_alert()
        resolved["status"] = "resolved"
        payload = _alertmanager_payload([resolved])
        self.assertEqual(alert_triage.extract_defects(payload), [])

    def test_webhook_process_files_one_deduplicated_defect_with_evidence(self) -> None:
        alert_triage = _load_scripts_module("alert_triage")
        github = FakeGitHub()
        payload = _alertmanager_payload([_firing_alert()])
        with serve_http(github.handler) as url:
            with tempfile.TemporaryDirectory() as temp_dir:
                sink = Path(temp_dir) / "defects"
                payload_path = Path(temp_dir) / "payload.json"
                payload_path.write_text(json.dumps(payload), encoding="utf-8")
                code = alert_triage.main(
                    [
                        "process",
                        "--payload",
                        str(payload_path),
                        "--repo",
                        "zerosoul13/graphite-rs-stack",
                        "--token",
                        "test-token",
                        "--api-base",
                        url,
                        "--sink-dir",
                        str(sink),
                    ]
                )
                self.assertEqual(code, 0)
                self.assertEqual(len(github.issues), 1)
                issue = github.issues[0]
                self.assertTrue(issue["title"].startswith("[defect][S2][alert]"))
                label_names = {label["name"] for label in issue["labels"]}
                required_labels = {
                    "defect",
                    "severity:S2",
                    "route:fix-task",
                    "source:prometheus-alert",
                    "component:go-carbon-rs",
                    "status:todo",
                }
                self.assertTrue(
                    required_labels.issubset(label_names),
                    f"missing labels: {required_labels - label_names}",
                )
                self.assertIn("defect-fingerprint: alert:GraphiteIngestRejections:go-carbon-rs", issue["body"])
                self.assertIn("Expected", issue["body"])
                self.assertIn("brownfield_ingest_points_rejected_total", issue["body"])
                created = json.loads(next(sink.glob("triage-*.json")).read_text(encoding="utf-8"))
                self.assertEqual(created["filed_defects"], 1)
                self.assertEqual(created["results"][0]["result"]["action"], "created")

                # Same alert again: updated comment, no duplicate issue.
                code = alert_triage.main(
                    [
                        "process",
                        "--payload",
                        str(payload_path),
                        "--repo",
                        "zerosoul13/graphite-rs-stack",
                        "--token",
                        "test-token",
                        "--api-base",
                        url,
                        "--sink-dir",
                        str(sink),
                    ]
                )
                self.assertEqual(code, 0)
                self.assertEqual(len(github.issues), 1)
                self.assertEqual(len(github.comments), 1)

    def test_webhook_server_files_defect_and_answers_health(self) -> None:
        alert_triage = _load_scripts_module("alert_triage")
        defect_filing = _load_scripts_module("defect_filing")
        github = FakeGitHub()
        with serve_http(github.handler) as url:
            with tempfile.TemporaryDirectory() as temp_dir:
                sink = Path(temp_dir) / "defects"
                filer = defect_filing.DefectFiler(
                    repo="zerosoul13/graphite-rs-stack",
                    token="test-token",
                    api_base=url,
                    sink_dir=sink,
                )
                service = alert_triage.AlertTriageService(filer, sink_dir=sink)
                server = alert_triage.create_server("127.0.0.1", 0, service)
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    base = f"http://127.0.0.1:{server.server_port}"
                    with urllib.request.urlopen(base + "/healthz", timeout=5) as response:
                        self.assertEqual(response.status, 200)
                        self.assertEqual(json.loads(response.read()), {"status": "ok"})
                    request = urllib.request.Request(
                        base + "/webhook",
                        data=json.dumps(_alertmanager_payload([_firing_alert()])).encode("utf-8"),
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    with urllib.request.urlopen(request, timeout=5) as response:
                        self.assertEqual(response.status, 202)
                        body = json.loads(response.read())
                    self.assertEqual(body["filed_defects"], 1)
                finally:
                    server.shutdown()
                    server.server_close()
                    thread.join(timeout=2)
                self.assertEqual(len(github.issues), 1)
                self.assertTrue(list(sink.glob("webhooks/alertmanager-*.json")))
                self.assertTrue(list(sink.glob("triage-*.json")))

    def test_webhook_rejects_invalid_payload(self) -> None:
        alert_triage = _load_scripts_module("alert_triage")
        defect_filing = _load_scripts_module("defect_filing")
        with tempfile.TemporaryDirectory() as temp_dir:
            sink = Path(temp_dir) / "defects"
            filer = defect_filing.DefectFiler(sink_dir=sink, dry_run=True)
            service = alert_triage.AlertTriageService(filer, sink_dir=sink)
            server = alert_triage.create_server("127.0.0.1", 0, service)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                request = urllib.request.Request(
                    f"http://127.0.0.1:{server.server_port}/webhook",
                    data=b"not-json",
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as context:
                    urllib.request.urlopen(request, timeout=5)
                self.assertEqual(context.exception.code, 400)
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
