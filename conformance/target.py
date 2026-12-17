"""Target stack configuration and preflight checks."""

from __future__ import annotations

import json
import os
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from .errors import GoldenError, TargetConfigError

SCHEMA_VERSION = 1
KNOWN_CAPABILITIES = {
    "ingest.plaintext",
    "ingest.pickle",
    "render",
    "tags",
    "config.check",
    "storage",
}
RENDER_STYLES = ("graphite", "carbonserver")


@dataclass
class Target:
    path: Path
    root: Path
    raw: Dict[str, Any]
    name: str
    description: str
    profile: str
    oracles: Dict[str, str]
    capabilities: Set[str]
    alignment_seconds: int
    lookback_seconds: int
    settle_seconds: float
    poll_timeout_seconds: float
    carbon_plaintext: Optional[Dict[str, Any]]
    carbon_pickle: Optional[Dict[str, Any]]
    render: Optional[Dict[str, Any]]
    config_check: Optional[Dict[str, Any]]
    storage: Optional[Dict[str, Any]]
    lifecycle: Optional[Dict[str, Any]]

    def require_capability(self, capability: str) -> None:
        if capability not in self.capabilities:
            raise TargetConfigError(
                f"target {self.name!r} does not declare required capability {capability!r}"
            )

    def carbon_endpoint(self, protocol: str) -> Dict[str, Any]:
        if protocol == "plaintext":
            if self.carbon_plaintext is None:
                raise TargetConfigError("target has no carbon.plaintext endpoint")
            return self.carbon_plaintext
        if protocol == "pickle":
            if self.carbon_pickle is None:
                raise TargetConfigError("target has no carbon.pickle endpoint")
            return self.carbon_pickle
        raise TargetConfigError(f"unsupported carbon protocol {protocol!r}")


def _load_json(path: Path) -> Any:
    try:
        with path.open("r", encoding="utf-8") as handle:
            return json.load(handle)
    except FileNotFoundError:
        raise TargetConfigError(f"target configuration not found: {path}") from None
    except json.JSONDecodeError as exc:
        raise TargetConfigError(f"{path}: invalid JSON: {exc}") from None


def _validate_endpoint(value: Any, where: str) -> Dict[str, Any]:
    if not isinstance(value, dict):
        raise TargetConfigError(f"{where} must be an object")
    host = value.get("host", "127.0.0.1")
    port = value.get("port")
    if not isinstance(host, str) or not host:
        raise TargetConfigError(f"{where}.host must be a non-empty string")
    if not isinstance(port, int) or isinstance(port, bool) or not (0 < port < 65536):
        raise TargetConfigError(f"{where}.port must be an integer between 1 and 65535")
    return {"host": host, "port": port}


def _validate_render(value: Any) -> Dict[str, Any]:
    if not isinstance(value, dict):
        raise TargetConfigError("render must be an object")
    url = value.get("url")
    if not isinstance(url, str) or not url.startswith(("http://", "https://")):
        raise TargetConfigError("render.url must be an http(s) URL")
    style = value.get("style", "graphite")
    if style not in RENDER_STYLES:
        raise TargetConfigError(f"render.style must be one of {RENDER_STYLES!r}")
    headers = value.get("headers", {})
    if not isinstance(headers, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in headers.items()
    ):
        raise TargetConfigError("render.headers must be an object of string headers")
    timeout = value.get("timeout_seconds", 10)
    if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or timeout <= 0:
        raise TargetConfigError("render.timeout_seconds must be a positive number")
    result = dict(value)
    result.update({"url": url, "style": style, "headers": headers, "timeout_seconds": float(timeout)})
    probe_url = value.get("probe_url")
    if probe_url is not None and (
        not isinstance(probe_url, str)
        or not probe_url.startswith(("http://", "https://"))
    ):
        raise TargetConfigError("render.probe_url must be an http(s) URL or null")
    return result


