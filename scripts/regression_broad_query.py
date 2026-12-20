#!/usr/bin/env python3
"""Always-on regression probe: a broad wildcard render query stays in budget.

Seeds a representative set of series through the documented plaintext path,
waits for the rows to land in ClickHouse, then times broad wildcard queries
against graphite-api ``/render``. The query must return HTTP 200 with every
seeded series inside the latency budget (default 10s, the Grafana/graphite-web
fetch timeout noted in BRO-212).
"""

from __future__ import annotations

import argparse
import json
import math
import socket
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from stacklib import (
    body_snippet,
    clickhouse_headers,
    clickhouse_table,
    env,
    http_request,
)

STEP_SECONDS = 60
DEFAULT_SERIES_COUNT = 200
DEFAULT_BUDGET_SECONDS = 10.0
DEFAULT_WAIT_SECONDS = 30.0
DEFAULT_TRIALS = 3


class ProbeError(RuntimeError):
    pass


def utc_now() -> str:
    return datetime.now(tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _check(
    check_id: str,
    description: str,
    passed: bool,
    expected: Any,
    actual: Any,
    detail: str,
) -> Dict[str, Any]:
    return {
        "id": check_id,
        "description": description,
        "status": "passed" if passed else "failed",
        "expected": expected,
        "actual": actual,
        "detail": detail,
    }


def build_workload(series_count: int, now: Optional[int] = None) -> Dict[str, Any]:
    if series_count <= 0:
        raise ProbeError("series count must be positive")
    timestamp = int(time.time() if now is None else now)
    base = (timestamp // STEP_SECONDS) * STEP_SECONDS
    prefix = f"regression.broad.{timestamp}"
    metrics = [f"{prefix}.{index:04d}.value" for index in range(series_count)]
    points: List[Tuple[str, float, int]] = []
    for index, metric in enumerate(metrics):
        value = float(index + 1)
        points.append((metric, value, base - STEP_SECONDS))
        points.append((metric, value + 0.5, base))
    return {
        "base": base,
        "from": base - 120,
        "until": base,
        "prefix": prefix,
        "wildcard_target": f"{prefix}.*.value",
        "metrics": metrics,
        "points": points,
        "expected_rows": len(points),
    }


def encode_plaintext(points: List[Tuple[str, float, int]]) -> bytes:
    return "".join(f"{name} {value!r} {ts}\n" for name, value, ts in points).encode("utf-8")


def send_plaintext(host: str, port: int, payload: bytes, timeout: float = 15.0) -> None:
    try:
        with socket.create_connection((host, port), timeout=timeout) as connection:
            connection.settimeout(timeout)
            connection.sendall(payload)
    except OSError as exc:
        raise ProbeError(f"could not send broad-query workload to {host}:{port}: {exc}") from exc


def count_stored_rows(clickhouse_url: str, prefix: str, base: int) -> int:
    sql = (
        f"SELECT count() FROM {clickhouse_table()} FINAL "
        f"WHERE startsWith(metric, {sql_string(prefix)}) "
        f"AND timestamp >= toDateTime({base - STEP_SECONDS}) "
        f"AND timestamp <= toDateTime({base})"
    )
    response = http_request(
        clickhouse_url.rstrip("/"),
        method="POST",
        body=sql.encode("utf-8"),
        headers=clickhouse_headers(),
        timeout=10.0,
    )
    if response.status != 200:
        raise ProbeError(
            f"ClickHouse query failed (HTTP {response.status}): {body_snippet(response)}"
        )
    try:
        return int(response.body.decode("utf-8", errors="replace").strip())
    except ValueError as exc:
        raise ProbeError(f"ClickHouse returned a non-integer count: {exc}") from exc


def sql_string(value: str) -> str:
    return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"


def wait_for_rows(
    clickhouse_url: str, prefix: str, base: int, expected: int, wait_seconds: float
) -> Tuple[bool, int, str]:
    deadline = time.monotonic() + max(wait_seconds, 0.0)
    last_count = -1
    last_error = "no attempt"
    while True:
        try:
            last_count = count_stored_rows(clickhouse_url, prefix, base)
            if last_count == expected:
                return True, last_count, f"{last_count} rows stored"
            last_error = f"found {last_count} rows, expected {expected}"
        except Exception as exc:  # noqa: BLE001 - retry until deadline
            last_error = str(exc)
        if time.monotonic() >= deadline:
            return False, last_count, last_error
        time.sleep(0.5)


def prometheus_p95(render_p95_expression: str, prometheus_url: str) -> Dict[str, Any]:
    query = urllib.parse.urlencode({"query": render_p95_expression})
    request = urllib.request.Request(
        f"{prometheus_url.rstrip('/')}/api/v1/query?{query}", method="GET"
    )
    try:
        with urllib.request.urlopen(request, timeout=5.0) as response:
            payload = json.loads(response.read().decode("utf-8"))
        result = (payload.get("data") or {}).get("result") or []
        values: List[float] = []
        for item in result:
            try:
                number = float(item["value"][1])
            except (KeyError, IndexError, TypeError, ValueError):
                continue
            if math.isfinite(number):
                values.append(number)
        return {"expression": render_p95_expression, "values": values}
    except Exception as exc:  # noqa: BLE001 - best-effort evidence only
        return {"expression": render_p95_expression, "error": str(exc)}


def broad_query_once(
    render_url: str, target: str, from_ts: int, until_ts: int, timeout: float
) -> Dict[str, Any]:
    query = urllib.parse.urlencode(
        {
            "target": target,
            "from": str(from_ts),
            "until": str(until_ts),
            "format": "json",
        }
    )
    started = time.perf_counter()
    try:
        response = http_request(f"{render_url}?{query}", timeout=timeout)
        elapsed = time.perf_counter() - started
        if response.status != 200:
            return {
                "status": response.status,
                "elapsed_seconds": elapsed,
                "series": None,
                "error": body_snippet(response),
            }
        payload = json.loads(response.body.decode("utf-8"))
        if not isinstance(payload, list):
            return {
                "status": response.status,
                "elapsed_seconds": elapsed,
                "series": None,
                "error": f"expected JSON list, got {type(payload).__name__}",
            }
        return {
            "status": response.status,
            "elapsed_seconds": elapsed,
            "series": len(payload),
            "error": None,
        }
    except Exception as exc:  # noqa: BLE001 - report attempt failure
        elapsed = time.perf_counter() - started
        return {
            "status": None,
            "elapsed_seconds": elapsed,
            "series": None,
            "error": str(exc),
        }


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prometheus", default=env("PROMETHEUS_URL", "http://127.0.0.1:9090"))
    parser.add_argument("--clickhouse-url", default=env("CLICKHOUSE_URL", "http://127.0.0.1:8123"))
    parser.add_argument("--carbon-host", default=env("CARBON_HOST", "127.0.0.1"))
    parser.add_argument("--carbon-port", type=int, default=int(env("CARBON_PORT", "2003")))
    parser.add_argument(
        "--render-url",
        default=env("GRAPHITE_API_RENDER_URL", "http://127.0.0.1:8080/render"),
    )
    parser.add_argument("--series-count", type=int, default=DEFAULT_SERIES_COUNT)
    parser.add_argument("--budget-seconds", type=float, default=DEFAULT_BUDGET_SECONDS)
    parser.add_argument("--wait-seconds", type=float, default=DEFAULT_WAIT_SECONDS)
    parser.add_argument("--trials", type=int, default=DEFAULT_TRIALS)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--json", action="store_true")
    return parser


def run(args: argparse.Namespace) -> int:
    checks: List[Dict[str, Any]] = []
    try:
        workload = build_workload(args.series_count)
    except ProbeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    report: Dict[str, Any] = {
        "schema": 1,
        "kind": "broad-query",
        "generated_at": utc_now(),
        "endpoints": {
            "plaintext": f"{args.carbon_host}:{args.carbon_port}",
            "render": args.render_url,
        },
        "budget_seconds": args.budget_seconds,
        "trials": args.trials,
        "workload": {
            "prefix": workload["prefix"],
            "wildcard_target": workload["wildcard_target"],
            "series_count": args.series_count,
            "points_per_series": 2,
            "expected_rows": workload["expected_rows"],
            "base": workload["base"],
            "from": workload["from"],
            "until": workload["until"],
        },
        "checks": checks,
    }

    payload = encode_plaintext(workload["points"])
    try:
        send_plaintext(args.carbon_host, args.carbon_port, payload)
        send_ok, send_detail = True, f"sent {args.series_count} series ({len(payload)} bytes)"
    except ProbeError as exc:
        send_ok, send_detail = False, str(exc)
    checks.append(
        _check(
            "broad-query-send",
            "Broad-query series workload was accepted on the plaintext path.",
            send_ok,
            f"{args.series_count} series x 2 points",
            send_ok,
            send_detail,
        )
    )

    rows_ok, rows_count, rows_detail = wait_for_rows(
        args.clickhouse_url,
        workload["prefix"],
        workload["base"],
        workload["expected_rows"],
        args.wait_seconds,
    )
    checks.append(
        _check(
            "broad-query-data-ready",
            "All broad-query workload rows landed in ClickHouse.",
            rows_ok,
            workload["expected_rows"],
            rows_count,
            rows_detail,
        )
    )

    # Even if rows are missing we still time the query: a fast wrong answer is a
    # separate observable failure (series count check below).
    attempts: List[Dict[str, Any]] = []
    timeout = max(args.budget_seconds * 2.0 + 5.0, 15.0)
    for _ in range(max(args.trials, 1)):
        attempts.append(
            broad_query_once(
                args.render_url,
                workload["wildcard_target"],
                workload["from"],
                workload["until"],
                timeout,
            )
        )
    report["attempts"] = attempts
    statuses = [attempt["status"] for attempt in attempts]
    check_ok = all(status == 200 for status in statuses)
    checks.append(
        _check(
            "broad-query-http-status",
            "Broad wildcard render query returned HTTP 200 on every trial.",
            check_ok,
            200,
            statuses,
            "; ".join(
                f"trial {i + 1}: status={a['status']} error={a['error']}"
                for i, a in enumerate(attempts)
            ),
        )
    )

    series_counts = [attempt["series"] for attempt in attempts]
    carry_ok = all(count == args.series_count for count in series_counts)
    checks.append(
        _check(
            "broad-query-series-count",
            "Broad wildcard query returned every seeded series.",
            carry_ok,
            args.series_count,
            series_counts,
            f"target={workload['wildcard_target']} series counts={series_counts}",
        )
    )

    durations = [attempt["elapsed_seconds"] for attempt in attempts]
    max_duration = max(durations) if durations else float("inf")
    budget_ok = check_ok and max_duration <= args.budget_seconds
    checks.append(
        _check(
            "broad-query-budget",
            "Broad wildcard query stayed inside the latency budget.",
            budget_ok,
            f"<= {args.budget_seconds:.3f}s",
            round(max_duration, 4),
            f"trial durations={[round(d, 4) for d in durations]}s max={max_duration:.4f}s "
            f"budget={args.budget_seconds:.3f}s",
        )
    )

    p95_expression = (
        "histogram_quantile(0.95, sum by (le) "
        '(rate(brownfield_graphite_api_http_request_duration_seconds_bucket{job="graphite-api-rs",route="render"}[5m])))'
    )
    report["render_p95_observation"] = prometheus_p95(p95_expression, args.prometheus)
    report["max_duration_seconds"] = round(max_duration, 4)

    return _finish(report, args)


def _finish(report: Dict[str, Any], args: argparse.Namespace) -> int:
    checks = report["checks"]
    passed = sum(1 for check in checks if check["status"] == "passed")
    failed = len(checks) - passed
    report["summary"] = {"total": len(checks), "passed": passed, "failed": failed}
    report["status"] = "passed" if failed == 0 else "failed"
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(
            json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        for check in checks:
            print(f"{check['status'].upper():6} {check['id']}: {check['detail']}")
        print(f"Summary: {passed} passed, {failed} failed ({len(checks)} total)")
        if args.report:
            print(f"Report: {args.report}")
    return 0 if failed == 0 else 1


def main(argv: Optional[List[str]] = None) -> int:
    args = _parser().parse_args(argv)
    try:
        return run(args)
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
