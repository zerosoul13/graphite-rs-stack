#!/usr/bin/env python3
"""Measurement primitives for the BRO-26 Loadtest Showcase.

Kept standard-library-only so the same module runs in CI and on the host.
"""

from __future__ import annotations

import base64
import dataclasses
import http.client
import json
import os
import platform
import shlex
import socket
import statistics
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Optional, Sequence

from workload import (
    pickle_frame,
    plaintext_payload,
    summarize_latencies,
)

ROOT = Path(__file__).resolve().parents[2]
WHISPER_SCRIPT = Path(__file__).resolve().parent / "whisper_verify.py"


class ShowcaseError(RuntimeError):
    """Fatal showcase setup or measurement error."""


# ---------------------------------------------------------------------------
# Environment / endpoints
# ---------------------------------------------------------------------------


def env(name: str, default: str = "") -> str:
    return os.environ.get(name, default)


def parse_host_port(value: str, name: str) -> tuple[str, int]:
    value = value.strip()
    if value.startswith("http://") or value.startswith("https://"):
        parsed = urllib.parse.urlsplit(value)
        if not parsed.hostname or not parsed.port:
            raise ShowcaseError(f"{name} must include host and port: {value!r}")
        return parsed.hostname, parsed.port
    if value.count(":") != 1:
        raise ShowcaseError(f"{name} must be host:port, got {value!r}")
    host, port_text = value.rsplit(":", 1)
    try:
        port = int(port_text)
    except ValueError as error:
        raise ShowcaseError(f"{name} has invalid port: {value!r}") from error
    return host, port


@dataclass
class Endpoints:
    rust_plaintext: tuple[str, int]
    rust_pickle: tuple[str, int]
    rust_query_url: str
    rust_graphite_api_url: str
    rust_graphite_web_url: str
    rust_metrics_urls: dict[str, str]
    baseline_plaintext: tuple[str, int]
    baseline_pickle: tuple[str, int]
    baseline_query_url: str
    baseline_graphite_web_url: str
    baseline_metrics_urls: dict[str, str]
    baseline_whisper_dir: Optional[Path]
    baseline_python: str
    clickhouse_url: str
    clickhouse_user: str
    clickhouse_password: str
    clickhouse_database: str
    clickhouse_table: str
    prometheus_url: str
    grafana_url: str
    grafana_user: str
    grafana_password: str
    alloy_url: str
    loki_url: str

    @classmethod
    def from_env(cls) -> "Endpoints":
        host = env("SHOWCASE_HOST", "127.0.0.1")
        whisper_dir = env("SHOWCASE_BASELINE_WHISPER_DIR")
        return cls(
            rust_plaintext=parse_host_port(
                env("SHOWCASE_RUST_PLAINTEXT", f"{host}:2003"), "SHOWCASE_RUST_PLAINTEXT"
            ),
            rust_pickle=parse_host_port(
                env("SHOWCASE_RUST_PICKLE", f"{host}:2004"), "SHOWCASE_RUST_PICKLE"
            ),
            rust_query_url=env(
                "SHOWCASE_RUST_QUERY_URL", f"http://{host}:8080"
            ).rstrip("/"),
            rust_graphite_api_url=env(
                "GRAPHITE_API_URL", f"http://{host}:8080"
            ).rstrip("/"),
            rust_graphite_web_url=env(
                "SHOWCASE_RUST_GRAPHITE_WEB_URL", f"http://{host}:8000"
            ).rstrip("/"),
            rust_metrics_urls={
                "ingest": env("INGEST_URL", f"http://{host}:9100").rstrip("/"),
                "carbon-relay": env("CARBON_RELAY_URL", f"http://{host}:9110").rstrip("/"),
                "graphite-api": env(
                    "GRAPHITE_API_METRICS_URL", f"http://{host}:9112"
                ).rstrip("/"),
                "graphite-web-exporter": env(
                    "GRAPHITE_WEB_METRICS_URL", f"http://{host}:9113"
                ).rstrip("/"),
            },
            baseline_plaintext=parse_host_port(
                env("SHOWCASE_BASELINE_PLAINTEXT", f"{host}:12003"),
                "SHOWCASE_BASELINE_PLAINTEXT",
            ),
            baseline_pickle=parse_host_port(
                env("SHOWCASE_BASELINE_PICKLE", f"{host}:12004"),
                "SHOWCASE_BASELINE_PICKLE",
            ),
            baseline_query_url=env(
                "SHOWCASE_BASELINE_QUERY_URL", f"http://{host}:18000"
            ).rstrip("/"),
            baseline_graphite_web_url=env(
                "SHOWCASE_BASELINE_GRAPHITE_WEB_URL", f"http://{host}:18080"
            ).rstrip("/"),
            baseline_metrics_urls={
                "baseline-go-carbon": env(
                    "SHOWCASE_BASELINE_GO_CARBON_METRICS_URL", f"http://{host}:12100"
                ).rstrip("/"),
                "baseline-graphite-web-exporter": env(
                    "SHOWCASE_BASELINE_EXPORTER_METRICS_URL", f"http://{host}:19113"
                ).rstrip("/"),
            },
            baseline_whisper_dir=Path(whisper_dir) if whisper_dir else None,
            baseline_python=env("SHOWCASE_BASELINE_PYTHON", "python3"),
            clickhouse_url=env("CLICKHOUSE_URL", f"http://{host}:8123").rstrip("/"),
            clickhouse_user=env("CLICKHOUSE_USER", "brownfield"),
            clickhouse_password=env("CLICKHOUSE_PASSWORD", "brownfield-demo"),
            clickhouse_database=env("CLICKHOUSE_DATABASE", "graphite"),
            clickhouse_table=env("CLICKHOUSE_TABLE", "metrics"),
            prometheus_url=env("PROMETHEUS_URL", f"http://{host}:9090").rstrip("/"),
            grafana_url=env("GRAFANA_URL", f"http://{host}:3000").rstrip("/"),
            grafana_user=env("GRAFANA_ADMIN_USER", "admin"),
            grafana_password=env("GRAFANA_ADMIN_PASSWORD", "admin"),
            alloy_url=env("SHOWCASE_ALLOY_URL", f"http://{host}:12345").rstrip("/"),
            loki_url=env("SHOWCASE_LOKI_URL", f"http://{host}:3100").rstrip("/"),
        )


