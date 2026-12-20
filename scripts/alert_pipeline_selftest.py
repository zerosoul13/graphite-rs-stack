#!/usr/bin/env python3
"""Live selftest for the Prometheus -> Alertmanager -> defect-triage pipeline.

Fault injection for the alert pipeline: send one malformed pickle frame to the
documented TCP 2004 endpoint so ``brownfield_ingest_points_rejected_total``
increments, wait for the ``GraphiteIngestRejections`` alert rule to fire in
Prometheus, then wait for the Alertmanager webhook receiver to record the
resulting defect (including the GitHub issue URL and labels when a token is
configured). Writes a JSON evidence report for the workflow artifact.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import socket
import struct
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional


def utc_now() -> str:
    return datetime.now(tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def http_json(url: str, headers: Optional[Dict[str, str]] = None, timeout: float = 10.0) -> Any:
    request = urllib.request.Request(url, headers=headers or {}, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")[:500]
        raise RuntimeError(f"HTTP {exc.code} from {url}: {body}") from exc
    except (urllib.error.URLError, OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"request to {url} failed: {exc}") from exc


def send_malformed_pickle(host: str, port: int) -> Dict[str, Any]:
    frame = struct.pack("!L", 5) + b"hello"
    with socket.create_connection((host, port), timeout=10.0) as connection:
        connection.settimeout(10.0)
        connection.sendall(frame)
        try:
            connection.shutdown(socket.SHUT_WR)
        except OSError:
            pass
    return {"endpoint": f"{host}:{port}", "bytes": len(frame), "payload_hex": frame.hex()}


def firing_alerts(prometheus_url: str, alertname: str) -> List[Dict[str, Any]]:
    payload = http_json(f"{prometheus_url.rstrip('/')}/api/v1/alerts")
    alerts = (payload.get("data") or {}).get("alerts") or []
    return [
        alert
        for alert in alerts
        if isinstance(alert, dict) and alert.get("labels", {}).get("alertname") == alertname
    ]


def metric_observed(prometheus_url: str, expression: str, timeout: float) -> Dict[str, Any]:
    query = urllib.parse.urlencode({"query": expression})
    deadline = time.monotonic() + max(timeout, 0.0)
    last: Any = None
    while True:
        try:
            payload = http_json(f"{prometheus_url.rstrip('/')}/api/v1/query?{query}")
            results = (payload.get("data") or {}).get("result") or []
            last = results
            for item in results:
                try:
                    value = float(item["value"][1])
                except (KeyError, IndexError, TypeError, ValueError):
                    continue
                if value > 0:
                    return {"expression": expression, "value": value, "observed_at": utc_now()}
        except Exception as exc:  # noqa: BLE001 - retry until deadline
            last = str(exc)
        if time.monotonic() >= deadline:
            raise RuntimeError(f"metric {expression} stayed zero/unavailable within {timeout:.0f}s ({last})")
        time.sleep(1.0)


def wait_for_alert(
    prometheus_url: str, alertname: str, timeout: float, poll_interval: float = 2.0
) -> Dict[str, Any]:
    deadline = time.monotonic() + max(timeout, 0.0)
    last_state: Any = None
    last_signature = None
    while True:
        try:
            alerts = firing_alerts(prometheus_url, alertname)
            last_state = alerts
            signature = [
                (alert.get("state"), alert.get("activeAt"), alert.get("value"))
                for alert in alerts
            ]
            if signature != last_signature:
                print(
                    f"alert {alertname} state transition at {utc_now()}: "
                    f"{json.dumps(signature)}",
                    flush=True,
                )
                last_signature = signature
            for alert in alerts:
                if str(alert.get("state", "")).lower() == "firing":
                    return alert
        except Exception as exc:  # noqa: BLE001 - retry until deadline
            last_state = str(exc)
        if time.monotonic() >= deadline:
            raise RuntimeError(
                f"alert {alertname} did not reach firing within {timeout:.0f}s "
                f"(last state: {json.dumps(last_state)[:1200]})"
            )
        time.sleep(poll_interval)


def wait_for_defect_record(
    sink_dir: Path,
    alertname: str,
    timeout: float,
    poll_interval: float = 2.0,
) -> Dict[str, Any]:
    deadline = time.monotonic() + max(timeout, 0.0)
    last_seen = "no triage record yet"
    while True:
        if sink_dir.is_dir():
            for path in sorted(sink_dir.glob("triage-*.json")):
                try:
                    record = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError) as exc:
                    last_seen = f"{path}: {exc}"
                    continue
                for entry in record.get("results") or []:
                    defect = entry.get("defect") or {}
                    fingerprint = str(defect.get("fingerprint") or "")
                    if fingerprint == f"alert:{alertname}:go-carbon-rs":
                        return {
                            "record_path": str(path),
                            "defect": defect,
                            "result": entry.get("result") or {},
                            "record": record,
                        }
                last_seen = f"{path} does not contain {alertname}"
        if time.monotonic() >= deadline:
            raise RuntimeError(
                f"defect triage record for {alertname} not found within {timeout:.0f}s "
                f"({last_seen})"
            )
        time.sleep(poll_interval)


def fetch_github_issue(issue_url: str, token: str, repo: str) -> Dict[str, Any]:
    if not token or not repo:
        return {"skipped": "no GitHub token/repo"}
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "brownfield-graphite-alert-selftest",
    }
    api_base = (os.environ.get("GITHUB_API_URL") or "https://api.github.com").rstrip("/")
    match = re.search(r"/issues/(\d+)(?:$|[?#])", str(issue_url))
    if match and repo:
        url = f"{api_base}/repos/{repo}/issues/{match.group(1)}"
    elif str(issue_url).startswith("http"):
        url = str(issue_url)
    else:
        url = f"{api_base}/repos/{repo}/issues/{issue_url}"
    payload = http_json(url, headers=headers)
    return {
        "number": payload.get("number"),
        "url": payload.get("html_url"),
        "state": payload.get("state"),
        "title": payload.get("title"),
        "labels": [label.get("name") for label in payload.get("labels") or []],
        "body_excerpt": str(payload.get("body") or "")[:2000],
    }


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prometheus", default="http://127.0.0.1:9090")
    parser.add_argument("--alertmanager", default="http://127.0.0.1:9093")
    parser.add_argument("--sink-dir", type=Path, default=Path("reports/defects"))
    parser.add_argument("--pickle-host", default="127.0.0.1")
    parser.add_argument("--pickle-port", type=int, default=2004)
    parser.add_argument("--alertname", default="GraphiteIngestRejections")
    parser.add_argument("--alert-timeout", type=float, default=240.0)
    parser.add_argument("--defect-timeout", type=float, default=90.0)
    parser.add_argument("--report", type=Path, required=True)
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    args = _parser().parse_args(argv)
    evidence: Dict[str, Any] = {
        "schema": 1,
        "kind": "alert-pipeline-selftest",
        "generated_at": utc_now(),
        "injected_fault": {
            "type": "malformed-pickle-frame",
            "purpose": "increment brownfield_ingest_points_rejected_total{reason=parse}",
            "alertname": args.alertname,
        },
        "steps": [],
    }
    report_path = args.report
    report_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        injected = send_malformed_pickle(args.pickle_host, args.pickle_port)
        evidence["injected_payload"] = injected
        evidence["steps"].append({"step": "send-malformed-pickle", "detail": injected})
        print(f"sent malformed pickle frame to {injected['endpoint']}", flush=True)

        observed = metric_observed(
            args.prometheus,
            'sum(brownfield_ingest_points_rejected_total{job="go-carbon-rs",reason!="queue_full"})',
            60.0,
        )
        evidence["metric_observed"] = observed
        evidence["steps"].append({"step": "prometheus-metric-observed", "detail": observed})
        print(f"prometheus observed rejection metric: {json.dumps(observed)}", flush=True)

        alert = wait_for_alert(args.prometheus, args.alertname, args.alert_timeout)
        evidence["alert"] = alert
        evidence["steps"].append({"step": "prometheus-alert-firing", "detail": alert.get("labels")})
        print(f"alert {args.alertname} is firing: {alert.get('labels')}", flush=True)

        record = wait_for_defect_record(args.sink_dir, args.alertname, args.defect_timeout)
        evidence["triage"] = {
            "record_path": record["record_path"],
            "defect": record["defect"],
            "result": record["result"],
        }
        evidence["steps"].append(
            {"step": "defect-filing", "detail": record["result"]}
        )
        print(
            f"defect filing result: {json.dumps(record['result'])[:600]}",
            flush=True,
        )

        result = record["result"]
        if result.get("action") not in ("created", "updated") or not result.get("issue_url"):
            raise RuntimeError(
                "defect-triage did not file a GitHub issue "
                f"(action={result.get('action')!r}, reason={result.get('reason')!r}); "
                "check DEFECT_TRIAGE_GITHUB_TOKEN/DEFECT_TRIAGE_REPO"
            )
        token = os.environ.get("DEFECT_TRIAGE_GITHUB_TOKEN") or os.environ.get("GITHUB_TOKEN") or ""
        repo = os.environ.get("DEFECT_TRIAGE_REPO") or os.environ.get("GITHUB_REPOSITORY") or ""
        issue = fetch_github_issue(str(result.get("issue_url")), token, repo)
        evidence["github_issue"] = issue
        labels = set(issue.get("labels") or [])
        required = {"defect", "severity:S2", "route:fix-task", "source:prometheus-alert"}
        missing = sorted(required - labels)
        if missing:
            raise RuntimeError(f"filed GitHub issue is missing labels: {missing}")
        try:
            evidence["alertmanager_alerts"] = http_json(
                f"{args.alertmanager.rstrip('/')}/api/v2/alerts"
            )
        except Exception as exc:  # noqa: BLE001 - optional supporting evidence
            evidence["alertmanager_alerts_error"] = str(exc)
        evidence["status"] = "passed"
        evidence["steps"].append(
            {"step": "github-issue-verified", "detail": {"labels": sorted(labels), "url": issue.get("url")}}
        )
        report_path.write_text(
            json.dumps(evidence, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        print(f"selftest passed: {issue.get('url')}", flush=True)
        return 0
    except Exception as exc:  # noqa: BLE001 - record failure evidence then fail
        evidence["status"] = "failed"
        evidence["error"] = str(exc)
        report_path.write_text(
            json.dumps(evidence, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
