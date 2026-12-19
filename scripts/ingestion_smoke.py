#!/usr/bin/env python3
"""Prove a fresh point traverses the documented ingest path end to end.

Sends a unique metric over Carbon plaintext TCP (host port 2003 -> carbon-relay
-> ingest:2003 -> go-carbon-rs -> ClickHouse), then verifies that:

1. the rows land in ClickHouse within the wait budget (default 15s, a small
   multiple of the stack's 5s Prometheus scrape interval),
2. ``graphite-api`` returns the series with the exact values, and
3. Grafana's provisioned Graphite datasource returns the series through
   ``/api/ds/query``.

It fails loudly, with ingest ``/readyz`` diagnostics, when every container
reports healthy but no points are being ingested.
"""

from __future__ import annotations

import argparse
import json
import math
import socket
import sys
import time
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from stacklib import (
    body_snippet,
    clickhouse_query_text,
    clickhouse_table,
    decode_json,
    env,
    grafana_auth_header,
    http_request,
    service_urls,
    sql_string_literal,
)

DEFAULT_METRIC_PREFIX = "brownfield.ingest_smoke"
DEFAULT_WAIT_SECONDS = 15.0
EXPECTED_OFFSETS = (-120, -60, 0)
EXPECTED_VALUES = (11.0, 22.0, 33.5)


class SmokeError(RuntimeError):
    pass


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


def build_points(metric: str, base: int) -> List[Tuple[str, float, int]]:
    return [
        (metric, value, base + offset)
        for offset, value in zip(EXPECTED_OFFSETS, EXPECTED_VALUES)
    ]


def send_plaintext(
    carbon_host: str, carbon_port: int, points: List[Tuple[str, float, int]]
) -> bytes:
    payload = "".join(
        f"{metric} {value} {timestamp}\n" for metric, value, timestamp in points
    ).encode("utf-8")
    try:
        with socket.create_connection((carbon_host, carbon_port), timeout=5.0) as conn:
            conn.sendall(payload)
    except OSError as error:
        raise SmokeError(
            f"could not send plaintext to {carbon_host}:{carbon_port} "
            f"(documented Carbon TCP path): {error}"
        ) from error
    return payload


def ingest_readyz_detail(urls: Dict[str, str]) -> str:
    try:
        response = http_request(urls["ingest"] + "/readyz", timeout=12.0)
        body = body_snippet(response, 300)
        return f"ingest /readyz -> HTTP {response.status} {body}"
    except Exception as error:  # noqa: BLE001 - diagnostics are best effort
        return f"ingest /readyz unreachable: {error}"


def wait_for_clickhouse(
    metric: str,
    base: int,
    wait_seconds: float,
    urls: Dict[str, str],
) -> Tuple[Dict[int, float], float]:
    expected = {base + offset: value for offset, value in zip(EXPECTED_OFFSETS, EXPECTED_VALUES)}
    sql = (
        f"SELECT toUnixTimestamp(timestamp) AS ts, value "
        f"FROM {clickhouse_table()} FINAL "
        f"WHERE metric = {sql_string_literal(metric)} "
        f"AND timestamp >= toDateTime({base - 180}) "
        f"AND timestamp <= toDateTime({base + 60}) "
        f"ORDER BY timestamp FORMAT JSONEachRow"
    )
    started = time.monotonic()
    deadline = started + wait_seconds
    last_state = "no response from ClickHouse"
    while True:
        try:
            text = clickhouse_query_text(sql, timeout=10.0)
            rows = [json.loads(line) for line in text.splitlines() if line.strip()]
            actual: Dict[int, float] = {}
            for row in rows:
                actual[int(row["ts"])] = float(row["value"])
            if actual.keys() == expected.keys() and all(
                math.isclose(actual[ts], value, rel_tol=0.0, abs_tol=1e-9)
                for ts, value in expected.items()
            ):
                return actual, time.monotonic() - started
            last_state = (
                f"found {len(actual)} of {len(expected)} rows for {metric}: {actual!r}"
            )
        except Exception as error:  # noqa: BLE001 - retry until deadline
            last_state = str(error)
        if time.monotonic() >= deadline:
            raise SmokeError(
                f"zero/full points for {metric} did not reach ClickHouse within "
                f"{wait_seconds:.1f}s ({last_state}). Containers may all report "
                f"healthy while ingestion is stalled; {ingest_readyz_detail(urls)}"
            )
        time.sleep(0.25)


