#!/usr/bin/env python3
"""Validate and exercise the ClickHouse incoming-data Grafana dashboard.

The smoke check:
  1. statically validates the provisioned ClickHouse datasource file, the
     pinned plugin Dockerfile, the idempotent read-only user init script, and
     the dashboard JSON;
  2. checks the live Grafana datasource + dashboard provisioning;
  3. runs every SQL panel query through Grafana's /api/ds/query proxy against
     live ClickHouse with seeded data, asserting HTTP 200 and expected columns;
  4. creates a temporary empty ClickHouse table, rewrites the dashboard queries
     to that table, and runs every query again to prove the empty state returns
     HTTP 200 without errors;
  5. verifies the provisioned Grafana user is read-only (SELECT works, a write
     is denied).
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from stacklib import (
    body_snippet,
    env,
    grafana_auth_header,
    http_request,
    service_urls,
    validate_identifier,
)

DASHBOARD_PATH = ROOT / "deploy" / "grafana" / "dashboards" / "clickhouse-incoming.json"
DATASOURCES_PATH = ROOT / "deploy" / "grafana" / "provisioning" / "datasources" / "datasources.yml"
GRAFANA_DOCKERFILE = ROOT / "deploy" / "grafana" / "Dockerfile"
GRAFANA_USER_INIT = ROOT / "deploy" / "clickhouse" / "init" / "002-grafana-user.sh"
COMPOSE_PATH = ROOT / "compose.yaml"

DATASOURCE_TYPE = "grafana-clickhouse-datasource"
DATASOURCE_VAR = "datasource"
DATASOURCE_REF = "${datasource}"
DASHBOARD_UID = "clickhouse-incoming"
PLUGIN_VERSION = "4.26.0"

# Every non-text panel in the dashboard must have an entry here. These are the
# columns the ClickHouse Grafana plugin returns through /api/ds/query; the
# unit tests assert this table covers the dashboard exactly.
PANEL_EXPECTATIONS: Dict[str, Dict[str, Any]] = {
    "Win · Compression ratio (live)": {"columns": ["compression_ratio"], "empty": "columns"},
    "Win · On-disk size (live)": {"columns": ["on_disk_bytes"], "empty": "columns"},
    "Win · Uncompressed size (live)": {"columns": ["uncompressed_bytes"], "empty": "columns"},
    "Win · Unique points (window)": {"columns": ["unique_points"], "empty": "columns"},
    "Distinct metrics (window)": {"columns": ["distinct_metrics"], "empty": "columns"},
    "Raw rows (window)": {"columns": ["raw_rows"], "empty": "columns"},
    "Ingest lag (now − max received_at)": {"columns": ["ingest_lag_seconds"], "empty": "columns"},
    "Latest received_at (UTC)": {"columns": ["latest_received_utc"], "empty": "columns"},
    "Latest timestamp age (now − max timestamp)": {
        "columns": ["latest_timestamp_age_seconds"],
        "empty": "columns",
    },
    "Latest metric timestamp (UTC)": {"columns": ["latest_timestamp_utc"], "empty": "columns"},
    "Incoming rows per second (received_at)": {
        "columns": ["time", "rows_per_second"],
        "empty": "zero_rows",
    },
    "Unique points per minute (timestamp)": {
        "columns": ["time", "unique_points_per_minute"],
        "empty": "zero_rows",
    },
    "Active metrics over time (received_at)": {
        "columns": ["time", "active_metrics"],
        "empty": "zero_rows",
    },
    "New metrics over time (first seen in window)": {
        "columns": ["time", "new_metrics"],
        "empty": "zero_rows",
    },
    "Top metrics by stored points (window)": {
        "columns": [
            "metric",
            "unique_points",
            "raw_rows",
            "avg_value",
            "first_timestamp",
            "last_timestamp",
        ],
        "empty": "zero_rows",
    },
    "Recent rows (latest received, LIMIT 50)": {
        "columns": ["metric", "value", "timestamp", "received_at"],
        "empty": "zero_rows",
    },
    "Metric lookup / search": {
        "columns": ["metric", "unique_points", "raw_rows", "last_value", "latest_received"],
        "empty": "zero_rows",
    },
    "Storage & parts (system.parts, live)": {
        "columns": [
            "active_parts",
            "rows_on_disk",
            "on_disk_bytes",
            "uncompressed_bytes",
            "compressed_bytes",
            "compression_ratio",
            "oldest_timestamp",
            "newest_timestamp",
        ],
        "empty": "columns",
    },
    "Table definition & retention TTL (system.tables)": {
        "columns": ["engine", "partition_key", "sorting_key", "ttl_clause"],
        "empty": "columns",
    },
}

SINGLEQUOTE_VAR = re.compile(r"\$\{([A-Za-z0-9_]+):singlequote\}")
ANY_VAR = re.compile(r"\$\{[^}]+\}")


class SmokeFailure(RuntimeError):
    pass


def require(condition: bool, message: str) -> None:
    if not condition:
        raise SmokeFailure(message)


def iter_panels(panels: Sequence[Mapping[str, Any]]) -> List[Mapping[str, Any]]:
    out: List[Mapping[str, Any]] = []
    for panel in panels:
        if panel.get("type") == "row":
            out.extend(iter_panels(panel.get("panels", [])))
        else:
            out.append(panel)
    return out


def query_panels(dashboard: Mapping[str, Any]) -> List[Mapping[str, Any]]:
    return [
        panel
        for panel in iter_panels(dashboard.get("panels", []))
        if panel.get("type") != "text" and panel.get("targets")
    ]


def load_dashboard(path: Path = DASHBOARD_PATH) -> Dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    require(isinstance(payload, dict), f"dashboard {path} is not a JSON object")
    return payload


def dashboard_defaults(dashboard: Mapping[str, Any]) -> Dict[str, str]:
    variables: Dict[str, str] = {}
    templating = dashboard.get("templating", {})
    for item in templating.get("list", []) if isinstance(templating, dict) else []:
        if not isinstance(item, dict) or "name" not in item:
            continue
        current = item.get("current", {})
        value = current.get("value", "") if isinstance(current, dict) else ""
        if value is None:
            value = ""
        variables[str(item["name"])] = str(value)
    return variables


def find_datasource_variable(dashboard: Mapping[str, Any]) -> Optional[Mapping[str, Any]]:
    templating = dashboard.get("templating", {})
    items = templating.get("list", []) if isinstance(templating, dict) else []
    for item in items:
        if (
            isinstance(item, dict)
            and item.get("name") == DATASOURCE_VAR
            and item.get("type") == "datasource"
        ):
            return item
    return None


def iter_datasource_refs(node: Any, path: str = "") -> List[Tuple[str, Any]]:
    refs: List[Tuple[str, Any]] = []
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


def datasource_wiring_problems(
    dashboard: Mapping[str, Any], *, resolved_uid: Optional[str] = None
) -> List[str]:
    """Checks for the dashboard datasource variable and refs.

    With no ``resolved_uid`` (static file check) every reference must be the
    literal ``${datasource}`` and no ClickHouse uid/name may appear. When a live
    dashboard is inspected, allow Grafana to have materialised the resolved uid.
    """
    problems: List[str] = []

    def need(condition: bool, message: str) -> None:
        if not condition:
            problems.append(message)

    allowed_uids = {DATASOURCE_REF}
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
        if isinstance(item, dict) and item.get("name") == DATASOURCE_VAR
    ]
    need(
        len(datasource_vars) == 1,
        f"dashboard must define exactly one datasource template variable (found {len(datasource_vars)})",
    )
    need(
        len(named) == 1,
        f"dashboard must define a datasource template variable named {DATASOURCE_VAR!r}",
    )
    if named:
        variable = named[0]
        need(
            variable.get("type") == "datasource",
            f"template variable {DATASOURCE_VAR!r} must be type 'datasource'",
        )
        need(
            variable.get("query") == DATASOURCE_TYPE,
            f"template variable {DATASOURCE_VAR!r} must list plugin {DATASOURCE_TYPE!r}",
        )
        need(
            variable.get("includeAll") in (False, None),
            f"template variable {DATASOURCE_VAR!r} must not include an All option",
        )
        current = variable.get("current")
        if isinstance(current, dict):
            for key in ("value", "text"):
                value = current.get(key)
                allowed_values = {None, ""}
                if resolved_uid:
                    allowed_values.add(str(resolved_uid))
                need(
                    value in allowed_values,
                    f"template variable {DATASOURCE_VAR!r} must not hardcode current {key} {value!r}",
                )
    metric_filters = [
        item
        for item in items
        if isinstance(item, dict)
        and item.get("name") == "metric_filter"
        and item.get("type") == "textbox"
    ]
    need(len(metric_filters) == 1, "dashboard must keep the metric_filter textbox variable")

    refs = iter_datasource_refs(dashboard)
    need(bool(refs), "dashboard has no datasource references")
    for path, ref in refs:
        need(
            isinstance(ref, dict)
            and ref.get("uid") in allowed_uids
            and ref.get("type") == DATASOURCE_TYPE,
            f"datasource reference at {path} must resolve through ${{{DATASOURCE_VAR}}} "
            f"as {DATASOURCE_TYPE}, got {ref!r}",
        )

    for panel in iter_panels(dashboard.get("panels", [])):
        title = str(panel.get("title", "?"))
        panel_ds = panel.get("datasource")
        need(
            isinstance(panel_ds, dict)
            and panel_ds.get("uid") in allowed_uids
            and panel_ds.get("type") == DATASOURCE_TYPE,
            f"panel {title!r} datasource must resolve through ${{{DATASOURCE_VAR}}}",
        )
        for index, target in enumerate(panel.get("targets") or []):
            target_ds = target.get("datasource") if isinstance(target, dict) else None
            need(
                isinstance(target_ds, dict)
                and target_ds.get("uid") in allowed_uids
                and target_ds.get("type") == DATASOURCE_TYPE,
                f"panel {title!r} target {index} datasource must resolve through "
                f"${{{DATASOURCE_VAR}}}",
            )

    if resolved_uid is None:
        serialized = json.dumps(dashboard, sort_keys=True)
        need(
            re.search(r'"uid"\s*:\s*"clickhouse"', serialized) is None,
            "dashboard JSON hardcodes the ClickHouse datasource uid 'clickhouse'",
        )
        need(
            re.search(r'"name"\s*:\s*"ClickHouse"', serialized) is None,
            "dashboard JSON hardcodes the ClickHouse datasource name 'ClickHouse'",
        )
    return problems


def _singlequote(value: str) -> str:
    # Matches Grafana's SingleQuote variable formatter.
    return "'" + value.replace("'", "\\'") + "'"


def interpolate_sql(sql: str, variables: Mapping[str, str]) -> str:
    def replace(match: re.Match[str]) -> str:
        name = match.group(1)
        if name not in variables:
            raise SmokeFailure(f"dashboard variable {name!r} has no value")
        return _singlequote(variables[name])

    result = SINGLEQUOTE_VAR.sub(replace, sql)
    leftover = ANY_VAR.search(result)
    if leftover:
        raise SmokeFailure(f"unsupported template variable in SQL: {leftover.group(0)}")
    return result


def rewrite_for_empty_table(sql: str, table: str) -> str:
    table = validate_identifier(table, "empty table")
    rewritten = sql.replace("graphite.metrics", f"graphite.{table}")
    rewritten = rewritten.replace("table = 'metrics'", f"table = '{table}'")
    rewritten = rewritten.replace("name = 'metrics'", f"name = '{table}'")
    if table not in rewritten:
        raise SmokeFailure("empty-table rewrite did not touch any table reference")
    return rewritten


def build_query_payload(
    panel: Mapping[str, Any],
    sql: str,
    time_from: str,
    time_to: str,
    *,
    datasource_uid: Optional[str] = None,
) -> Dict[str, Any]:
    targets = panel.get("targets") or []
    require(bool(targets), f"panel {panel.get('title')!r} has no query targets")
    target = targets[0]
    datasource = target.get("datasource") or panel.get("datasource")
    require(isinstance(datasource, dict), f"panel {panel.get('title')!r} has no datasource")
    if datasource.get("uid") == DATASOURCE_REF:
        require(
            bool(datasource_uid),
            f"panel {panel.get('title')!r} needs a resolved uid for ${{{DATASOURCE_VAR}}}",
        )
        datasource = dict(datasource)
        datasource["uid"] = str(datasource_uid)
    query: Dict[str, Any] = {
        "refId": target.get("refId", "A"),
        "datasource": datasource,
        "rawSql": sql,
        "editorType": target.get("editorType", "sql"),
        "format": target.get("format", 1),
        "pluginVersion": target.get("pluginVersion", ""),
    }
    return {
        "queries": [query],
        "from": time_from,
        "to": time_to,
    }


def frame_columns(frame: Mapping[str, Any]) -> List[str]:
    fields = frame.get("schema", {}).get("fields", [])
    if not isinstance(fields, list):
        return []
    return [str(field.get("name", "")) for field in fields if isinstance(field, dict)]


def frame_row_count(frame: Mapping[str, Any]) -> int:
    values = frame.get("data", {}).get("values", [])
    if not isinstance(values, list) or not values:
        return 0
    lengths = [len(column) for column in values if isinstance(column, list)]
    return max(lengths) if lengths else 0


def evaluate_result(
    payload: Mapping[str, Any], expected: Mapping[str, Any], phase: str
) -> List[str]:
    problems: List[str] = []
    results = payload.get("results")
    if not isinstance(results, dict):
        return ["response has no results object"]
    result = results.get("A")
    if not isinstance(result, dict):
        return ["response has no result for refId A"]
    if result.get("error"):
        problems.append(f"query error: {result['error']}")
    if result.get("status", 200) != 200:
        problems.append(f"status {result.get('status')}")
    frames = result.get("frames")
    if not isinstance(frames, list) or not frames:
        problems.append("no frames")
        return problems
    expected_columns = list(expected["columns"])
    if phase == "empty" and expected.get("empty") == "zero_rows":
        for frame in frames:
            if not isinstance(frame, dict):
                continue
            columns = frame_columns(frame)
            rows = frame_row_count(frame)
            if rows != 0:
                problems.append(f"expected zero rows on empty data, got {rows}")
            if columns and columns != expected_columns:
                problems.append(f"unexpected columns on empty data: {columns}")
        return problems

    first = frames[0]
    if not isinstance(first, dict):
        return ["first frame is not an object"]
    columns = frame_columns(first)
    if columns != expected_columns:
        problems.append(f"columns {columns} != expected {expected_columns}")
    rows = frame_row_count(first)
    if rows < 1:
        problems.append(f"expected at least 1 row, got {rows}")
    return problems


def request_json(
    url: str,
    *,
    method: str = "GET",
    auth: Optional[Mapping[str, str]] = None,
    json_body: Any = None,
    timeout: float = 20.0,
) -> Tuple[int, Any, str]:
    headers = dict(auth or {})
    body: Optional[bytes] = None
    if json_body is not None:
        headers["Content-Type"] = "application/json"
        body = json.dumps(json_body).encode("utf-8")
    response = http_request(url, method=method, body=body, headers=headers, timeout=timeout)
    text = response.body.decode("utf-8", errors="replace")
    try:
        parsed = json.loads(text) if text.strip() else None
    except json.JSONDecodeError:
        parsed = None
    return response.status, parsed, text


def clickhouse_http(
    url: str,
    user: str,
    password: str,
    sql: str,
    *,
    timeout: float = 15.0,
) -> Tuple[int, str]:
    request = urllib.request.Request(
        url.rstrip("/") + "/",
        data=sql.encode("utf-8"),
        headers={
            "Content-Type": "text/plain; charset=utf-8",
            "X-ClickHouse-User": user,
            "X-ClickHouse-Key": password,
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode("utf-8", errors="replace")


def wait_for(name: str, check: Any, timeout: float) -> Any:
    deadline = time.monotonic() + timeout
    last_error: Optional[Exception] = None
    while True:
        try:
            return check()
        except Exception as error:  # noqa: BLE001 - retried until timeout
            last_error = error
        if time.monotonic() >= deadline:
            raise SmokeFailure(f"{name} not ready within {timeout}s: {last_error}")
        time.sleep(1.0)


def validate_static_files(dashboard: Mapping[str, Any]) -> List[str]:
    problems: List[str] = []

    def need(condition: bool, message: str) -> None:
        if not condition:
            problems.append(message)

    need(dashboard.get("uid") == DASHBOARD_UID, f"dashboard uid must be {DASHBOARD_UID}")
    need(bool(dashboard.get("title")), "dashboard title is missing")
    need(bool(dashboard.get("refresh")), "dashboard refresh is missing")
    need(isinstance(dashboard.get("time"), dict), "dashboard time range is missing")

    problems.extend(datasource_wiring_problems(dashboard))

    panels = iter_panels(dashboard.get("panels", []))
    text_panels = [panel for panel in panels if panel.get("type") == "text"]
    need(bool(text_panels), "dashboard needs a text panel with win/caveat context")
    if text_panels:
        content = str(text_panels[0].get("options", {}).get("content", ""))
        for term in ("ReplacingMergeTree", "single-node demo", "not a benchmark", "30-day TTL"):
            need(term.lower() in content.lower(), f"text panel must mention {term!r}")
        need("hard-coded benchmark" in content or "hard-coded" in content, "text panel must disclaim hard-coded numbers")

    query_panels_list = query_panels(dashboard)
    titles = [str(panel.get("title", "")) for panel in query_panels_list]
    for title in titles:
        need(title in PANEL_EXPECTATIONS, f"panel {title!r} missing from smoke expectations")
    for title in PANEL_EXPECTATIONS:
        need(title in titles, f"expected dashboard panel {title!r} is missing")

    for panel in query_panels_list:
        title = str(panel.get("title", "?"))
        targets = panel.get("targets") or []
        need(len(targets) == 1, f"panel {title!r} must have one SQL target")
        if not targets:
            continue
        target = targets[0]
        need(target.get("editorType") == "sql", f"panel {title!r} must use SQL editor")
        need(
            str(target.get("pluginVersion", "")) == PLUGIN_VERSION,
            f"panel {title!r} must target plugin version {PLUGIN_VERSION}",
        )
        need(bool(target.get("rawSql", "").strip()), f"panel {title!r} has empty rawSql")
        sql = str(target.get("rawSql", ""))
        references_metrics = "graphite.metrics" in sql or (
            "system.parts" in sql and "table = 'metrics'" in sql
        ) or ("system.tables" in sql and "name = 'metrics'" in sql)
        need(references_metrics, f"panel {title!r} must query graphite.metrics or its metadata")
        need(
            "$__time" in sql or "system." in sql,
            f"panel {title!r} must be time-filtered or metadata-bounded",
        )
        if panel.get("type") == "table" and "system." not in sql:
            need("LIMIT" in sql.upper(), f"table panel {title!r} must use LIMIT")
        need("SELECT" in sql.upper(), f"panel {title!r} must be a SELECT query")
        for forbidden in ("INSERT ", "ALTER ", "DROP ", "CREATE ", "TRUNCATE "):
            need(forbidden not in sql.upper(), f"panel {title!r} contains forbidden SQL {forbidden.strip()}")

    serialized = json.dumps(dashboard)
    for secret_marker in ("grafana-demo", "brownfield-demo", "CLICKHOUSE_PASSWORD"):
        need(secret_marker not in serialized, f"dashboard JSON must not embed credential marker {secret_marker!r}")

    # Provisioned datasource and plugin/user wiring.
    datasources_text = DATASOURCES_PATH.read_text(encoding="utf-8")
    need(
        re.search(r"^\s*uid:\s*\S+", datasources_text, re.MULTILINE) is not None,
        "datasources.yml must declare a datasource uid",
    )
    for needle in (
        f"type: {DATASOURCE_TYPE}",
        "host: $CLICKHOUSE_GRAFANA_HOST",
        "username: ${CLICKHOUSE_GRAFANA_USER}",
        "password: ${CLICKHOUSE_GRAFANA_PASSWORD}",
        "protocol: http",
        "defaultDatabase: graphite",
        "defaultTable: metrics",
    ):
        need(needle in datasources_text, f"datasources.yml missing {needle!r}")
    need("admin" not in datasources_text.lower(), "datasources.yml must not reference admin credentials")

    dockerfile = GRAFANA_DOCKERFILE.read_text(encoding="utf-8")
    need("docker.io/grafana/grafana:13.3.3" in dockerfile, "Grafana Dockerfile must pin grafana/grafana:13.3.3")
    need(DATASOURCE_TYPE in dockerfile, "Grafana Dockerfile must install the ClickHouse plugin")
    need(PLUGIN_VERSION in dockerfile, f"Grafana Dockerfile must pin plugin {PLUGIN_VERSION}")
    need("/usr/share/grafana/plugins" in dockerfile, "Grafana Dockerfile must install outside persistent /var/lib/grafana")

    init_script = GRAFANA_USER_INIT.read_text(encoding="utf-8")
    for needle in (
        "CREATE USER IF NOT EXISTS",
        "ALTER USER",
        "GRANT SELECT ON graphite.*",
        "GRANT SELECT ON system.parts",
        "GRANT SELECT ON system.tables",
    ):
        need(needle in init_script, f"002-grafana-user.sh missing {needle!r}")
    need("GRANT ALL" not in init_script.upper(), "init script must not grant ALL")
    need(os.access(GRAFANA_USER_INIT, os.X_OK), "002-grafana-user.sh must be executable for the init hook")

    compose_text = COMPOSE_PATH.read_text(encoding="utf-8")
    for needle in (
        "image: localhost/brownfield/grafana:local",
        "context: ./deploy/grafana",
        "dockerfile: Dockerfile",
        "GF_PATHS_PLUGINS: /usr/share/grafana/plugins",
        "CLICKHOUSE_GRAFANA_USER:",
        "CLICKHOUSE_GRAFANA_PASSWORD:",
    ):
        need(needle in compose_text, f"compose.yaml missing {needle!r}")
    return problems


def list_clickhouse_datasources(
    grafana_url: str, auth: Mapping[str, str], timeout: float
) -> List[Dict[str, Any]]:
    """List every ClickHouse datasource Grafana exposes, mirroring what the
    dashboard's datasource template variable enumerates."""

    def lookup() -> List[Dict[str, Any]]:
        status, payload, text = request_json(
            f"{grafana_url}/api/datasources",
            auth=auth,
            timeout=10.0,
        )
        require(
            status == 200 and isinstance(payload, list),
            f"datasource list HTTP {status}: {text[:300]}",
        )
        matches = [
            item
            for item in payload
            if isinstance(item, dict)
            and item.get("type") == DATASOURCE_TYPE
            and item.get("uid")
        ]
        require(
            bool(matches),
            f"no provisioned {DATASOURCE_TYPE} datasource is available to resolve "
            f"${{{DATASOURCE_VAR}}}",
        )
        return matches

    return wait_for("ClickHouse datasource provisioning", lookup, timeout)


