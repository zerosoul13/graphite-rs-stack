#!/usr/bin/env python3
"""Deterministic workload generation and statistics helpers for BRO-26.

The same seeded dataset and query mix are generated once and replayed against
both stacks. No third-party Python packages are required.
"""

from __future__ import annotations

import hashlib
import json
import math
import pickle
import struct
from pathlib import Path
from typing import Any, Iterable, Sequence

ROOT = Path(__file__).resolve().parents[2]
GOLDEN_DIR = ROOT / "fixtures" / "golden"

STEP_SECONDS = 60
QUERY_SLOTS = 360  # 6 hours at 60 s
QUERY_HOSTS = 20
QUERY_METRICS = ("cpu", "memory", "requests")

# 20h of minute slots stays safely inside both stacks' 24h retention.
MAX_INGEST_SLOTS = 1200
PROTOCOLS = ("plaintext", "pickle")

# A Graphite function mix mirroring the task brief: raw series, sum, average,
# max, moving average, alias and scale. Every target is evaluated through each
# stack's graphite-web HTTP front end.
SHOWCASE_QUERIES: tuple[dict[str, str], ...] = (
    {"name": "series", "target": "showcase.host01.cpu"},
    {"name": "sumSeries", "target": "sumSeries(showcase.host*.cpu)"},
    {"name": "averageSeries", "target": "averageSeries(showcase.host*.cpu)"},
    {"name": "maxSeries", "target": "maxSeries(showcase.host*.cpu)"},
    {"name": "movingAverage", "target": "movingAverage(showcase.host01.cpu,10)"},
    {"name": "alias", "target": "alias(showcase.host01.cpu,'CPU')"},
    {"name": "scale", "target": "scale(showcase.host01.cpu,2)"},
)


