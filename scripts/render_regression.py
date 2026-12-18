#!/usr/bin/env python3
"""Prove stored +Inf and empty-data render behavior through the Compose stack.

Regression for DEF-001 (BRO-54): the stack's graphite-api image was pinned to a
pre-BRO-48/49 commit where one stored ``+Inf`` sample made ``/render`` return
HTTP 503, an empty-data window for an existing series returned ``[]``, and the
JSON ``tags`` object omitted ``name``.

This script sends a finite point plus a ``+Inf`` point for a unique metric over
the documented Carbon plaintext path (host TCP 2003 -> carbon-relay -> ingest ->
go-carbon-rs -> ClickHouse), waits for both rows to land in ClickHouse, and
then asserts through graphite-api ``/render``:

1. the ``+Inf`` window returns HTTP 200 with the infinite point normalized to
   JSON ``null`` while the finite point is preserved,
2. an empty-data window for the existing series returns the DROP-API-02 aligned
   null grid rather than ``[]``,
3. both responses include ``tags.name`` equal to the metric name.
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
    http_request,
    service_urls,
    sql_string_literal,
)

DEFAULT_METRIC_PREFIX = "brownfield.render_regression"
DEFAULT_WAIT_SECONDS = 30.0
STEP_SECONDS = 60
# The +Inf window is (base - 120, base]: aligned grid slots base-60 and base.
INF_FROM_OFFSET = -120
INF_UNTIL_OFFSET = 0
# Empty-data window inside the default 24h retention: aligned grid slots
# base-3540, base-3480, base-3420, and base-3360.
EMPTY_FROM_OFFSET = -3600
EMPTY_UNTIL_OFFSET = -3360


class RenderRegressionError(RuntimeError):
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


def expected_grid_slots(from_ts: int, until_ts: int, step: int = STEP_SECONDS) -> List[int]:
    """Graphite ``(from, until]`` aligned grid timestamps for step-aligned bounds."""
    aligned_from = (from_ts // step) * step
    aligned_until = (until_ts // step) * step
    if aligned_until <= aligned_from:
        aligned_until = aligned_from + step
    start = aligned_from + step
    if start > aligned_until:
        return []
    return list(range(start, aligned_until + 1, step))


def build_points(metric: str, base: int) -> List[Tuple[str, str, int]]:
    return [
        (metric, "1", base - STEP_SECONDS),
        (metric, "inf", base),
    ]


def send_plaintext(
    carbon_host: str, carbon_port: int, points: List[Tuple[str, str, int]]
) -> bytes:
    payload = "".join(
        f"{metric} {value} {timestamp}\n" for metric, value, timestamp in points
    ).encode("utf-8")
    try:
        with socket.create_connection((carbon_host, carbon_port), timeout=5.0) as conn:
            conn.sendall(payload)
    except OSError as error:
        raise RenderRegressionError(
            f"could not send plaintext to {carbon_host}:{carbon_port} "
            f"(documented Carbon TCP path): {error}"
        ) from error
    return payload


def wait_for_clickhouse(
    metric: str, base: int, wait_seconds: float
) -> Dict[int, Dict[str, Any]]:
    expected_timestamps = {base - STEP_SECONDS, base}
    sql = (
        f"SELECT toUnixTimestamp(timestamp) AS ts, toString(value) AS raw_value, "
        f"isInfinite(value) AS infinite "
        f"FROM {clickhouse_table()} FINAL "
        f"WHERE metric = {sql_string_literal(metric)} "
        f"AND timestamp >= toDateTime({base - 120}) "
        f"AND timestamp <= toDateTime({base + 60}) "
        f"ORDER BY timestamp FORMAT JSONEachRow"
    )
    deadline = time.monotonic() + max(wait_seconds, 0.0)
    last_state = "no response from ClickHouse"
    while True:
        try:
            text = clickhouse_query_text(sql, timeout=10.0)
            rows = [json.loads(line) for line in text.splitlines() if line.strip()]
            actual = {int(row["ts"]): row for row in rows}
            if actual.keys() == expected_timestamps and int(
                actual[base].get("infinite", 0)
            ) == 1:
                return actual
            last_state = (
                f"found {len(actual)} of {len(expected_timestamps)} rows for "
                f"{metric}: {actual!r}"
            )
        except Exception as error:  # noqa: BLE001 - retry until deadline
            last_state = str(error)
        if time.monotonic() >= deadline:
            raise RenderRegressionError(
                f"finite/+Inf points for {metric} did not land in ClickHouse "
                f"within {wait_seconds:.1f}s ({last_state})"
            )
        time.sleep(0.25)


def render_url(metric: str, from_ts: int, until_ts: int, urls: Dict[str, str]) -> str:
    query = urllib.parse.urlencode(
        {
            "target": metric,
            "from": str(from_ts),
            "until": str(until_ts),
            "format": "json",
        }
    )
    return f"{urls['graphite_api']}/render?{query}"


def _render_series(
    payload: Any, metric: str
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    if not isinstance(payload, list) or not payload:
        return None, f"render returned no series: {payload!r}"
    for series in payload:
        if isinstance(series, dict) and series.get("target") == metric:
            return series, None
    return None, f"render returned no series for target {metric}: {payload!r}"


def validate_inf_payload(
    payload: Any, metric: str, base: int
) -> Tuple[Optional[List[Any]], Optional[Dict[str, Any]], Optional[str]]:
    series, error = _render_series(payload, metric)
    if series is None:
        return None, None, error
    datapoints = series.get("datapoints")
    tags = series.get("tags")
    expected_timestamps = [base - STEP_SECONDS, base]
    if not isinstance(datapoints, list) or len(datapoints) != 2:
        return datapoints, tags, (
            f"expected {len(expected_timestamps)} aligned datapoints, "
            f"got {datapoints!r}"
        )
    timestamps = [
        point[1] if isinstance(point, list) and len(point) == 2 else None
        for point in datapoints
    ]
    if timestamps != expected_timestamps:
        return datapoints, tags, (
            f"expected timestamps {expected_timestamps}, got {timestamps!r}"
        )
    first_value = datapoints[0][0]
    if (
        isinstance(first_value, bool)
        or not isinstance(first_value, (int, float))
        or not math.isclose(float(first_value), 1.0, abs_tol=1e-9)
    ):
        return datapoints, tags, f"finite point was not preserved: {datapoints[0]!r}"
    if datapoints[1][0] is not None:
        return datapoints, tags, (
            f"stored +Inf was not normalized to JSON null: {datapoints[1]!r}"
        )
    return datapoints, tags, None


def validate_empty_payload(
    payload: Any, metric: str, from_ts: int, until_ts: int
) -> Tuple[Optional[List[Any]], Optional[Dict[str, Any]], Optional[str]]:
    series, error = _render_series(payload, metric)
    if series is None:
        return None, None, error
    datapoints = series.get("datapoints")
    tags = series.get("tags")
    expected_timestamps = expected_grid_slots(from_ts, until_ts)
    if not isinstance(datapoints, list) or len(datapoints) != len(expected_timestamps):
        return datapoints, tags, (
            f"expected {len(expected_timestamps)} aligned grid points "
            f"({expected_timestamps}), got {datapoints!r}"
        )
    timestamps = [
        point[1] if isinstance(point, list) and len(point) == 2 else None
        for point in datapoints
    ]
    if timestamps != expected_timestamps:
        return datapoints, tags, (
            f"empty-data window timestamps {timestamps!r} are not the aligned "
            f"grid {expected_timestamps!r}"
        )
    if any(point[0] is not None for point in datapoints):
        return datapoints, tags, (
            f"empty-data window grid contains non-null values: {datapoints!r}"
        )
    if any(timestamp % STEP_SECONDS != 0 for timestamp in timestamps):
        return datapoints, tags, (
            f"empty-data window grid is not {STEP_SECONDS}s aligned: {timestamps!r}"
        )
    return datapoints, tags, None


def _tags_name_error(tags: Optional[Dict[str, Any]], metric: str) -> Optional[str]:
    if not isinstance(tags, dict):
        return f"tags missing or not an object: {tags!r}"
    if tags.get("name") != metric:
        return f"tags.name is {tags.get('name')!r}, expected {metric!r} (tags={tags!r})"
    return None


def execute_regression(
    carbon_host: str,
    carbon_port: int,
    wait_seconds: float,
    *,
    metric_prefix: str = DEFAULT_METRIC_PREFIX,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    urls = service_urls()
    base = (int(time.time()) // STEP_SECONDS) * STEP_SECONDS
    metric = f"{metric_prefix}.{int(time.time() * 1000)}"
    points = build_points(metric, base)
    checks: List[Dict[str, Any]] = []
    context: Dict[str, Any] = {
        "metric": metric,
        "base": base,
        "carbon": f"{carbon_host}:{carbon_port}",
        "inf_window": {
            "from": base + INF_FROM_OFFSET,
            "until": base + INF_UNTIL_OFFSET,
        },
        "empty_window": {
            "from": base + EMPTY_FROM_OFFSET,
            "until": base + EMPTY_UNTIL_OFFSET,
        },
    }

    try:
        payload = send_plaintext(carbon_host, carbon_port, points)
        checks.append(
            _check(
                "carbon-send",
                "Finite and +Inf points were sent over the documented Carbon TCP path.",
                True,
                f"2 points to {carbon_host}:{carbon_port}",
                len(points),
                f"sent {len(payload)} bytes for {metric} to {carbon_host}:{carbon_port}",
            )
        )
    except RenderRegressionError as error:
        checks.append(
            _check(
                "carbon-send",
                "Finite and +Inf points were sent over the documented Carbon TCP path.",
                False,
                f"2 points to {carbon_host}:{carbon_port}",
                None,
                str(error),
            )
        )
        return checks, context

    try:
        rows = wait_for_clickhouse(metric, base, wait_seconds)
        checks.append(
            _check(
                "clickhouse-nonfinite-row",
                "Both points reached ClickHouse and the +Inf point is stored as infinite.",
                True,
                {"timestamps": [base - STEP_SECONDS, base], "infinite_at": base},
                {
                    "timestamps": sorted(rows),
                    "raw_values": {str(ts): row.get("raw_value") for ts, row in rows.items()},
                },
                f"{len(rows)} rows stored for {metric}; +Inf stored at {base}",
            )
        )
    except RenderRegressionError as error:
        checks.append(
            _check(
                "clickhouse-nonfinite-row",
                "Both points reached ClickHouse and the +Inf point is stored as infinite.",
                False,
                {"timestamps": [base - STEP_SECONDS, base], "infinite_at": base},
                None,
                str(error),
            )
        )
        return checks, context

    inf_from = base + INF_FROM_OFFSET
    inf_until = base + INF_UNTIL_OFFSET
    inf_response = http_request(
        render_url(metric, inf_from, inf_until, urls), timeout=15.0
    )
    inf_datapoints: Optional[List[Any]] = None
    inf_tags: Optional[Dict[str, Any]] = None
    if inf_response.status != 200:
        inf_error = (
            f"graphite-api /render returned HTTP {inf_response.status}: "
            f"{body_snippet(inf_response)}"
        )
    else:
        try:
            inf_payload = decode_json(inf_response, "graphite-api +Inf render")
            inf_datapoints, inf_tags, inf_error = validate_inf_payload(
                inf_payload, metric, base
            )
        except Exception as error:  # noqa: BLE001 - record as failed check
            inf_error = str(error)
    checks.append(
        _check(
            "render-inf-normalized",
            "A stored +Inf sample renders HTTP 200 with the point normalized to null.",
            inf_error is None,
            {"status": 200, "datapoints": [[1.0, base - STEP_SECONDS], [None, base]]},
            {"status": inf_response.status, "datapoints": inf_datapoints},
            inf_error
            or f"HTTP 200; +Inf at {base} normalized to null, finite point preserved",
        )
    )

    empty_from = base + EMPTY_FROM_OFFSET
    empty_until = base + EMPTY_UNTIL_OFFSET
    empty_response = http_request(
        render_url(metric, empty_from, empty_until, urls), timeout=15.0
    )
    empty_datapoints: Optional[List[Any]] = None
    empty_tags: Optional[Dict[str, Any]] = None
    if empty_response.status != 200:
        empty_error = (
            f"graphite-api /render returned HTTP {empty_response.status}: "
            f"{body_snippet(empty_response)}"
        )
    else:
        try:
            empty_payload = decode_json(empty_response, "graphite-api empty-window render")
            expected_timestamps = expected_grid_slots(empty_from, empty_until)
            if not isinstance(empty_payload, list) or not empty_payload:
                empty_error = (
                    f"empty-data window returned {empty_payload!r} instead of the "
                    f"DROP-API-02 aligned null grid at {expected_timestamps!r}"
                )
                if isinstance(empty_payload, list):
                    empty_datapoints = []
                    empty_tags = None
            else:
                empty_datapoints, empty_tags, empty_error = validate_empty_payload(
                    empty_payload, metric, empty_from, empty_until
                )
        except Exception as error:  # noqa: BLE001 - record as failed check
            empty_error = str(error)
    checks.append(
        _check(
            "render-empty-window-grid",
            "An empty-data window for an existing series returns the aligned null grid.",
            empty_error is None,
            {
                "status": 200,
                "timestamps": expected_grid_slots(empty_from, empty_until),
                "values": [None] * len(expected_grid_slots(empty_from, empty_until)),
            },
            {"status": empty_response.status, "datapoints": empty_datapoints},
            empty_error
            or (
                f"HTTP 200; {len(empty_datapoints or [])} aligned null grid points "
                f"for {metric}"
            ),
        )
    )

    tags_errors = []
    for label, tags, status in (
        ("+Inf window", inf_tags, inf_response.status),
        ("empty window", empty_tags, empty_response.status),
    ):
        if status != 200:
            tags_errors.append(f"{label}: render returned HTTP {status}")
            continue
        error = _tags_name_error(tags, metric)
        if error:
            tags_errors.append(f"{label}: {error}")
    checks.append(
        _check(
            "render-tags-name",
            "Render JSON includes tags.name for both windows.",
            not tags_errors,
            {"tags.name": metric},
            {"inf_window": inf_tags, "empty_window": empty_tags},
            "; ".join(tags_errors)
            or f"both render responses include tags.name={metric!r}",
        )
    )
    return checks, context


def verify_render_regression(
    carbon_host: str = "127.0.0.1",
    carbon_port: int = 2003,
    wait_seconds: float = DEFAULT_WAIT_SECONDS,
) -> str:
    """Run the regression and raise ``RenderRegressionError`` on any failure."""
    checks, context = execute_regression(carbon_host, carbon_port, wait_seconds)
    failed = [check for check in checks if check["status"] != "passed"]
    if failed:
        raise RenderRegressionError(
            "; ".join(f"{check['id']}: {check['detail']}" for check in failed)
        )
    return (
        f"stored +Inf rendered HTTP 200 as null, empty window returned the aligned "
        f"null grid, and tags.name was present for {context['metric']}."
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
        "windows": {
            "inf": context.get("inf_window"),
            "empty": context.get("empty_window"),
        },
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
                "FAIL render-regression: stored +Inf rendering, empty-window grid, "
                "or tags.name does not match the BRO-49 graphite-api behavior",
                file=sys.stderr,
            )
    return 0 if failed == 0 else 1


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--carbon-host", default=env("CARBON_HOST", "127.0.0.1"))
    parser.add_argument("--carbon-port", type=int, default=int(env("CARBON_PORT", "2003")))
    parser.add_argument("--wait-seconds", type=float, default=DEFAULT_WAIT_SECONDS)
    parser.add_argument("--metric-prefix", default=DEFAULT_METRIC_PREFIX)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--json", action="store_true")
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    args = _parser().parse_args(argv)
    try:
        checks, context = execute_regression(
            args.carbon_host,
            args.carbon_port,
            args.wait_seconds,
            metric_prefix=args.metric_prefix,
        )
        return _finish(checks, context, args)
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