def _validate_config_check(value: Any) -> Dict[str, Any]:
    if not isinstance(value, dict):
        raise TargetConfigError("config_check must be an object")
    command = value.get("command")
    if not isinstance(command, list) or not command or not all(
        isinstance(part, str) and part for part in command
    ):
        raise TargetConfigError("config_check.command must be a non-empty list of strings")
    has_file_placeholder = any("{file}" in part for part in command)
    has_compose_file_placeholder = any("{signal}" in part for part in command) and any(
        "{filename}" in part or "{file_name}" in part for part in command
    )
    if not has_file_placeholder and not has_compose_file_placeholder:
        raise TargetConfigError(
            "config_check.command must contain {file}, or both {signal} and {filename}"
        )
    timeout = value.get("timeout_seconds", 10)
    if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or timeout <= 0:
        raise TargetConfigError("config_check.timeout_seconds must be a positive number")
    cwd = value.get("cwd")
    if cwd is not None and (not isinstance(cwd, str) or not cwd):
        raise TargetConfigError("config_check.cwd must be a non-empty string or null")
    result = dict(value)
    result.update({"command": command, "timeout_seconds": float(timeout)})
    if cwd is not None:
        result["cwd"] = cwd
    return result


def _validate_storage(value: Any) -> Dict[str, Any]:
    if not isinstance(value, dict):
        raise TargetConfigError("storage must be an object")
    storage_type = value.get("type", "clickhouse-http")
    if storage_type != "clickhouse-http":
        raise TargetConfigError("storage.type must be 'clickhouse-http'")
    url = value.get("url")
    if not isinstance(url, str) or not url.startswith(("http://", "https://")):
        raise TargetConfigError("storage.url must be an http(s) URL")
    database = value.get("database", "default")
    if not isinstance(database, str) or not database:
        raise TargetConfigError("storage.database must be a non-empty string")
    queries = value.get("queries")
    if not isinstance(queries, dict) or not queries:
        raise TargetConfigError("storage.queries must be a non-empty object")
    normalized_queries: Dict[str, Dict[str, str]] = {}
    for name, query in queries.items():
        if not isinstance(name, str) or not name or not isinstance(query, dict):
            raise TargetConfigError("storage.queries entries must be named objects")
        sql = query.get("sql")
        if not isinstance(sql, str) or not sql.strip():
            raise TargetConfigError(f"storage.queries.{name}.sql must be a non-empty string")
        timestamp_field = query.get("timestamp_field", "timestamp")
        value_field = query.get("value_field", "value")
        if not isinstance(timestamp_field, str) or not timestamp_field:
            raise TargetConfigError(
                f"storage.queries.{name}.timestamp_field must be a non-empty string"
            )
        if not isinstance(value_field, str) or not value_field:
            raise TargetConfigError(
                f"storage.queries.{name}.value_field must be a non-empty string"
            )
        normalized_queries[name] = {
            "sql": sql.strip(),
            "timestamp_field": timestamp_field,
            "value_field": value_field,
        }
    if "metric_points" not in normalized_queries:
        raise TargetConfigError("storage.queries must define a 'metric_points' query")
    user_env = value.get("user_env")
    password_env = value.get("password_env")
    for field_name, field_value in (("user_env", user_env), ("password_env", password_env)):
        if field_value is not None and (not isinstance(field_value, str) or not field_value):
            raise TargetConfigError(f"storage.{field_name} must be a non-empty string or null")
    timeout = value.get("timeout_seconds", 10)
    if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or timeout <= 0:
        raise TargetConfigError("storage.timeout_seconds must be a positive number")
    result = dict(value)
    result.update(
        {
            "type": storage_type,
            "url": url,
            "database": database,
            "queries": normalized_queries,
            "timeout_seconds": float(timeout),
        }
    )
    return result