def check_graphite_api(metric: str, base: int, urls: Dict[str, str]) -> List[float]:
    query = urllib.parse.urlencode(
        {
            "target": metric,
            "from": str(base - 180),
            "until": str(base),
            "format": "json",
        }
    )
    response = http_request(
        f"{urls['graphite_api']}/render?{query}", timeout=15.0
    )
    if response.status != 200:
        raise SmokeError(
            f"graphite-api /render returned HTTP {response.status}: "
            f"{body_snippet(response)}"
        )
    payload = decode_json(response, "graphite-api render")
    if not isinstance(payload, list) or not payload:
        raise SmokeError(f"graphite-api /render returned no series: {payload!r}")
    values: List[float] = []
    for series in payload:
        if not isinstance(series, dict):
            continue
        for point in series.get("datapoints") or []:
            if (
                isinstance(point, list)
                and len(point) == 2
                and isinstance(point[0], (int, float))
                and not isinstance(point[0], bool)
            ):
                values.append(float(point[0]))
    missing = [
        expected
        for expected in EXPECTED_VALUES
        if not any(math.isclose(value, expected, abs_tol=1e-9) for value in values)
    ]
    if missing:
        raise SmokeError(
            f"graphite-api /render for {metric} is missing values {missing}; "
            f"returned {values}"
        )
    return values


def _numeric_frame_values(frames: List[Dict[str, Any]]) -> List[float]:
    values: List[float] = []
    for frame in frames:
        columns = frame.get("data", {}).get("values", [])
        if not isinstance(columns, list):
            continue
        # The first column is the time axis; remaining columns are values.
        for column in columns[1:]:
            if not isinstance(column, list):
                continue
            for value in column:
                if (
                    isinstance(value, (int, float))
                    and not isinstance(value, bool)
                    and math.isfinite(float(value))
                ):
                    values.append(float(value))
    return values


def check_grafana(metric: str, base: int, urls: Dict[str, str]) -> List[float]:
    grafana = urls["grafana"]
    auth = grafana_auth_header()
    health = decode_json(
        http_request(grafana + "/api/health", headers=auth, timeout=10.0),
        "Grafana health",
    )
    if not isinstance(health, dict) or health.get("database") != "ok":
        raise SmokeError(f"Grafana health check failed: {health!r}")
    payload = {
        "queries": [
            {
                "refId": "A",
                "datasource": {"type": "graphite", "uid": "graphite"},
                "target": f"sumSeries({metric})",
            }
        ],
        "from": str((base - 240) * 1000),
        "to": str((base + 60) * 1000),
    }
    response = http_request(
        grafana + "/api/ds/query",
        method="POST",
        body=json.dumps(payload).encode("utf-8"),
        headers={**auth, "Content-Type": "application/json"},
        timeout=20.0,
    )
    if response.status != 200:
        raise SmokeError(
            f"Grafana /api/ds/query returned HTTP {response.status}: "
            f"{body_snippet(response)}"
        )
    data = decode_json(response, "Grafana ds query")
    result = data.get("results", {}).get("A") if isinstance(data, dict) else None
    if not isinstance(result, dict):
        raise SmokeError(f"Grafana ds query returned no result for query A: {data!r}")
    if result.get("error"):
        raise SmokeError(f"Grafana ds query error: {result['error']}")
    if result.get("status", 200) != 200:
        raise SmokeError(f"Grafana ds query status {result.get('status')}: {result!r}")
    values = _numeric_frame_values(result.get("frames", []))
    missing = [
        expected
        for expected in EXPECTED_VALUES
        if not any(math.isclose(value, expected, abs_tol=1e-9) for value in values)
    ]
    if missing:
        raise SmokeError(
            f"Grafana returned no datapoints for {metric} with expected values "
            f"{missing}; got {values}"
        )
    return values


