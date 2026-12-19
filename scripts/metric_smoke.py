#!/usr/bin/env python3
"""Check the shared Prometheus metric contract and workload counter movement.

This is an operational smoke check, not part of the drop-in compatibility
contract (internal operational metrics are explicitly excluded from the
contract). It verifies that every expected scrape target is up, that the
required metric families are scraped, and that core pipeline counters move when
golden-shaped signals are ingested and queried.
"""

from __future__ import annotations

import argparse
import glob
import json
import math
import os
import socket
import stat
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parents[1]

DEFAULT_EXPECTED_JOBS: Tuple[str, ...] = (
    "prometheus",
    "carbon-relay-rs",
    "go-carbon-rs",
    "graphite-api-rs",
    "clickhouse",
    "graphite-web",
    "grafana",
    "alloy",
)

PRESENCE_QUERIES: Tuple[Tuple[str, str], ...] = (
    ("relay-build-info", "carbon_relay_build_info == 1"),
    ("relay-points-accepted", "carbon_relay_points_accepted_total"),
    ("relay-points-rejected", "carbon_relay_points_rejected_total"),
    ("relay-points-sent", "carbon_relay_points_sent_total"),
    ("relay-points-dropped", "carbon_relay_points_dropped_total"),
    ("relay-destination-queue-depth", "carbon_relay_destination_queue_depth"),
    ("relay-spool-depth", "carbon_relay_spool_live_depth"),
    ("ingest-build-info", "brownfield_ingest_build_info == 1"),
    ("graphite-api-build-info", "brownfield_graphite_api_build_info == 1"),
    ("clickhouse-info", 'ClickHouse_Info{job="clickhouse"} == 1'),
    ("clickhouse-inserted-rows", "ClickHouseProfileEvents_InsertedRows"),
    ("clickhouse-insert-query", "ClickHouseProfileEvents_InsertQuery"),
    ("graphite-web-probe", 'graphite_web_up{job="graphite-web"} == 1'),
    ("graphite-web-query-errors", "graphite_web_query_errors_total"),
    ("grafana-build-info", "grafana_build_info == 1"),
    ("ingest-points-accepted", "brownfield_ingest_points_accepted_total"),
    ("ingest-points-rejected", "brownfield_ingest_points_rejected_total"),
    (
        "ingest-clickhouse-rows-written",
        "brownfield_ingest_clickhouse_rows_written_total",
    ),
    (
        "ingest-clickhouse-write-errors",
        "brownfield_ingest_clickhouse_write_errors_total",
    ),
    (
        "ingest-clickhouse-batches-written",
        "brownfield_ingest_clickhouse_batches_written_total",
    ),
    ("ingest-queue-depth", "brownfield_ingest_queue_depth"),
    (
        "ingest-clickhouse-write-latency",
        "brownfield_ingest_clickhouse_write_duration_seconds_count",
    ),
    ("graphite-api-http-requests", "brownfield_graphite_api_http_requests_total"),
    (
        "graphite-api-clickhouse-queries",
        "brownfield_graphite_api_clickhouse_queries_total",
    ),
    (
        "graphite-api-clickhouse-query-errors",
        "brownfield_graphite_api_clickhouse_query_errors_total",
    ),
    (
        "graphite-api-clickhouse-query-rows",
        "brownfield_graphite_api_clickhouse_query_rows_total",
    ),
    (
        "graphite-api-http-latency",
        "brownfield_graphite_api_http_request_duration_seconds_count",
    ),
    (
        "graphite-api-clickhouse-query-latency",
        "brownfield_graphite_api_clickhouse_query_duration_seconds_count",
    ),
    # Grafana Alloy in the base demo stack (BRO-189): Alloy self scrape,
    # remote-written scrape targets, and host/process series.
    ("alloy-up", 'up{job="alloy"} == 1'),
    (
        "alloy-host-remote-write-target",
        'min(up{job=~"alloy-host|integrations/unix"}) == 1',
    ),
    (
        "alloy-processes-remote-write-target",
        'min(up{job=~"alloy-processes|integrations/process"}) == 1',
    ),
    (
        "alloy-containers-remote-write-target",
        'min(up{job=~"alloy-containers|integrations/cadvisor"}) == 1',
    ),
    (
        "alloy-stack-remote-write-target",
        'min(up{job="alloy-rust-stack"}) == 1',
    ),
    (
        "alloy-host-cpu-metric",
        'node_cpu_seconds_total{job=~"alloy-host|integrations/unix"}',
    ),
    (
        "alloy-process-cpu-metric",
        'namedprocess_namegroup_cpu_seconds_total{job=~"alloy-processes|integrations/process"}',
    ),
    (
        "alloy-process-rss-metric",
        'namedprocess_namegroup_memory_bytes{memtype="resident",job=~"alloy-processes|integrations/process"}',
    ),
)