# ---------------------------------------------------------------------------
# Compose lifecycle helper
# ---------------------------------------------------------------------------


class ComposeManager:
    def __init__(
        self,
        *,
        lifecycle: str = "compose",
        compose_cmd: Optional[str] = None,
        compose_files: Optional[str] = None,
        root: Path = ROOT,
    ) -> None:
        self.lifecycle = lifecycle
        self.root = root
        self.cmd = shlex.split(
            compose_cmd or env("COMPOSE_CMD") or env("COMPOSE") or "podman compose"
        )
        files_text = (
            compose_files
            or env("COMPOSE_FILES")
            or "-f compose.yaml -f compose.showcase.yaml"
        )
        self.files = shlex.split(files_text)
        self.env = os.environ.copy()
        self.env.setdefault(
            "PROMETHEUS_CONFIG", "./deploy/showcase/prometheus/prometheus.yml"
        )
        self.env.setdefault(
            "GRAFANA_PROVISIONING_DIR", "./deploy/showcase/grafana/provisioning"
        )
        self.env.setdefault(
            "GRAFANA_SHOWCASE_DASHBOARDS", "./deploy/showcase/grafana/dashboards"
        )

    def _base(self) -> list[str]:
        return [*self.cmd, *self.files]

    def run(
        self,
        args: Sequence[str],
        *,
        timeout: float = 300.0,
        check: bool = True,
        capture: bool = True,
    ) -> subprocess.CompletedProcess[str]:
        command = [*self._base(), *args]
        try:
            result = subprocess.run(
                command,
                cwd=self.root,
                env=self.env,
                capture_output=capture,
                text=True,
                timeout=timeout,
            )
        except FileNotFoundError as error:
            raise ShowcaseError(
                f"Compose command not found: {' '.join(self.cmd)}"
            ) from error
        except subprocess.TimeoutExpired as error:
            raise ShowcaseError(
                f"Compose command timed out after {timeout:.0f}s: {' '.join(command)}"
            ) from error
        if check and result.returncode != 0:
            output = (result.stderr or "") + (result.stdout or "")
            raise ShowcaseError(
                f"Compose command failed ({result.returncode}): {' '.join(command)}\n"
                f"{output[-2000:]}"
            )
        return result

    def exec_in(
        self, service: str, command: Sequence[str], *, timeout: float = 120.0
    ) -> subprocess.CompletedProcess[str]:
        return self.run(["exec", "-T", service, *command], timeout=timeout)


# ---------------------------------------------------------------------------
# HTTP helpers
# ---------------------------------------------------------------------------


@dataclass
class HttpResponse:
    status: int
    headers: dict[str, str]
    body: bytes


def http_request(
    url: str,
    *,
    method: str = "GET",
    body: Optional[bytes] = None,
    headers: Optional[Mapping[str, str]] = None,
    timeout: float = 10.0,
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
                response.status,
                dict(response.headers.items()),
                response.read(),
            )
    except urllib.error.HTTPError as error:
        return HttpResponse(error.code, dict(error.headers.items()), error.read())
    except (urllib.error.URLError, OSError) as error:
        raise ShowcaseError(f"request to {url} failed: {error}") from error


def body_preview(response: HttpResponse, limit: int = 300) -> str:
    text = response.body.decode("utf-8", errors="replace").strip()
    text = " ".join(text.split())
    return text[:limit] + ("..." if len(text) > limit else "")