def aligned_anchor(now: float | None = None) -> int:
    """Latest minute-aligned slot at least one minute in the past."""
    import time

    current = time.time() if now is None else now
    return int(current // STEP_SECONDS) * STEP_SECONDS - STEP_SECONDS


def deterministic_unit(seed: int, *parts: object) -> float:
    """Deterministic [0, 1) value derived from seed and parts."""
    material = "|".join([str(seed), *(str(part) for part in parts)]).encode("utf-8")
    digest = hashlib.sha256(material).digest()
    return int.from_bytes(digest[:8], "big") / float(1 << 64)


def deterministic_value(seed: int, metric: str, timestamp: int) -> float:
    unit = deterministic_unit(seed, metric, timestamp)
    return round(1.0 + unit * 999.0, 4)


def query_dataset(
    seed: int,
    anchor: int,
    *,
    hosts: int = QUERY_HOSTS,
    slots: int = QUERY_SLOTS,
    step: int = STEP_SECONDS,
) -> list[tuple[str, float, int, str]]:
    """Return deterministic minute-aligned (metric, value, ts, protocol) rows."""
    rows: list[tuple[str, float, int, str]] = []
    first_ts = anchor - (slots - 1) * step
    for host_index in range(1, hosts + 1):
        for metric in QUERY_METRICS:
            name = f"showcase.host{host_index:02d}.{metric}"
            for slot in range(slots):
                timestamp = first_ts + slot * step
                value = deterministic_value(seed, name, timestamp)
                # Mix in pickle frames for 20% of series through the direct
                # pickle ingress; plaintext goes through each stack's TCP
                # ingress path (relay -> ingest for Rust; go-carbon TCP for
                # baseline).
                protocol = "pickle" if host_index % 5 == 0 else "plaintext"
                rows.append((name, value, timestamp, protocol))
    return rows


def query_window(anchor: int, slots: int = QUERY_SLOTS, step: int = STEP_SECONDS) -> dict[str, int]:
    first_ts = anchor - (slots - 1) * step
    # Contract DROP-API-02: render windows are (from, until] and the first
    # emitted point is the first seeded sample at `first_ts`.
    return {
        "from": first_ts - step,
        "until": anchor,
        "first": first_ts,
        "last": anchor,
        "step": step,
        "points": slots,
    }


def ingest_dataset(
    seed: int,
    anchor: int,
    *,
    rate: int,
    warmup_seconds: float,
    measure_seconds: float,
    cardinality: int,
    pickle_ratio: float = 0.2,
    step: int = STEP_SECONDS,
) -> tuple[list[tuple[str, float, int, str]], int]:
    """Return deterministic ingest rows and the warmup line count.

    Slot assignment is round-robin across series; each (series, slot) pair is
    unique. Timestamps lie inside the 60s:24h retention window of both stacks.
    """
    if rate <= 0:
        raise ValueError("rate must be positive")
    if cardinality <= 0:
        raise ValueError("cardinality must be positive")
    warmup_lines = int(round(rate * warmup_seconds))
    measure_lines = int(round(rate * measure_seconds))
    total_lines = warmup_lines + measure_lines
    if total_lines == 0:
        raise ValueError("workload contains zero lines")
    if cardinality * MAX_INGEST_SLOTS < total_lines:
        raise ValueError(
            f"cardinality {cardinality} x {MAX_INGEST_SLOTS} slots cannot hold "
            f"{total_lines} unique points; raise --cardinality or lower --rate/--duration"
        )
    if not 0.0 <= pickle_ratio <= 1.0:
        raise ValueError("pickle_ratio must be between 0 and 1")

    # Deterministic contiguous protocol blocks keep pickle frames large while
    # still mixing both ingress paths throughout the run (4 plaintext blocks,
    # then 1 pickle block).
    block_size = max(1, cardinality)
    if pickle_ratio >= 1.0:
        pickle_period = 1
    elif pickle_ratio <= 0.0:
        pickle_period = 0
    else:
        pickle_period = max(2, int(round(1.0 / pickle_ratio)))
        if pickle_period == 2 and abs(pickle_ratio - 0.5) > 0.05:
            pickle_period = 5

    rows: list[tuple[str, float, int, str]] = []
    for index in range(total_lines):
        series_index = index % cardinality
        slot = index // cardinality
        metric = f"showcase.ingest.s{series_index:03d}"
        # Latest ingest slot is one minute before the query anchor.
        timestamp = anchor - step - slot * step
        value = deterministic_value(seed, metric, timestamp)
        if pickle_period == 1:
            protocol = "pickle"
        elif pickle_period == 0:
            protocol = "plaintext"
        else:
            block_index = index // block_size
            protocol = "pickle" if block_index % pickle_period == pickle_period - 1 else "plaintext"
        rows.append((metric, value, timestamp, protocol))
    return rows, warmup_lines


def plaintext_payload(rows: Iterable[tuple[str, float, int]]) -> bytes:
    return "".join(f"{metric} {value} {timestamp}\n" for metric, value, timestamp in rows).encode(
        "utf-8"
    )


def pickle_frame(items: Sequence[tuple[str, float, int]]) -> bytes:
    """Encode Carbon pickle framing: 4-byte big-endian length + pickle bytes."""
    payload = pickle.dumps(
        [(metric, (timestamp, value)) for metric, value, timestamp in items],
        protocol=2,
    )
    return struct.pack("!L", len(payload)) + payload


def golden_signal_rows(anchor: int) -> list[tuple[str, float, int, str]]:
    """Load fixtures/golden/signals.json into a minute-aligned window."""
    signals = json.loads((GOLDEN_DIR / "signals.json").read_text(encoding="utf-8"))
    step = int(signals["step_seconds"])
    points = int(signals["points"])
    base = anchor - (points - 1) * step
    rows: list[tuple[str, float, int, str]] = []
    for metric in signals["metrics"]:
        name = str(metric["name"])
        for index, value in enumerate(metric["values"]):
            rows.append((name, float(value), base + index * step, "plaintext"))
    return rows


def golden_functions() -> list[dict[str, Any]]:
    payload = json.loads((GOLDEN_DIR / "functions.json").read_text(encoding="utf-8"))
    return list(payload["functions"])


def golden_window(anchor: int) -> dict[str, Any]:
    signals = json.loads((GOLDEN_DIR / "signals.json").read_text(encoding="utf-8"))
    step = int(signals["step_seconds"])
    points = int(signals["points"])
    base = anchor - (points - 1) * step
    return {
        "from": base,
        "until": base + points * step,
        "step": step,
        "points": points,
    }


def percentile(sorted_values: Sequence[float], fraction: float) -> float | None:
    if not sorted_values:
        return None
    if len(sorted_values) == 1:
        return float(sorted_values[0])
    position = (len(sorted_values) - 1) * fraction
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return float(sorted_values[lower])
    weight = position - lower
    return float(sorted_values[lower] * (1.0 - weight) + sorted_values[upper] * weight)


def summarize_latencies(values_ms: Sequence[float]) -> dict[str, Any]:
    ordered = sorted(float(value) for value in values_ms)
    if not ordered:
        return {
            "count": 0,
            "min_ms": None,
            "mean_ms": None,
            "p50_ms": None,
            "p95_ms": None,
            "p99_ms": None,
            "max_ms": None,
        }
    count = len(ordered)
    return {
        "count": count,
        "min_ms": round(ordered[0], 4),
        "mean_ms": round(sum(ordered) / count, 4),
        "p50_ms": round(percentile(ordered, 0.50) or 0.0, 4),
        "p95_ms": round(percentile(ordered, 0.95) or 0.0, 4),
        "p99_ms": round(percentile(ordered, 0.99) or 0.0, 4),
        "max_ms": round(ordered[-1], 4),
    }


def canonical_series(payload: Any) -> list[dict[str, Any]]:
    """Normalize graphite render JSON for deterministic comparison."""
    if not isinstance(payload, list):
        raise ValueError(f"render payload is not a list: {type(payload).__name__}")
    normalized: list[dict[str, Any]] = []
    for series in payload:
        if not isinstance(series, dict):
            raise ValueError("render series is not an object")
        datapoints = []
        for point in series.get("datapoints", []):
            value = point[0] if isinstance(point, list) and len(point) == 2 else point
            timestamp = point[1] if isinstance(point, list) and len(point) == 2 else None
            datapoints.append([value, timestamp])
        normalized.append({"target": series.get("target"), "datapoints": datapoints})
    normalized.sort(key=lambda item: (str(item["target"]), json.dumps(item["datapoints"])))
    return normalized


def compare_render_payloads(
    left: Any, right: Any, *, tolerance: float = 1e-9
) -> tuple[bool, list[str]]:
    """Compare two render payloads; returns (match, differences)."""
    differences: list[str] = []
    try:
        left_series = canonical_series(left)
        right_series = canonical_series(right)
    except ValueError as error:
        return False, [str(error)]
    if len(left_series) != len(right_series):
        differences.append(
            f"series count differs: {len(left_series)} vs {len(right_series)}"
        )
    for index, (left_item, right_item) in enumerate(zip(left_series, right_series)):
        if left_item["target"] != right_item["target"]:
            differences.append(
                f"series {index} name differs: {left_item['target']!r} vs {right_item['target']!r}"
            )
            continue
        left_points = left_item["datapoints"]
        right_points = right_item["datapoints"]
        if len(left_points) != len(right_points):
            differences.append(
                f"{left_item['target']}: datapoint count differs "
                f"({len(left_points)} vs {len(right_points)})"
            )
            continue
        for point_index, (left_point, right_point) in enumerate(
            zip(left_points, right_points)
        ):
            left_value, left_ts = left_point
            right_value, right_ts = right_point
            if left_ts != right_ts:
                differences.append(
                    f"{left_item['target']}[{point_index}]: timestamp "
                    f"{left_ts} vs {right_ts}"
                )
                break
            if left_value is None or right_value is None:
                if left_value is not right_value:
                    differences.append(
                        f"{left_item['target']}[{point_index}]: null mismatch "
                        f"{left_value!r} vs {right_value!r}"
                    )
                    break
                continue
            try:
                if abs(float(left_value) - float(right_value)) > tolerance:
                    differences.append(
                        f"{left_item['target']}[{point_index}]: value "
                        f"{left_value!r} vs {right_value!r}"
                    )
                    break
            except (TypeError, ValueError):
                if left_value != right_value:
                    differences.append(
                        f"{left_item['target']}[{point_index}]: value mismatch"
                    )
                    break
        if len(differences) >= 20:
            break
    return not differences, differences
