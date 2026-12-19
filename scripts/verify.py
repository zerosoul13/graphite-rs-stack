#!/usr/bin/env python3
"""Verify the end-to-end Brownfield Graphite stack."""

from __future__ import annotations

import glob
import hashlib
import json
import math
import os
import socket
import stat
import sys
import time
import urllib.parse
from typing import Any, Callable, Iterable

from clickhouse_dashboard_smoke import (
    DATASOURCE_REF,
    DATASOURCE_TYPE,
    DATASOURCE_VAR,
    PANEL_EXPECTATIONS as CLICKHOUSE_PANEL_EXPECTATIONS,
    build_query_payload as build_clickhouse_query_payload,
    dashboard_defaults as clickhouse_dashboard_defaults,
    datasource_wiring_problems as clickhouse_datasource_wiring_problems,
    evaluate_result as evaluate_clickhouse_result,
    interpolate_sql as interpolate_clickhouse_sql,
)
from ingestion_smoke import verify_live_ingestion
from stacklib import (
    FIXTURES_DIR,
    body_snippet,
    clickhouse_query_text,
    clickhouse_table,
    decode_json,
    env,
    grafana_auth_header,
    http_request,
    load_fixture,
    load_seed_window,
    service_urls,
    sql_metric_list,
)

TOLERANCE = 1e-9
CONTRACT_PROMETHEUS_JOBS = (
    "prometheus",
    "carbon-relay-rs",
    "go-carbon-rs",
    "graphite-api-rs",
    "clickhouse",
    "graphite-web",
    "grafana",
)
ALLOY_PROMETHEUS_JOB = "alloy"
EXPECTED_PROMETHEUS_JOBS = CONTRACT_PROMETHEUS_JOBS + (ALLOY_PROMETHEUS_JOB,)
ALLOY_REMOTE_WRITE_JOBS = (
    ("alloy-host", 'alloy-host|integrations/unix'),
    ("alloy-processes", 'alloy-processes|integrations/process'),
    ("alloy-containers", 'alloy-containers|integrations/cadvisor'),
    ("alloy-rust-stack", 'alloy-rust-stack'),
)
SYSTEM_HEALTH_DASHBOARD_UID = "system-health"
PROMETHEUS_DATASOURCE_TYPE = "prometheus"
PROMETHEUS_DATASOURCE_VAR = "datasource"
PROMETHEUS_DATASOURCE_REF = "${datasource}"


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
    candidates: list[str] = []
    socket_env = os.environ.get("CONTAINER_SOCKET", "").strip()
    if socket_env:
        path = (
            socket_env[len("unix://"):]
            if socket_env.startswith("unix://")
            else socket_env
        )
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


def iter_datasource_refs(node: Any, path: str = "") -> list[tuple[str, Any]]:
    refs: list[tuple[str, Any]] = []
    if isinstance(node, dict):
        if "datasource" in node:
            refs.append((path or "/", node["datasource"]))
        for key, value in node.items():
            if key == "datasource":
                continue
            refs.extend(iter_datasource_refs(value, f"{path}/{key}"))
    elif isinstance(node, list):
        for index, value in enumerate(node):
            refs.extend(iter_datasource_refs(value, f"{path}/{index}"))
    return refs


def prometheus_datasource_wiring_problems(
    dashboard: dict[str, Any], *, resolved_uid: str | None = None
) -> list[str]:
    """Validate the system-health dashboard's datasource template variable.

    With no ``resolved_uid`` (static check) every datasource reference must be
    ``${datasource}`` and no hardcoded Prometheus uid may appear. When a live
    dashboard is inspected, allow Grafana to have materialised the resolved uid.
    """

    problems: list[str] = []
    allowed_uids = {PROMETHEUS_DATASOURCE_REF}
    if resolved_uid:
        allowed_uids.add(str(resolved_uid))

    templating = dashboard.get("templating", {})
    items = templating.get("list", []) if isinstance(templating, dict) else []
    if not isinstance(items, list):
        items = []
    datasource_vars = [
        item
        for item in items
        if isinstance(item, dict) and item.get("type") == "datasource"
    ]
    named = [
        item
        for item in items
        if isinstance(item, dict) and item.get("name") == PROMETHEUS_DATASOURCE_VAR
    ]
    if len(datasource_vars) != 1:
        problems.append(
            "dashboard must define exactly one datasource template variable "
            f"(found {len(datasource_vars)})"
        )
    if len(named) != 1:
        problems.append(
            "dashboard must define a datasource template variable named "
            f"{PROMETHEUS_DATASOURCE_VAR!r}"
        )
    if named:
        variable = named[0]
        if variable.get("type") != "datasource":
            problems.append(
                f"template variable {PROMETHEUS_DATASOURCE_VAR!r} must be type 'datasource'"
            )
        if variable.get("query") != PROMETHEUS_DATASOURCE_TYPE:
            problems.append(
                f"template variable {PROMETHEUS_DATASOURCE_VAR!r} must list plugin "
                f"{PROMETHEUS_DATASOURCE_TYPE!r}"
            )
        if variable.get("includeAll") not in (False, None):
            problems.append(
                f"template variable {PROMETHEUS_DATASOURCE_VAR!r} must not include All"
            )
        current = variable.get("current")
        if isinstance(current, dict):
            for key in ("value", "text"):
                value = current.get(key)
                allowed_values = {None, ""}
                if resolved_uid:
                    allowed_values.add(str(resolved_uid))
                if value not in allowed_values:
                    problems.append(
                        f"template variable {PROMETHEUS_DATASOURCE_VAR!r} must not "
                        f"hardcode current {key} {value!r}"
                    )

    refs = iter_datasource_refs(dashboard)
    if not refs:
        problems.append("dashboard has no datasource references")
    for path, ref in refs:
        if not (
            isinstance(ref, dict)
            and ref.get("uid") in allowed_uids
            and ref.get("type") == PROMETHEUS_DATASOURCE_TYPE
        ):
            problems.append(
                f"datasource reference at {path} must resolve through "
                f"${{{PROMETHEUS_DATASOURCE_VAR}}} as {PROMETHEUS_DATASOURCE_TYPE}, "
                f"got {ref!r}"
            )

    for panel in iter_panels(dashboard.get("panels", [])):
        if panel.get("type") == "text":
            continue
        title = str(panel.get("title", "?"))
        panel_ds = panel.get("datasource")
        if not (
            isinstance(panel_ds, dict)
            and panel_ds.get("uid") in allowed_uids
            and panel_ds.get("type") == PROMETHEUS_DATASOURCE_TYPE
        ):
            problems.append(
                f"panel {title!r} datasource must resolve through "
                f"${{{PROMETHEUS_DATASOURCE_VAR}}}"
            )
        targets = panel.get("targets") or []
        if not targets:
            problems.append(f"panel {title!r} has no query targets")
        for index, target in enumerate(targets):
            target_ds = target.get("datasource") if isinstance(target, dict) else None
            if not (
                isinstance(target_ds, dict)
                and target_ds.get("uid") in allowed_uids
                and target_ds.get("type") == PROMETHEUS_DATASOURCE_TYPE
            ):
                problems.append(
                    f"panel {title!r} target {index} datasource must resolve "
                    f"through ${{{PROMETHEUS_DATASOURCE_VAR}}}"
                )

    if resolved_uid is None:
        serialized = json.dumps(dashboard, sort_keys=True)
        if '"uid": "prometheus"' in serialized:
            problems.append(
                "dashboard JSON hardcodes the Prometheus datasource uid 'prometheus'"
            )
    return problems