def require_json(response: HttpResponse, context: str) -> Any:
    if response.status != 200:
        raise ShowcaseError(
            f"{context}: HTTP {response.status} {body_preview(response)}"
        )
    try:
        return json.loads(response.body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ShowcaseError(
            f"{context}: invalid JSON ({error}): {body_preview(response)}"
        ) from error


def require_text(response: HttpResponse, context: str) -> str:
    if response.status != 200:
        raise ShowcaseError(
            f"{context}: HTTP {response.status} {body_preview(response)}"
        )
    return response.body.decode("utf-8", errors="replace")


def authorization_header(username: str, password: str) -> dict[str, str]:
    token = base64.b64encode(f"{username}:{password}".encode("utf-8")).decode("ascii")
    return {"Authorization": f"Basic {token}"}


class KeepAliveClient:
    """Minimal HTTP/1.1 keep-alive client for load generation."""

    def __init__(self, base_url: str, timeout: float = 10.0) -> None:
        parsed = urllib.parse.urlsplit(base_url)
        self.scheme = parsed.scheme or "http"
        self.host = parsed.hostname or "127.0.0.1"
        self.port = parsed.port or (443 if self.scheme == "https" else 80)
        self.base_path = parsed.path.rstrip("/")
        self.timeout = timeout
        self.connection: Optional[http.client.HTTPConnection] = None

    def _connect(self) -> http.client.HTTPConnection:
        if self.connection is None:
            if self.scheme == "https":
                self.connection = http.client.HTTPSConnection(
                    self.host, self.port, timeout=self.timeout
                )
            else:
                self.connection = http.client.HTTPConnection(
                    self.host, self.port, timeout=self.timeout
                )
        return self.connection

    def close(self) -> None:
        if self.connection is not None:
            try:
                self.connection.close()
            except OSError:
                pass
            self.connection = None

    def get(self, path: str, timeout: Optional[float] = None) -> tuple[int, bytes]:
        if timeout is not None:
            self.timeout = timeout
        full_path = f"{self.base_path}{path}"
        last_error: Optional[Exception] = None
        for _attempt in range(2):
            try:
                connection = self._connect()
                connection.request("GET", full_path, headers={"Connection": "keep-alive"})
                response = connection.getresponse()
                body = response.read()
                status = response.status
                if response.will_close:
                    self.close()
                return status, body
            except (http.client.HTTPException, OSError) as error:
                last_error = error
                self.close()
        raise ShowcaseError(f"GET {full_path} failed: {last_error}")


def render_path(target: str, from_ts: int, until_ts: int) -> str:
    query = urllib.parse.urlencode(
        {
            "target": target,
            "from": from_ts,
            "until": until_ts,
            "format": "json",
        }
    )
    return f"/render?{query}"


def fetch_render(
    base_url: str, target: str, from_ts: int, until_ts: int, timeout: float = 30.0
) -> Any:
    url = base_url.rstrip("/") + render_path(target, from_ts, until_ts)
    return require_json(http_request(url, timeout=timeout), f"render {target}")


# ---------------------------------------------------------------------------
# ClickHouse and Whisper storage verification
# ---------------------------------------------------------------------------


def validate_identifier(value: str, name: str) -> str:
    if (
        not value
        or not (value[0].isascii() and (value[0].isalpha() or value[0] == "_"))
        or not all(ch.isascii() and (ch.isalnum() or ch == "_") for ch in value)
    ):
        raise ShowcaseError(f"{name} must be a simple SQL identifier, got {value!r}")
    return value


def sql_literal(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace("'", "\\'")
    return f"'{escaped}'"


class StorageClient:
    def __init__(
        self,
        endpoints: Endpoints,
        compose: Optional[ComposeManager] = None,
    ) -> None:
        self.endpoints = endpoints
        self.compose = compose

    @property
    def table(self) -> str:
        database = validate_identifier(
            self.endpoints.clickhouse_database, "CLICKHOUSE_DATABASE"
        )
        table = validate_identifier(self.endpoints.clickhouse_table, "CLICKHOUSE_TABLE")
        return f"`{database}`.`{table}`"

    def clickhouse_query(self, sql: str, timeout: float = 20.0) -> str:
        headers = {
            "X-ClickHouse-User": self.endpoints.clickhouse_user,
            "X-ClickHouse-Key": self.endpoints.clickhouse_password,
        }
        response = http_request(
            self.endpoints.clickhouse_url,
            method="POST",
            body=sql.encode("utf-8"),
            headers=headers,
            timeout=timeout,
        )
        return require_text(response, "ClickHouse query")

    def clickhouse_count(self, prefix: str, start: int, end: int) -> int:
        sql = (
            f"SELECT count() FROM {self.table} FINAL "
            f"WHERE metric LIKE {sql_literal(prefix + '%')} "
            f"AND timestamp >= toDateTime({int(start)}, 'UTC') "
            f"AND timestamp < toDateTime({int(end)}, 'UTC')"
        )
        text = self.clickhouse_query(sql).strip()
        try:
            return int(text.splitlines()[-1])
        except (ValueError, IndexError) as error:
            raise ShowcaseError(
                f"unexpected ClickHouse count response: {text!r}"
            ) from error

    def whisper_count(self, prefix: str, start: int, end: int) -> dict[str, Any]:
        args = [
            "python",
            "/opt/showcase/whisper_verify.py",
            "--root",
            "/var/lib/graphite/whisper",
            "--prefix",
            prefix,
            "--start",
            str(int(start)),
            "--end",
            str(int(end)),
        ]
        if self.compose is not None and self.compose.lifecycle == "compose":
            result = self.compose.exec_in("baseline-graphite-web", args)
            stdout = result.stdout
            stderr = result.stderr
        else:
            whisper_dir = self.endpoints.baseline_whisper_dir
            if whisper_dir is None:
                raise ShowcaseError(
                    "baseline Whisper verification needs SHOWCASE_BASELINE_WHISPER_DIR "
                    "in --no-lifecycle mode (or use Compose lifecycle)"
                )
            command = [
                self.endpoints.baseline_python,
                str(WHISPER_SCRIPT),
                "--root",
                str(whisper_dir),
                "--prefix",
                prefix,
                "--start",
                str(int(start)),
                "--end",
                str(int(end)),
            ]
            try:
                result = subprocess.run(
                    command, capture_output=True, text=True, timeout=60
                )
            except (OSError, subprocess.SubprocessError) as error:
                raise ShowcaseError(
                    f"whisper_verify failed to run ({' '.join(command)}): {error}"
                ) from error
            stdout = result.stdout
            stderr = result.stderr
        payload = None
        for line in reversed(stdout.splitlines()):
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                payload = json.loads(line)
            except json.JSONDecodeError:
                continue
            break
        if payload is None:
            raise ShowcaseError(
                f"whisper_verify returned no JSON (rc={result.returncode}): "
                f"{stderr[-500:] or stdout[-500:]}"
            )
        if not payload.get("ok"):
            raise ShowcaseError(f"whisper verification failed: {payload}")
        return payload

    def count(self, stack: str, prefix: str, start: int, end: int) -> int:
        if stack == "rust":
            return self.clickhouse_count(prefix, start, end)
        if stack == "baseline":
            return int(self.whisper_count(prefix, start, end)["points"])
        raise ShowcaseError(f"unknown stack: {stack}")

    def reset(self, stack: str, prefix: str) -> dict[str, Any]:
        """Remove a metric prefix so repeated runs stay deterministic.

        Mirrors scripts/seed.py's reset of golden.* in ClickHouse (needed
        because movingAverage prefetches points before the requested window).
        """
        if stack == "rust":
            sql = (
                f"ALTER TABLE {self.table} DELETE "
                f"WHERE metric LIKE {sql_literal(prefix + '%')} "
                f"SETTINGS mutations_sync = 2"
            )
            self.clickhouse_query(sql, timeout=60.0)
            return {"ok": True, "stack": stack, "prefix": prefix}
        if stack == "baseline":
            args = [
                "python",
                "/opt/showcase/whisper_verify.py",
                "--clean",
                "--root",
                "/var/lib/graphite/whisper",
                "--prefix",
                prefix,
            ]
            if self.compose is not None and self.compose.lifecycle == "compose":
                result = self.compose.exec_in("baseline-graphite-web", args)
                stdout = result.stdout
            else:
                whisper_dir = self.endpoints.baseline_whisper_dir
                if whisper_dir is None:
                    raise ShowcaseError(
                        "baseline Whisper reset needs SHOWCASE_BASELINE_WHISPER_DIR "
                        "in --no-lifecycle mode"
                    )
                command = [
                    self.endpoints.baseline_python,
                    str(WHISPER_SCRIPT),
                    "--clean",
                    "--root",
                    str(whisper_dir),
                    "--prefix",
                    prefix,
                ]
                try:
                    result = subprocess.run(
                        command, capture_output=True, text=True, timeout=60
                    )
                except (OSError, subprocess.SubprocessError) as error:
                    raise ShowcaseError(
                        f"whisper_verify --clean failed to run: {error}"
                    ) from error
                stdout = result.stdout
            payload = None
            for line in reversed(stdout.splitlines()):
                line = line.strip()
                if line.startswith("{"):
                    try:
                        payload = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    break
            if payload is None or not payload.get("ok"):
                raise ShowcaseError(f"baseline prefix reset failed: {payload or stdout[-400:]}")
            return payload
        raise ShowcaseError(f"unknown stack: {stack}")


# ---------------------------------------------------------------------------
# Dataset seeding and golden render comparison
# ---------------------------------------------------------------------------


def send_rows_to_stack(
    endpoints: Endpoints,
    stack: str,
    rows: Sequence[tuple[str, float, int, str]],
    *,
    timeout: float = 30.0,
    connect_timeout: float = 30.0,
) -> dict[str, Any]:
    if stack == "rust":
        plaintext_ep = endpoints.rust_plaintext
        pickle_ep = endpoints.rust_pickle
    elif stack == "baseline":
        plaintext_ep = endpoints.baseline_plaintext
        pickle_ep = endpoints.baseline_pickle
    else:
        raise ShowcaseError(f"unknown stack: {stack}")

    plain_rows = [(m, v, ts) for m, v, ts, protocol in rows if protocol == "plaintext"]
    pickle_rows = [(m, v, ts) for m, v, ts, protocol in rows if protocol == "pickle"]

    deadline = time.monotonic() + connect_timeout

    def connect(hostport: tuple[str, int]) -> socket.socket:
        last_error: Optional[Exception] = None
        while True:
            try:
                return socket.create_connection(hostport, timeout=5.0)
            except OSError as error:
                last_error = error
                if time.monotonic() >= deadline:
                    raise ShowcaseError(
                        f"could not connect to {hostport}: {last_error}"
                    ) from error
                time.sleep(0.25)

    started = time.monotonic()
    if plain_rows:
        payload = plaintext_payload(plain_rows)
        with connect(plaintext_ep) as connection:
            connection.settimeout(timeout)
            # Chunk writes so large datasets fit through socket buffers cleanly.
            chunk_size = 256 * 1024
            for offset in range(0, len(payload), chunk_size):
                connection.sendall(payload[offset : offset + chunk_size])
    if pickle_rows:
        with connect(pickle_ep) as connection:
            connection.settimeout(timeout)
            # Group by metric for compact Carbon pickle frames.
            batched: dict[str, list[tuple[str, float, int]]] = {}
            for row in pickle_rows:
                batched.setdefault(row[0], []).append(row)
            for metric in sorted(batched):
                items = batched[metric]
                for offset in range(0, len(items), 100):
                    connection.sendall(pickle_frame(items[offset : offset + 100]))
    return {
        "plaintext_points": len(plain_rows),
        "pickle_points": len(pickle_rows),
        "send_seconds": round(time.monotonic() - started, 4),
    }


def wait_for_storage(
    storage: StorageClient,
    stack: str,
    prefix: str,
    start: int,
    end: int,
    expected: int,
    *,
    timeout: float = 120.0,
    poll_interval: float = 1.0,
) -> dict[str, Any]:
    started = time.monotonic()
    last_count = -1
    last_error = ""
    while True:
        try:
            count = storage.count(stack, prefix, start, end)
            last_count = count
            if count >= expected:
                return {
                    "ok": True,
                    "expected": expected,
                    "observed": count,
                    "seconds": round(time.monotonic() - started, 3),
                }
            last_error = f"stored {count}/{expected}"
        except Exception as error:  # noqa: BLE001 - retry while ingest drains
            last_error = str(error)
        if time.monotonic() - started >= timeout:
            return {
                "ok": False,
                "expected": expected,
                "observed": last_count,
                "seconds": round(time.monotonic() - started, 3),
                "error": last_error,
            }
        time.sleep(poll_interval)


# ---------------------------------------------------------------------------
# Prometheus and Grafana helpers
# ---------------------------------------------------------------------------


def prometheus_query(
    base_url: str, expression: str, *, timeout: float = 10.0
) -> list[dict[str, Any]]:
    query = urllib.parse.urlencode({"query": expression})
    payload = require_json(
        http_request(f"{base_url.rstrip('/')}/api/v1/query?{query}", timeout=timeout),
        f"Prometheus query {expression!r}",
    )
    if not isinstance(payload, dict) or payload.get("status") != "success":
        raise ShowcaseError(
            f"Prometheus query {expression!r} failed: {payload!r}"
        )
    result = payload.get("data", {}).get("result", [])
    return result if isinstance(result, list) else []


def prometheus_scalar(base_url: str, expression: str) -> Optional[float]:
    total = 0.0
    found = False
    for item in prometheus_query(base_url, expression):
        value = item.get("value") if isinstance(item, dict) else None
        if not isinstance(value, list) or len(value) != 2:
            continue
        try:
            number = float(value[1])
        except (TypeError, ValueError):
            continue
        if number != number or number in (float("inf"), float("-inf")):
            continue
        total += number
        found = True
    return total if found else None


def prometheus_range(
    base_url: str,
    expression: str,
    start: float,
    end: float,
    *,
    step: float = 1.0,
    timeout: float = 15.0,
) -> dict[str, Any]:
    """Fetch a range query and return raw series as JSON-serializable data."""
    params = urllib.parse.urlencode(
        {
            "query": expression,
            "start": f"{start:.3f}",
            "end": f"{end:.3f}",
            "step": f"{step:g}",
        }
    )
    try:
        payload = require_json(
            http_request(
                f"{base_url.rstrip('/')}/api/v1/query_range?{params}",
                timeout=timeout,
            ),
            f"Prometheus range {expression!r}",
        )
    except ShowcaseError as error:
        return {"expression": expression, "error": str(error), "series": []}
    if not isinstance(payload, dict) or payload.get("status") != "success":
        return {
            "expression": expression,
            "error": f"status {payload.get('status') if isinstance(payload, dict) else payload!r}",
            "series": [],
        }
    raw_series = payload.get("data", {}).get("result", [])
    series: list[dict[str, Any]] = []
    for item in raw_series:
        if not isinstance(item, dict):
            continue
        values: list[list[float]] = []
        for pair in item.get("values", []):
            if not isinstance(pair, list) or len(pair) != 2:
                continue
            try:
                values.append([float(pair[0]), float(pair[1])])
            except (TypeError, ValueError):
                continue
        series.append({"metric": item.get("metric", {}), "values": values})
    return {"expression": expression, "series": series}


def series_delta(series_list: Sequence[dict[str, Any]]) -> Optional[float]:
    total = 0.0
    found = False
    for series in series_list:
        values = series.get("values", [])
        if len(values) < 2:
            continue
        total += float(values[-1][1]) - float(values[0][1])
        found = True
    return total if found else None


def series_peak(series_list: Sequence[dict[str, Any]]) -> Optional[float]:
    peak: Optional[float] = None
    for series in series_list:
        for _timestamp, value in series.get("values", []):
            if peak is None or value > peak:
                peak = float(value)
    return peak


def grafana_datasources(base_url: str, user: str, password: str) -> list[dict[str, Any]]:
    payload = require_json(
        http_request(
            f"{base_url.rstrip('/')}/api/datasources",
            headers=authorization_header(user, password),
            timeout=10.0,
        ),
        "Grafana datasources",
    )
    return payload if isinstance(payload, list) else []


# ---------------------------------------------------------------------------
# Ingest load generator
# ---------------------------------------------------------------------------


@dataclass
class IngestOptions:
    rate: int = 2000
    warmup_seconds: float = 5.0
    duration_seconds: float = 15.0
    cardinality: int = 60
    pickle_ratio: float = 0.2
    senders: int = 4
    drain_timeout_seconds: float = 180.0


def _send_chunk(
    connection: Optional[socket.socket],
    hostport: tuple[str, int],
    payload: bytes,
    timeout: float,
) -> Optional[socket.socket]:
    last_error: Optional[Exception] = None
    for _attempt in range(3):
        try:
            if connection is None:
                connection = socket.create_connection(hostport, timeout=min(5.0, timeout))
                connection.settimeout(timeout)
            connection.sendall(payload)
            return connection
        except OSError as error:
            last_error = error
            if connection is not None:
                try:
                    connection.close()
                except OSError:
                    pass
            connection = None
    raise ShowcaseError(f"send to {hostport} failed after retries: {last_error}")


def run_ingest_workload(
    endpoints: Endpoints,
    stack: str,
    rows: Sequence[tuple[str, float, int, str]],
    warmup_lines: int,
    options: IngestOptions,
    *,
    storage: StorageClient,
    storage_prefix: str,
    storage_start: int,
    storage_end: int,
    prometheus_url: str,
) -> dict[str, Any]:
    if stack == "rust":
        plaintext_ep = endpoints.rust_plaintext
        pickle_ep = endpoints.rust_pickle
    else:
        plaintext_ep = endpoints.baseline_plaintext
        pickle_ep = endpoints.baseline_pickle

    senders = max(1, options.senders)
    shards: list[list[tuple[int, tuple[str, float, int, str]]]] = [
        [] for _ in range(senders)
    ]
    for global_index, row in enumerate(rows):
        shards[global_index % senders].append((global_index, row))

    rate = float(options.rate)
    warmup_seconds = float(options.warmup_seconds)
    duration_seconds = float(options.duration_seconds)
    start_at = time.monotonic() + 0.5
    measure_expected_start = start_at + warmup_lines / rate

    lock = threading.Lock()
    state: dict[str, Any] = {
        "sent_plaintext": 0,
        "sent_pickle": 0,
        "sent_warmup": 0,
        "sent_measure": 0,
        "send_errors": 0,
        "error_samples": [],
        "single_errors": [],
        "measure_first_started": None,
        "measure_last_finished": None,
        "thread_end": [],
    }

    def sender_worker(shard: list[tuple[int, tuple[str, float, int, str]]]) -> None:
        plaintext_conn: Optional[socket.socket] = None
        pickle_conn: Optional[socket.socket] = None
        index = 0
        try:
            while index < len(shard):
                global_index, row = shard[index]
                protocol = row[3]
                phase_is_measure = global_index >= warmup_lines
                batch_limit = 50 if protocol == "pickle" else 25
                chunk: list[tuple[int, tuple[str, float, int, str]]] = []
                while index < len(shard) and len(chunk) < batch_limit:
                    next_global, next_row = shard[index]
                    if next_row[3] != protocol:
                        break
                    if (next_global >= warmup_lines) != phase_is_measure:
                        break
                    chunk.append((next_global, next_row))
                    index += 1
                if not chunk:
                    break
                last_global = chunk[-1][0]
                scheduled = start_at + last_global / rate
                delay = scheduled - time.monotonic()
                if delay > 0:
                    time.sleep(delay)
                if phase_is_measure:
                    first_scheduled = start_at + chunk[0][0] / rate
                    with lock:
                        if (
                            state["measure_first_started"] is None
                            or first_scheduled < state["measure_first_started"]
                        ):
                            state["measure_first_started"] = first_scheduled
                try:
                    if protocol == "plaintext":
                        payload = plaintext_payload(
                            (metric, value, ts)
                            for _idx, (metric, value, ts, _p) in chunk
                        )
                        plaintext_conn = _send_chunk(
                            plaintext_conn, plaintext_ep, payload, 10.0
                        )
                    else:
                        items = [
                            (metric, value, ts)
                            for _idx, (metric, value, ts, _p) in chunk
                        ]
                        payload = pickle_frame(items)
                        pickle_conn = _send_chunk(
                            pickle_conn, pickle_ep, payload, 10.0
                        )
                except ShowcaseError as error:
                    with lock:
                        state["send_errors"] += len(chunk)
                        if len(state["error_samples"]) < 10:
                            state["error_samples"].append(str(error))
                    continue
                now = time.monotonic()
                with lock:
                    count = len(chunk)
                    if protocol == "plaintext":
                        state["sent_plaintext"] += count
                    else:
                        state["sent_pickle"] += count
                    if phase_is_measure:
                        state["sent_measure"] += count
                        if (
                            state["measure_last_finished"] is None
                            or now > state["measure_last_finished"]
                        ):
                            state["measure_last_finished"] = now
                    else:
                        state["sent_warmup"] += count
        finally:
            for connection in (plaintext_conn, pickle_conn):
                if connection is not None:
                    try:
                        connection.close()
                    except OSError:
                        pass
            with lock:
                state["thread_end"].append(time.monotonic())

    started_wall = time.time()
    threads = [
        threading.Thread(target=sender_worker, args=(shard,), daemon=True)
        for shard in shards
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    send_end = time.monotonic()
    send_elapsed = max(0.0, send_end - start_at)

    # Drain: wait until both the send path and storage reflect every unique row.
    drain = wait_for_storage(
        storage,
        stack,
        storage_prefix,
        storage_start,
        storage_end,
        len(rows),
        timeout=options.drain_timeout_seconds,
        poll_interval=0.5,
    )
    run_end_wall = time.time()
    measure_span = None
    if (
        state["measure_first_started"] is not None
        and state["measure_last_finished"] is not None
    ):
        measure_span = max(
            0.0, state["measure_last_finished"] - state["measure_first_started"]
        )
    expected_measure_lines = len(rows) - warmup_lines
    end_to_end_rate = None
    if drain["ok"] and expected_measure_lines > 0:
        drain_absolute = send_end + drain["seconds"]
        window = max(1e-9, drain_absolute - measure_expected_start)
        end_to_end_rate = round(expected_measure_lines / window, 2)

    return {
        "stack": stack,
        "started_at_epoch": round(started_wall, 3),
        "ended_at_epoch": round(run_end_wall, 3),
        "run_started_monotonic_offset": 0.0,
        "metrics_window": {"start_epoch": round(started_wall, 3), "end_epoch": round(run_end_wall, 3)},
        "config": {
            "rate_lines_per_second": options.rate,
            "warmup_seconds": options.warmup_seconds,
            "duration_seconds": options.duration_seconds,
            "cardinality_series": options.cardinality,
            "pickle_ratio": options.pickle_ratio,
            "senders": options.senders,
            "total_unique_points": len(rows),
            "warmup_points": warmup_lines,
            "measure_points": expected_measure_lines,
        },
        "send": {
            "sent_total": state["sent_plaintext"] + state["sent_pickle"],
            "sent_plaintext": state["sent_plaintext"],
            "sent_pickle": state["sent_pickle"],
            "sent_warmup": state["sent_warmup"],
            "sent_measure": state["sent_measure"],
            "send_errors": state["send_errors"],
            "error_samples": state["error_samples"],
            "send_elapsed_seconds": round(send_elapsed, 4),
            "measure_send_span_seconds": round(measure_span, 4)
            if measure_span is not None
            else None,
            "achieved_offered_rate": round(
                (state["sent_warmup"] + state["sent_measure"]) / max(send_elapsed, 1e-9),
                2,
            ),
            "measure_send_rate": round(
                state["sent_measure"] / max(measure_span or 1e-9, 1e-9), 2
            )
            if measure_span
            else None,
        },
        "storage": {
            "prefix": storage_prefix,
            "window_start": storage_start,
            "window_end": storage_end,
            "expected_points": len(rows),
            "verification": drain,
            "end_to_end_measure_rate": end_to_end_rate,
        },
        "prometheus_samples_hint": {
            "start_epoch": round(started_wall, 3),
            "end_epoch": round(run_end_wall, 3),
            "steady_window": {
                "start_epoch": round(started_wall + warmup_seconds, 3),
                "end_epoch": round(started_wall + warmup_seconds + duration_seconds, 3),
            },
        },
    }


# ---------------------------------------------------------------------------
# Query/render load generator
# ---------------------------------------------------------------------------


@dataclass
class QueryOptions:
    rate: float = 20.0
    warmup_seconds: float = 3.0
    duration_seconds: float = 10.0
    concurrency: int = 4
    timeout_seconds: float = 30.0


def run_query_workload(
    base_url: str,
    stack: str,
    queries: Sequence[dict[str, str]],
    window: dict[str, int],
    options: QueryOptions,
) -> dict[str, Any]:
    if options.rate <= 0:
        raise ShowcaseError("query rate must be positive")
    rate = float(options.rate)
    warmup_requests = int(round(rate * options.warmup_seconds))
    measure_requests = int(round(rate * options.duration_seconds))
    total_requests = warmup_requests + measure_requests
    if total_requests == 0:
        raise ShowcaseError("query workload contains zero requests")

    start_at = time.monotonic() + 0.25
    lock = threading.Lock()
    next_index = [0]
    records: list[dict[str, Any]] = []

    def worker() -> None:
        client = KeepAliveClient(base_url, timeout=options.timeout_seconds)
        try:
            while True:
                with lock:
                    index = next_index[0]
                    if index >= total_requests:
                        break
                    next_index[0] += 1
                scheduled = start_at + index / rate
                delay = scheduled - time.monotonic()
                if delay > 0:
                    time.sleep(delay)
                query = queries[index % len(queries)]
                phase = "measure" if index >= warmup_requests else "warmup"
                path = render_path(query["target"], window["from"], window["until"])
                started_mono = time.monotonic()
                status = 0
                error = ""
                body_bytes = 0
                ok = False
                try:
                    status, body = client.get(path, timeout=options.timeout_seconds)
                    body_bytes = len(body)
                    if status == 200:
                        parsed = json.loads(body.decode("utf-8"))
                        ok = isinstance(parsed, list) and len(parsed) > 0
                        if not ok:
                            error = "empty or non-list render response"
                    else:
                        error = f"HTTP {status}"
                except Exception as exc:  # noqa: BLE001 - record per-request failure
                    error = str(exc)
                    status = status or 0
                    client.close()
                finished_mono = time.monotonic()
                latency_ms = (finished_mono - started_mono) * 1000.0
                with lock:
                    records.append(
                        {
                            "index": index,
                            "query": query["name"],
                            "target": query["target"],
                            "phase": phase,
                            "started_offset_s": round(started_mono - start_at, 6),
                            "finished_offset_s": round(finished_mono - start_at, 6),
                            "latency_ms": round(latency_ms, 4),
                            "status": status,
                            "ok": ok,
                            "error": error,
                            "response_bytes": body_bytes,
                        }
                    )
        finally:
            client.close()

    wall_started = time.time()
    threads = [
        threading.Thread(target=worker, daemon=True)
        for _ in range(max(1, options.concurrency))
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    wall_ended = time.time()

    measure_records = [record for record in records if record["phase"] == "measure"]
    warmup_records = [record for record in records if record["phase"] == "warmup"]
    ok_measure = [record for record in measure_records if record["ok"]]
    errors = [record for record in measure_records if not record["ok"]]
    latency_summary = summarize_latencies(
        [record["latency_ms"] for record in ok_measure]
    )
    per_query: dict[str, Any] = {}
    for query in queries:
        name = query["name"]
        query_records = [record for record in ok_measure if record["query"] == name]
        per_query[name] = {
            "target": query["target"],
            "count": len(query_records),
            "latency_ms": summarize_latencies(
                [record["latency_ms"] for record in query_records]
            ),
            "errors": len(
                [record for record in errors if record["query"] == name]
            ),
        }

    measure_started = [
        record["started_offset_s"] for record in measure_records
    ]
    measure_finished = [
        record["finished_offset_s"] for record in measure_records
    ]
    span = None
    if measure_started and measure_finished:
        span = max(measure_finished) - min(measure_started)
    elapsed_wall = max(1e-9, wall_ended - wall_started)
    return {
        "stack": stack,
        "started_at_epoch": round(wall_started, 3),
        "ended_at_epoch": round(wall_ended, 3),
        "metrics_window": {
            "start_epoch": round(wall_started, 3),
            "end_epoch": round(wall_ended, 3),
            "steady_window": {
                "start_epoch": round(wall_started + options.warmup_seconds, 3),
                "end_epoch": round(
                    wall_started + options.warmup_seconds + options.duration_seconds, 3
                ),
            },
        },
        "config": {
            "query_rate_per_second": options.rate,
            "warmup_seconds": options.warmup_seconds,
            "duration_seconds": options.duration_seconds,
            "concurrency": options.concurrency,
            "query_mix": [dict(query) for query in queries],
            "window": window,
        },
        "requests": {
            "requested_total": total_requests,
            "requested_warmup": warmup_requests,
            "requested_measure": measure_requests,
            "completed_total": len(records),
            "completed_warmup": len(warmup_records),
            "completed_measure": len(measure_records),
            "ok_measure": len(ok_measure),
            "errors_measure": len(errors),
            "error_rate": round(len(errors) / len(measure_records), 6)
            if measure_records
            else None,
            "error_samples": errors[:10],
            "wall_seconds": round(elapsed_wall, 4),
            "measure_span_seconds": round(span, 4) if span is not None else None,
            "achieved_measure_rate": round(len(ok_measure) / span, 2)
            if span
            else None,
        },
        "latency_ms": latency_summary,
        "per_query": per_query,
        "raw_requests": records,
    }


# ---------------------------------------------------------------------------
# Resource/metric summaries
# ---------------------------------------------------------------------------


def prometheus_range_queries(
    prometheus_url: str,
    start: float,
    end: float,
    queries: Mapping[str, str],
    *,
    step: float = 1.0,
) -> dict[str, Any]:
    output: dict[str, Any] = {}
    for name, expression in queries.items():
        output[name] = prometheus_range(
            prometheus_url, expression, start, end, step=step
        )
    return output


def collect_environment() -> dict[str, Any]:
    def read_text(path: str) -> Optional[str]:
        try:
            return Path(path).read_text(encoding="utf-8").strip()
        except OSError:
            return None

    return {
        "hostname": socket.gethostname(),
        "platform": platform.platform(),
        "kernel": platform.release(),
        "machine": platform.machine(),
        "cpu_count": os.cpu_count(),
        "cpu_model": next(
            (
                line.split(":", 1)[1].strip()
                for line in (read_text("/proc/cpuinfo") or "").splitlines()
                if line.lower().startswith("model name")
            ),
            None,
        ),
        "memory_total_bytes": next(
            (
                int(line.split()[1]) * 1024
                for line in (read_text("/proc/meminfo") or "").splitlines()
                if line.startswith("MemTotal:")
            ),
            None,
        ),
        "python": platform.python_version(),
        "docker_runtime_available": bool(
            os.path.exists("/var/run/docker.sock")
            or os.path.exists("/run/podman/podman.sock")
        ),
    }


def machine_facts() -> dict[str, Any]:
    """Small compatibility wrapper used by reports/tests."""
    return collect_environment()