def check_grafana_tags(metric: str, urls: Dict[str, str]) -> List[str]:
    """Verify Grafana's Graphite datasource tag autocomplete path (BRO-126).

    Grafana's Graphite datasource calls `tags/autoComplete/tags` and
    `tags/autoComplete/values` through the datasource proxy. graphite-web's
    RemoteFinder forwards those calls to the Rust graphite-api service; a
    missing route there makes tag fetching fail with HTTP 404.
    """
    grafana = urls["grafana"]
    auth = grafana_auth_header()
    tag_query = urllib.parse.urlencode({"tagPrefix": "", "limit": "5000"})
    response = http_request(
        f"{grafana}/api/datasources/proxy/uid/graphite/tags/autoComplete/tags?{tag_query}",
        headers=auth,
        timeout=10.0,
    )
    if response.status != 200:
        raise SmokeError(
            f"Grafana Graphite tag fetch returned HTTP {response.status}: "
            f"{body_snippet(response)}"
        )
    tags = decode_json(response, "Grafana Graphite tag autocomplete")
    if not isinstance(tags, list) or not all(isinstance(tag, str) for tag in tags):
        raise SmokeError(
            f"Grafana Graphite tag fetch did not return a JSON string list: {tags!r}"
        )
    if "name" not in tags:
        raise SmokeError(
            f"Grafana Graphite tag fetch is missing the implicit 'name' tag: {tags!r}"
        )

    values_query = urllib.parse.urlencode(
        {"tag": "name", "valuePrefix": metric, "limit": "5000"}
    )
    values_response = http_request(
        f"{grafana}/api/datasources/proxy/uid/graphite/tags/autoComplete/values?{values_query}",
        headers=auth,
        timeout=10.0,
    )
    if values_response.status != 200:
        raise SmokeError(
            f"Grafana Graphite tag value fetch returned HTTP {values_response.status}: "
            f"{body_snippet(values_response)}"
        )
    values = decode_json(values_response, "Grafana Graphite tag value autocomplete")
    if not isinstance(values, list) or metric not in values:
        raise SmokeError(
            f"Grafana Graphite tag value fetch is missing {metric!r}: {values!r}"
        )
    return tags


def _retry_probe(
    label: str, wait_seconds: float, probe
) -> Any:
    """Retry a read-side smoke probe while pooled clients reconnect.

    The write path is already proven by ClickHouse rows before these probes
    run, so a transient 503/timeout (for example a pooled connection to a
    ClickHouse container that just restarted) should be retried rather than
    failing the smoke immediately. Persistent errors still fail loudly.
    """
    deadline = time.monotonic() + max(wait_seconds, 0.0)
    last_error = "no attempt"
    while True:
        try:
            return probe()
        except SmokeError as error:
            last_error = str(error)
        except Exception as error:  # noqa: BLE001 - retry transport errors
            last_error = f"{type(error).__name__}: {error}"
        if time.monotonic() >= deadline:
            raise SmokeError(
                f"{label} did not succeed within {wait_seconds:.1f}s: {last_error}"
            )
        time.sleep(0.25)