SYSTEM_HEALTH_REQUIRED_TERMS = (
    # component names
    "prometheus",
    "alloy",
    "carbon-relay",
    "go-carbon",
    "graphite-api",
    "clickhouse",
    "graphite-web",
    "grafana",
    # host and resource coverage
    "cpu",
    "memory",
    "disk",
    "network",
    "filesystem",
    "process",
    "container",
    # Alloy remote-write and self-health
    "remote-write",
    "self scrape",
    # core pipeline signals
    "ingest accepted",
    "relay delivery",
    "queue",
    "spool",
    "clickhouse writes",
    "write latency",
    "query errors",
    "http latency",
)


def system_health_dashboard_problems(
    dashboard: dict[str, Any], *, resolved_uid: str | None = None
) -> list[str]:
    """Static checks for the provisioned system-health overview dashboard."""

    problems: list[str] = []
    if dashboard.get("uid") != SYSTEM_HEALTH_DASHBOARD_UID:
        problems.append(
            f"dashboard uid must be {SYSTEM_HEALTH_DASHBOARD_UID!r}, "
            f"got {dashboard.get('uid')!r}"
        )
    if not dashboard.get("title"):
        problems.append("dashboard has no title")
    if not dashboard.get("refresh"):
        problems.append("dashboard must document a refresh interval")
    time_range = dashboard.get("time")
    if not (
        isinstance(time_range, dict)
        and time_range.get("from")
        and time_range.get("to")
    ):
        problems.append("dashboard must document a default time range")
    problems.extend(
        prometheus_datasource_wiring_problems(dashboard, resolved_uid=resolved_uid)
    )
    panels = list(iter_panels(dashboard.get("panels", [])))
    queryable = [panel for panel in panels if panel.get("type") != "text"]
    if len(queryable) < 24:
        problems.append(
            f"system-health dashboard has only {len(queryable)} query panels; "
            "expected at least 24"
        )
    haystack = " ".join(
        [str(panel.get("title", "")) for panel in panels]
        + [
            str(target.get("expr", ""))
            for panel in panels
            for target in panel.get("targets", [])
        ]
        + [str(dashboard.get("title", ""))]
    ).lower()
    for term in SYSTEM_HEALTH_REQUIRED_TERMS:
        if term not in haystack:
            problems.append(f"system-health dashboard is missing coverage term {term!r}")
    return problems


def panel_uses_container_metrics(panel: dict[str, Any]) -> bool:
    return any(
        "container_" in str(target.get("expr", ""))
        for target in panel.get("targets", [])
    )


class CheckFailure(RuntimeError):
    pass


def require(condition: bool, message: str) -> None:
    if not condition:
        raise CheckFailure(message)