def _validate_lifecycle(value: Any) -> Dict[str, Any]:
    if not isinstance(value, dict):
        raise TargetConfigError("lifecycle must be an object")
    lifecycle_type = value.get("type", "compose")
    if lifecycle_type != "compose":
        raise TargetConfigError("lifecycle.type must be 'compose'")
    file_value = value.get("file")
    if not isinstance(file_value, str) or not file_value:
        raise TargetConfigError("lifecycle.file must be a non-empty path")
    ready = value.get("ready", [])
    if not isinstance(ready, list):
        raise TargetConfigError("lifecycle.ready must be a list")
    for index, probe in enumerate(ready):
        if not isinstance(probe, dict):
            raise TargetConfigError(f"lifecycle.ready[{index}] must be an object")
        kind = probe.get("type")
        if kind == "tcp":
            _validate_endpoint(probe, f"lifecycle.ready[{index}]")
        elif kind == "http":
            url = probe.get("url")
            if not isinstance(url, str) or not url.startswith(("http://", "https://")):
                raise TargetConfigError(f"lifecycle.ready[{index}].url must be an http(s) URL")
        else:
            raise TargetConfigError(f"lifecycle.ready[{index}].type must be 'tcp' or 'http'")
    startup_timeout = value.get("startup_timeout_seconds", 120)
    if not isinstance(startup_timeout, (int, float)) or isinstance(startup_timeout, bool) or startup_timeout <= 0:
        raise TargetConfigError("lifecycle.startup_timeout_seconds must be a positive number")
    build_timeout = value.get("build_timeout_seconds", 900)
    if not isinstance(build_timeout, (int, float)) or isinstance(build_timeout, bool) or build_timeout <= 0:
        raise TargetConfigError("lifecycle.build_timeout_seconds must be a positive number")
    down_timeout = value.get("down_timeout_seconds", 60)
    if not isinstance(down_timeout, (int, float)) or isinstance(down_timeout, bool) or down_timeout <= 0:
        raise TargetConfigError("lifecycle.down_timeout_seconds must be a positive number")
    compose_command = value.get("compose_command")
    if compose_command is not None and (
        not isinstance(compose_command, list)
        or not compose_command
        or not all(isinstance(part, str) and part for part in compose_command)
    ):
        raise TargetConfigError("lifecycle.compose_command must be a non-empty list of strings or null")
    result = dict(value)
    result.update(
        {
            "file": file_value,
            "ready": ready,
            "startup_timeout_seconds": float(startup_timeout),
            "build_timeout_seconds": float(build_timeout),
            "down_timeout_seconds": float(down_timeout),
        }
    )
    return result


def _infer_capabilities(raw: Dict[str, Any], explicit: Any) -> Set[str]:
    if explicit is not None:
        if not isinstance(explicit, list) or not all(isinstance(item, str) for item in explicit):
            raise TargetConfigError("capabilities must be a list of strings")
        unknown = set(explicit) - KNOWN_CAPABILITIES
        if unknown:
            raise TargetConfigError(f"unknown capabilities: {', '.join(sorted(unknown))}")
        return set(explicit)
    capabilities: Set[str] = set()
    carbon = raw.get("carbon", {})
    if isinstance(carbon, dict):
        if "plaintext" in carbon:
            capabilities.add("ingest.plaintext")
        if "pickle" in carbon:
            capabilities.add("ingest.pickle")
    if "render" in raw:
        capabilities.add("render")
    if raw.get("tags") is True:
        capabilities.add("tags")
    if "config_check" in raw:
        capabilities.add("config.check")
    if "storage" in raw:
        capabilities.add("storage")
    return capabilities