def check_live_datasource(
    grafana_url: str, auth: Mapping[str, str], timeout: float
) -> Dict[str, Any]:
    matches = list_clickhouse_datasources(grafana_url, auth, timeout)
    ordered = sorted(
        matches,
        key=lambda item: (str(item.get("name", "")), str(item.get("uid", ""))),
    )
    resolved_uid = str(ordered[0]["uid"])

    def lookup() -> Dict[str, Any]:
        status, payload, text = request_json(
            f"{grafana_url}/api/datasources/uid/{urllib.parse.quote(resolved_uid, safe='')}",
            auth=auth,
            timeout=10.0,
        )
        require(
            status == 200 and isinstance(payload, dict),
            f"datasource lookup HTTP {status}: {text[:300]}",
        )
        return payload

    datasource = wait_for("ClickHouse datasource provisioning", lookup, timeout)
    require(datasource.get("uid") == resolved_uid, "datasource uid mismatch")
    require(
        datasource.get("type") == DATASOURCE_TYPE,
        f"datasource type is {datasource.get('type')!r}",
    )
    json_data = datasource.get("jsonData") or {}
    require(bool(json_data.get("host")), "datasource host is empty")
    require(bool(json_data.get("username")), "datasource username is empty")
    require(
        str(json_data.get("protocol", "http")) == "http",
        "datasource protocol must be http",
    )

    def healthy() -> Dict[str, Any]:
        status, payload, text = request_json(
            f"{grafana_url}/api/datasources/uid/{urllib.parse.quote(resolved_uid, safe='')}/health",
            auth=auth,
            timeout=15.0,
        )
        require(
            status == 200 and isinstance(payload, dict),
            f"datasource health HTTP {status}: {text[:300]}",
        )
        require(
            payload.get("status") == "OK",
            f"datasource health is {payload.get('status')!r}: {payload.get('message', '')}",
        )
        return payload

    wait_for("ClickHouse datasource health", healthy, timeout)
    return {
        "datasource": datasource,
        "resolved_uid": resolved_uid,
        "options": [str(item.get("uid")) for item in ordered],
    }


