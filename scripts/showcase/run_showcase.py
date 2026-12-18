#!/usr/bin/env python3
"""Run the BRO-26 side-by-side loadtest showcase end to end.

Default Compose flow (`make showcase`):

  1. (Re)start the base stack + compose.showcase.yaml overlay
  2. Wait for both stacks, Prometheus, Grafana, Alloy, and Loki
  3. Seed the existing golden fixtures into both stacks and cross-check the
     12 golden function renders (expected values + cross-stack parity)
  4. Seed the deterministic showcase dataset into both stacks and cross-check
     storage footprint + all showcase queries
  5. Run the same seeded ingest and query workloads back-to-back against the
     Rust + ClickHouse stack and the traditional Whisper stack
  6. Collect Prometheus/Alloy/host/process/ClickHouse samples and verify
     targets, dashboard panels, and Alloy/Loki telemetry
  7. Save raw JSON results and publish the Markdown results report

Use `--no-lifecycle` with SHOWCASE_* endpoint overrides for an externally
managed stack (for example native loopback processes on a host without a
container runtime).
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import socket
import subprocess
import sys
import time
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Optional, Sequence

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))
if str(SCRIPT_DIR.parent) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR.parent))

import workload as W  # noqa: E402
import measure as M  # noqa: E402
from measure import (  # noqa: E402
    ComposeManager,
    Endpoints,
    IngestOptions,
    QueryOptions,
    ShowcaseError,
    StorageClient,
)

ROOT = SCRIPT_DIR.parents[1]

EXPECTED_PROMETHEUS_JOBS: tuple[str, ...] = (
    "prometheus",
    "carbon-relay-rs",
    "go-carbon-rs",
    "graphite-api-rs",
    "clickhouse",
    "graphite-web",
    "grafana",
    "baseline-go-carbon",
    "baseline-graphite-web",
    "alloy",
    "loki",
)

RUST_PROCESS_GROUPS = ("go-carbon-rs", "carbon-relay-rs", "graphite-api-rs", "graphite-web-rs")
BASELINE_PROCESS_GROUPS = ("baseline-go-carbon", "baseline-graphite-web")

HOST_QUERIES = {
    "host_cpu_user": 'sum(rate(node_cpu_seconds_total{mode="user"}[1m]))',
    "host_cpu_system": 'sum(rate(node_cpu_seconds_total{mode="system"}[1m]))',
    "host_cpu_idle": 'sum(rate(node_cpu_seconds_total{mode="idle"}[1m]))',
    "host_memory_total_bytes": "node_memory_MemTotal_bytes",
    "host_memory_available_bytes": "node_memory_MemAvailable_bytes",
    "host_disk_read_bytes_rate": "sum(rate(node_disk_read_bytes_total[1m]))",
    "host_disk_written_bytes_rate": "sum(rate(node_disk_written_bytes_total[1m]))",
}

INGEST_STACK_QUERIES = {
    "relay_queue_depth": "sum(carbon_relay_destination_queue_depth)",
    "relay_spool_depth": "sum(carbon_relay_spool_live_depth)",
    "ingest_queue_depth": "brownfield_ingest_queue_depth",
    "ingest_accepted_rate": "sum(rate(brownfield_ingest_points_accepted_total[1m]))",
    "ingest_written_rate": "sum(rate(brownfield_ingest_clickhouse_rows_written_total[1m]))",
    "ingest_rejected_total": "sum(brownfield_ingest_points_rejected_total)",
    "ingest_write_errors_total": "sum(brownfield_ingest_clickhouse_write_errors_total)",
    "baseline_tcp_received_rate": "sum(rate(metrics_received_tcp_total[1m]))",
    "baseline_graphite_web_query_errors": "sum(graphite_web_query_errors_total{job=\"baseline-graphite-web\"})",
    "rust_graphite_web_query_errors": "sum(graphite_web_query_errors_total{job=\"graphite-web\"})",
    "clickhouse_inserted_rows_rate": 'sum(rate(ClickHouseProfileEvents_InsertedRows{job="clickhouse"}[1m]))',
    "clickhouse_insert_queries_rate": 'sum(rate(ClickHouseProfileEvents_InsertQuery{job="clickhouse"}[1m]))',
    "clickhouse_failed_insert_rate": 'sum(rate(ClickHouseProfileEvents_FailedInsertQuery{job="clickhouse"}[1m]))',
    "clickhouse_insert_latency_us": 'ClickHouseProfileEvents_InsertQueryTimeMicroseconds{job="clickhouse"}',
}

QUERY_STACK_QUERIES = {
    "rust_render_requests_rate": 'sum(rate(brownfield_graphite_api_http_requests_total{route="render"}[1m]))',
    "baseline_render_requests_rate": 'sum(rate(graphite_web_http_requests_total{job="baseline-graphite-web",route="render"}[1m]))',
    "rust_query_errors_rate": 'sum(rate(brownfield_graphite_api_query_errors_total[1m]))',
    "baseline_query_errors_rate": 'sum(rate(graphite_web_query_errors_total{job="baseline-graphite-web"}[1m]))',
    "rust_graphite_api_ch_queries_rate": "sum(rate(brownfield_graphite_api_clickhouse_queries_total[1m]))",
    "clickhouse_select_queries_rate": 'sum(rate(ClickHouseProfileEvents_SelectQuery{job="clickhouse"}[1m]))',
    "clickhouse_select_latency_us": 'ClickHouseProfileEvents_SelectQueryTimeMicroseconds{job="clickhouse"}',
}


def process_queries(groups: Sequence[str]) -> dict[str, str]:
    pattern = "|".join(groups)
    return {
        "process_cpu_seconds_total": (
            "namedprocess_namegroup_cpu_seconds_total"
            f'{{groupname=~"{pattern}"}}'
        ),
        "process_rss_bytes": (
            "namedprocess_namegroup_memory_bytes"
            f'{{memtype="resident",groupname=~"{pattern}"}}'
        ),
    }


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return ""


def dockerfile_arg(path: Path, name: str) -> Optional[str]:
    match = re.search(rf"^ARG\s+{re.escape(name)}=(\S+)\s*$", read_text(path), re.M)
    return match.group(1) if match else None


def git_head() -> Optional[str]:
    try:
        result = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=10,
        )
        if result.returncode == 0:
            return result.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return None


def versions_metadata() -> dict[str, Any]:
    pins_path = ROOT / "oracles" / "pins.json"
    pins: dict[str, Any] = {}
    if pins_path.is_file():
        try:
            raw = json.loads(pins_path.read_text(encoding="utf-8"))
            pins = {
                name: {"version": pin.get("version"), "commit": pin.get("commit")}
                for name, pin in (raw.get("pins") or {}).items()
            }
        except (OSError, ValueError):
            pins = {}
    return {
        "stack_git_head": git_head(),
        "oracle_pins": pins,
        "service_pins": {
            "go-carbon-rs": dockerfile_arg(
                ROOT / "docker" / "go-carbon-rs.Dockerfile", "GO_CARBON_RS_REF"
            ),
            "graphite-api-rs": dockerfile_arg(
                ROOT / "docker" / "graphite-api.Dockerfile", "GRAPHITE_API_REF"
            ),
            "carbon-relay-rs": dockerfile_arg(
                ROOT / "docker" / "carbon-relay.Dockerfile", "CARBON_RELAY_REF"
            ),
        },
        "images": {
            "clickhouse": "clickhouse/clickhouse-server:26.3.78.119",
            "prometheus": "prom/prometheus:v3.13.7",
            "grafana": "grafana/grafana:13.3.3",
            "alloy": "grafana/alloy:v1.23.0",
            "loki": "grafana/loki:3.7.11",
            "baseline-go-carbon": "brownfield/go-carbon-baseline:0.19.1",
            "baseline-graphite-web": "brownfield/graphite-web-baseline:1.1.10",
        },
    }


# ---------------------------------------------------------------------------
# Readiness and observability verification
# ---------------------------------------------------------------------------


def probe(checks: dict[str, Callable[[], None]], timeout: float, label: str) -> None:
    pending = dict(checks)
    errors: dict[str, str] = {}
    started = time.monotonic()
    print(f"Waiting for {label}...", flush=True)
    while pending and time.monotonic() - started < timeout:
        for name in list(pending):
            try:
                pending[name]()
            except Exception as error:  # noqa: BLE001 - keep waiting until timeout
                errors[name] = str(error)
            else:
                pending.pop(name, None)
                errors.pop(name, None)
                print(f"  ready: {name}", flush=True)
        if pending:
            time.sleep(1.5)
    if pending:
        detail = "; ".join(f"{name}: {errors.get(name, 'not ready')}" for name in sorted(pending))
        raise ShowcaseError(f"{label} not ready after {timeout:.0f}s: {detail}")
    print(f"All {label} ready.", flush=True)


def http_ok(url: str, *, expect_body: Optional[bytes] = None, timeout: float = 4.0) -> None:
    response = M.http_request(url, timeout=timeout)
    if response.status != 200:
        raise ShowcaseError(f"HTTP {response.status} from {url}")
    if expect_body is not None and expect_body not in response.body:
        raise ShowcaseError(f"unexpected body from {url}: {M.body_preview(response)}")


def wait_for_stack(ep: Endpoints, timeout: float) -> None:
    def check_alloy() -> None:
        response = M.http_request(ep.alloy_url + "/-/ready", timeout=3.0)
        if response.status == 200:
            return
        http_ok(ep.alloy_url + "/metrics", timeout=3.0)

    def check_prometheus_targets() -> None:
        problems = prometheus_target_problems(ep, EXPECTED_PROMETHEUS_JOBS)
        if problems:
            raise ShowcaseError("; ".join(problems))

    checks: dict[str, Callable[[], None]] = {
        "ClickHouse": lambda: http_ok(ep.clickhouse_url + "/ping", expect_body=b"Ok"),
        "Rust ingest": lambda: http_ok(ep.rust_metrics_urls["ingest"] + "/readyz"),
        "Rust relay": lambda: http_ok(ep.rust_metrics_urls["carbon-relay"] + "/health"),
        "Rust Graphite API": lambda: http_ok(ep.rust_graphite_api_url + "/readyz"),
        "Rust graphite-web proxy": lambda: http_ok(ep.rust_graphite_web_url + "/version"),
        "Rust graphite-web exporter": lambda: http_ok(
            ep.rust_metrics_urls["graphite-web-exporter"] + "/healthz"
        ),
        "Baseline go-carbon": lambda: http_ok(
            ep.baseline_metrics_urls["baseline-go-carbon"] + "/metrics"
        ),
        "Baseline graphite-web": lambda: http_ok(
            ep.baseline_graphite_web_url + "/version"
        ),
        "Baseline graphite-web exporter": lambda: http_ok(
            ep.baseline_metrics_urls["baseline-graphite-web-exporter"] + "/healthz"
        ),
        "Prometheus": lambda: http_ok(ep.prometheus_url + "/-/ready"),
        "Grafana": lambda: http_ok(ep.grafana_url + "/api/health"),
        "Alloy": check_alloy,
        "Loki": lambda: http_ok(ep.loki_url + "/ready"),
        "Prometheus targets": check_prometheus_targets,
    }
    probe(checks, timeout, "showcase services")


def prometheus_active_targets(ep: Endpoints) -> dict[str, list[dict[str, Any]]]:
    payload = M.require_json(
        M.http_request(
            ep.prometheus_url + "/api/v1/targets?state=active", timeout=10.0
        ),
        "Prometheus active targets",
    )
    by_job: dict[str, list[dict[str, Any]]] = {}
    for target in payload.get("data", {}).get("activeTargets", []):
        job = target.get("labels", {}).get("job")
        if job:
            by_job.setdefault(job, []).append(target)
    return by_job


def prometheus_target_problems(
    ep: Endpoints, expected_jobs: Sequence[str]
) -> list[str]:
    by_job = prometheus_active_targets(ep)
    problems: list[str] = []
    for job in expected_jobs:
        targets = by_job.get(job, [])
        if not targets:
            problems.append(f"{job} (missing)")
            continue
        down = [target for target in targets if target.get("health") != "up"]
        if down:
            problems.append(
                f"{job} (down: "
                + "; ".join(
                    str(target.get("lastError") or target.get("health"))
                    for target in down
                )
                + ")"
            )
    return problems


def alloy_up_status(ep: Endpoints) -> dict[str, Optional[float]]:
    # Alloy's bundled exporter targets keep their own job label
    # (`integrations/unix`, `integrations/process`, ...); accept either that
    # label or the configured scrape job name.
    candidates = {
        "alloy-host": r"alloy-host|integrations/unix",
        "alloy-processes": r"alloy-processes|integrations/process",
        "alloy-containers": r"alloy-containers|integrations/cadvisor",
        "alloy-rust-stack": r"alloy-rust-stack",
        "alloy-whisper-stack": r"alloy-whisper-stack",
    }
    status: dict[str, Optional[float]] = {}
    for job, pattern in candidates.items():
        try:
            status[job] = M.prometheus_scalar(
                ep.prometheus_url, f'min(up{{job=~"{pattern}"}})'
            )
        except ShowcaseError:
            status[job] = None
    return status


def loki_has_logs(ep: Endpoints) -> dict[str, Any]:
    try:
        labels = M.require_json(
            M.http_request(ep.loki_url + "/loki/api/v1/labels", timeout=10.0),
            "Loki labels",
        )
        label_names = labels.get("data", []) if isinstance(labels, dict) else []
        found: list[dict[str, Any]] = []
        errors: list[str] = []
        for job in ("alloy-container-logs", "alloy-file-logs"):
            try:
                streams = M.require_json(
                    M.http_request(
                        ep.loki_url
                        + "/loki/api/v1/query_range?"
                        + urllib.parse.urlencode(
                            {"query": f'{{job="{job}"}}', "limit": "5"}
                        ),
                        timeout=10.0,
                    ),
                    f"Loki query {job}",
                )
                results = (
                    streams.get("data", {}).get("result", [])
                    if isinstance(streams, dict)
                    else []
                )
                if results:
                    found.append(
                        {
                            "job": job,
                            "streams": len(results),
                            "sample_stream_labels": results[0].get("stream"),
                        }
                    )
            except Exception as error:  # noqa: BLE001
                errors.append(f"{job}: {error}")
        return {
            "ok": bool(found),
            "labels": label_names,
            "streams": sum(item["streams"] for item in found),
            "jobs": found,
            "errors": errors,
            "sample_stream_labels": found[0]["sample_stream_labels"] if found else None,
        }
    except Exception as error:  # noqa: BLE001 - report logs evidence without failing metrics
        return {"ok": False, "error": str(error), "labels": [], "streams": 0, "jobs": []}


def iter_panels(panels: Iterable[dict[str, Any]]) -> Iterable[dict[str, Any]]:
    for panel in panels:
        if panel.get("type") == "row":
            yield from iter_panels(panel.get("panels", []))
        else:
            yield panel


def frames_have_numeric(frames: list[dict[str, Any]]) -> bool:
    for frame in frames:
        columns = frame.get("data", {}).get("values", [])
        if not isinstance(columns, list) or len(columns) < 2:
            continue
        for column in columns[1:]:
            if not isinstance(column, list):
                continue
            for value in column:
                if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value)):
                    return True
    return False


def query_grafana_panel(
    ep: Endpoints, panel: dict[str, Any], time_from: str, time_to: str
) -> list[str]:
    queries: list[dict[str, Any]] = []
    for target in panel.get("targets", []):
        ref_id = target.get("refId", "A")
        datasource = target.get("datasource") or panel.get("datasource") or {}
        ds_type = datasource.get("type") if isinstance(datasource, dict) else None
        if ds_type == "loki":
            continue
        queries.append(
            {
                "refId": ref_id,
                "datasource": datasource,
                "expr": target.get("expr", ""),
                **({"instant": True} if target.get("instant") else {}),
            }
        )
    if not queries:
        return []
    payload = {"queries": queries, "from": time_from, "to": time_to}
    response = M.http_request(
        ep.grafana_url + "/api/ds/query",
        method="POST",
        body=json.dumps(payload).encode("utf-8"),
        headers={
            **M.authorization_header(ep.grafana_user, ep.grafana_password),
            "Content-Type": "application/json",
        },
        timeout=20.0,
    )
    data = M.require_json(response, "Grafana panel query")
    problems: list[str] = []
    results = data.get("results", {}) if isinstance(data, dict) else {}
    for query in queries:
        ref_id = query["refId"]
        result = results.get(ref_id)
        if not isinstance(result, dict):
            problems.append(f"{ref_id}: missing result")
            continue
        if result.get("error"):
            problems.append(f"{ref_id}: {result['error']}")
            continue
        if result.get("status", 200) != 200:
            problems.append(f"{ref_id}: status {result.get('status')}")
            continue
        frames = result.get("frames", [])
        if not frames:
            problems.append(f"{ref_id}: no frames")
        elif not frames_have_numeric(frames):
            problems.append(f"{ref_id}: no numeric series values")
    return problems


def verify_observability(
    ep: Endpoints, *, lifecycle: str, output_dir: Path
) -> dict[str, Any]:
    target_problems = prometheus_target_problems(ep, EXPECTED_PROMETHEUS_JOBS)
    alloy_up = alloy_up_status(ep)
    required_alloy = ["alloy-host", "alloy-processes", "alloy-rust-stack", "alloy-whisper-stack"]
    if lifecycle == "compose":
        required_alloy.append("alloy-containers")
    missing_alloy = [job for job in required_alloy if alloy_up.get(job) != 1.0]

    datasources = M.grafana_datasources(ep.grafana_url, ep.grafana_user, ep.grafana_password)
    datasource_uids = {str(item.get("uid")) for item in datasources if isinstance(item, dict)}
    datasource_health: dict[str, Any] = {}
    for uid in ("graphite", "prometheus", "loki"):
        if uid not in datasource_uids:
            datasource_health[uid] = {"status": "missing"}
            continue
        try:
            response = M.http_request(
                f"{ep.grafana_url}/api/datasources/uid/{uid}/health",
                headers=M.authorization_header(ep.grafana_user, ep.grafana_password),
                timeout=15.0,
            )
            payload = M.require_json(response, f"Grafana datasource {uid}")
            datasource_health[uid] = {
                "status": payload.get("status"),
                "message": payload.get("message"),
            }
        except Exception as error:  # noqa: BLE001
            datasource_health[uid] = {"status": "error", "message": str(error)}

    dashboard_uid = "loadtest-showcase"
    dashboard_panels: list[dict[str, Any]] = []
    dashboard_errors: list[str] = []
    dashboard_meta: dict[str, Any] = {}
    try:
        response = M.http_request(
            f"{ep.grafana_url}/api/dashboards/uid/{dashboard_uid}",
            headers=M.authorization_header(ep.grafana_user, ep.grafana_password),
            timeout=10.0,
        )
        payload = M.require_json(response, "Grafana showcase dashboard")
        dashboard_meta = {
            "provisioned": payload.get("meta", {}).get("provisioned"),
            "title": payload.get("dashboard", {}).get("title"),
            "uid": payload.get("dashboard", {}).get("uid"),
            "version": payload.get("dashboard", {}).get("version"),
        }
        if dashboard_meta.get("provisioned") is not True:
            dashboard_errors.append("dashboard is not provisioned from a file")
        panels = list(iter_panels(payload.get("dashboard", {}).get("panels", [])))
        if not panels:
            dashboard_errors.append("dashboard has no panels")
        for panel in panels:
            has_loki = any(
                isinstance(target.get("datasource"), dict)
                and target["datasource"].get("type") == "loki"
                for target in panel.get("targets", [])
            )
            entry: dict[str, Any] = {
                "id": panel.get("id"),
                "title": panel.get("title"),
                "type": panel.get("type"),
                "datasource": "loki" if has_loki else "prometheus",
                "ok": True,
                "errors": [],
            }
            if not has_loki:
                if lifecycle != "compose" and str(panel.get("title", "")).startswith("Container "):
                    entry["skipped"] = "container runtime not available in native mode"
                else:
                    problems = query_grafana_panel(ep, panel, "now-30m", "now")
                    entry["errors"] = problems
                    entry["ok"] = not problems
            dashboard_panels.append(entry)
    except Exception as error:  # noqa: BLE001
        dashboard_errors.append(str(error))

    loki = loki_has_logs(ep)
    result = {
        "prometheus_target_problems": target_problems,
        "prometheus_targets_up": not target_problems,
        "alloy_remote_write_up": alloy_up,
        "alloy_required_jobs": required_alloy,
        "alloy_missing_jobs": missing_alloy,
        "datasources": datasource_health,
        "dashboard": dashboard_meta,
        "dashboard_errors": dashboard_errors,
        "dashboard_panels": dashboard_panels,
        "loki_logs": loki,
    }
    failures: list[str] = []
    if target_problems:
        failures.append("Prometheus targets not up: " + "; ".join(target_problems))
    if missing_alloy:
        failures.append("Alloy remote-write targets missing/down: " + ", ".join(missing_alloy))
    for uid in ("graphite", "prometheus"):
        if datasource_health.get(uid, {}).get("status") != "OK":
            failures.append(f"Grafana datasource {uid} not healthy: {datasource_health.get(uid)}")
    if dashboard_errors:
        failures.extend(dashboard_errors)
    failed_panels = [
        f"{panel['title']} ({'; '.join(panel['errors'])})"
        for panel in dashboard_panels
        if not panel["ok"]
    ]
    if failed_panels:
        failures.append("Grafana panels without data: " + "; ".join(failed_panels[:8]))
    if lifecycle == "compose" and not loki.get("ok"):
        failures.append(f"Loki has no container logs: {loki}")
    if lifecycle != "compose" and not loki.get("ok"):
        failures.append(f"Loki has no Alloy-shipped logs: {loki}")
    result["failures"] = failures
    result["passed"] = not failures
    (output_dir / "dashboard-panels.json").write_text(
        json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return result


# ---------------------------------------------------------------------------
# Correctness cross-checks
# ---------------------------------------------------------------------------


def golden_crosscheck(
    ep: Endpoints, storage: StorageClient, anchor: int
) -> dict[str, Any]:
    rows = W.golden_signal_rows(anchor)
    window = W.golden_window(anchor)
    step = int(window["step"])
    points = int(window["points"])
    base = int(window["from"])
    until = int(window["until"])
    expected_points = len(rows)
    prefix = "golden."

    resets = {
        stack: storage.reset(stack, prefix) for stack in ("rust", "baseline")
    }
    sends = {
        stack: M.send_rows_to_stack(ep, stack, rows, timeout=30.0)
        for stack in ("rust", "baseline")
    }
    storage_results: dict[str, Any] = {}
    for stack in ("rust", "baseline"):
        drain = M.wait_for_storage(
            storage,
            stack,
            prefix,
            base,
            until,
            expected_points,
            timeout=60.0,
            poll_interval=1.0,
        )
        storage_results[stack] = drain

    query_from = base - step
    query_until = base + (points - 1) * step
    functions = W.golden_functions()
    targets: dict[str, Any] = {}
    passed = bool(storage_results["rust"]["ok"] and storage_results["baseline"]["ok"])
    failures: list[str] = []
    for stack in ("rust", "baseline"):
        if not storage_results[stack]["ok"]:
            failures.append(f"golden storage {stack} failed: {storage_results[stack]}")

    for fixture in functions:
        name = fixture["name"]
        target = fixture["target"]
        expected_payload = [
            {
                "target": fixture["expected_name"],
                "datapoints": [
                    [value, base + index * step]
                    for index, value in enumerate(fixture["expected_values"])
                ],
            }
        ]
        entry: dict[str, Any] = {"target": target}
        try:
            rust_payload = M.fetch_render(
                ep.rust_query_url, target, query_from, query_until
            )
            baseline_payload = M.fetch_render(
                ep.baseline_query_url, target, query_from, query_until
            )
            rust_expected_ok, rust_expected_diffs = W.compare_render_payloads(
                expected_payload, rust_payload
            )
            baseline_expected_ok, baseline_expected_diffs = W.compare_render_payloads(
                expected_payload, baseline_payload
            )
            cross_ok, cross_diffs = W.compare_render_payloads(
                rust_payload, baseline_payload
            )
            entry.update(
                {
                    "rust_expected_match": rust_expected_ok,
                    "baseline_expected_match": baseline_expected_ok,
                    "cross_stack_match": cross_ok,
                    "rust_differences": rust_expected_diffs,
                    "baseline_differences": baseline_expected_diffs,
                    "cross_stack_differences": cross_diffs,
                    "rust_series": len(rust_payload)
                    if isinstance(rust_payload, list)
                    else None,
                    "baseline_series": len(baseline_payload)
                    if isinstance(baseline_payload, list)
                    else None,
                }
            )
            if not (rust_expected_ok and baseline_expected_ok and cross_ok):
                passed = False
                failures.append(f"golden target {name} mismatch")
        except Exception as error:  # noqa: BLE001 - record per-target failure
            entry["error"] = str(error)
            passed = False
            failures.append(f"golden target {name}: {error}")
        targets[name] = entry

    return {
        "name": "existing-golden-signals-and-functions",
        "window": window,
        "query": {"from": query_from, "until": query_until, "step": step},
        "expected_points": expected_points,
        "resets": resets,
        "sends": sends,
        "storage": storage_results,
        "functions": targets,
        "passed": passed,
        "failures": failures,
    }


def showcase_dataset_crosscheck(
    ep: Endpoints, storage: StorageClient, seed: int, anchor: int
) -> dict[str, Any]:
    rows = W.query_dataset(seed, anchor)
    window = W.query_window(anchor)
    timestamps = [row[2] for row in rows]
    storage_start = min(timestamps)
    storage_end = max(timestamps) + W.STEP_SECONDS
    prefix = "showcase.host"

    resets = {
        stack: storage.reset(stack, prefix) for stack in ("rust", "baseline")
    }
    sends = {
        stack: M.send_rows_to_stack(ep, stack, rows, timeout=60.0)
        for stack in ("rust", "baseline")
    }
    storage_results: dict[str, Any] = {}
    for stack in ("rust", "baseline"):
        storage_results[stack] = M.wait_for_storage(
            storage,
            stack,
            prefix,
            storage_start,
            storage_end,
            len(rows),
            timeout=120.0,
            poll_interval=1.0,
        )

    queries: dict[str, Any] = {}
    passed = bool(storage_results["rust"]["ok"] and storage_results["baseline"]["ok"])
    failures: list[str] = []
    for stack in ("rust", "baseline"):
        if not storage_results[stack]["ok"]:
            failures.append(f"dataset storage {stack} failed: {storage_results[stack]}")

    for query in W.SHOWCASE_QUERIES:
        name = query["name"]
        target = query["target"]
        entry: dict[str, Any] = {"target": target}
        try:
            rust_payload = M.fetch_render(
                ep.rust_query_url, target, window["from"], window["until"]
            )
            baseline_payload = M.fetch_render(
                ep.baseline_query_url, target, window["from"], window["until"]
            )
            match, diffs = W.compare_render_payloads(rust_payload, baseline_payload)
            entry.update(
                {
                    "match": match,
                    "differences": diffs,
                    "rust_series": len(rust_payload)
                    if isinstance(rust_payload, list)
                    else None,
                    "baseline_series": len(baseline_payload)
                    if isinstance(baseline_payload, list)
                    else None,
                    "rust_points": sum(
                        len(series.get("datapoints", []))
                        for series in rust_payload
                        if isinstance(series, dict)
                    )
                    if isinstance(rust_payload, list)
                    else None,
                }
            )
            if not match:
                passed = False
                failures.append(f"query {name} mismatch")
        except Exception as error:  # noqa: BLE001
            entry["error"] = str(error)
            passed = False
            failures.append(f"query {name}: {error}")
        queries[name] = entry

    return {
        "name": "showcase-dataset-and-query-parity",
        "seed": seed,
        "anchor": anchor,
        "points_expected": len(rows),
        "window": window,
        "storage_prefix": prefix,
        "storage_window": {"start": storage_start, "end": storage_end},
        "resets": resets,
        "sends": sends,
        "storage": storage_results,
        "queries": queries,
        "passed": passed,
        "failures": failures,
    }


# ---------------------------------------------------------------------------
# Prometheus sample collection and summaries
# ---------------------------------------------------------------------------


def summarize_process_samples(
    ranges: dict[str, Any], group_names: Sequence[str] | None = None
) -> dict[str, Any]:
    cpu_range = ranges.get("process_cpu_seconds_total", {})
    rss_range = ranges.get("process_rss_bytes", {})
    cpu_series = cpu_range.get("series", []) if isinstance(cpu_range, dict) else []
    rss_series = rss_range.get("series", []) if isinstance(rss_range, dict) else []
    cpu_by_group: dict[str, float] = {}
    for series in cpu_series:
        group = str(series.get("metric", {}).get("groupname", "unknown"))
        values = series.get("values", [])
        if len(values) < 2:
            continue
        delta = float(values[-1][1]) - float(values[0][1])
        cpu_by_group[group] = cpu_by_group.get(group, 0.0) + max(0.0, delta)
    rss_by_group: dict[str, float] = {}
    for series in rss_series:
        group = str(series.get("metric", {}).get("groupname", "unknown"))
        values = series.get("values", [])
        peak = max((float(value) for _ts, value in values), default=0.0)
        rss_by_group[group] = max(rss_by_group.get(group, 0.0), peak / (1024.0 * 1024.0))
    return {
        "cpu_seconds": {key: round(value, 4) for key, value in sorted(cpu_by_group.items())},
        "cpu_seconds_total": round(sum(cpu_by_group.values()), 4)
        if cpu_by_group
        else None,
        "peak_rss_mb": {key: round(value, 3) for key, value in sorted(rss_by_group.items())},
        "peak_rss_mb_total": round(sum(rss_by_group.values()), 3)
        if rss_by_group
        else None,
    }


def collect_phase_metrics(
    ep: Endpoints,
    *,
    start_epoch: float,
    end_epoch: float,
    process_groups: Sequence[str],
    stack_queries: dict[str, str],
    steady_window: Optional[dict[str, float]] = None,
) -> dict[str, Any]:
    queries: dict[str, str] = {}
    queries.update(process_queries(process_groups))
    queries.update(HOST_QUERIES)
    queries.update(stack_queries)
    # Pad by one scrape interval so the last scrape is included.
    ranges = M.prometheus_range_queries(
        ep.prometheus_url,
        max(0.0, start_epoch - 5.0),
        end_epoch + 5.0,
        queries,
        step=1.0,
    )
    process_summary = summarize_process_samples(ranges, process_groups)
    return {
        "window": {
            "start_epoch": round(start_epoch, 3),
            "end_epoch": round(end_epoch, 3),
            "steady_window": steady_window,
        },
        "queries": queries,
        "ranges": ranges,
        "process_summary": process_summary,
    }


# ---------------------------------------------------------------------------
# Report generation
# ---------------------------------------------------------------------------


def fmt(value: Any, digits: int = 2) -> str:
    if value is None:
        return "n/a"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, int):
        return f"{value:,}"
    if isinstance(value, float):
        return f"{value:,.{digits}f}"
    return str(value)


def fmt_ms(summary: dict[str, Any], key: str) -> str:
    value = summary.get(key)
    return "n/a" if value is None else f"{float(value):.2f} ms"


def process_cpu_us_per_point(summary: dict[str, Any], points: int) -> Optional[float]:
    cpu_seconds = summary.get("cpu_seconds_total")
    if cpu_seconds is None or not points:
        return None
    return round(float(cpu_seconds) * 1_000_000.0 / points, 2)


def render_results_markdown(
    raw: dict[str, Any], *, raw_link: str, evidence_link: str
) -> str:
    meta = raw["metadata"]
    ingest = raw["ingest"]
    query = raw["query"]
    correctness = raw["correctness"]
    observability = raw["observability"]
    lines: list[str] = []
    lines.append("# BRO-26 Loadtest Showcase — Measured Results")
    lines.append("")
    lines.append(f"Generated: `{raw['generated_at']}`")
    lines.append("")
    lines.append(f"- Execution mode: `{meta['lifecycle']}`")
    lines.append(f"- Stack commit: `{meta.get('versions', {}).get('stack_git_head')}`")
    lines.append(f"- Run seed / anchor: `{meta['workload']['seed']}` / `{meta['workload']['anchor']}`")
    lines.append(f"- Raw results: [`raw-results.json`]({raw_link})")
    lines.append(f"- Dashboard panel evidence: [`dashboard-panels.json`]({evidence_link})")
    lines.append("")
    lines.append("## Headline measurements")
    lines.append("")
    lines.append("All values below are computed from this run's raw results. Same seed, same dataset, same query window; stacks run back-to-back on the same host.")
    lines.append("")
    lines.append("| Metric | Rust + ClickHouse | Traditional Whisper | Source |")
    lines.append("| --- | --- | --- | --- |")
    rust_ing = ingest["rust"]
    base_ing = ingest["baseline"]
    rust_q = query["rust"]
    base_q = query["baseline"]
    raw_src = f"[raw-results.json]({raw_link})"
    obs_src = f"[dashboard-panels.json]({evidence_link})"
    lines.append(
        "| Ingest offered rate (lines/s) | {r} | {b} | {s} |".format(
            r=fmt(rust_ing["send"]["achieved_offered_rate"]),
            b=fmt(base_ing["send"]["achieved_offered_rate"]),
            s=raw_src,
        )
    )
    lines.append(
        "| Ingest end-to-end measurement stored points/s | {r} | {b} | {s} |".format(
            r=fmt(rust_ing["storage"].get("end_to_end_measure_rate")),
            b=fmt(base_ing["storage"].get("end_to_end_measure_rate")),
            s=raw_src,
        )
    )
    lines.append(
        "| Ingest stored footprint | {r} / {re} | {b} / {be} | {s} |".format(
            r=fmt(rust_ing["storage"]["verification"]["observed"]),
            re=fmt(rust_ing["storage"]["verification"]["expected"]),
            b=fmt(base_ing["storage"]["verification"]["observed"]),
            be=fmt(base_ing["storage"]["verification"]["expected"]),
            s=raw_src,
        )
    )
    rust_summary = rust_ing.get("metrics", {}).get("process_summary", {})
    base_summary = base_ing.get("metrics", {}).get("process_summary", {})
    rust_cpu_us = process_cpu_us_per_point(rust_summary, rust_ing["config"]["total_unique_points"])
    base_cpu_us = process_cpu_us_per_point(base_summary, base_ing["config"]["total_unique_points"])
    lines.append(
        "| Ingest process CPU (µs/point) | {r} | {b} | Alloy process exporter ({s}) |".format(
            r=fmt(rust_cpu_us), b=fmt(base_cpu_us), s=raw_src
        )
    )
    lines.append(
        "| Ingest process peak RSS (MB) | {r} | {b} | Alloy process exporter ({s}) |".format(
            r=fmt(rust_summary.get("peak_rss_mb_total")),
            b=fmt(base_summary.get("peak_rss_mb_total")),
            s=raw_src,
        )
    )
    lines.append(
        "| Query latency p50 / p95 / p99 (client, ms) | {r} | {b} | {s} |".format(
            r=" / ".join(
                fmt(rust_q["latency_ms"].get(key))
                for key in ("p50_ms", "p95_ms", "p99_ms")
            ),
            b=" / ".join(
                fmt(base_q["latency_ms"].get(key))
                for key in ("p50_ms", "p95_ms", "p99_ms")
            ),
            s=raw_src,
        )
    )
    lines.append(
        "| Query throughput (req/s) | {r} | {b} | {s} |".format(
            r=fmt(rust_q["requests"].get("achieved_measure_rate")),
            b=fmt(base_q["requests"].get("achieved_measure_rate")),
            s=raw_src,
        )
    )
    lines.append(
        "| Query error rate | {r} | {b} | {s} |".format(
            r=fmt(rust_q["requests"].get("error_rate"), 4),
            b=fmt(base_q["requests"].get("error_rate"), 4),
            s=raw_src,
        )
    )
    q_rust_summary = rust_q.get("metrics", {}).get("process_summary", {})
    q_base_summary = base_q.get("metrics", {}).get("process_summary", {})
    lines.append(
        "| Query process CPU (s) / peak RSS (MB) | {r} / {rr} | {b} / {br} | Alloy process exporter ({s}) |".format(
            r=fmt(q_rust_summary.get("cpu_seconds_total"), 3),
            rr=fmt(q_rust_summary.get("peak_rss_mb_total")),
            b=fmt(q_base_summary.get("cpu_seconds_total"), 3),
            br=fmt(q_base_summary.get("peak_rss_mb_total")),
            s=raw_src,
        )
    )
    lines.append(
        "| Grafana Loadtest Showcase dashboard | {s} | {s} | provisioned `uid=loadtest-showcase` |".format(
            s=obs_src
        )
    )
    lines.append("")
    lines.append("## Correctness cross-check")
    lines.append("")
    lines.append(f"- Golden fixtures + 12 golden functions: **{'PASS' if correctness['golden']['passed'] else 'FAIL'}**")
    lines.append(f"  - Rust ClickHouse count: `{correctness['golden']['storage']['rust'].get('observed')}` / `{correctness['golden']['expected_points']}`; baseline Whisper count: `{correctness['golden']['storage']['baseline'].get('observed')}` / `{correctness['golden']['expected_points']}`")
    lines.append(f"- Showcase dataset ({correctness['dataset']['points_expected']:,} points) + {len(correctness['dataset']['queries'])} query targets: **{'PASS' if correctness['dataset']['passed'] else 'FAIL'}**")
    lines.append(f"  - Rust ClickHouse count: `{correctness['dataset']['storage']['rust'].get('observed')}` / `{correctness['dataset']['points_expected']}`; baseline Whisper count: `{correctness['dataset']['storage']['baseline'].get('observed')}` / `{correctness['dataset']['points_expected']}`")
    if correctness["golden"].get("failures"):
        lines.append(f"  - Golden failures: `{correctness['golden']['failures']}`")
    if correctness["dataset"].get("failures"):
        lines.append(f"  - Dataset failures: `{correctness['dataset']['failures']}`")
    lines.append("")
    lines.append("### Per-query parity")
    lines.append("")
    lines.append("| Query | Target | Match | Points |")
    lines.append("| --- | --- | --- | --- |")
    for name, item in correctness["dataset"]["queries"].items():
        lines.append(
            f"| `{name}` | `{item.get('target')}` | {fmt(item.get('match'))} | {fmt(item.get('rust_points'))} |"
        )
    lines.append("")
    lines.append("## Observability")
    lines.append("")
    lines.append(f"- Prometheus expected jobs up: **{fmt(observability.get('prometheus_targets_up'))}** ({len(EXPECTED_PROMETHEUS_JOBS)} jobs)")
    lines.append(f"- Alloy remote-write targets: `{observability.get('alloy_remote_write_up')}`")
    lines.append(f"- Grafana dashboard panels checked: {len(observability.get('dashboard_panels', []))}; failed: {len([p for p in observability.get('dashboard_panels', []) if not p.get('ok')])}")
    lines.append(f"- Loki container log streams: `{observability.get('loki_logs')}`")
    lines.append(f"- Observability passed: **{fmt(observability.get('passed'))}**")
    if observability.get("failures"):
        lines.append(f"- Failures: `{observability['failures']}`")
    lines.append("")
    lines.append("## Ingest detail")
    lines.append("")
    for stack in ("rust", "baseline"):
        item = ingest[stack]
        lines.append(f"### {stack}")
        lines.append("")
        lines.append(f"- Config: `{json.dumps(item['config'], sort_keys=True)}`")
        lines.append(f"- Send: `{json.dumps(item['send'], sort_keys=True)}`")
        lines.append(f"- Storage: `{json.dumps(item['storage'], sort_keys=True)}`")
        lines.append(f"- Process metrics: `{json.dumps(item['metrics']['process_summary'], sort_keys=True)}`")
        lines.append("")
    lines.append("## Query detail")
    lines.append("")
    for stack in ("rust", "baseline"):
        item = query[stack]
        lines.append(f"### {stack}")
        lines.append("")
        lines.append(f"- Config: `{json.dumps({k: v for k, v in item['config'].items() if k != 'query_mix'}, sort_keys=True)}`")
        lines.append(f"- Requests: `{json.dumps(item['requests'], sort_keys=True)}`")
        lines.append(f"- Latency: `{json.dumps(item['latency_ms'], sort_keys=True)}`")
        lines.append(f"- Per-query p50/p95/p99 ms:")
        for name, detail in item["per_query"].items():
            lat = detail["latency_ms"]
            lines.append(
                f"  - `{name}`: {fmt(lat.get('p50_ms'))} / {fmt(lat.get('p95_ms'))} / {fmt(lat.get('p99_ms'))} (n={lat.get('count')}, errors={detail.get('errors')})"
            )
        lines.append(f"- Process metrics: `{json.dumps(item['metrics']['process_summary'], sort_keys=True)}`")
        lines.append("")
    lines.append("## Environment and versions")
    lines.append("")
    lines.append(f"- Environment: `{json.dumps(meta.get('environment'), sort_keys=True)}`")
    lines.append(f"- Versions: `{json.dumps(meta.get('versions'), sort_keys=True)}`")
    lines.append("")
    lines.append("## Limitations")
    lines.append("")
    for limitation in meta.get("limitations", []):
        lines.append(f"- {limitation}")
    lines.append("")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=20261218)
    parser.add_argument("--anchor", type=int, default=None, help="explicit minute-aligned anchor epoch")
    parser.add_argument("--rate", type=int, default=5000, help="ingest offered lines/s")
    parser.add_argument("--duration", type=float, default=15.0, help="ingest measurement seconds")
    parser.add_argument("--warmup", type=float, default=5.0, help="ingest warmup seconds")
    parser.add_argument("--cardinality", type=int, default=100, help="ingest series count")
    parser.add_argument("--pickle-ratio", type=float, default=0.2)
    parser.add_argument("--senders", type=int, default=4)
    parser.add_argument("--drain-timeout", type=float, default=180.0)
    parser.add_argument("--query-rate", type=float, default=40.0, help="render req/s")
    parser.add_argument("--query-duration", type=float, default=15.0)
    parser.add_argument("--query-warmup", type=float, default=3.0)
    parser.add_argument("--query-concurrency", type=int, default=8)
    parser.add_argument(
        "--stack-order",
        default="rust,baseline",
        help="comma-separated stack run order for each phase",
    )
    parser.add_argument(
        "--lifecycle",
        choices=("compose", "none"),
        default="compose",
        help="manage Compose lifecycle or attach to an external stack",
    )
    parser.add_argument("--no-lifecycle", action="store_true", help="alias for --lifecycle none")
    parser.add_argument("--compose-cmd", default=None)
    parser.add_argument("--compose-files", default=None)
    parser.add_argument("--reuse-stack", action="store_true", help="skip compose down before up")
    parser.add_argument("--teardown", action="store_true", help="stop Compose after the run")
    parser.add_argument("--ready-timeout", type=float, default=420.0)
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=ROOT / "reports" / "showcase" / "latest",
    )
    parser.add_argument(
        "--published-results",
        type=Path,
        default=ROOT / "docs" / "showcase" / "latest-results.md",
    )
    parser.add_argument("--no-publish", action="store_true")
    parser.add_argument(
        "--skip-observability",
        action="store_true",
        help="skip Prometheus/Alloy/Loki/Grafana verification (not for published runs)",
    )
    args = parser.parse_args(argv)
    if args.no_lifecycle:
        args.lifecycle = "none"
    stacks = [part.strip() for part in args.stack_order.split(",") if part.strip()]
    if sorted(stacks) != ["baseline", "rust"]:
        parser.error("--stack-order must contain rust and baseline once each")
    args.stack_order_list = stacks
    if args.anchor is not None and args.anchor % W.STEP_SECONDS != 0:
        parser.error("--anchor must be aligned to 60 seconds")
    return args


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    args.output_dir.mkdir(parents=True, exist_ok=True)
    lifecycle = args.lifecycle
    compose: Optional[ComposeManager] = (
        ComposeManager(
            lifecycle="compose",
            compose_cmd=args.compose_cmd,
            compose_files=args.compose_files,
        )
        if lifecycle == "compose"
        else None
    )
    ep = Endpoints.from_env()
    storage = StorageClient(ep, compose)
    anchor = args.anchor if args.anchor is not None else W.aligned_anchor()
    started_at = now_iso()
    raw: dict[str, Any] = {
        "schema": 1,
        "generated_at": started_at,
        "metadata": {
            "lifecycle": lifecycle,
            "workload": {
                "seed": args.seed,
                "anchor": anchor,
                "ingest_rate": args.rate,
                "ingest_warmup_seconds": args.warmup,
                "ingest_duration_seconds": args.duration,
                "ingest_cardinality": args.cardinality,
                "pickle_ratio": args.pickle_ratio,
                "senders": args.senders,
                "query_rate": args.query_rate,
                "query_warmup_seconds": args.query_warmup,
                "query_duration_seconds": args.query_duration,
                "query_concurrency": args.query_concurrency,
            },
            "environment": M.collect_environment(),
            "versions": versions_metadata(),
            "endpoints": {
                "rust_plaintext": list(ep.rust_plaintext),
                "rust_pickle": list(ep.rust_pickle),
                "rust_query_url": ep.rust_query_url,
                "baseline_plaintext": list(ep.baseline_plaintext),
                "baseline_pickle": list(ep.baseline_pickle),
                "baseline_query_url": ep.baseline_query_url,
                "prometheus_url": ep.prometheus_url,
                "grafana_url": ep.grafana_url,
                "alloy_url": ep.alloy_url,
                "loki_url": ep.loki_url,
            },
        },
    }

    exit_code = 0
    try:
        if compose is not None:
            if not args.reuse_stack:
                print("Resetting showcase Compose stack (down -v)...", flush=True)
                compose.run(["down", "-v", "--remove-orphans"], timeout=180, check=False)
            print("Starting showcase Compose stack (up -d --build)...", flush=True)
            compose.run(["up", "-d", "--build"], timeout=1800)
        wait_for_stack(ep, args.ready_timeout)

        print("Running golden-signal cross-check...", flush=True)
        golden = golden_crosscheck(ep, storage, anchor)
        print(
            f"  golden cross-check: {'PASS' if golden['passed'] else 'FAIL'}",
            flush=True,
        )

        print("Running showcase dataset + query parity cross-check...", flush=True)
        dataset = showcase_dataset_crosscheck(ep, storage, args.seed, anchor)
        print(
            f"  dataset cross-check: {'PASS' if dataset['passed'] else 'FAIL'} "
            f"({dataset['points_expected']:,} points)",
            flush=True,
        )

        ingest_rows, warmup_lines = W.ingest_dataset(
            args.seed,
            anchor,
            rate=args.rate,
            warmup_seconds=args.warmup,
            measure_seconds=args.duration,
            cardinality=args.cardinality,
            pickle_ratio=args.pickle_ratio,
        )
        ingest_timestamps = [row[2] for row in ingest_rows]
        storage_prefix = "showcase.ingest."
        storage_start = min(ingest_timestamps)
        storage_end = max(ingest_timestamps) + W.STEP_SECONDS
        ingest_options = IngestOptions(
            rate=args.rate,
            warmup_seconds=args.warmup,
            duration_seconds=args.duration,
            cardinality=args.cardinality,
            pickle_ratio=args.pickle_ratio,
            senders=args.senders,
            drain_timeout_seconds=args.drain_timeout,
        )
        ingest_results: dict[str, Any] = {}
        for stack in args.stack_order_list:
            print(f"Running ingest workload against {stack}...", flush=True)
            storage.reset(stack, storage_prefix)
            result = M.run_ingest_workload(
                ep,
                stack,
                ingest_rows,
                warmup_lines,
                ingest_options,
                storage=storage,
                storage_prefix=storage_prefix,
                storage_start=storage_start,
                storage_end=storage_end,
                prometheus_url=ep.prometheus_url,
            )
            metrics = collect_phase_metrics(
                ep,
                start_epoch=result["metrics_window"]["start_epoch"],
                end_epoch=result["metrics_window"]["end_epoch"],
                process_groups=RUST_PROCESS_GROUPS
                if stack == "rust"
                else BASELINE_PROCESS_GROUPS,
                stack_queries=INGEST_STACK_QUERIES,
                steady_window=result["prometheus_samples_hint"]["steady_window"],
            )
            result["metrics"] = metrics
            ingest_results[stack] = result
            print(
                f"  {stack}: stored {result['storage']['verification']['observed']}/"
                f"{result['storage']['verification']['expected']} "
                f"in {result['storage']['verification']['seconds']}s",
                flush=True,
            )
            time.sleep(1.0)
        raw["ingest"] = ingest_results

        query_window = W.query_window(anchor)
        query_options = QueryOptions(
            rate=args.query_rate,
            warmup_seconds=args.query_warmup,
            duration_seconds=args.query_duration,
            concurrency=args.query_concurrency,
        )
        query_results: dict[str, Any] = {}
        for stack in args.stack_order_list:
            print(f"Running query workload against {stack}...", flush=True)
            base_url = ep.rust_query_url if stack == "rust" else ep.baseline_query_url
            result = M.run_query_workload(
                base_url,
                stack,
                W.SHOWCASE_QUERIES,
                query_window,
                query_options,
            )
            metrics = collect_phase_metrics(
                ep,
                start_epoch=result["metrics_window"]["start_epoch"],
                end_epoch=result["metrics_window"]["end_epoch"],
                process_groups=RUST_PROCESS_GROUPS
                if stack == "rust"
                else BASELINE_PROCESS_GROUPS,
                stack_queries=QUERY_STACK_QUERIES,
                steady_window=result["metrics_window"]["steady_window"],
            )
            result["metrics"] = metrics
            query_results[stack] = result
            print(
                f"  {stack}: {result['requests']['ok_measure']}/"
                f"{result['requests']['completed_measure']} ok, "
                f"p50 {result['latency_ms']['p50_ms']} ms, "
                f"p95 {result['latency_ms']['p95_ms']} ms",
                flush=True,
            )
            time.sleep(1.0)
        raw["query"] = query_results
        raw["correctness"] = {"golden": golden, "dataset": dataset}

        if args.skip_observability:
            observability: dict[str, Any] = {"skipped": True, "passed": None}
        else:
            print("Verifying observability (Prometheus, Alloy, Loki, Grafana)...", flush=True)
            observability = verify_observability(
                ep, lifecycle=lifecycle, output_dir=args.output_dir
            )
            print(
                f"  observability: {'PASS' if observability.get('passed') else 'FAIL'}",
                flush=True,
            )
        raw["observability"] = observability

        limitations: list[str] = []
        if lifecycle != "compose":
            limitations.append(
                "Local sandbox run used native loopback processes instead of Compose containers "
                "because no Docker/Podman runtime is available on this host; container resource "
                "isolation and cgroup metrics are not exercised here."
            )
        limitations.append(
            "Shared sandbox host (see environment); values are evidence for this host and "
            "run, not a production SLA or capacity plan."
        )
        limitations.append(
            "The baseline persists to Whisper inside go-carbon while the Rust stack writes "
            "ClickHouse over HTTP; end-to-end storage throughput includes different storage "
            "engines, and ClickHouse write/query metrics are subject-only."
        )
        limitations.append(
            "Query latency compares each stack's render API path (graphite-api-rs -> "
            "ClickHouse vs graphite-web 1.1.10 -> Whisper through the lightweight "
            "graphite-web-exporter proxy for metric capture) without CPU pinning or "
            "legacy graphite-api 1.1.3 profiling; the graphite-web 1.2.1-pre2 UI bridge "
            "is exercised by the correctness cross-check, not the throughput benchmark."
        )
        limitations.append(
            "Baseline go-carbon v0.19.1 exposes no queue-depth Prometheus gauge; the "
            "queue/backlog panel covers the Rust stack plus baseline TCP receive rate."
        )
        raw["metadata"]["limitations"] = limitations
        raw["metadata"]["completed_at"] = now_iso()

        raw_path = args.output_dir / "raw-results.json"
        raw_relative = os.path.relpath(raw_path, ROOT)
        raw["metadata"]["raw_results_relative"] = raw_relative
        raw_relative_evidence = os.path.relpath(
            args.output_dir / "dashboard-panels.json", ROOT
        )
        raw["metadata"]["dashboard_evidence_relative"] = raw_relative_evidence
        raw_path.write_text(
            json.dumps(raw, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        output_markdown = render_results_markdown(
            raw,
            raw_link=raw_path.name,
            evidence_link="dashboard-panels.json",
        )
        (args.output_dir / "results.md").write_text(output_markdown, encoding="utf-8")
        if not args.no_publish:
            args.published_results.parent.mkdir(parents=True, exist_ok=True)
            published_markdown = render_results_markdown(
                raw,
                raw_link=os.path.relpath(raw_path, args.published_results.parent),
                evidence_link=os.path.relpath(
                    args.output_dir / "dashboard-panels.json",
                    args.published_results.parent,
                ),
            )
            args.published_results.write_text(published_markdown, encoding="utf-8")
        print(f"Wrote raw results: {raw_path}", flush=True)
        print(f"Wrote results report: {args.output_dir / 'results.md'}", flush=True)
        if not args.no_publish:
            print(f"Published results: {args.published_results}", flush=True)

        if not golden["passed"] or not dataset["passed"]:
            exit_code = 1
        if not args.skip_observability and not observability.get("passed"):
            exit_code = 1
        for stack in ("rust", "baseline"):
            if not ingest_results[stack]["storage"]["verification"]["ok"]:
                exit_code = 1
            if query_results[stack]["requests"]["errors_measure"]:
                exit_code = 1
    except Exception as error:  # noqa: BLE001 - surface clean failure and save partial
        print(f"showcase failed: {error}", file=sys.stderr)
        raw["error"] = str(error)
        raw["metadata"]["completed_at"] = now_iso()
        (args.output_dir / "raw-results.json").write_text(
            json.dumps(raw, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        exit_code = 1
    finally:
        if compose is not None and args.teardown:
            print("Stopping showcase Compose stack...", flush=True)
            compose.run(["down", "--remove-orphans"], timeout=180, check=False)
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