# Container metrics are only expected when a Docker-compatible socket is
# available to Alloy (Docker/rootless Podman with a socket). `verify.py`
# applies the same detection and skips the container dashboard panels honestly
# when no socket is present.
ALLOY_CONTAINER_PRESENCE_QUERIES: Tuple[Tuple[str, str], ...] = (
    (
        "alloy-container-cpu-metric",
        'container_cpu_usage_seconds_total{job=~"alloy-containers|integrations/cadvisor"}',
    ),
    (
        "alloy-container-memory-metric",
        'container_memory_working_set_bytes{job=~"alloy-containers|integrations/cadvisor"}',
    ),
)


def alloy_container_metrics_expected() -> bool:
    """Whether container metrics should be asserted for this run.

    Override with ``ALLOY_CONTAINER_METRICS=1`` (require) or ``=0`` (skip);
    otherwise auto-detect a live Docker/Podman socket that Alloy can use.
    """

    override = os.environ.get("ALLOY_CONTAINER_METRICS", "").strip().lower()
    if override in ("1", "true", "yes", "required"):
        return True
    if override in ("0", "false", "no", "skip"):
        return False
    candidates: List[str] = []
    socket_env = os.environ.get("CONTAINER_SOCKET", "").strip()
    if socket_env:
        path = socket_env[len("unix://"):] if socket_env.startswith("unix://") else socket_env
        candidates.append(path)
        if path.startswith("/host/run/"):
            candidates.append("/run/" + path[len("/host/run/"):])
    candidates.extend(["/var/run/docker.sock", "/run/docker.sock"])
    xdg_runtime = os.environ.get("XDG_RUNTIME_DIR")
    if xdg_runtime:
        candidates.append(os.path.join(xdg_runtime, "podman", "podman.sock"))
    candidates.extend(glob.glob("/run/user/*/podman/podman.sock"))
    for candidate in candidates:
        try:
            if stat.S_ISSOCK(os.stat(candidate).st_mode):
                return True
        except OSError:
            continue
    return False


class SmokeError(RuntimeError):
    pass


def _http_json(url: str, timeout: float = 10.0) -> Any:
    request = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")[:500]
        raise SmokeError(f"HTTP {exc.code} from {url}: {body}") from exc
    except (urllib.error.URLError, OSError, json.JSONDecodeError) as exc:
        raise SmokeError(f"request to {url} failed: {exc}") from exc


def prometheus_query(base_url: str, expression: str, timeout: float = 10.0) -> List[Dict[str, Any]]:
    query = urllib.parse.urlencode({"query": expression})
    payload = _http_json(f"{base_url.rstrip('/')}/api/v1/query?{query}", timeout=timeout)
    if not isinstance(payload, dict) or payload.get("status") != "success":
        raise SmokeError(
            f"Prometheus query {expression!r} returned status "
            f"{payload.get('status') if isinstance(payload, dict) else payload!r}"
        )
    result = payload.get("data", {}).get("result", [])
    return result if isinstance(result, list) else []


def parse_vector_sum(result: Sequence[Dict[str, Any]]) -> Optional[float]:
    total = 0.0
    found = False
    for item in result:
        value = item.get("value")
        if not isinstance(value, list) or len(value) != 2:
            continue
        try:
            number = float(value[1])
        except (TypeError, ValueError):
            continue
        if not math.isfinite(number):
            continue
        total += number
        found = True
    return total if found else None