def check_live_dashboard(
    grafana_url: str, auth: Mapping[str, str], timeout: float
) -> Dict[str, Any]:
    def lookup() -> Dict[str, Any]:
        status, payload, text = request_json(
            f"{grafana_url}/api/dashboards/uid/{DASHBOARD_UID}",
            auth=auth,
            timeout=10.0,
        )
        require(status == 200 and isinstance(payload, dict), f"dashboard lookup HTTP {status}: {text[:300]}")
        payload_dict = payload.get("dashboard")
        meta = payload.get("meta")
        require(isinstance(payload_dict, dict), "dashboard payload missing dashboard object")
        require(isinstance(meta, dict) and meta.get("provisioned") is True, "dashboard is not provisioned from a file")
        return payload_dict

    return wait_for("ClickHouse dashboard provisioning", lookup, timeout)


def run_dashboard_phase(
    name: str,
    grafana_url: str,
    auth: Mapping[str, str],
    dashboard: Mapping[str, Any],
    panels: Sequence[Mapping[str, Any]],
    *,
    variables: Mapping[str, str],
    time_from: str,
    time_to: str,
    phase: str,
    datasource_uid: Optional[str] = None,
    rewrite_table: Optional[str] = None,
) -> Tuple[List[Dict[str, Any]], List[str]]:
    results: List[Dict[str, Any]] = []
    errors: List[str] = []
    for panel in panels:
        title = str(panel.get("title", "?"))
        expected = PANEL_EXPECTATIONS.get(title)
        if expected is None:
            errors.append(f"{title}: no smoke expectation")
            continue
        target = (panel.get("targets") or [{}])[0]
        sql = interpolate_sql(str(target.get("rawSql", "")), variables)
        if rewrite_table:
            sql = rewrite_for_empty_table(sql, rewrite_table)
        payload = build_query_payload(
            panel, sql, time_from, time_to, datasource_uid=datasource_uid
        )
        started = time.monotonic()
        try:
            status, response, text = request_json(
                f"{grafana_url}/api/ds/query",
                method="POST",
                auth=auth,
                json_body=payload,
                timeout=25.0,
            )
        except Exception as error:  # noqa: BLE001 - report per panel
            errors.append(f"{title}: request failed: {error}")
            results.append({"panel": title, "ok": False, "error": str(error)})
            continue
        duration_ms = round((time.monotonic() - started) * 1000.0, 2)
        problems: List[str] = []
        if status != 200:
            problems.append(f"HTTP {status}: {text[:300]}")
        elif not isinstance(response, dict):
            problems.append("response is not JSON")
        else:
            problems.extend(evaluate_result(response, expected, phase))
        entry = {
            "panel": title,
            "phase": phase,
            "ok": not problems,
            "http_status": status,
            "duration_ms": duration_ms,
        }
        if isinstance(response, dict):
            result = (response.get("results") or {}).get("A") if isinstance(response.get("results"), dict) else None
            if isinstance(result, dict):
                frames = result.get("frames") or []
                if frames and isinstance(frames[0], dict):
                    entry["columns"] = frame_columns(frames[0])
                    entry["rows"] = frame_row_count(frames[0])
                if result.get("error"):
                    entry["error"] = result.get("error")
        if problems:
            entry["problems"] = problems
            errors.extend(f"{name} / {title}: {problem}" for problem in problems)
        results.append(entry)
    return results, errors


