"""Compare normalized observations with fixture expectations."""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Tuple

from .models import Diff

ABS_TOLERANCE = 1e-6
REL_TOLERANCE = 1e-6
MAX_POINT_DIFFS = 100


def _finite_number(value: Any) -> Optional[float]:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        if math.isfinite(number):
            return number
    return None


def numbers_equal(expected: Any, actual: Any) -> bool:
    if expected is None or actual is None:
        return expected is None and actual is None
    expected_number = _finite_number(expected)
    actual_number = _finite_number(actual)
    if expected_number is None or actual_number is None:
        return False
    return math.isclose(
        expected_number,
        actual_number,
        rel_tol=REL_TOLERANCE,
        abs_tol=ABS_TOLERANCE,
    )


def _normalize_points(points: Any) -> Optional[List[Tuple[int, Any]]]:
    if not isinstance(points, list):
        return None
    normalized: List[Tuple[int, Any]] = []
    for item in points:
        if not isinstance(item, (list, tuple)) or len(item) != 2:
            return None
        offset, value = item
        if isinstance(offset, bool) or not isinstance(offset, (int, float)):
            return None
        normalized.append((int(offset), value))
    return normalized


def _compare_points(
    observation: str,
    expected_points: Any,
    actual_points: Any,
    path: str,
    mismatch_kind: str,
) -> List[Diff]:
    expected_normalized = _normalize_points(expected_points)
    actual_normalized = _normalize_points(actual_points)
    if expected_normalized is None:
        return [
            Diff(
                observation=observation,
                kind="invalid_expected_points",
                message="expected points are not a list of [offset, value] pairs",
                path=path,
                expected=expected_points,
                actual=actual_points,
            )
        ]
    if actual_normalized is None:
        return [
            Diff(
                observation=observation,
                kind="invalid_actual_points",
                message="actual points are not a list of [offset, value] pairs",
                path=path,
                expected=expected_points,
                actual=actual_points,
            )
        ]

    diffs: List[Diff] = []
    expected_offsets = [offset for offset, _ in expected_normalized]
    actual_offsets = [offset for offset, _ in actual_normalized]
    if expected_offsets != actual_offsets:
        diffs.append(
            Diff(
                observation=observation,
                kind="timestamp_mismatch",
                message="point timestamp offsets do not match the expected query grid",
                path=path,
                expected=expected_offsets,
                actual=actual_offsets,
            )
        )

    actual_by_offset: Dict[int, List[Any]] = {}
    for offset, value in actual_normalized:
        actual_by_offset.setdefault(offset, []).append(value)

    point_diffs = 0
    for offset, expected_value in expected_normalized:
        values = actual_by_offset.get(offset)
        if not values:
            continue
        if len(values) > 1:
            if point_diffs < MAX_POINT_DIFFS:
                diffs.append(
                    Diff(
                        observation=observation,
                        kind="duplicate_offsets",
                        message=f"multiple actual points at offset {offset}",
                        path=f"{path}.{offset}",
                        expected=expected_value,
                        actual=values,
                    )
                )
                point_diffs += 1
            continue
        actual_value = values[0]
        if not numbers_equal(expected_value, actual_value):
            if point_diffs < MAX_POINT_DIFFS:
                diffs.append(
                    Diff(
                        observation=observation,
                        kind=mismatch_kind,
                        message=f"value mismatch at offset {offset}",
                        path=f"{path}.{offset}",
                        expected=expected_value,
                        actual=actual_value,
                    )
                )
                point_diffs += 1

    if point_diffs >= MAX_POINT_DIFFS:
        diffs.append(
            Diff(
                observation=observation,
                kind="diff_truncated",
                message=f"more than {MAX_POINT_DIFFS} point differences were found",
                path=path,
                expected=None,
                actual=None,
            )
        )
    return diffs


def _compare_render_error(observation: str, expected: Dict[str, Any], actual: Any) -> List[Diff]:
    if not isinstance(actual, dict):
        return [
            Diff(
                observation=observation,
                kind="http_error",
                message="expected an HTTP error response",
                expected={"error_contains": expected["error_contains"]},
                actual=actual,
            )
        ]
    if actual.get("error") is None and actual.get("status", 0) < 400:
        return [
            Diff(
                observation=observation,
                kind="expected_http_error",
                message="expected an HTTP error response but the request succeeded",
                expected={"error_contains": expected["error_contains"]},
                actual={"status": actual.get("status"), "series": actual.get("series")},
            )
        ]
    body = str(actual.get("body") or "")
    error_text = str(actual.get("error") or "")
    combined = (body + "\n" + error_text).lower()
    diffs: List[Diff] = []
    for needle in expected["error_contains"]:
        if needle.lower() not in combined:
            diffs.append(
                Diff(
                    observation=observation,
                    kind="error_message_mismatch",
                    message=f"HTTP error response did not contain {needle!r}",
                    path="body",
                    expected=needle,
                    actual=body[:2000],
                )
            )
    return diffs