def is_number(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def value_matches(actual: Any, expected: Any) -> bool:
    if expected is None:
        return actual is None
    if not is_number(actual):
        return False
    return abs(float(actual) - float(expected)) <= TOLERANCE


def first_value_mismatch(
    actual: list[Any], expected: list[Any]
) -> tuple[int, Any, Any] | None:
    if len(actual) != len(expected):
        return None
    for index, (actual_value, expected_value) in enumerate(zip(actual, expected)):
        if not value_matches(actual_value, expected_value):
            return index, actual_value, expected_value
    return None


def compare_render_series(
    payload: Any, fixture: dict[str, Any], window: dict[str, Any], location: str
) -> None:
    label = f"{fixture['name']} ({fixture['target']})"
    require(
        isinstance(payload, list) and len(payload) == 1,
        f"{location} {label}: expected exactly 1 series, got {type(payload).__name__}"
        + (f" with {len(payload)} items" if isinstance(payload, list) else ""),
    )
    series = payload[0]
    require(isinstance(series, dict), f"{location} {label}: series is not an object")
    require(
        series.get("target") == fixture["expected_name"],
        f"{location} {label}: name {series.get('target')!r}, expected {fixture['expected_name']!r}",
    )
    datapoints = series.get("datapoints")
    expected_values = fixture["expected_values"]
    require(
        isinstance(datapoints, list),
        f"{location} {label}: datapoints is not a list",
    )
    require(
        len(datapoints) == len(expected_values),
        f"{location} {label}: {len(datapoints)} points, expected {len(expected_values)}",
    )

    actual_values: list[Any] = []
    actual_times: list[int] = []
    for index, point in enumerate(datapoints):
        require(
            isinstance(point, list) and len(point) == 2,
            f"{location} {label}: point {index} is not [value, timestamp]",
        )
        actual_values.append(point[0])
        actual_times.append(point[1])

    mismatch = first_value_mismatch(actual_values, expected_values)
    require(
        mismatch is None,
        f"{location} {label}: value mismatch at point {mismatch[0] if mismatch else '?'}"
        + (f" ({mismatch[1]!r} vs {mismatch[2]!r})" if mismatch else ""),
    )
    expected_times = [
        window["from"] + index * window["step"]
        for index in range(len(expected_values))
    ]
    require(
        actual_times == expected_times,
        f"{location} {label}: timestamps do not align to the seeded window",
    )


def render_url(base_url: str, target: str, window: dict[str, Any]) -> str:
    # Contract DROP-API-02: render windows are `(from, until]`. The seeded
    # window `[base, base + points*step)` is queried as
    # `from = base - step`, `until = base + (points - 1) * step` so the first
    # emitted timestamp is the first seeded sample at `base`.
    query = urllib.parse.urlencode(
        {
            "target": target,
            "from": window["from"] - window["step"],
            "until": window["until"] - window["step"],
            "format": "json",
        }
    )
    return f"{base_url}/render?{query}"


def check_render_functions(
    base_url: str,
    functions: list[dict[str, Any]],
    window: dict[str, Any],
    location: str,
) -> None:
    failures: list[str] = []
    for fixture in functions:
        try:
            response = http_request(
                render_url(base_url, fixture["target"], window), timeout=20.0
            )
            payload = decode_json(response, f"{location} {fixture['name']}")
            compare_render_series(payload, fixture, window, location)
        except Exception as error:  # noqa: BLE001 - aggregate per-function failures
            failures.append(f"{fixture['name']}: {error}")
    if failures:
        preview = "; ".join(failures[:4])
        suffix = f"; and {len(failures) - 4} more" if len(failures) > 4 else ""
        raise CheckFailure(
            f"{len(functions) - len(failures)}/{len(functions)} targets passed: {preview}{suffix}"
        )


def check_metric_find(base_url: str, golden_names: set[str], location: str) -> None:
    query = urllib.parse.urlencode({"format": "json", "query": "golden.*.*"})
    response = http_request(
        f"{base_url}/metrics/find?{query}", timeout=10.0
    )
    nodes = decode_json(response, f"{location} find")
    require(isinstance(nodes, list), f"{location}: find response is not a list")
    leaves = {
        node.get("path")
        for node in nodes
        if isinstance(node, dict) and node.get("is_leaf") is True
    }
    missing = sorted(golden_names - leaves)
    require(
        not missing,
        f"{location}: find is missing golden leaves {', '.join(missing)}",
    )


def check_clickhouse(
    window: dict[str, Any], signals: dict[str, Any]
) -> str:
    metrics = signals["metrics"]
    names = [metric["name"] for metric in metrics]
    query = (
        f"SELECT metric, toUnixTimestamp(timestamp) AS ts, value "
        f"FROM {clickhouse_table()} FINAL "
        f"WHERE timestamp >= toDateTime({window['from']}) "
        f"AND timestamp < toDateTime({window['until']}) "
        f"AND metric IN ({sql_metric_list(names)}) "
        f"ORDER BY metric, ts FORMAT JSONEachRow"
    )
    text = clickhouse_query_text(query)
    rows = [json.loads(line) for line in text.splitlines() if line.strip()]

    actual: dict[tuple[str, int], float] = {}
    for row in rows:
        key = (str(row["metric"]), int(row["ts"]))
        require(key not in actual, f"duplicate ClickHouse row for {key}")
        actual[key] = float(row["value"])

    expected: dict[tuple[str, int], float] = {}
    for metric in metrics:
        name = metric["name"]
        for index, value in enumerate(metric["values"]):
            expected[(name, window["from"] + index * window["step"])] = float(value)

    missing = expected.keys() - actual.keys()
    extra = actual.keys() - expected.keys()
    require(
        not missing,
        f"ClickHouse is missing {len(missing)} expected golden rows",
    )
    require(
        not extra,
        f"ClickHouse has {len(extra)} unexpected rows in the seeded window",
    )
    for key, expected_value in expected.items():
        require(
            value_matches(actual[key], expected_value),
            f"ClickHouse value mismatch for {key}: got {actual[key]!r}, expected {expected_value!r}",
        )

    return (
        f"{len(expected)}/{len(expected)} golden rows match fixtures in "
        f"{clickhouse_table()} for timestamps {window['from']}..{window['until']}."
    )


def check_rust_api(
    urls: dict[str, str],
    window: dict[str, Any],
    signals: dict[str, Any],
    functions: list[dict[str, Any]],
) -> str:
    base = urls["graphite_api"]
    ready = http_request(base + "/readyz", timeout=5.0)
    require(ready.status == 200, f"graphite-api /readyz returned HTTP {ready.status}")

    golden_names = {metric["name"] for metric in signals["metrics"]}
    index = decode_json(
        http_request(base + "/metrics/index.json", timeout=10.0),
        "graphite-api index",
    )
    require(isinstance(index, list), "graphite-api /metrics/index.json is not a list")
    missing_index = sorted(golden_names - set(index))
    require(
        not missing_index,
        f"graphite-api index is missing {', '.join(missing_index)}",
    )
    check_metric_find(base, golden_names, "graphite-api")
    check_render_functions(base, functions, window, "graphite-api")
    return (
        f"{len(functions)}/{len(functions)} golden function targets match; "
        f"all {len(golden_names)} golden metrics are indexed and discoverable."
    )


def check_graphite_web(
    urls: dict[str, str],
    window: dict[str, Any],
    signals: dict[str, Any],
    functions: list[dict[str, Any]],
) -> str:
    base = urls["graphite_web"]
    golden_names = {metric["name"] for metric in signals["metrics"]}
    check_metric_find(base, golden_names, "graphite-web")
    check_render_functions(base, functions, window, "graphite-web")
    return (
        f"{len(functions)}/{len(functions)} golden function targets match "
        f"end to end through graphite-web."
    )


def prometheus_query(prometheus_url: str, expression: str) -> list[dict[str, Any]]:
    query = urllib.parse.urlencode({"query": expression})
    response = http_request(
        f"{prometheus_url}/api/v1/query?{query}", timeout=10.0
    )
    payload = decode_json(response, f"Prometheus query {expression!r}")
    require(
        payload.get("status") == "success",
        f"Prometheus query {expression!r} returned status {payload.get('status')!r}",
    )
    return payload.get("data", {}).get("result", [])


def prometheus_scalar(prometheus_url: str, expression: str) -> float | None:
    total = 0.0
    found = False
    for item in prometheus_query(prometheus_url, expression):
        value = item.get("value") if isinstance(item, dict) else None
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


def send_carbon_points(points: list[tuple[str, float, int]]) -> None:
    host = env("CARBON_HOST", "127.0.0.1")
    port = int(env("CARBON_PORT", "2003"))
    payload = "".join(
        f"{metric} {value} {timestamp}\n" for metric, value, timestamp in points
    )
    with socket.create_connection((host, port), timeout=5.0) as connection:
        connection.sendall(payload.encode("utf-8"))


# Histogram panels use rate() over 5m/1m windows. A single traffic burst that
# falls between two Prometheus scrapes is never observed as a counter increase,
# so histogram_quantile returns NaN for the whole window. Prime each rate-based
# panel with two workload waves separated by a confirmed scrape.
GRAFANA_WORKLOAD_COUNTERS = (
    ("graphite-web HTTP latency", "sum(graphite_web_http_request_duration_seconds_count)"),
    ("ingest ClickHouse write latency", "sum(brownfield_ingest_clickhouse_write_duration_seconds_count)"),
    ("relay destination flush latency", "sum(carbon_relay_destination_flush_duration_seconds_count)"),
    ("Graphite API HTTP latency", "sum(brownfield_graphite_api_http_request_duration_seconds_count)"),
    ("Graphite API ClickHouse latency", "sum(brownfield_graphite_api_clickhouse_query_duration_seconds_count)"),
    ("ClickHouse insert latency", "sum(ClickHouseProfileEvents_InsertQuery)"),
)


def _workload_wave(
    urls: dict[str, str], window: dict[str, Any], generation: int
) -> None:
    base = (int(time.time()) // 60) * 60
    metric = f"verify.grafana.workload.{base}.{generation}"
    points = [
        (metric, float(generation * 10 + index), base - 120 + index * 60)
        for index in range(3)
    ]
    try:
        send_carbon_points(points)
    except OSError:
        pass
    for base_url, timeout in ((urls["graphite_web"], 20.0), (urls["graphite_api"], 20.0)):
        try:
            http_request(
                render_url(base_url, "sumSeries(golden.gauge.*)", window),
                timeout=timeout,
            )
        except Exception:  # noqa: BLE001 - best effort priming; panels are checked next
            pass
    try:
        http_request(
            urls["graphite_web"] + "/metrics/find?format=json&query=golden.*.*",
            timeout=10.0,
        )
    except Exception:  # noqa: BLE001 - best effort priming; panels are checked next
        pass


def _wait_for_scrape(
    prometheus_url: str,
    counters: dict[str, tuple[str, float | None]],
    timeout: float = 25.0,
) -> None:
    pending = dict(counters)
    deadline = time.monotonic() + timeout
    while pending:
        for label, (expression, before) in list(pending.items()):
            try:
                value = prometheus_scalar(prometheus_url, expression)
            except Exception:  # noqa: BLE001 - retry until the next scrape
                value = None
            if value is not None and (before is None or value > before):
                pending.pop(label)
        if not pending:
            return
        if time.monotonic() >= deadline:
            return
        time.sleep(0.5)


def prime_grafana_workload(
    urls: dict[str, str], window: dict[str, Any]
) -> None:
    prometheus = urls["prometheus"]

    def snapshot() -> dict[str, tuple[str, float | None]]:
        state: dict[str, tuple[str, float | None]] = {}
        for label, expression in GRAFANA_WORKLOAD_COUNTERS:
            try:
                state[label] = (expression, prometheus_scalar(prometheus, expression))
            except Exception:  # noqa: BLE001 - optional primed counter
                state[label] = (expression, None)
        return state

    before_first = snapshot()
    _workload_wave(urls, window, 1)
    _wait_for_scrape(prometheus, before_first)
    before_second = snapshot()
    _workload_wave(urls, window, 2)
    _wait_for_scrape(prometheus, before_second)


def inspect_prometheus_targets(prometheus_url: str) -> list[str]:
    response = http_request(
        f"{prometheus_url}/api/v1/targets?state=active", timeout=10.0
    )
    payload = decode_json(response, "Prometheus targets")
    by_job: dict[str, list[dict[str, Any]]] = {}
    for target in payload.get("data", {}).get("activeTargets", []):
        job = target.get("labels", {}).get("job")
        if job:
            by_job.setdefault(job, []).append(target)

    problems: list[str] = []
    for job in EXPECTED_PROMETHEUS_JOBS:
        targets = by_job.get(job, [])
        if not targets:
            problems.append(f"{job} (missing)")
            continue
        down = [
            target
            for target in targets
            if target.get("health") != "up"
        ]
        if down:
            detail = "; ".join(
                (target.get("lastError") or target.get("health") or "down")
                for target in down
            )
            problems.append(f"{job} (down: {detail})")
    return problems


def check_prometheus(urls: dict[str, str]) -> str:
    prometheus = urls["prometheus"]
    alloy_ready = http_request(urls["alloy"] + "/-/ready", timeout=5.0)
    require(
        alloy_ready.status == 200,
        f"Alloy /-/ready returned HTTP {alloy_ready.status}",
    )
    deadline = time.monotonic() + 60.0
    target_problems: list[str] = []
    while True:
        try:
            target_problems = inspect_prometheus_targets(prometheus)
        except Exception as error:  # noqa: BLE001 - retry while Prometheus starts
            target_problems = [str(error)]
        if not target_problems:
            break
        if time.monotonic() >= deadline:
            raise CheckFailure(
                "Prometheus targets are not healthy: " + "; ".join(target_problems)
            )
        time.sleep(2.0)

    metric_conditions = [
        ("Prometheus self metrics", "prometheus_build_info"),
        ("Prometheus head series", "prometheus_tsdb_head_series"),
        ("relay build info", "carbon_relay_build_info"),
        ("relay accepted points", "carbon_relay_points_accepted_total"),
        ("relay rejected points", "carbon_relay_points_rejected_total"),
        ("relay sent points", "carbon_relay_points_sent_total"),
        ("relay dropped points", "carbon_relay_points_dropped_total"),
        ("relay destination queue depth", "carbon_relay_destination_queue_depth"),
        ("relay spool depth", "carbon_relay_spool_live_depth"),
        ("relay flush latency", "carbon_relay_destination_flush_duration_seconds_count"),
        (
            "ingested points accepted",
            "sum(brownfield_ingest_points_accepted_total) >= 80",
        ),
        (
            "ingest rejected points",
            "brownfield_ingest_points_rejected_total",
        ),
        (
            "ingest invalid-name rejections",
            'brownfield_ingest_points_rejected_total{reason="invalid_name"}',
        ),
        ("ingest queue depth", "brownfield_ingest_queue_depth"),
        (
            "ClickHouse rows written",
            "sum(brownfield_ingest_clickhouse_rows_written_total) >= 80",
        ),
        (
            "ingest ClickHouse write errors",
            "brownfield_ingest_clickhouse_write_errors_total",
        ),
        (
            "ingest ClickHouse write latency",
            "brownfield_ingest_clickhouse_write_duration_seconds_count",
        ),
        ("ingest build info", "brownfield_ingest_build_info"),
        ("graphite-api build info", "brownfield_graphite_api_build_info"),
        (
            "Graphite API HTTP requests",
            "brownfield_graphite_api_http_requests_total",
        ),
        (
            "Graphite API HTTP latency",
            "brownfield_graphite_api_http_request_duration_seconds_count",
        ),
        (
            "Graphite API query errors",
            "brownfield_graphite_api_query_errors_total",
        ),
        (
            "Graphite function requests",
            "brownfield_graphite_api_render_function_requests_total",
        ),
        (
            "Graphite API ClickHouse queries",
            "sum(brownfield_graphite_api_clickhouse_queries_total) > 0",
        ),
        (
            "Graphite API ClickHouse query errors",
            "brownfield_graphite_api_clickhouse_query_errors_total",
        ),
        (
            "Graphite API ClickHouse query latency",
            "brownfield_graphite_api_clickhouse_query_duration_seconds_count",
        ),
        ("ClickHouse Prometheus endpoint", 'ClickHouse_Info{job="clickhouse"} == 1'),
        (
            "ClickHouse inserted rows",
            "sum(ClickHouseProfileEvents_InsertedRows) > 0",
        ),
        ("ClickHouse insert queries", "ClickHouseProfileEvents_InsertQuery"),
        ("ClickHouse failed inserts", "ClickHouseProfileEvents_FailedInsertQuery"),
        (
            "ClickHouse insert latency",
            "ClickHouseProfileEvents_InsertQueryTimeMicroseconds",
        ),
        ("ClickHouse memory tracking", "ClickHouseMetrics_MemoryTracking"),
        ("ClickHouse resident memory", "ClickHouseAsyncMetrics_MemoryResident"),
        ("ClickHouse disk used", "ClickHouseAsyncMetrics_DiskUsed_default"),
        ("ClickHouse disk total", "ClickHouseAsyncMetrics_DiskTotal_default"),
        (
            "graphite-web HTTP probe",
            'graphite_web_up{job="graphite-web"} == 1',
        ),
        (
            "graphite-web HTTP requests",
            "sum(graphite_web_http_requests_total) > 0",
        ),
        (
            "graphite-web HTTP latency",
            "graphite_web_http_request_duration_seconds_count",
        ),
        (
            "graphite-web function requests",
            "sum(graphite_web_function_requests_total) > 0",
        ),
        ("graphite-web query errors", "graphite_web_query_errors_total"),
        ("grafana build info", "grafana_build_info"),
        (
            "grafana HTTP latency",
            "grafana_http_request_duration_seconds_count",
        ),
        (
            "relay accepted 80 golden points",
            "sum(carbon_relay_points_accepted_total) >= 80",
        ),
        (
            "relay delivered 80 golden points",
            "sum(carbon_relay_points_sent_total) >= 80",
        ),
        # Grafana Alloy base-stack collection (BRO-189).
        ("Alloy self scrape target", 'up{job="alloy"} == 1'),
        (
            "Alloy host remote-write target",
            'min(up{job=~"alloy-host|integrations/unix"}) == 1',
        ),
        (
            "Alloy process remote-write target",
            'min(up{job=~"alloy-processes|integrations/process"}) == 1',
        ),
        (
            "Alloy container remote-write target",
            'min(up{job=~"alloy-containers|integrations/cadvisor"}) == 1',
        ),
        (
            "Alloy stack remote-write target",
            'min(up{job="alloy-rust-stack"}) == 1',
        ),
        (
            "Alloy host CPU series",
            'node_cpu_seconds_total{job=~"alloy-host|integrations/unix"}',
        ),
        (
            "Alloy host memory series",
            'node_memory_MemTotal_bytes{job=~"alloy-host|integrations/unix"}',
        ),
        (
            "Alloy process CPU series",
            'namedprocess_namegroup_cpu_seconds_total{job=~"alloy-processes|integrations/process"}',
        ),
        (
            "Alloy process RSS series",
            'namedprocess_namegroup_memory_bytes{memtype="resident",job=~"alloy-processes|integrations/process"}',
        ),
    ]
    if alloy_container_metrics_expected():
        metric_conditions.extend(
            [
                (
                    "Alloy container CPU series",
                    'container_cpu_usage_seconds_total{job=~"alloy-containers|integrations/cadvisor"}',
                ),
                (
                    "Alloy container memory series",
                    'container_memory_working_set_bytes{job=~"alloy-containers|integrations/cadvisor"}',
                ),
            ]
        )
    missing: list[str] = []
    deadline = time.monotonic() + 60.0
    while True:
        missing = []
        for description, expression in metric_conditions:
            try:
                if not prometheus_query(prometheus, expression):
                    missing.append(description)
            except Exception as error:  # noqa: BLE001 - retry until scraped
                missing.append(f"{description} ({error})")
        if not missing:
            break
        if time.monotonic() >= deadline:
            raise CheckFailure(
                "Prometheus has not scraped required metrics: " + "; ".join(missing)
            )
        time.sleep(2.0)

    container_note = (
        "Alloy host/process/container series are queryable"
        if alloy_container_metrics_expected()
        else "Alloy host/process series are queryable (no container socket detected; "
        "container-series assertions skipped)"
    )
    return (
        f"{len(EXPECTED_PROMETHEUS_JOBS)}/{len(EXPECTED_PROMETHEUS_JOBS)} scrape targets "
        f"are up (7 contract + Alloy); {container_note}; all core ingestion, relay, "
        f"ClickHouse, Graphite API, graphite-web, and Grafana metrics are reporting."
    )


def iter_panels(panels: Iterable[dict[str, Any]]) -> Iterable[dict[str, Any]]:
    for panel in panels:
        if panel.get("type") == "row":
            yield from iter_panels(panel.get("panels", []))
        else:
            yield panel


def frames_have_series(frames: list[dict[str, Any]]) -> bool:
    for frame in frames:
        columns = frame.get("data", {}).get("values", [])
        if not isinstance(columns, list) or len(columns) < 2:
            continue
        for column in columns[1:]:
            if not isinstance(column, list):
                continue
            for value in column:
                if is_number(value):
                    return True
    return False


def query_grafana_panel(
    grafana_url: str,
    auth: dict[str, str],
    kind: str,
    panel: dict[str, Any],
    time_from: str,
    time_to: str,
    variables: dict[str, str] | None = None,
    datasource_uid: str | None = None,
) -> list[str]:
    if kind == "clickhouse":
        title = str(panel.get("title", ""))
        expected = CLICKHOUSE_PANEL_EXPECTATIONS.get(title)
        if expected is None:
            return [f"panel {title!r} has no clickhouse smoke expectation"]
        targets = panel.get("targets") or []
        if len(targets) != 1:
            return ["clickhouse panel must have exactly one SQL target"]
        target_ds = targets[0].get("datasource") or panel.get("datasource")
        allowed_uids = {DATASOURCE_REF}
        if datasource_uid:
            allowed_uids.add(str(datasource_uid))
        if not (
            isinstance(target_ds, dict)
            and target_ds.get("uid") in allowed_uids
            and target_ds.get("type") == DATASOURCE_TYPE
        ):
            return [
                f"panel {title!r} datasource must resolve through ${{{DATASOURCE_VAR}}}"
            ]
        if not datasource_uid:
            return [
                f"panel {title!r} needs a live {DATASOURCE_TYPE} datasource to resolve "
                f"${{{DATASOURCE_VAR}}}"
            ]
        try:
            sql = interpolate_clickhouse_sql(
                str(targets[0].get("rawSql", "")), variables or {}
            )
        except Exception as error:  # noqa: BLE001 - report as panel problem
            return [f"SQL interpolation failed: {error}"]
        payload = build_clickhouse_query_payload(
            panel, sql, time_from, time_to, datasource_uid=datasource_uid
        )
        response = http_request(
            f"{grafana_url}/api/ds/query",
            method="POST",
            body=json.dumps(payload).encode("utf-8"),
            headers={**auth, "Content-Type": "application/json"},
            timeout=20.0,
        )
        if response.status != 200:
            return [f"HTTP {response.status}: {body_snippet(response)}"]
        try:
            data = json.loads(response.body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            return [f"invalid JSON: {error}"]
        if not isinstance(data, dict):
            return ["response is not a JSON object"]
        return [
            f"A: {problem}"
            for problem in evaluate_clickhouse_result(data, expected, "seeded")
        ]

    queries: list[dict[str, Any]] = []
    for target in panel.get("targets", []):
        ref_id = target.get("refId", "A")
        datasource = target.get("datasource") or panel.get("datasource")
        if kind == "graphite":
            queries.append(
                {
                    "refId": ref_id,
                    "datasource": datasource,
                    "target": target.get("target", ""),
                }
            )
        else:
            if isinstance(datasource, dict) and datasource.get("uid") == PROMETHEUS_DATASOURCE_REF:
                if not datasource_uid:
                    return [
                        f"{ref_id}: unresolved {PROMETHEUS_DATASOURCE_REF} datasource"
                    ]
                datasource = {**datasource, "uid": str(datasource_uid)}
            query: dict[str, Any] = {
                "refId": ref_id,
                "datasource": datasource,
                "expr": target.get("expr", ""),
            }
            if target.get("instant"):
                query["instant"] = True
            queries.append(query)

    if not queries:
        return ["panel has no query targets"]

    payload = {"queries": queries, "from": time_from, "to": time_to}
    response = http_request(
        f"{grafana_url}/api/ds/query",
        method="POST",
        body=json.dumps(payload).encode("utf-8"),
        headers={**auth, "Content-Type": "application/json"},
        timeout=20.0,
    )
    if response.status != 200:
        return [f"HTTP {response.status}: {body_snippet(response)}"]
    try:
        data = json.loads(response.body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        return [f"invalid JSON: {error}"]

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
        elif not frames_have_series(frames):
            problems.append(f"{ref_id}: no numeric series values")
    return problems


def check_grafana(
    urls: dict[str, str], window: dict[str, Any]
) -> str:
    grafana = urls["grafana"]
    auth = grafana_auth_header()

    health = decode_json(
        http_request(grafana + "/api/health", headers=auth, timeout=10.0),
        "Grafana health",
    )
    require(
        isinstance(health, dict) and health.get("database") == "ok",
        f"Grafana health check failed: {health!r}",
    )

    datasources: dict[str, dict[str, Any]] = {}
    deadline = time.monotonic() + 60.0
    while True:
        response = http_request(
            grafana + "/api/datasources", headers=auth, timeout=10.0
        )
        listed = decode_json(response, "Grafana datasources")
        if isinstance(listed, list):
            datasources = {
                str(item["uid"]): item
                for item in listed
                if isinstance(item, dict) and "uid" in item
            }
        problems = [
            f"{name} datasource missing (expected type {expected_type})"
            for name, expected_type in (
                ("graphite", "graphite"),
                ("prometheus", "prometheus"),
            )
            if name not in datasources
            or datasources[name].get("type") != expected_type
        ]
        clickhouse_uids = sorted(
            uid
            for uid, item in datasources.items()
            if item.get("type") == DATASOURCE_TYPE
        )
        if not clickhouse_uids:
            problems.append(
                f"no {DATASOURCE_TYPE} datasource provisioned to resolve ${{{DATASOURCE_VAR}}}"
            )
        if not problems:
            break
        if time.monotonic() >= deadline:
            raise CheckFailure("; ".join(problems))
        time.sleep(2.0)

    pending_health = {"graphite", "prometheus", *clickhouse_uids}
    health_errors: dict[str, str] = {}
    deadline = time.monotonic() + 60.0
    while pending_health:
        for uid in sorted(pending_health):
            try:
                response = http_request(
                    f"{grafana}/api/datasources/uid/{uid}/health",
                    headers=auth,
                    timeout=15.0,
                )
                payload = decode_json(response, f"Grafana {uid} datasource health")
                if payload.get("status") == "OK":
                    pending_health.discard(uid)
                    health_errors.pop(uid, None)
                else:
                    health_errors[uid] = str(payload.get("message") or payload)
            except Exception as error:  # noqa: BLE001 - retry while services warm up
                health_errors[uid] = str(error)
        if not pending_health:
            break
        if time.monotonic() >= deadline:
            raise CheckFailure(
                "Grafana datasource health failed: "
                + "; ".join(
                    f"{uid}: {health_errors.get(uid, 'not healthy')}"
                    for uid in sorted(pending_health)
                )
            )
        time.sleep(2.0)

    prometheus_uids = sorted(
        uid
        for uid, item in datasources.items()
        if item.get("type") == PROMETHEUS_DATASOURCE_TYPE
    )
    prometheus_uid = (
        "prometheus"
        if "prometheus" in datasources
        and datasources["prometheus"].get("type") == PROMETHEUS_DATASOURCE_TYPE
        else (prometheus_uids[0] if prometheus_uids else None)
    )
    require(
        prometheus_uid is not None,
        "Grafana has no provisioned Prometheus datasource",
    )

    dashboard_specs = [
        {
            "uid": "graphite-golden",
            "kind": "graphite",
            "from": str(window["from"] * 1000),
            "to": str(window["until"] * 1000),
        },
        {
            "uid": "stack-health",
            "kind": "prometheus",
            "from": "now-30m",
            "to": "now",
        },
        {
            "uid": SYSTEM_HEALTH_DASHBOARD_UID,
            "kind": "prometheus",
            "from": "now-30m",
            "to": "now",
            "datasource_variable": True,
        },
        {
            "uid": "clickhouse-incoming",
            "kind": "clickhouse",
            "from": "now-6h",
            "to": "now",
        },
    ]
    panels: list[dict[str, Any]] = []
    counts: dict[str, int] = {}
    deadline = time.monotonic() + 60.0
    while True:
        panels = []
        missing_dashboards: list[str] = []
        for spec in dashboard_specs:
            uid = spec["uid"]
            kind = spec["kind"]
            try:
                response = http_request(
                    f"{grafana}/api/dashboards/uid/{uid}",
                    headers=auth,
                    timeout=10.0,
                )
                payload = decode_json(response, f"Grafana dashboard {uid}")
                require(
                    payload.get("meta", {}).get("provisioned") is True,
                    f"dashboard {uid} is not provisioned from a file",
                )
                dashboard_panels = list(iter_panels(payload["dashboard"]["panels"]))
                require(dashboard_panels, f"dashboard {uid} has no panels")
                queryable_panels = [
                    panel for panel in dashboard_panels if panel.get("type") != "text"
                ]
                require(queryable_panels, f"dashboard {uid} has no query panels")
                counts[uid] = len(queryable_panels)
                variables = (
                    clickhouse_dashboard_defaults(payload["dashboard"])
                    if kind == "clickhouse"
                    else {}
                )
                datasource_uid = None
                if kind == "clickhouse":
                    wiring = clickhouse_datasource_wiring_problems(
                        payload["dashboard"], resolved_uid=clickhouse_uids[0]
                    )
                    require(
                        not wiring,
                        f"dashboard {uid} datasource wiring: " + "; ".join(wiring),
                    )
                    datasource_uid = clickhouse_uids[0]
                elif spec.get("datasource_variable"):
                    problems = system_health_dashboard_problems(
                        payload["dashboard"], resolved_uid=prometheus_uid
                    )
                    require(
                        not problems,
                        f"dashboard {uid} validation: " + "; ".join(problems),
                    )
                    datasource_uid = prometheus_uid
                for panel in queryable_panels:
                    panels.append(
                        {
                            "uid": uid,
                            "kind": kind,
                            "panel": panel,
                            "from": spec["from"],
                            "to": spec["to"],
                            "variables": variables,
                            "datasource_uid": datasource_uid,
                            "key": f"{uid}:{panel.get('title', panel.get('id'))}",
                        }
                    )
            except Exception as error:  # noqa: BLE001 - wait for provisioning
                missing_dashboards.append(f"{uid}: {error}")
        if not missing_dashboards:
            break
        if time.monotonic() >= deadline:
            raise CheckFailure("; ".join(missing_dashboards))
        time.sleep(2.0)

    pending: dict[str, dict[str, Any]] = {}
    skipped_container_panels: list[str] = []
    for item in panels:
        if (
            item["kind"] == "prometheus"
            and not alloy_container_metrics_expected()
            and panel_uses_container_metrics(item["panel"])
        ):
            skipped_container_panels.append(item["key"])
            continue
        pending[item["key"]] = item

    prime_grafana_workload(urls, window)
    panel_errors: dict[str, list[str]] = {}
    deadline = time.monotonic() + 60.0
    while pending:
        for key in list(pending):
            item = pending[key]
            try:
                problems = query_grafana_panel(
                    grafana,
                    auth,
                    item["kind"],
                    item["panel"],
                    item["from"],
                    item["to"],
                    item.get("variables"),
                    item.get("datasource_uid"),
                )
            except Exception as error:  # noqa: BLE001 - retry until scraped
                problems = [str(error)]
            if problems:
                panel_errors[key] = problems
            else:
                panel_errors.pop(key, None)
                pending.pop(key, None)
        if not pending:
            break
        if time.monotonic() >= deadline:
            preview = "; ".join(
                f"{key} ({', '.join(panel_errors.get(key, ['no series']))})"
                for key in list(pending)[:5]
            )
            raise CheckFailure(f"{len(pending)} panels did not return series: {preview}")
        time.sleep(2.0)

    skipped_note = (
        f" ({len(skipped_container_panels)} container panels skipped: no container socket detected)"
        if skipped_container_panels
        else ""
    )
    return (
        f"Graphite, Prometheus, and ClickHouse datasources are healthy; provisioned "
        f"dashboards returned data for all {counts['graphite-golden']} graphite-golden, "
        f"{counts['stack-health']} stack-health, {counts['system-health']} system-health, "
        f"and {counts['clickhouse-incoming']} clickhouse-incoming query panels"
        f"{skipped_note}; system-health ${{{PROMETHEUS_DATASOURCE_VAR}}} resolved to "
        f"{prometheus_uid}; ClickHouse ${{{DATASOURCE_VAR}}} resolved to {clickhouse_uids[0]}."
    )


def main() -> int:
    window = load_seed_window()
    if window is None:
        print(
            "FAIL setup: no seed window found. Run `make up` (or scripts/seed.py) first.",
            file=sys.stderr,
        )
        return 1

    signals_bytes = (FIXTURES_DIR / "signals.json").read_bytes()
    fixture_hash = hashlib.sha256(signals_bytes).hexdigest()
    if window.get("fixture_sha256") != fixture_hash:
        print(
            "FAIL setup: fixtures changed since the last seed. Re-run scripts/seed.py.",
            file=sys.stderr,
        )
        return 1

    signals = load_fixture("signals.json")
    functions = load_fixture("functions.json")["functions"]
    urls = service_urls()

    checks: list[tuple[str, Callable[[], str]]] = [
        ("ClickHouse", lambda: check_clickhouse(window, signals)),
        ("Rust Graphite API", lambda: check_rust_api(urls, window, signals, functions)),
        ("graphite-web", lambda: check_graphite_web(urls, window, signals, functions)),
        ("Prometheus", lambda: check_prometheus(urls)),
        ("Grafana", lambda: check_grafana(urls, window)),
        (
            "Live ingestion",
            lambda: verify_live_ingestion(
                carbon_host=env("CARBON_HOST", "127.0.0.1"),
                carbon_port=int(env("CARBON_PORT", "2003")),
            ),
        ),
    ]

    failures = 0
    for name, check in checks:
        try:
            summary = check()
        except Exception as error:  # noqa: BLE001 - report all section results
            failures += 1
            print(f"FAIL {name}: {error}", flush=True)
        else:
            print(f"PASS {name}: {summary}", flush=True)

    if failures:
        print(f"Verification failed ({failures}/{len(checks)} checks).", file=sys.stderr)
        return 1
    print("Verification passed.", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