def prometheus_scalar(base_url: str, expression: str) -> Optional[float]:
    return parse_vector_sum(prometheus_query(base_url, expression))


def target_problems(base_url: str, expected_jobs: Sequence[str]) -> List[str]:
    payload = _http_json(f"{base_url.rstrip('/')}/api/v1/targets?state=active")
    by_job: Dict[str, List[Dict[str, Any]]] = {}
    if isinstance(payload, dict):
        for target in payload.get("data", {}).get("activeTargets", []):
            job = target.get("labels", {}).get("job")
            if job:
                by_job.setdefault(job, []).append(target)
    problems: List[str] = []
    for job in expected_jobs:
        targets = by_job.get(job, [])
        if not targets:
            problems.append(f"{job} (missing)")
            continue
        down = [target for target in targets if target.get("health") != "up"]
        if down:
            detail = "; ".join(
                str(target.get("lastError") or target.get("health") or "down")
                for target in down
            )
            problems.append(f"{job} (down: {detail})")
    return problems


def _wait_for(label: str, timeout: float, probe: Any) -> Any:
    """Poll probe until it returns (True, value), raising SmokeError on timeout."""

    deadline = time.monotonic() + timeout
    last_error = "no result"
    while True:
        try:
            ok, value = probe()
            if ok:
                return value
            last_error = "condition not met"
        except SmokeError as exc:
            last_error = str(exc)
        if time.monotonic() >= deadline:
            raise SmokeError(f"{label} did not satisfy within {timeout:.0f}s: {last_error}")
        time.sleep(1.0)


def _wait_for_scalar_delta(
    base_url: str,
    expression: str,
    baseline: float,
    minimum_delta: float,
    timeout: float,
) -> float:
    def probe() -> Tuple[bool, Optional[float]]:
        value = prometheus_scalar(base_url, expression)
        return value is not None and value >= baseline + minimum_delta, value

    return _wait_for(f"counter {expression!r}", timeout, probe)


def send_plaintext(carbon: Tuple[str, int], metric: str, base: int, timeout: float = 5.0) -> int:
    points = [(base - 180, 10.0), (base - 120, 20.0), (base - 60, 30.0)]
    payload = "".join(f"{metric} {value} {timestamp}\n" for timestamp, value in points)
    with socket.create_connection(carbon, timeout=timeout) as connection:
        connection.sendall(payload.encode("utf-8"))
    return len(points)


def fetch_render_series(render_url: str, metric: str, base: int, timeout: float = 10.0) -> int:
    query = urllib.parse.urlencode(
        {
            "target": f"sumSeries({metric})",
            "from": str(base - 240),
            "until": str(base),
            "format": "json",
        }
    )
    payload = _http_json(f"{render_url}?{query}", timeout=timeout)
    if not isinstance(payload, list):
        raise SmokeError(f"render endpoint did not return a JSON list: {type(payload).__name__}")
    return len(payload)


def _check(check_id: str, description: str, passed: bool, expected: Any, actual: Any, detail: str) -> Dict[str, Any]:
    return {
        "id": check_id,
        "description": description,
        "status": "passed" if passed else "failed",
        "expected": expected,
        "actual": actual,
        "detail": detail,
    }


def _load_target_defaults(target_path: Optional[Path]) -> Dict[str, Any]:
    if target_path is None:
        return {}
    payload = json.loads(target_path.read_text(encoding="utf-8"))
    prometheus = payload.get("prometheus") if isinstance(payload, dict) else None
    return prometheus if isinstance(prometheus, dict) else {}