def execute_smoke(
    carbon_host: str,
    carbon_port: int,
    wait_seconds: float,
    *,
    metric_prefix: str = DEFAULT_METRIC_PREFIX,
    skip_grafana: bool = False,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    urls = service_urls()
    base = (int(time.time()) // 60) * 60
    metric = f"{metric_prefix}.{int(time.time() * 1000)}"
    points = build_points(metric, base)
    checks: List[Dict[str, Any]] = []
    context: Dict[str, Any] = {
        "metric": metric,
        "base": base,
        "carbon": f"{carbon_host}:{carbon_port}",
    }

    try:
        payload = send_plaintext(carbon_host, carbon_port, points)
        checks.append(
            _check(
                "carbon-send",
                "Plaintext points were sent over the documented Carbon TCP path.",
                True,
                f"3 points to {carbon_host}:{carbon_port}",
                len(points),
                f"sent {len(payload)} bytes for {metric} to {carbon_host}:{carbon_port}",
            )
        )
    except SmokeError as error:
        checks.append(
            _check(
                "carbon-send",
                "Plaintext points were sent over the documented Carbon TCP path.",
                False,
                f"3 points to {carbon_host}:{carbon_port}",
                None,
                str(error),
            )
        )
        return checks, context

    try:
        rows, latency = wait_for_clickhouse(metric, base, wait_seconds, urls)
        context["clickhouse_latency_seconds"] = latency
        checks.append(
            _check(
                "clickhouse-rows",
                "All sent points were stored in ClickHouse and match expected values.",
                True,
                len(EXPECTED_VALUES),
                len(rows),
                f"{len(rows)}/{len(EXPECTED_VALUES)} rows landed in "
                f"{clickhouse_table()} in {latency:.2f}s",
            )
        )
    except SmokeError as error:
        checks.append(
            _check(
                "clickhouse-rows",
                "All sent points were stored in ClickHouse and match expected values.",
                False,
                len(EXPECTED_VALUES),
                None,
                str(error),
            )
        )
        return checks, context

    try:
        values = _retry_probe(
            "graphite-api render",
            wait_seconds,
            lambda: check_graphite_api(metric, base, urls),
        )
        checks.append(
            _check(
                "graphite-api-render",
                "graphite-api render returns the freshly ingested series.",
                True,
                list(EXPECTED_VALUES),
                values,
                f"graphite-api returned values {values} for {metric}",
            )
        )
    except SmokeError as error:
        checks.append(
            _check(
                "graphite-api-render",
                "graphite-api render returns the freshly ingested series.",
                False,
                list(EXPECTED_VALUES),
                None,
                str(error),
            )
        )

    if skip_grafana:
        return checks, context
    try:
        values = _retry_probe(
            "Grafana graph query",
            wait_seconds,
            lambda: check_grafana(metric, base, urls),
        )
        checks.append(
            _check(
                "grafana-query",
                "Grafana's provisioned Graphite datasource returns the series.",
                True,
                list(EXPECTED_VALUES),
                values,
                f"Grafana /api/ds/query returned values {values} for {metric}",
            )
        )
    except SmokeError as error:
        checks.append(
            _check(
                "grafana-query",
                "Grafana's provisioned Graphite datasource returns the series.",
                False,
                list(EXPECTED_VALUES),
                None,
                str(error),
            )
        )
    try:
        tags = _retry_probe(
            "Grafana Graphite tag autocomplete",
            wait_seconds,
            lambda: check_grafana_tags(metric, urls),
        )
        checks.append(
            _check(
                "grafana-tags",
                "Grafana's provisioned Graphite datasource fetches tags and values.",
                True,
                "JSON tag list containing 'name' and value autocomplete containing the fresh metric",
                tags,
                f"Grafana datasource proxy tag fetch returned {len(tags)} tags and "
                f"name value autocomplete returned {metric}",
            )
        )
    except SmokeError as error:
        checks.append(
            _check(
                "grafana-tags",
                "Grafana's provisioned Graphite datasource fetches tags and values.",
                False,
                "JSON tag list containing 'name' and value autocomplete containing the fresh metric",
                None,
                str(error),
            )
        )
    return checks, context


def verify_live_ingestion(
    carbon_host: str = "127.0.0.1",
    carbon_port: int = 2003,
    wait_seconds: float = DEFAULT_WAIT_SECONDS,
) -> str:
    """Run the smoke check and raise ``SmokeError`` on any failure."""
    checks, context = execute_smoke(carbon_host, carbon_port, wait_seconds)
    failed = [check for check in checks if check["status"] != "passed"]
    if failed:
        raise SmokeError(
            "; ".join(f"{check['id']}: {check['detail']}" for check in failed)
        )
    latency = context.get("clickhouse_latency_seconds", 0.0)
    return (
        f"fresh metric {context['metric']} reached ClickHouse in {latency:.2f}s, "
        f"rendered by graphite-api and visible in Grafana."
    )


def _finish(
    checks: List[Dict[str, Any]],
    context: Dict[str, Any],
    args: argparse.Namespace,
) -> int:
    passed = sum(1 for check in checks if check["status"] == "passed")
    failed = len(checks) - passed
    report = {
        "schema": 1,
        "generated_at": datetime.now(tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "metric": context.get("metric"),
        "carbon": context.get("carbon"),
        "clickhouse_latency_seconds": context.get("clickhouse_latency_seconds"),
        "summary": {"total": len(checks), "passed": passed, "failed": failed},
        "checks": checks,
    }
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(
            json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        for check in checks:
            status = check["status"].upper()
            print(f"{status:6} {check['id']}: {check['detail']}")
        print(f"Summary: {passed} passed, {failed} failed ({len(checks)} total)")
        if args.report:
            print(f"Report: {args.report}")
        if failed:
            print(
                "FAIL ingestion-smoke: containers may report healthy while no new "
                "points are reaching ClickHouse",
                file=sys.stderr,
            )
    return 0 if failed == 0 else 1


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--carbon-host", default=env("CARBON_HOST", "127.0.0.1"))
    parser.add_argument("--carbon-port", type=int, default=int(env("CARBON_PORT", "2003")))
    parser.add_argument("--wait-seconds", type=float, default=DEFAULT_WAIT_SECONDS)
    parser.add_argument("--metric-prefix", default=DEFAULT_METRIC_PREFIX)
    parser.add_argument("--skip-grafana", action="store_true")
    parser.add_argument("--report", type=Path)
    parser.add_argument("--json", action="store_true")
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    args = _parser().parse_args(argv)
    try:
        checks, context = execute_smoke(
            args.carbon_host,
            args.carbon_port,
            args.wait_seconds,
            metric_prefix=args.metric_prefix,
            skip_grafana=args.skip_grafana,
        )
        return _finish(checks, context, args)
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