def setup_empty_table(
    clickhouse_url: str, user: str, password: str, table: str
) -> None:
    validate_identifier(table, "empty table")
    statements = [
        f"DROP TABLE IF EXISTS graphite.{table}",
        f"CREATE TABLE graphite.{table} AS graphite.metrics",
        f"TRUNCATE TABLE graphite.{table}",
    ]
    for statement in statements:
        status, body = clickhouse_http(clickhouse_url, user, password, statement)
        if status != 200:
            raise SmokeFailure(f"empty-table setup failed ({statement}): HTTP {status} {body[:300]}")


def cleanup_empty_table(clickhouse_url: str, user: str, password: str, table: str) -> None:
    try:
        clickhouse_http(clickhouse_url, user, password, f"DROP TABLE IF EXISTS graphite.{table}")
    except Exception:  # noqa: BLE001 - best effort cleanup
        pass


def check_read_only_user(
    clickhouse_url: str,
    user: str,
    password: str,
    admin_user: str,
    admin_password: str,
) -> Dict[str, Any]:
    detail: Dict[str, Any] = {"user": user}
    status, body = clickhouse_http(clickhouse_url, user, password, "SELECT currentUser()")
    if status != 200:
        raise SmokeFailure(f"read-only user SELECT failed: HTTP {status} {body[:300]}")
    detail["current_user"] = body.strip()
    status, body = clickhouse_http(
        clickhouse_url,
        user,
        password,
        "SELECT count() FROM system.parts WHERE database = 'graphite' AND table = 'metrics'",
    )
    if status != 200:
        raise SmokeFailure(f"read-only user system.parts query failed: HTTP {status} {body[:300]}")
    probe = "metrics_dashboard_smoke_write_probe"
    status, body = clickhouse_http(
        clickhouse_url,
        user,
        password,
        f"CREATE TABLE graphite.{probe} (x UInt8) ENGINE = Memory",
    )
    detail["write_probe_http_status"] = status
    if status == 200:
        clickhouse_http(clickhouse_url, admin_user, admin_password, f"DROP TABLE IF EXISTS graphite.{probe}")
        raise SmokeFailure("read-only user was able to CREATE TABLE")
    if "ACCESS_DENIED" not in body and "Not enough privileges" not in body:
        raise SmokeFailure(f"write probe failed for an unexpected reason: HTTP {status} {body[:300]}")
    detail["write_denied"] = True
    return detail


