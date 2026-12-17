"""ClickHouse HTTP storage assertion adapter."""

from __future__ import annotations

import json
import math
import os
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from typing import Any, Dict, List

from ..errors import ObservationError
from ..models import Timebase
from ..target import Target

MAX_ERROR_BODY = 2000


def _with_json_format(sql: str) -> str:
    statement = sql.strip()
    if statement.endswith(";"):
        statement = statement[:-1].rstrip()
    if statement.upper().endswith("FORMAT JSON"):
        return statement
    return statement + "\nFORMAT JSON"


def _parse_numeric(value: Any, field_name: str) -> Any:
    if value is None:
        return None
    if isinstance(value, bool):
        raise ObservationError(f"storage field {field_name!r} contained a boolean")
    if isinstance(value, (int, float)):
        number = float(value)
        if not math.isfinite(number):
            return None
        return value
    if isinstance(value, str):
        try:
            number = float(value)
        except ValueError as exc:
            raise ObservationError(
                f"storage field {field_name!r} was not numeric: {value!r}"
            ) from exc
        if not math.isfinite(number):
            return None
        if number.is_integer():
            return int(number)
        return number
    raise ObservationError(f"storage field {field_name!r} had an unsupported value: {value!r}")


def _parse_timestamp(value: Any, field_name: str) -> int:
    if isinstance(value, str):
        text_value = value.strip()
        try:
            return int(text_value)
        except ValueError:
            try:
                return int(float(text_value))
            except ValueError:
                pass
        normalized = text_value[:-1] + "+00:00" if text_value.endswith("Z") else text_value
        try:
            parsed = datetime.fromisoformat(normalized)
        except ValueError as exc:
            raise ObservationError(
                f"storage field {field_name!r} contained an invalid timestamp: {value!r}"
            ) from exc
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return int(parsed.timestamp())
    parsed = _parse_numeric(value, field_name)
    if parsed is None:
        raise ObservationError(f"storage field {field_name!r} was null")
    return int(parsed)


def _build_url(storage: Dict[str, Any], step: Dict[str, Any], timebase: Timebase) -> str:
    parts = urllib.parse.urlsplit(storage["url"])
    params = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
    params.extend(
        [
            ("database", storage["database"]),
            ("param_metric", step["metric"]),
            ("param_from", str(timebase.base + int(step["from"]))),
            ("param_until", str(timebase.base + int(step["until"]))),
            ("output_format_json_quote_64bit_integers", "0"),
        ]
    )
    return urllib.parse.urlunsplit(
        (parts.scheme, parts.netloc, parts.path, urllib.parse.urlencode(params), parts.fragment)
    )


def _auth_headers(storage: Dict[str, Any]) -> Dict[str, str]:
    headers: Dict[str, str] = {"Content-Type": "text/plain; charset=utf-8"}
    user_env = storage.get("user_env")
    password_env = storage.get("password_env")
    if user_env:
        user = os.environ.get(user_env)
        if user is None:
            raise ObservationError(f"storage user environment variable {user_env} is not set")
        headers["X-ClickHouse-User"] = user
    if password_env:
        password = os.environ.get(password_env)
        if password is None:
            raise ObservationError(
                f"storage password environment variable {password_env} is not set"
            )
        headers["X-ClickHouse-Key"] = password
    return headers


def query_storage(target: Target, step: Dict[str, Any], timebase: Timebase) -> Dict[str, Any]:
    if target.storage is None:
        raise ObservationError("target has no storage configuration")
    storage = target.storage
    query_name = step.get("query", "metric_points")
    query_config = storage["queries"].get(query_name)
    if query_config is None:
        raise ObservationError(f"target storage does not define query {query_name!r}")
    url = _build_url(storage, step, timebase)
    headers = _auth_headers(storage)
    body = _with_json_format(query_config["sql"]).encode("utf-8")
    request = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=float(storage["timeout_seconds"])) as response:
            response_body = response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        error_body = exc.read().decode("utf-8", errors="replace")[:MAX_ERROR_BODY]
        raise ObservationError(
            f"ClickHouse query failed with HTTP {exc.code}: {error_body}"
        ) from exc
    except (urllib.error.URLError, OSError) as exc:
        raise ObservationError(f"ClickHouse query failed: {exc}") from exc

    try:
        data = json.loads(response_body)
    except json.JSONDecodeError as exc:
        raise ObservationError(f"ClickHouse response was not valid JSON: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("data"), list):
        raise ObservationError("ClickHouse JSON response did not contain a data list")

    timestamp_field = query_config["timestamp_field"]
    value_field = query_config["value_field"]
    rows: List[List[Any]] = []
    for index, row in enumerate(data["data"]):
        if not isinstance(row, dict):
            raise ObservationError(f"ClickHouse row {index} is not an object")
        if timestamp_field not in row:
            raise ObservationError(
                f"ClickHouse row {index} is missing timestamp field {timestamp_field!r}"
            )
        if value_field not in row:
            raise ObservationError(
                f"ClickHouse row {index} is missing value field {value_field!r}"
            )
        timestamp = _parse_timestamp(row[timestamp_field], timestamp_field)
        value = _parse_numeric(row[value_field], value_field)
        rows.append([timestamp - timebase.base, value])
    rows.sort(key=lambda row: row[0])
    return {"rows": rows}