def run(args: argparse.Namespace) -> int:
    defaults = _load_target_defaults(args.target)
    prometheus_url = args.prometheus or defaults.get("url") or "http://127.0.0.1:9090"
    expected_jobs = tuple(args.expected_jobs.split(",")) if args.expected_jobs else tuple(
        defaults.get("expected_jobs") or DEFAULT_EXPECTED_JOBS
    )
    workload = defaults.get("workload") or {}
    carbon_section = workload.get("carbon") or {}
    carbon = (
        args.carbon_host or carbon_section.get("host") or "127.0.0.1",
        args.carbon_port or carbon_section.get("port") or 2003,
    )
    render_url = args.render_url or workload.get("render_url") or "http://127.0.0.1:8080/render"

    checks: List[Dict[str, Any]] = []
    deadline = time.monotonic() + args.wait_seconds
    target_error = ""
    try:
        while True:
            try:
                problems = target_problems(prometheus_url, expected_jobs)
            except SmokeError as exc:
                problems = [str(exc)]
            if not problems:
                break
            target_error = "; ".join(problems)
            if time.monotonic() >= deadline:
                raise SmokeError(f"targets not healthy: {target_error}")
            time.sleep(1.0)
    except SmokeError as exc:
        checks.append(
            _check(
                "scrape-targets",
                "Every expected Prometheus job is active and up.",
                False,
                list(expected_jobs),
                None,
                str(exc),
            )
        )
        return _finish(checks, prometheus_url, args)
    checks.append(
        _check(
            "scrape-targets",
            "Every expected Prometheus job is active and up.",
            True,
            list(expected_jobs),
            list(expected_jobs),
            f"{len(expected_jobs)}/{len(expected_jobs)} jobs up.",
        )
    )

    presence_queries = list(PRESENCE_QUERIES)
    if alloy_container_metrics_expected():
        presence_queries.extend(ALLOY_CONTAINER_PRESENCE_QUERIES)
    for query_id, expression in presence_queries:
        try:
            value = _wait_for(
                f"metric {query_id}",
                args.wait_seconds,
                lambda expression=expression: (
                    (scalar := prometheus_scalar(prometheus_url, expression)) is not None,
                    scalar,
                ),
            )
            checks.append(
                _check(
                    f"metric-{query_id}",
                    f"Required metric family is scraped: {expression}.",
                    True,
                    "present",
                    value,
                    "metric present",
                )
            )
        except SmokeError as exc:
            checks.append(
                _check(
                    f"metric-{query_id}",
                    f"Required metric family is scraped: {expression}.",
                    False,
                    "present",
                    None,
                    str(exc),
                )
            )

    if not args.skip_workload and all(check["status"] == "passed" for check in checks):
        checks.extend(_workload_checks(prometheus_url, carbon, render_url, args.wait_seconds))

    return _finish(checks, prometheus_url, args)


