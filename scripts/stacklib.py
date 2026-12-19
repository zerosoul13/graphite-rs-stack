"""Shared helpers for the Brownfield Graphite stack scripts."""

from __future__ import annotations

import base64
import json
import os
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

ROOT = Path(__file__).resolve().parent.parent
RUN_DIR = ROOT / ".run"
FIXTURES_DIR = ROOT / "fixtures" / "golden"
SEED_WINDOW_FILE = RUN_DIR / "seed-window.json"


def load_env_file() -> None:
    path = ROOT / ".env"
    if not path.is_file():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if not key or key in os.environ:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        os.environ[key] = value


load_env_file()


def env(name: str, default: str = "") -> str:
    return os.environ.get(name, default)


def service_urls() -> dict[str, str]:
    return {
        "clickhouse": env("CLICKHOUSE_URL", "http://127.0.0.1:8123").rstrip("/"),
        "ingest": env("INGEST_URL", "http://127.0.0.1:9100").rstrip("/"),
        "carbon_relay": env("CARBON_RELAY_URL", "http://127.0.0.1:9110").rstrip("/"),
        "graphite_api": env("GRAPHITE_API_URL", "http://127.0.0.1:8080").rstrip("/"),
        "graphite_api_metrics": env(
            "GRAPHITE_API_METRICS_URL", "http://127.0.0.1:9112"
        ).rstrip("/"),
        "graphite_web": env("GRAPHITE_WEB_URL", "http://127.0.0.1:8000").rstrip("/"),
        "graphite_web_metrics": env(
            "GRAPHITE_WEB_METRICS_URL", "http://127.0.0.1:9113"
        ).rstrip("/"),
        "prometheus": env("PROMETHEUS_URL", "http://127.0.0.1:9090").rstrip("/"),
        "grafana": env("GRAFANA_URL", "http://127.0.0.1:3000").rstrip("/"),
        "alloy": env("ALLOY_URL", "http://127.0.0.1:12345").rstrip("/"),
    }


@dataclass
class HttpResponse:
    status: int
    headers: Mapping[str, str]
    body: bytes


def http_request(
    url: str,
    *,
    method: str = "GET",
    body: bytes | None = None,
    headers: Mapping[str, str] | None = None,
    timeout: float = 5.0,
) -> HttpResponse:
    request_headers = dict(headers or {})
    if body is not None and "Content-Type" not in request_headers:
        request_headers["Content-Type"] = "text/plain; charset=utf-8"
    request = urllib.request.Request(
        url, data=body, headers=request_headers, method=method.upper()
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return HttpResponse(
                response.status, dict(response.headers.items()), response.read()
            )
    except urllib.error.HTTPError as error:
        return HttpResponse(
            error.code, dict(error.headers.items()), error.read()
        )


def body_snippet(response: HttpResponse, limit: int = 300) -> str:
    text = response.body.decode("utf-8", errors="replace").strip()
    text = " ".join(text.split())
    if len(text) > limit:
        return text[:limit] + "..."
    return text


def decode_json(response: HttpResponse, context: str) -> Any:
    if response.status != 200:
        raise RuntimeError(
            f"{context}: HTTP {response.status} {body_snippet(response)}"
        )
    try:
        return json.loads(response.body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise RuntimeError(
            f"{context}: invalid JSON response ({error}): {body_snippet(response)}"
        ) from error


def basic_auth_header(username: str, password: str) -> dict[str, str]:
    token = base64.b64encode(f"{username}:{password}".encode("utf-8")).decode(
        "ascii"
    )
    return {"Authorization": f"Basic {token}"}


def grafana_auth_header() -> dict[str, str]:
    return basic_auth_header(
        env("GRAFANA_ADMIN_USER", "admin"),
        env("GRAFANA_ADMIN_PASSWORD", "admin"),
    )


def validate_identifier(value: str, name: str) -> str:
    if (
        not value
        or not (value[0].isascii() and (value[0].isalpha() or value[0] == "_"))
        or not all(ch.isascii() and (ch.isalnum() or ch == "_") for ch in value)
    ):
        raise ValueError(f"{name} must be a simple SQL identifier, got {value!r}")
    return value


def clickhouse_table() -> str:
    database = validate_identifier(
        env("CLICKHOUSE_DATABASE", "graphite"), "CLICKHOUSE_DATABASE"
    )
    table = validate_identifier(env("CLICKHOUSE_TABLE", "metrics"), "CLICKHOUSE_TABLE")
    return f"`{database}`.`{table}`"


def clickhouse_headers() -> dict[str, str]:
    return {
        "X-ClickHouse-User": env("CLICKHOUSE_USER", "brownfield"),
        "X-ClickHouse-Key": env("CLICKHOUSE_PASSWORD", "brownfield-demo"),
    }


def clickhouse_request(
    sql: str,
    *,
    timeout: float = 10.0,
    extra_params: Mapping[str, str] | None = None,
) -> HttpResponse:
    url = service_urls()["clickhouse"]
    if extra_params:
        url += "?" + urllib.parse.urlencode(dict(extra_params))
    return http_request(
        url,
        method="POST",
        body=sql.encode("utf-8"),
        headers=clickhouse_headers(),
        timeout=timeout,
    )


def clickhouse_query_text(sql: str, *, timeout: float = 10.0) -> str:
    response = clickhouse_request(sql, timeout=timeout)
    if response.status != 200:
        raise RuntimeError(
            f"ClickHouse query failed (HTTP {response.status}): {body_snippet(response)}"
        )
    return response.body.decode("utf-8", errors="replace")


def clickhouse_ping() -> bool:
    response = http_request(
        service_urls()["clickhouse"] + "/ping", timeout=3.0
    )
    return response.status == 200 and response.body.strip().startswith(b"Ok")


def sql_string_literal(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace("'", "\\'")
    return f"'{escaped}'"


def sql_metric_list(names: list[str]) -> str:
    return ", ".join(sql_string_literal(name) for name in names)


def load_fixture(filename: str) -> Any:
    return json.loads((FIXTURES_DIR / filename).read_text(encoding="utf-8"))


def load_seed_window() -> dict[str, Any] | None:
    if not SEED_WINDOW_FILE.is_file():
        return None
    return json.loads(SEED_WINDOW_FILE.read_text(encoding="utf-8"))


def save_seed_window(window: Mapping[str, Any]) -> None:
    RUN_DIR.mkdir(parents=True, exist_ok=True)
    temporary = SEED_WINDOW_FILE.with_suffix(".json.tmp")
    temporary.write_text(
        json.dumps(window, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    temporary.replace(SEED_WINDOW_FILE)