def load_target(path: Path, root_override: Optional[Path] = None) -> Target:
    raw = _load_json(path)
    if not isinstance(raw, dict):
        raise TargetConfigError(f"{path}: top level must be an object")
    if raw.get("schema") != SCHEMA_VERSION:
        raise TargetConfigError(f"{path}: schema must be {SCHEMA_VERSION}")

    name = raw.get("name")
    if not isinstance(name, str) or not name:
        raise TargetConfigError(f"{path}: name must be a non-empty string")
    description = raw.get("description", "")
    if not isinstance(description, str):
        raise TargetConfigError(f"{path}: description must be a string")
    profile = raw.get("profile", "graphite-web")
    if not isinstance(profile, str) or not profile:
        raise TargetConfigError(f"{path}: profile must be a non-empty string")
    oracles = raw.get("oracles", {})
    if not isinstance(oracles, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in oracles.items()
    ):
        raise TargetConfigError(f"{path}: oracles must be an object of strings")
    capabilities = _infer_capabilities(raw, raw.get("capabilities"))

    carbon = raw.get("carbon", {})
    if not isinstance(carbon, dict):
        raise TargetConfigError(f"{path}: carbon must be an object")
    carbon_plaintext = None
    carbon_pickle = None
    if "ingest.plaintext" in capabilities:
        if "plaintext" not in carbon:
            raise TargetConfigError("ingest.plaintext capability requires carbon.plaintext")
        carbon_plaintext = _validate_endpoint(carbon["plaintext"], "carbon.plaintext")
    if "ingest.pickle" in capabilities:
        if "pickle" not in carbon:
            raise TargetConfigError("ingest.pickle capability requires carbon.pickle")
        carbon_pickle = _validate_endpoint(carbon["pickle"], "carbon.pickle")

    render = None
    if "render" in capabilities:
        if "render" not in raw:
            raise TargetConfigError("render capability requires a render section")
        render = _validate_render(raw["render"])

    config_check = None
    if "config.check" in capabilities:
        if "config_check" not in raw:
            raise TargetConfigError("config.check capability requires a config_check section")
        config_check = _validate_config_check(raw["config_check"])

    storage = None
    if "storage" in capabilities:
        if "storage" not in raw:
            raise TargetConfigError("storage capability requires a storage section")
        storage = _validate_storage(raw["storage"])

    if "tags" in capabilities and "render" not in capabilities:
        raise TargetConfigError("tags capability requires the render capability")

    lifecycle = None
    if raw.get("lifecycle") is not None:
        lifecycle = _validate_lifecycle(raw["lifecycle"])

    timebase_config = raw.get("timebase", {})
    if not isinstance(timebase_config, dict):
        raise TargetConfigError(f"{path}: timebase must be an object")
    alignment_seconds = timebase_config.get("alignment_seconds", 600)
    lookback_seconds = timebase_config.get("lookback_seconds", 7200)
    if not isinstance(alignment_seconds, int) or isinstance(alignment_seconds, bool) or alignment_seconds <= 0:
        raise TargetConfigError("timebase.alignment_seconds must be a positive integer")
    if not isinstance(lookback_seconds, int) or isinstance(lookback_seconds, bool) or lookback_seconds < 0:
        raise TargetConfigError("timebase.lookback_seconds must be a non-negative integer")

    settle_seconds = raw.get("settle_seconds", 2.0)
    poll_timeout_seconds = raw.get("poll_timeout_seconds", 6.0)
    for field_name, field_value in (("settle_seconds", settle_seconds), ("poll_timeout_seconds", poll_timeout_seconds)):
        if not isinstance(field_value, (int, float)) or isinstance(field_value, bool) or field_value < 0:
            raise TargetConfigError(f"{field_name} must be a non-negative number")

    if root_override is not None:
        root = root_override.resolve()
    else:
        root_value = raw.get("root", ".")
        root_path = Path(root_value)
        root = (root_path if root_path.is_absolute() else (Path.cwd() / root_path)).resolve()

    if lifecycle is not None:
        compose_path = Path(lifecycle["file"])
        if not compose_path.is_absolute():
            compose_path = root / compose_path
        lifecycle["compose_path"] = compose_path.resolve()
        if not lifecycle["compose_path"].is_file():
            raise TargetConfigError(f"lifecycle compose file not found: {lifecycle['compose_path']}")

    return Target(
        path=path.resolve(),
        root=root,
        raw=raw,
        name=name,
        description=description,
        profile=profile,
        oracles=oracles,
        capabilities=capabilities,
        alignment_seconds=alignment_seconds,
        lookback_seconds=lookback_seconds,
        settle_seconds=float(settle_seconds),
        poll_timeout_seconds=float(poll_timeout_seconds),
        carbon_plaintext=carbon_plaintext,
        carbon_pickle=carbon_pickle,
        render=render,
        config_check=config_check,
        storage=storage,
        lifecycle=lifecycle,
    )