def _compare_render_series(observation: str, expected: Dict[str, Any], actual: Any) -> List[Diff]:
    if not isinstance(actual, dict):
        return [
            Diff(
                observation=observation,
                kind="missing_actual",
                message="render observation has no actual result",
                expected=expected,
                actual=actual,
            )
        ]
    if actual.get("error") is not None or actual.get("status", 200) >= 400:
        return [
            Diff(
                observation=observation,
                kind="http_error",
                message="render request failed",
                expected=expected,
                actual={
                    "status": actual.get("status"),
                    "body": str(actual.get("body") or "")[:2000],
                    "error": actual.get("error"),
                },
            )
        ]

    actual_series = actual.get("series")
    if not isinstance(actual_series, list):
        return [
            Diff(
                observation=observation,
                kind="invalid_actual_series",
                message="render result is missing a series list",
                expected=expected,
                actual=actual,
            )
        ]

    expected_series = expected["series"]
    expected_by_name = {item["name"]: item for item in expected_series}
    actual_by_name: Dict[str, Dict[str, Any]] = {}
    diffs: List[Diff] = []
    for index, item in enumerate(actual_series):
        if not isinstance(item, dict) or not isinstance(item.get("name"), str):
            diffs.append(
                Diff(
                    observation=observation,
                    kind="invalid_actual_series",
                    message=f"actual series entry {index} is not an object with a name",
                    path=f"series[{index}]",
                    expected=None,
                    actual=item,
                )
            )
            continue
        name = item["name"]
        if name in actual_by_name:
            diffs.append(
                Diff(
                    observation=observation,
                    kind="duplicate_series",
                    message=f"actual render returned duplicate series {name!r}",
                    path=f"series[{name}]",
                    expected=None,
                    actual=item,
                )
            )
            continue
        actual_by_name[name] = item

    expected_names = [item["name"] for item in expected_series]
    actual_names = [item["name"] for item in actual_series if isinstance(item, dict) and isinstance(item.get("name"), str)]
    for name in expected_names:
        if name not in actual_by_name:
            expected_series_item = expected_by_name[name]
            diffs.append(
                Diff(
                    observation=observation,
                    kind="missing_series",
                    message=f"expected series {name!r} was not returned",
                    path=f"series[{name}]",
                    expected=expected_series_item,
                    actual=None,
                )
            )
    if not expected.get("allow_extra", False):
        for name in actual_names:
            if name not in expected_by_name:
                diffs.append(
                    Diff(
                        observation=observation,
                        kind="unexpected_series",
                        message=f"unexpected series {name!r} was returned",
                        path=f"series[{name}]",
                        expected=None,
                        actual=actual_by_name.get(name),
                    )
                )

    if expected.get("order", "any") == "exact":
        expected_order = expected_names
        actual_order = [name for name in actual_names if name in expected_by_name]
        if expected_order != actual_order:
            diffs.append(
                Diff(
                    observation=observation,
                    kind="order_mismatch",
                    message="series order does not match the expected order",
                    path="series",
                    expected=expected_order,
                    actual=actual_order,
                )
            )

    for name in expected_names:
        actual_item = actual_by_name.get(name)
        if actual_item is None:
            continue
        expected_item = expected_by_name[name]
        diffs.extend(
            _compare_points(
                observation=observation,
                expected_points=expected_item["points"],
                actual_points=actual_item.get("points"),
                path=f"series[{name}].points",
                mismatch_kind="value_mismatch",
            )
        )
        if "tags" in expected_item:
            expected_tags = expected_item["tags"]
            actual_tags = actual_item.get("tags")
            if actual_tags != expected_tags:
                diffs.append(
                    Diff(
                        observation=observation,
                        kind="tags_mismatch",
                        message=f"tags for series {name!r} do not match",
                        path=f"series[{name}].tags",
                        expected=expected_tags,
                        actual=actual_tags,
                    )
                )
    return diffs


def _compare_config_check(observation: str, expected: Dict[str, Any], actual: Any) -> List[Diff]:
    if not isinstance(actual, dict):
        return [
            Diff(
                observation=observation,
                kind="missing_actual",
                message="config_check observation has no actual result",
                expected=expected,
                actual=actual,
            )
        ]
    diffs: List[Diff] = []
    if actual.get("accepted") is not expected["accepted"]:
        diffs.append(
            Diff(
                observation=observation,
                kind="config_acceptance_mismatch",
                message="config check accepted/rejected the sample differently",
                path="accepted",
                expected=expected["accepted"],
                actual={
                    "accepted": actual.get("accepted"),
                    "returncode": actual.get("returncode"),
                    "stdout": str(actual.get("stdout") or "")[:1000],
                    "stderr": str(actual.get("stderr") or "")[:1000],
                },
            )
        )
    message_contains = expected.get("message_contains")
    if message_contains is not None:
        combined = (str(actual.get("stdout") or "") + "\n" + str(actual.get("stderr") or "")).lower()
        for needle in message_contains:
            if needle.lower() not in combined:
                diffs.append(
                    Diff(
                        observation=observation,
                        kind="config_message_mismatch",
                        message=f"config check output did not contain {needle!r}",
                        path="message_contains",
                        expected=needle,
                        actual=combined[:2000],
                    )
                )
    return diffs


def _compare_storage(observation: str, expected: Dict[str, Any], actual: Any) -> List[Diff]:
    if not isinstance(actual, dict):
        return [
            Diff(
                observation=observation,
                kind="missing_actual",
                message="storage observation has no actual result",
                expected=expected,
                actual=actual,
            )
        ]
    if actual.get("error") is not None:
        return [
            Diff(
                observation=observation,
                kind="storage_error",
                message="storage query failed",
                expected=expected,
                actual=actual,
            )
        ]
    return _compare_points(
        observation=observation,
        expected_points=expected["rows"],
        actual_points=actual.get("rows"),
        path="rows",
        mismatch_kind="row_value_mismatch",
    )


def compare_observation(
    observation: str,
    kind: str,
    expected: Dict[str, Any],
    actual: Any,
) -> List[Diff]:
    if kind == "render":
        if "error_contains" in expected:
            return _compare_render_error(observation, expected, actual)
        return _compare_render_series(observation, expected, actual)
    if kind == "config_check":
        return _compare_config_check(observation, expected, actual)
    if kind == "storage":
        return _compare_storage(observation, expected, actual)
    return [
        Diff(
            observation=observation,
            kind="unknown_observation_kind",
            message=f"unknown observation kind {kind!r}",
            expected=expected,
            actual=actual,
        )
    ]
