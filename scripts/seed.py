#!/usr/bin/env python3
"""Send the golden fixtures over Carbon plaintext and wait for ClickHouse rows."""

from __future__ import annotations

import argparse
import hashlib
import json
import socket
import sys
import time
from datetime import datetime, timezone

from stacklib import (
    FIXTURES_DIR,
    body_snippet,
    clickhouse_request,
    clickhouse_query_text,
    clickhouse_table,
    env,
    save_seed_window,
    sql_metric_list,
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--from", dest="from_ts", type=int, help="explicit window start (Unix seconds)")
    parser.add_argument("--until", dest="until_ts", type=int, help="explicit exclusive window end (Unix seconds)")
    return parser.parse_args()


def format_utc(timestamp: int) -> str:
    return datetime.fromtimestamp(timestamp, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def send_carbon(payload: bytes) -> None:
    host = env("CARBON_HOST", "127.0.0.1")
    port = int(env("CARBON_PORT", "2003"))
    timeout = float(env("CARBON_TIMEOUT_SECONDS", "30"))
    deadline = time.monotonic() + timeout
    last_error = "unknown error"

    while True:
        try:
            with socket.create_connection((host, port), timeout=5.0) as connection:
                connection.sendall(payload)
            return
        except OSError as error:
            last_error = str(error)
            if time.monotonic() >= deadline:
                raise RuntimeError(
                    f"Carbon listener {host}:{port} did not accept points: {last_error}"
                ) from error
            time.sleep(0.5)


def main() -> int:
    args = parse_args()
    if (args.from_ts is None) != (args.until_ts is None):
        print("--from and --until must be supplied together", file=sys.stderr)
        return 2

    fixture_path = FIXTURES_DIR / "signals.json"
    fixture_bytes = fixture_path.read_bytes()
    fixture_hash = hashlib.sha256(fixture_bytes).hexdigest()
    signals = json.loads(fixture_bytes)

    step = int(signals["step_seconds"])
    points = int(signals["points"])
    metrics = signals["metrics"]
    if step <= 0 or points <= 0 or not metrics:
        print("signals.json must define a positive step, point count, and metrics", file=sys.stderr)
        return 2

    if args.from_ts is not None:
        base = args.from_ts
        until = args.until_ts
    else:
        now = int(time.time())
        base = (now // step) * step - (points - 1) * step
        until = base + points * step

    if until - base != points * step:
        print(
            f"window {base}..{until} does not match {points} points at {step}s steps",
            file=sys.stderr,
        )
        return 2

    lines: list[str] = []
    metric_names: list[str] = []
    for metric in metrics:
        name = str(metric["name"])
        values = metric["values"]
        if not name or any(ch.isspace() for ch in name):
            print(f"invalid metric name in fixture: {name!r}", file=sys.stderr)
            return 2
        if len(values) != points:
            print(f"metric {name} has {len(values)} values, expected {points}", file=sys.stderr)
            return 2
        metric_names.append(name)
        for index, value in enumerate(values):
            lines.append(f"{name} {value} {base + index * step}")

    payload = ("\n".join(lines) + "\n").encode("utf-8")

    # Graphite functions such as movingAverage intentionally prefetch points before
    # the requested window. Replacing only the golden series keeps repeated seeds
    # deterministic without touching unrelated metrics.
    reset_query = (
        f"ALTER TABLE {clickhouse_table()} DELETE "
        f"WHERE metric IN ({sql_metric_list(metric_names)}) "
        f"SETTINGS mutations_sync = 2"
    )
    reset_deadline = time.monotonic() + float(env("SEED_TIMEOUT_SECONDS", "60"))
    while True:
        try:
            reset_response = clickhouse_request(reset_query, timeout=30.0)
            if reset_response.status == 200:
                break
            reset_error = (
                f"HTTP {reset_response.status}: {body_snippet(reset_response)}"
            )
        except Exception as error:  # noqa: BLE001 - retry while ClickHouse starts
            reset_error = str(error)
        if time.monotonic() >= reset_deadline:
            print(
                f"Failed to clear previous golden rows: {reset_error}",
                file=sys.stderr,
            )
            return 1
        time.sleep(0.5)

    send_carbon(payload)

    expected_rows = len(metrics) * points
    query = (
        f"SELECT count() FROM {clickhouse_table()} FINAL "
        f"WHERE timestamp >= toDateTime({base}) AND timestamp < toDateTime({until}) "
        f"AND metric IN ({sql_metric_list(metric_names)})"
    )
    timeout = float(env("SEED_TIMEOUT_SECONDS", "60"))
    deadline = time.monotonic() + timeout
    last_state = "no response from ClickHouse"
    while True:
        try:
            count = int(clickhouse_query_text(query).strip())
            if count == expected_rows:
                break
            last_state = f"found {count} rows, expected {expected_rows}"
        except Exception as error:  # noqa: BLE001 - retry until ingest flushes
            last_state = str(error)
        if time.monotonic() >= deadline:
            print(f"Timed out waiting for ClickHouse rows: {last_state}", file=sys.stderr)
            return 1
        time.sleep(0.5)

    save_seed_window(
        {
            "version": 1,
            "fixture_sha256": fixture_hash,
            "from": base,
            "until": until,
            "step": step,
            "points": points,
            "metrics": metric_names,
        }
    )
    print(
        f"Seeded {expected_rows} golden points ({len(metrics)} metrics x {points}) "
        f"into {clickhouse_table()} for {format_utc(base)} .. {format_utc(until)}."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
