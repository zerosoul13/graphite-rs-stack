#!/usr/bin/env python3
"""Exercise the ClickHouse storage assertion adapter against a live server."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from conformance.adapters.storage import query_storage
from conformance.diff import compare_observation
from conformance.models import Timebase
from conformance.target import load_target

IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
USER_ENV = "GOLDEN_SMOKE_CLICKHOUSE_USER"
PASSWORD_ENV = "GOLDEN_SMOKE_CLICKHOUSE_PASSWORD"


def _request(
    url: str,
    user: str,
    password: str,
    sql: str,
    params: Optional[List[Tuple[str, str]]] = None,
    timeout: float = 10.0,
) -> Tuple[int, str]:
    target = url.rstrip("/") + "/"
    if params:
        target += "?" + urllib.parse.urlencode(params)
    request = urllib.request.Request(
        target,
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
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", errors="replace")


def _wait_ready(url: str, timeout: float) -> None:
    deadline = time.monotonic() + timeout
    last_error = "no response"
    while True:
        try:
            with urllib.request.urlopen(url.rstrip("/") + "/ping", timeout=2.0) as response:
                if response.status == 200:
                    return
                last_error = f"HTTP {response.status}"
        except (urllib.error.URLError, OSError) as exc:
            last_error = str(exc)
        if time.monotonic() >= deadline:
            raise RuntimeError(f"ClickHouse at {url} was not ready within {timeout}s: {last_error}")
        time.sleep(1.0)


def _execute(url: str, user: str, password: str, sql: str, context: str) -> None:
    status, body = _request(url, user, password, sql)
    if status != 200:
        raise RuntimeError(f"{context} failed with HTTP {status}: {body[:1000]}")


def _validated_identifier(value: str, name: str) -> str:
    if not IDENTIFIER.match(value):
        raise ValueError(f"{name} must be a simple SQL identifier, got {value!r}")
    return value


def _target_config(
    url: str,
    database: str,
    table: str,
    query: str,
    timestamp_field: str,
) -> Dict[str, Any]:
    return {
        "schema": 1,
        "name": "clickhouse-smoke",
        "description": "Ephemeral ClickHouse adapter smoke test",
        "profile": "rust-compose",
        "capabilities": ["storage"],
        "storage": {
            "type": "clickhouse-http",
            "url": url,
            "database": database,
            "user_env": USER_ENV,
            "password_env": PASSWORD_ENV,
            "queries": {
                "metric_points": {
                    "sql": query,
                    "timestamp_field": timestamp_field,
                    "value_field": "value",
                }
            },
            "timeout_seconds": 10,
        },
        "timebase": {"alignment_seconds": 600, "lookback_seconds": 7200},
    }


def run(args: argparse.Namespace) -> int:
    database = _validated_identifier(args.database, "database")
    table = _validated_identifier(args.table, "table")
    url = args.url.rstrip("/")
    _wait_ready(url, args.wait_seconds)

    os.environ[USER_ENV] = args.user
    os.environ[PASSWORD_ENV] = args.password

    base = (int(time.time()) // 600) * 600 - 7200
    table_ref = f"`{database}`.`{table}`"
    insert_sql = f"""
INSERT INTO {table_ref} (metric, timestamp, value)
VALUES
    ('gold.smoke.gauge', toDateTime({base - 120}, 'UTC'), 1.25),
    ('gold.smoke.gauge', toDateTime({base - 60}, 'UTC'), 3.75),
    ('gold.smoke.other', toDateTime({base - 60}, 'UTC'), 99.0)
"""
    query_sql = (
        "SELECT timestamp, value "
        f"FROM {table_ref} "
        "WHERE metric = {metric:String} "
        "AND timestamp >= toDateTime({from:UInt64}, 'UTC') "
        "AND timestamp <= toDateTime({until:UInt64}, 'UTC') "
        "ORDER BY timestamp"
    )

    try:
        _execute(url, args.user, args.password, f"CREATE DATABASE IF NOT EXISTS `{database}`", "create database")
        _execute(
            url,
            args.user,
            args.password,
            f"DROP TABLE IF EXISTS {table_ref}",
            "drop smoke table",
        )
        _execute(
            url,
            args.user,
            args.password,
            f"CREATE TABLE {table_ref} (metric String, timestamp DateTime('UTC'), value Float64) "
            "ENGINE = MergeTree ORDER BY (metric, timestamp)",
            "create smoke table",
        )
        _execute(url, args.user, args.password, insert_sql, "insert smoke rows")

        with tempfile.TemporaryDirectory(prefix="golden-clickhouse-smoke-") as temp_dir:
            config_path = Path(temp_dir) / "target.json"
            config_path.write_text(
                json.dumps(
                    _target_config(url, database, table, query_sql, "timestamp")
                ),
                encoding="utf-8",
            )
            target = load_target(config_path, root_override=ROOT)
            timebase = Timebase(base=base, alignment_seconds=600, lookback_seconds=7200)
            step = {
                "action": "storage",
                "id": "stored",
                "metric": "gold.smoke.gauge",
                "from": -180,
                "until": 0,
                "query": "metric_points",
            }
            actual = query_storage(target, step, timebase)
            expected = {"rows": [[-120, 1.25], [-60, 3.75]]}
            diffs = compare_observation("stored", "storage", expected, actual)

        result = {"status": "passed" if not diffs else "failed", "actual": actual, "diffs": [d.to_dict() for d in diffs]}
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0 if not diffs else 1
    finally:
        try:
            _execute(url, args.user, args.password, f"DROP TABLE IF EXISTS {table_ref}", "drop smoke table")
        except Exception as exc:  # noqa: BLE001 - preserve primary result
            print(f"warning: failed to clean up smoke table: {exc}", file=sys.stderr)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default=os.environ.get("CLICKHOUSE_URL", "http://127.0.0.1:8123"))
    parser.add_argument("--database", default=os.environ.get("CLICKHOUSE_DATABASE", "graphite"))
    parser.add_argument("--table", default="brownfield_golden_smoke")
    parser.add_argument("--user", default=os.environ.get("CLICKHOUSE_USER", "brownfield"))
    parser.add_argument("--password", default=os.environ.get("CLICKHOUSE_PASSWORD", "brownfield-demo"))
    parser.add_argument("--wait-seconds", type=float, default=60.0)
    args = parser.parse_args(argv)
    try:
        return run(args)
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