def _tcp_ready(host: str, port: int, timeout: float = 1.0) -> Tuple[bool, str]:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True, ""
    except OSError as exc:
        return False, str(exc)


def _http_ready(url: str, timeout: float = 3.0) -> Tuple[bool, str]:
    request = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            response.read(64)
            return True, ""
    except urllib.error.HTTPError as exc:
        # A running Graphite render endpoint may legitimately answer 400 for a
        # probe target; any HTTP status proves the server is accepting requests.
        if exc.code < 500:
            return True, ""
        return False, f"HTTP {exc.code}"
    except (urllib.error.URLError, OSError) as exc:
        return False, str(exc)


def _render_ready(render: Dict[str, Any]) -> Tuple[bool, str]:
    probe_url = render.get("probe_url")
    if probe_url:
        return _http_ready(probe_url)
    parts = urllib.parse.urlsplit(render["url"])
    query = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
    if not any(key == "target" for key, _ in query):
        now = int(time.time())
        query.extend(
            [
                ("target", "gold.preflight.probe"),
                ("from", str(now - 60)),
                ("until", str(now)),
                ("format", "json"),
            ]
        )
    url = urllib.parse.urlunsplit(
        (parts.scheme, parts.netloc, parts.path, urllib.parse.urlencode(query), parts.fragment)
    )
    return _http_ready(url)


def _storage_ready(storage: Dict[str, Any], timeout: float = 3.0) -> Tuple[bool, str]:
    parts = urllib.parse.urlsplit(storage["url"])
    query = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
    query.append(("database", storage["database"]))
    url = urllib.parse.urlunsplit(
        (parts.scheme, parts.netloc, parts.path or "/", urllib.parse.urlencode(query), parts.fragment)
    )
    headers = {"Content-Type": "text/plain; charset=utf-8"}
    for header, env_field in (
        ("X-ClickHouse-User", "user_env"),
        ("X-ClickHouse-Key", "password_env"),
    ):
        env_name = storage.get(env_field)
        if env_name:
            env_value = os.environ.get(env_name)
            if env_value is None:
                return False, f"environment variable {env_name} is not set"
            headers[header] = env_value
    request = urllib.request.Request(
        url, data=b"SELECT 1 FORMAT JSON", headers=headers, method="POST"
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read(4096).decode("utf-8", errors="replace").strip()
            if response.status == 200:
                return True, ""
            return False, f"HTTP {response.status}: {body[:200]}"
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")[:200]
        return False, f"HTTP {exc.code}: {body}"
    except (urllib.error.URLError, OSError) as exc:
        return False, str(exc)


def preflight(target: Target) -> None:
    """Verify that all declared target endpoints are reachable."""

    failures: List[str] = []
    if target.carbon_plaintext is not None:
        ok, detail = _tcp_ready(target.carbon_plaintext["host"], target.carbon_plaintext["port"])
        if not ok:
            failures.append(
                f"carbon plaintext {target.carbon_plaintext['host']}:{target.carbon_plaintext['port']} unreachable ({detail})"
            )
    if target.carbon_pickle is not None:
        ok, detail = _tcp_ready(target.carbon_pickle["host"], target.carbon_pickle["port"])
        if not ok:
            failures.append(
                f"carbon pickle {target.carbon_pickle['host']}:{target.carbon_pickle['port']} unreachable ({detail})"
            )
    if target.render is not None:
        ok, detail = _render_ready(target.render)
        if not ok:
            failures.append(f"render endpoint {target.render['url']} unreachable ({detail})")
    if target.storage is not None:
        ok, detail = _storage_ready(target.storage)
        if not ok:
            failures.append(f"storage endpoint {target.storage['url']} unreachable ({detail})")
    if failures:
        raise GoldenError("target preflight failed:\n  - " + "\n  - ".join(failures))
