"""Graphite and Carbonserver render API adapter."""

from __future__ import annotations

import json
import math
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List

from ..errors import ObservationError
from ..models import Timebase
from ..target import Target


def _normalize_render_value(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, bool):
        raise ObservationError("render response contained a boolean datapoint value")
    if isinstance(value, (int, float)):
        number = float(value)
        if not math.isfinite(number):
            return None
        return value
    if isinstance(value, str):
        try:
            number = float(value)
        except ValueError as exc:
            raise ObservationError(f"render response contained a non-numeric value: {value!r}") from exc
        return number if math.isfinite(number) else None
    raise ObservationError(f"render response contained an unsupported value: {value!r}")


def _parse_timestamp(value: Any) -> int:
    if isinstance(value, bool):
        raise ObservationError("render response contained a boolean timestamp")
    if isinstance(value, (int, float)):
        return int(value)
    if isinstance(value, str):
        try:
            return int(float(value))
        except ValueError as exc:
            raise ObservationError(f"render response contained an invalid timestamp: {value!r}") from exc
    raise ObservationError(f"render response contained an unsupported timestamp: {value!r}")


def build_render_url(
    base_url: str,
    targets: List[str],
    step: Dict[str, Any],
    timebase: Timebase,
) -> str:
    parts = urllib.parse.urlsplit(base_url)
    existing = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
    retained = [
        (key, value)
        for key, value in existing
        if key not in ("target", "from", "until", "format")
    ]
    params = retained
    for target_name in targets:
        params.append(("target", target_name))
    params.extend(
        [
            ("from", str(timebase.base + int(step["from"]))),
            ("until", str(timebase.base + int(step["until"]))),
            ("format", "json"),
        ]
    )
    return urllib.parse.urlunsplit(
        (parts.scheme, parts.netloc, parts.path, urllib.parse.urlencode(params), parts.fragment)
    )


def parse_graphite_series(body: str, base: int) -> List[Dict[str, Any]]:
    try:
        data = json.loads(body)
    except json.JSONDecodeError as exc:
        raise ObservationError(f"render response was not valid JSON: {exc}") from exc
    if not isinstance(data, list):
        raise ObservationError("Graphite render response must be a JSON list")
    series: List[Dict[str, Any]] = []
    for index, item in enumerate(data):
        if not isinstance(item, dict):
            raise ObservationError(f"Graphite series entry {index} is not an object")
        name = item.get("target", item.get("name"))
        if not isinstance(name, str) or not name:
            raise ObservationError(f"Graphite series entry {index} has no target name")
        datapoints = item.get("datapoints")
        if not isinstance(datapoints, list):
            raise ObservationError(f"Graphite series {name!r} has no datapoints list")
        points: List[List[Any]] = []
        for pair in datapoints:
            if not isinstance(pair, (list, tuple)) or len(pair) != 2:
                raise ObservationError(f"Graphite series {name!r} has an invalid datapoint")
            value, timestamp = pair
            points.append(
                [_parse_timestamp(timestamp) - base, _normalize_render_value(value)]
            )
        entry: Dict[str, Any] = {"name": name, "points": points}
        tags = item.get("tags")
        if isinstance(tags, dict):
            entry["tags"] = {str(key): str(value) for key, value in tags.items()}
        series.append(entry)
    return series


def parse_carbonserver_series(body: str, base: int) -> List[Dict[str, Any]]:
    try:
        data = json.loads(body)
    except json.JSONDecodeError as exc:
        raise ObservationError(f"carbonserver response was not valid JSON: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("metrics"), list):
        raise ObservationError("carbonserver render response must contain a metrics list")
    series: List[Dict[str, Any]] = []
    for index, item in enumerate(data["metrics"]):
        if not isinstance(item, dict):
            raise ObservationError(f"carbonserver metric entry {index} is not an object")
        name = item.get("name", item.get("target"))
        if not isinstance(name, str) or not name:
            raise ObservationError(f"carbonserver metric entry {index} has no name")
        values = item.get("values")
        if not isinstance(values, list):
            raise ObservationError(f"carbonserver metric {name!r} has no values list")
        is_absent = item.get("isAbsent", [])
        if not isinstance(is_absent, list):
            raise ObservationError(f"carbonserver metric {name!r} has an invalid isAbsent list")
        start_time = _parse_timestamp(item.get("startTime"))
        step_time = _parse_timestamp(item.get("stepTime"))
        if step_time <= 0:
            raise ObservationError(f"carbonserver metric {name!r} has a non-positive stepTime")
        points: List[List[Any]] = []
        for point_index, value in enumerate(values):
            absent = bool(is_absent[point_index]) if point_index < len(is_absent) else False
            offset = start_time + point_index * step_time - base
            points.append([offset, None if absent else _normalize_render_value(value)])
        series.append({"name": name, "points": points})
    return series


def _is_missing_metric_response(status: int, body: str) -> bool:
    if status != 404:
        return False
    lowered = body.lower()
    return "not found" in lowered or "no metrics found" in lowered


def fetch_render(target: Target, step: Dict[str, Any], timebase: Timebase) -> Dict[str, Any]:
    if target.render is None:
        raise ObservationError("target has no render configuration")
    targets = step.get("targets")
    if targets is None:
        targets = [step["target"]]
    url = build_render_url(target.render["url"], targets, step, timebase)
    headers = dict(target.render.get("headers", {}))
    headers.setdefault("Accept", "application/json")
    request = urllib.request.Request(url, headers=headers, method="GET")
    style = target.render["style"]
    try:
        with urllib.request.urlopen(
            request, timeout=float(target.render["timeout_seconds"])
        ) as response:
            status = response.status
            body = response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        status = exc.code
        body = exc.read().decode("utf-8", errors="replace")[:4000]
        if style == "carbonserver" and _is_missing_metric_response(status, body):
            return {"status": status, "series": []}
        return {"status": status, "body": body, "error": f"HTTP {status}"}
    except (urllib.error.URLError, OSError) as exc:
        raise ObservationError(f"render request failed: {exc}") from exc

    if not body.strip():
        raise ObservationError(f"render endpoint returned an empty HTTP {status} response")
    if style == "graphite":
        series = parse_graphite_series(body, timebase.base)
    elif style == "carbonserver":
        series = parse_carbonserver_series(body, timebase.base)
    else:
        raise ObservationError(f"unsupported render style: {style}")
    return {"status": status, "series": series}