def run(args: argparse.Namespace) -> Tuple[int, Dict[str, Any]]:
    dashboard = load_dashboard(Path(args.dashboard))
    report: Dict[str, Any] = {
        "status": "failed",
        "dashboard": {
            "path": str(Path(args.dashboard)),
            "uid": dashboard.get("uid"),
            "title": dashboard.get("title"),
            "panels": len(iter_panels(dashboard.get("panels", []))),
            "query_panels": len(query_panels(dashboard)),
        },
        "checks": [],
        "seeded": [],
        "empty": [],
        "errors": [],
    }
    errors: List[str] = report["errors"]

    def record(name: str, detail: str) -> None:
        report["checks"].append({"name": name, "status": "passed", "detail": detail})
        print(f"PASS {name}: {detail}", flush=True)

    try:
        static_problems = validate_static_files(dashboard)
        if static_problems:
            raise SmokeFailure("static validation failed: " + "; ".join(static_problems))
        record(
            "static",
            f"dashboard, provisioning, Grafana plugin pin, init script, and compose wiring valid "
            f"({report['dashboard']['query_panels']} SQL panels)",
        )

        urls = service_urls()
        grafana_url = (args.grafana_url or urls["grafana"]).rstrip("/")
        clickhouse_url = (args.clickhouse_url or urls["clickhouse"]).rstrip("/")
        if args.grafana_user is None:
            auth = grafana_auth_header()
        else:
            token = base64.b64encode(
                f"{args.grafana_user}:{args.grafana_password or ''}".encode("utf-8")
            ).decode("ascii")
            auth = {"Authorization": f"Basic {token}"}

        def clickhouse_ping() -> None:
            status, parsed, text = request_json(clickhouse_url + "/ping", timeout=3.0)
            require(status == 200 and "Ok" in text, f"ClickHouse ping HTTP {status}: {text[:120]}")

        wait_for("ClickHouse", clickhouse_ping, args.wait_seconds)

        discovery = check_live_datasource(grafana_url, auth, args.wait_seconds)
        datasource = discovery["datasource"]
        resolved_uid = discovery["resolved_uid"]
        datasource_options = discovery["options"]
        record(
            "datasource",
            f"{resolved_uid} ({datasource.get('type')}) healthy at {datasource.get('jsonData', {}).get('host')}:"
            f"{datasource.get('jsonData', {}).get('port')} as {datasource.get('jsonData', {}).get('username')}",
        )

        live_dashboard = check_live_dashboard(grafana_url, auth, args.wait_seconds)
        require(live_dashboard.get("uid") == DASHBOARD_UID, "live dashboard uid mismatch")
        live_problems = datasource_wiring_problems(
            live_dashboard, resolved_uid=resolved_uid
        )
        if live_problems:
            raise SmokeFailure(
                "live dashboard datasource wiring invalid: " + "; ".join(live_problems)
            )
        live_variable = find_datasource_variable(live_dashboard)
        if live_variable is None:
            raise SmokeFailure(
                f"live dashboard has no {DATASOURCE_VAR!r} datasource template variable"
            )
        require(
            resolved_uid in datasource_options,
            f"resolved datasource {resolved_uid!r} is not in variable options {datasource_options!r}",
        )
        report["datasource_variable"] = {
            "name": DATASOURCE_VAR,
            "type": live_variable.get("type"),
            "plugin": live_variable.get("query"),
            "label": live_variable.get("label"),
            "resolved_uid": resolved_uid,
            "options": datasource_options,
        }
        record(
            "datasource_variable",
            f"template variable {DATASOURCE_VAR!r} (type datasource, plugin {DATASOURCE_TYPE}) "
            f"lists {len(datasource_options)} ClickHouse datasource(s) {datasource_options} "
            f"and resolves to {resolved_uid}",
        )
        live_by_title = {
            str(panel.get("title", "")): panel
            for panel in iter_panels(live_dashboard.get("panels", []))
        }
        for panel in query_panels(dashboard):
            title = str(panel.get("title", ""))
            live = live_by_title.get(title)
            require(live is not None, f"live dashboard is missing panel {title!r}")
            live_targets = live.get("targets") or []
            require(bool(live_targets), f"live panel {title!r} has no targets")
            file_sql = str((panel.get("targets") or [{}])[0].get("rawSql", "")).strip()
            live_sql = str(live_targets[0].get("rawSql", "")).strip()
            require(
                live_sql == file_sql,
                f"live panel {title!r} SQL differs from the provisioned dashboard file",
            )
            live_ds = live_targets[0].get("datasource") or live.get("datasource")
            require(
                isinstance(live_ds, dict)
                and live_ds.get("uid") in (DATASOURCE_REF, resolved_uid)
                and live_ds.get("type") == DATASOURCE_TYPE,
                f"live panel {title!r} target datasource is not resolved through ${{{DATASOURCE_VAR}}}",
            )
        record("dashboard", f"{DASHBOARD_UID} provisioned with {len(iter_panels(live_dashboard.get('panels', [])))} panels (live SQL matches file)")

        time_from = args.time_from
        time_to = args.time_to
        defaults = dashboard_defaults(dashboard)
        seeded_results, seeded_errors = run_dashboard_phase(
            "seeded",
            grafana_url,
            auth,
            dashboard,
            query_panels(dashboard),
            variables=defaults,
            time_from=time_from,
            time_to=time_to,
            phase="seeded",
            datasource_uid=resolved_uid,
        )
        report["seeded"] = seeded_results
        if seeded_errors:
            errors.extend(seeded_errors)
        else:
            record("seeded_queries", f"all {len(seeded_results)} SQL panels returned HTTP 200 with expected columns")

        # Exercise the metric_filter text-box interpolation path with a value.
        lookup = next(
            (panel for panel in query_panels(dashboard) if panel.get("title") == "Metric lookup / search"),
            None,
        )
        if lookup is not None:
            try:
                target = (lookup.get("targets") or [{}])[0]
                variables = dict(defaults)
                variables["metric_filter"] = "golden"
                sql = interpolate_sql(str(target.get("rawSql", "")), variables)
                payload = build_query_payload(
                    lookup, sql, time_from, time_to, datasource_uid=resolved_uid
                )
                status, response, text = request_json(
                    f"{grafana_url}/api/ds/query",
                    method="POST",
                    auth=auth,
                    json_body=payload,
                    timeout=25.0,
                )
                if status != 200 or not isinstance(response, dict):
                    raise SmokeFailure(f"HTTP {status}: {text[:300]}")
                problems = evaluate_result(
                    response,
                    {"columns": PANEL_EXPECTATIONS["Metric lookup / search"]["columns"]},
                    "seeded_filtered",
                )
                if problems:
                    raise SmokeFailure("; ".join(problems))
                report["variable_filter"] = {"metric_filter": "golden", "ok": True}
                record("variable_filter", "metric_filter=golden SQL returned HTTP 200 with expected columns")
            except Exception as error:  # noqa: BLE001
                errors.append(f"variable_filter: {error}")

        if not args.skip_readonly_check:
            try:
                ro = check_read_only_user(
                    clickhouse_url,
                    args.grafana_clickhouse_user,
                    args.grafana_clickhouse_password,
                    args.clickhouse_user,
                    args.clickhouse_password,
                )
                report["read_only_user"] = ro
                record(
                    "read_only_user",
                    f"{args.grafana_clickhouse_user} can SELECT graphite/system.parts; CREATE TABLE denied (HTTP {ro['write_probe_http_status']})",
                )
            except Exception as error:  # noqa: BLE001
                errors.append(f"read_only_user: {error}")

        if not args.skip_empty:
            empty_table = args.empty_table
            try:
                setup_empty_table(clickhouse_url, args.clickhouse_user, args.clickhouse_password, empty_table)
                empty_results, empty_errors = run_dashboard_phase(
                    "empty",
                    grafana_url,
                    auth,
                    dashboard,
                    query_panels(dashboard),
                    variables=defaults,
                    time_from=time_from,
                    time_to=time_to,
                    phase="empty",
                    datasource_uid=resolved_uid,
                    rewrite_table=empty_table,
                )
            finally:
                cleanup_empty_table(clickhouse_url, args.clickhouse_user, args.clickhouse_password, empty_table)
            report["empty"] = empty_results
            if empty_errors:
                errors.extend(empty_errors)
            else:
                record(
                    "empty_queries",
                    f"all {len(empty_results)} SQL panels returned HTTP 200 without errors on an empty table",
                )

        if errors:
            report["status"] = "failed"
            for error in errors[:50]:
                print(f"FAIL {error}", flush=True)
            return 1, report
        report["status"] = "passed"
        print(f"ClickHouse dashboard smoke passed ({report['dashboard']['query_panels']} SQL panels, seeded + empty).", flush=True)
        return 0, report
    except SmokeFailure as error:
        errors.append(str(error))
        report["status"] = "failed"
        print(f"FAIL {error}", flush=True)
        return 1, report


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dashboard", default=str(DASHBOARD_PATH))
    parser.add_argument("--grafana-url", default=None)
    parser.add_argument("--clickhouse-url", default=None)
    parser.add_argument("--grafana-user", default=None)
    parser.add_argument("--grafana-password", default=None)
    parser.add_argument("--clickhouse-user", default=env("CLICKHOUSE_USER", "brownfield"))
    parser.add_argument("--clickhouse-password", default=env("CLICKHOUSE_PASSWORD", "brownfield-demo"))
    parser.add_argument(
        "--grafana-clickhouse-user",
        default=env("CLICKHOUSE_GRAFANA_USER", "grafana"),
    )
    parser.add_argument(
        "--grafana-clickhouse-password",
        default=env("CLICKHOUSE_GRAFANA_PASSWORD", "grafana-demo"),
    )
    parser.add_argument("--empty-table", default="metrics_dashboard_smoke_empty")
    parser.add_argument("--time-from", default="now-6h")
    parser.add_argument("--time-to", default="now")
    parser.add_argument("--wait-seconds", type=float, default=60.0)
    parser.add_argument("--skip-empty", action="store_true")
    parser.add_argument("--skip-readonly-check", action="store_true")
    parser.add_argument("--report", default=None)
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        code, report = run(args)
    except Exception as error:  # noqa: BLE001 - CLI boundary
        print(f"error: {error}", file=sys.stderr)
        return 2
    if args.report:
        path = Path(args.report)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