def _workload_checks(
    prometheus_url: str,
    carbon: Tuple[str, int],
    render_url: str,
    wait_seconds: float,
) -> List[Dict[str, Any]]:
    checks: List[Dict[str, Any]] = []
    accepted_expr = "sum(brownfield_ingest_points_accepted_total)"
    rows_expr = "sum(brownfield_ingest_clickhouse_rows_written_total)"
    render_requests_expr = 'sum(brownfield_graphite_api_http_requests_total{route="render"})'
    api_queries_expr = "sum(brownfield_graphite_api_clickhouse_queries_total)"
    function_expr = 'sum(brownfield_graphite_api_render_function_requests_total{function="sumSeries"})'

    def baseline(expression: str) -> float:
        value = prometheus_scalar(prometheus_url, expression)
        return 0.0 if value is None else value

    try:
        accepted_before = baseline(accepted_expr)
        rows_before = baseline(rows_expr)
        render_before = baseline(render_requests_expr)
        queries_before = baseline(api_queries_expr)
        function_before = baseline(function_expr)
    except SmokeError as exc:
        return [
            _check(
                "workload-baseline",
                "Core pipeline counters have a readable baseline.",
                False,
                "readable counters",
                None,
                str(exc),
            )
        ]

    base = (int(time.time()) // 60) * 60
    metric = f"golden.metric_smoke.{int(time.time() * 1000)}"
    sent = 0
    try:
        sent = send_plaintext(carbon, metric, base)
    except OSError as exc:
        return [
            _check(
                "ingest-workload",
                "Golden-shaped plaintext points are accepted by Carbon.",
                False,
                "accepted",
                None,
                f"failed to send plaintext to {carbon[0]}:{carbon[1]}: {exc}",
            )
        ]

    for check_id, expression, before, minimum in (
        ("ingest-counter-moved", accepted_expr, accepted_before, sent),
        ("clickhouse-rows-counter-moved", rows_expr, rows_before, sent),
    ):
        try:
            after = _wait_for_scalar_delta(prometheus_url, expression, before, minimum, wait_seconds)
            checks.append(
                _check(
                    check_id,
                    f"Counter increases after ingesting {sent} points: {expression}.",
                    True,
                    f">= {before + minimum}",
                    after,
                    f"delta {after - before:.0f}",
                )
            )
        except SmokeError as exc:
            checks.append(
                _check(
                    check_id,
                    f"Counter increases after ingesting {sent} points: {expression}.",
                    False,
                    f">= {before + minimum}",
                    None,
                    str(exc),
                )
            )

    if not all(check["status"] == "passed" for check in checks):
        return checks

    try:
        series = fetch_render_series(render_url, metric, base)
        checks.append(
            _check(
                "render-workload",
                "The Graphite API returns a series for the ingested metric.",
                series >= 1,
                ">= 1 series",
                series,
                f"{series} series returned",
            )
        )
    except SmokeError as exc:
        checks.append(
            _check(
                "render-workload",
                "The Graphite API returns a series for the ingested metric.",
                False,
                ">= 1 series",
                None,
                str(exc),
            )
        )
        return checks

    for check_id, expression, before in (
        ("render-request-counter-moved", render_requests_expr, render_before),
        ("graphite-api-query-counter-moved", api_queries_expr, queries_before),
        ("render-function-counter-moved", function_expr, function_before),
    ):
        try:
            after = _wait_for_scalar_delta(prometheus_url, expression, before, 1, wait_seconds)
            checks.append(
                _check(
                    check_id,
                    f"Counter increases after a render query: {expression}.",
                    True,
                    f">= {before + 1}",
                    after,
                    f"delta {after - before:.0f}",
                )
            )
        except SmokeError as exc:
            checks.append(
                _check(
                    check_id,
                    f"Counter increases after a render query: {expression}.",
                    False,
                    f">= {before + 1}",
                    None,
                    str(exc),
                )
            )
    return checks


def _finish(checks: List[Dict[str, Any]], prometheus_url: str, args: argparse.Namespace) -> int:
    passed = sum(1 for check in checks if check["status"] == "passed")
    failed = len(checks) - passed
    report = {
        "schema": 1,
        "generated_at": datetime.now(tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "prometheus": prometheus_url,
        "summary": {"total": len(checks), "passed": passed, "failed": failed},
        "checks": checks,
    }
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        for check in checks:
            status = check["status"].upper()
            print(f"{status:6} {check['id']}: {check['detail']}")
        print(
            f"Summary: {passed} passed, {failed} failed ({len(checks)} total)"
        )
        if args.report:
            print(f"Report: {args.report}")
    return 0 if failed == 0 else 1


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", type=Path, help="optional conformance target JSON with a prometheus block")
    parser.add_argument("--prometheus", help="Prometheus base URL (default: http://127.0.0.1:9090)")
    parser.add_argument("--expected-jobs", help="comma-separated Prometheus job names")
    parser.add_argument("--carbon-host", help="Carbon plaintext host")
    parser.add_argument("--carbon-port", type=int, help="Carbon plaintext port")
    parser.add_argument("--render-url", help="Graphite API render URL")
    parser.add_argument("--wait-seconds", type=float, default=60.0)
    parser.add_argument("--skip-workload", action="store_true", help="only check targets and metric presence")
    parser.add_argument("--report", type=Path, help="write the JSON report to this path")
    parser.add_argument("--json", action="store_true", help="print the JSON report to stdout")
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    args = _parser().parse_args(argv)
    try:
        return run(args)
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
