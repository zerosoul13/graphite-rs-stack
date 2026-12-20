#!/usr/bin/env python3
"""Prometheus Alertmanager webhook -> QA defect triage.

Receives Alertmanager webhook payloads for the golden-signal alerts in
``deploy/prometheus/alerts.yml`` and files a defect per firing alert through
``defect_filing.DefectFiler``. The alert rule labels drive severity:

* ``severity`` must be one of ``S1``..``S4`` (aliases such as ``critical`` map
  to S1/S2);
* ``route`` is preserved for S3/S4; S1/S2 always route straight to the fix
  queue (``route:fix-task`` + ``status:todo``);
* ``component`` scopes the defect to the owning component.

The same code can run as a small HTTP webhook service in Compose
(``serve``) or as a one-shot CLI over a captured payload (``process``).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple

from defect_filing import (
    Defect,
    DefectFiler,
    FIX_TASK_ROUTING,
    normalize_routing,
    normalize_severity,
    route_for_severity,
)

SOURCE = "prometheus-alert"
DEFAULT_COMPONENT = "graphite-rs-stack"


def utc_now() -> str:
    return datetime.now(tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _short(value: str, limit: int = 160) -> str:
    cleaned = " ".join(value.split())
    if len(cleaned) > limit:
        return cleaned[: limit - 3] + "..."
    return cleaned


def extract_defects(payload: Any) -> List[Defect]:
    """Convert an Alertmanager webhook payload into defects for firing alerts."""
    if not isinstance(payload, Mapping):
        raise ValueError("Alertmanager payload must be a JSON object")
    alerts = payload.get("alerts")
    if not isinstance(alerts, list):
        raise ValueError("Alertmanager payload has no alerts list")
    defects: List[Defect] = []
    for alert in alerts:
        if not isinstance(alert, Mapping):
            continue
        status = str(alert.get("status") or payload.get("status") or "firing")
        if status != "firing":
            continue
        labels = alert.get("labels") if isinstance(alert.get("labels"), Mapping) else {}
        annotations = (
            alert.get("annotations") if isinstance(alert.get("annotations"), Mapping) else {}
        )
        alertname = str(labels.get("alertname") or alert.get("alertname") or "Alert")
        severity = normalize_severity(labels.get("severity"), default="S3")
        routing = normalize_routing(labels.get("route"), severity)
        component = str(labels.get("component") or DEFAULT_COMPONENT)
        summary = _short(str(annotations.get("summary") or f"{alertname} is firing"))
        description = str(annotations.get("description") or "").strip()
        value = str(annotations.get("value") or annotations.get("$value") or "").strip()
        expected = str(
            annotations.get("expected")
            or "Golden-signal alert is silent on a healthy stack (queue_full=0, rejections=0, query p95 inside budget)"
        ).strip()
        actual_parts = [summary]
        if value:
            actual_parts.append(f"observed value: {value}")
        if description:
            actual_parts.append(description)
        actual = "; ".join(part for part in actual_parts if part)
        fingerprint = f"alert:{alertname}:{component}"
        title = f"[defect][{severity}][alert] {alertname}: {summary}"
        evidence: Dict[str, Any] = {
            "alertmanager": {
                "version": payload.get("version"),
                "status": payload.get("status"),
                "receiver": payload.get("receiver"),
                "groupKey": payload.get("groupKey"),
                "externalURL": payload.get("externalURL"),
                "groupLabels": payload.get("groupLabels") or {},
                "commonLabels": payload.get("commonLabels") or {},
                "commonAnnotations": payload.get("commonAnnotations") or {},
            },
            "alert": {
                "status": status,
                "labels": dict(labels),
                "annotations": dict(annotations),
                "startsAt": alert.get("startsAt"),
                "endsAt": alert.get("endsAt"),
                "generatorURL": alert.get("generatorURL"),
                "fingerprint": alert.get("fingerprint"),
            },
            "routing": {
                "severity": severity,
                "route": routing,
                "route_rule": (
                    "S1/S2 route straight to a fix task"
                    if severity in ("S1", "S2")
                    else "S3/S4 route to Product Owner triage"
                ),
            },
        }
        defects.append(
            Defect(
                title=title[:180],
                severity=severity,
                routing=routing,
                source=SOURCE,
                component=component,
                fingerprint=fingerprint,
                expected=expected,
                actual=actual,
                evidence=evidence,
                summary=summary,
                run_url=alert.get("generatorURL") if isinstance(alert.get("generatorURL"), str) else None,
            )
        )
    return defects


class AlertTriageService:
    def __init__(self, filer: DefectFiler, sink_dir: Optional[Path] = None) -> None:
        self.filer = filer
        self.sink_dir = Path(sink_dir) if sink_dir else filer.sink_dir

    def _record_raw_payload(self, payload: Any) -> Optional[Path]:
        if self.sink_dir is None:
            return None
        raw_dir = self.sink_dir / "webhooks"
        raw_dir.mkdir(parents=True, exist_ok=True)
        path = raw_dir / f"alertmanager-{time.time_ns()}.json"
        path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return path

    def handle_payload(self, payload: Any) -> Dict[str, Any]:
        defects = extract_defects(payload)
        raw_path = self._record_raw_payload(payload)
        results: List[Dict[str, Any]] = []
        for defect in defects:
            result = self.filer.file(defect)
            results.append({"defect": defect.to_dict(), "result": result})
        response = {
            "schema": 1,
            "received_at": utc_now(),
            "firing_alerts": len(defects),
            "filed_defects": len(results),
            "raw_payload": str(raw_path) if raw_path else None,
            "results": results,
        }
        if self.sink_dir is not None:
            records_dir = self.sink_dir
            records_dir.mkdir(parents=True, exist_ok=True)
            record_path = records_dir / f"triage-{time.time_ns()}.json"
            record_path.write_text(
                json.dumps(response, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
            )
            response["triage_record"] = str(record_path)
        return response


def _handler(service: AlertTriageService):
    class Handler(BaseHTTPRequestHandler):
        def _send(self, status: int, payload: Any) -> None:
            encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
            if self.path.split("?", 1)[0] in ("/healthz", "/health"):
                self._send(200, {"status": "ok"})
            else:
                self._send(404, {"error": "not found"})

        def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
            if self.path.split("?", 1)[0] != "/webhook":
                self._send(404, {"error": "not found"})
                return
            try:
                length = int(self.headers.get("Content-Length", "0") or "0")
                raw = self.rfile.read(length) if length > 0 else b""
                payload = json.loads(raw.decode("utf-8"))
                result = service.handle_payload(payload)
            except (ValueError, UnicodeDecodeError) as exc:
                self._send(400, {"error": f"invalid Alertmanager payload: {exc}"})
                return
            except Exception as exc:  # noqa: BLE001 - webhook must report failure
                self._send(500, {"error": str(exc)})
                return
            self._send(202, result)

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

    return Handler


def create_server(host: str, port: int, service: AlertTriageService) -> ThreadingHTTPServer:
    return ThreadingHTTPServer((host, port), _handler(service))


def _build_filer(args: argparse.Namespace) -> DefectFiler:
    return DefectFiler(
        repo=args.repo,
        token=args.token,
        api_base=args.api_base,
        sink_dir=args.sink_dir,
        dry_run=args.dry_run,
    )


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    serve_parser = sub.add_parser("serve", help="run the Alertmanager webhook receiver")
    serve_parser.add_argument("--listen", default="0.0.0.0:9119")
    serve_parser.add_argument("--repo")
    serve_parser.add_argument("--token")
    serve_parser.add_argument("--api-base")
    serve_parser.add_argument("--sink-dir", type=Path)
    serve_parser.add_argument("--dry-run", action="store_true")

    process_parser = sub.add_parser("process", help="process one captured webhook payload")
    process_parser.add_argument("--payload", type=Path, required=True)
    process_parser.add_argument("--repo")
    process_parser.add_argument("--token")
    process_parser.add_argument("--api-base")
    process_parser.add_argument("--sink-dir", type=Path)
    process_parser.add_argument("--dry-run", action="store_true")
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    args = _parser().parse_args(argv)
    if args.command == "serve":
        host, _, port_text = args.listen.rpartition(":")
        if not host or not port_text.isdigit():
            print("error: --listen must be HOST:PORT", file=sys.stderr)
            return 2
        filer = _build_filer(args)
        service = AlertTriageService(filer, sink_dir=args.sink_dir)
        server = create_server(host, int(port_text), service)
        print(
            f"alert-triage listening on {host}:{port_text} "
            f"(repo={filer.repo or '-'} token={'set' if filer.token else 'unset'})",
            flush=True,
        )
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()
        return 0
    if args.command == "process":
        try:
            payload = json.loads(args.payload.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            print(f"error: cannot read payload {args.payload}: {exc}", file=sys.stderr)
            return 2
        filer = _build_filer(args)
        service = AlertTriageService(filer, sink_dir=args.sink_dir)
        try:
            result = service.handle_payload(payload)
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            print(f"error: {exc}", file=sys.stderr)
            return 1
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
