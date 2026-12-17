from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from conformance.adapters.config_check import run_config_check
from conformance.adapters.render import (
    build_render_url,
    fetch_render,
    parse_carbonserver_series,
    parse_graphite_series,
)
from conformance.adapters.storage import query_storage
from conformance.diff import compare_observation
from conformance.errors import ObservationError
from conformance.fixtures import load_signal
from conformance.models import Timebase
from conformance.target import load_target
from tests.helpers import serve_http

BASE = 1700000400
TIMEBASE = Timebase(base=BASE, alignment_seconds=600, lookback_seconds=7200)


def _write_target(directory: Path, payload: dict) -> Path:
    path = directory / "target.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


class RenderAdapterTests(unittest.TestCase):
    def test_build_render_url_retains_extra_params(self) -> None:
        url = build_render_url(
            "http://example.test/graphite/render?token=abc&target=old",
            ["a.b", "c.d"],
            {"from": -60, "until": 0},
            TIMEBASE,
        )
        parsed = urllib.parse.urlsplit(url)
        params = urllib.parse.parse_qsl(parsed.query)
        self.assertEqual(parsed.path, "/graphite/render")
        self.assertEqual(
            params,
            [
                ("token", "abc"),
                ("target", "a.b"),
                ("target", "c.d"),
                ("from", str(BASE - 60)),
                ("until", str(BASE)),
                ("format", "json"),
            ],
        )

    def test_parse_graphite_series(self) -> None:
        series = parse_graphite_series(
            json.dumps(
                [
                    {
                        "target": "a.b",
                        "tags": {"host": "web1"},
                        "datapoints": [[1.5, BASE - 60], [None, BASE]],
                    }
                ]
            ),
            BASE,
        )
        self.assertEqual(
            series,
            [
                {
                    "name": "a.b",
                    "tags": {"host": "web1"},
                    "points": [[-60, 1.5], [0, None]],
                }
            ],
        )

    def test_parse_carbonserver_series(self) -> None:
        series = parse_carbonserver_series(
            json.dumps(
                {
                    "metrics": [
                        {
                            "name": "a.b",
                            "startTime": BASE - 60,
                            "stepTime": 60,
                            "values": [1.5, 0],
                            "isAbsent": [False, True],
                        }
                    ]
                }
            ),
            BASE,
        )
        self.assertEqual(series, [{"name": "a.b", "points": [[-60, 1.5], [0, None]]}])

    def test_fetch_render_graphite_and_carbonserver_404(self) -> None:
        seen = {}

        def graphite(method, path, headers, body):
            seen["path"] = path
            return 200, [{"target": "a.b", "datapoints": [[1.5, BASE - 60]]}]

        with tempfile.TemporaryDirectory() as temp_dir, serve_http(graphite) as url:
            target = load_target(
                _write_target(
                    Path(temp_dir),
                    {
                        "schema": 1,
                        "name": "render-test",
                        "capabilities": ["render"],
                        "render": {"url": url + "/render", "style": "graphite"},
                    },
                )
            )
            result = fetch_render(
                target,
                {"action": "render", "id": "obs", "targets": ["a.b"], "from": -120, "until": 0},
                TIMEBASE,
            )
        self.assertEqual(result["status"], 200)
        self.assertEqual(result["series"][0]["points"], [[-60, 1.5]])
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(seen["path"]).query)
        self.assertEqual(query["target"], ["a.b"])
        self.assertEqual(query["from"], [str(BASE - 120)])

        def missing(method, path, headers, body):
            return 404, "Not Found"

        with tempfile.TemporaryDirectory() as temp_dir, serve_http(missing) as url:
            target = load_target(
                _write_target(
                    Path(temp_dir),
                    {
                        "schema": 1,
                        "name": "carbontest",
                        "capabilities": ["render"],
                        "render": {"url": url + "/render", "style": "carbonserver"},
                    },
                )
            )
            result = fetch_render(
                target,
                {"action": "render", "id": "obs", "targets": ["missing"], "from": -120, "until": 0},
                TIMEBASE,
            )
        self.assertEqual(result["series"], [])


class StorageAdapterTests(unittest.TestCase):
    def test_query_storage_parses_datetime_strings_and_sorts_rows(self) -> None:
        requests = []

        def handler(method, path, headers, body):
            requests.append((method, path, headers, body.decode("utf-8")))
            first = datetime.fromtimestamp(BASE - 60, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
            second = datetime.fromtimestamp(BASE - 120, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
            return 200, {
                "data": [
                    {"timestamp": first, "value": 2.5},
                    {"timestamp": second, "value": 1},
                ]
            }

        with tempfile.TemporaryDirectory() as temp_dir, serve_http(handler) as url:
            target = load_target(
                _write_target(
                    Path(temp_dir),
                    {
                        "schema": 1,
                        "name": "storage-test",
                        "capabilities": ["storage"],
                        "storage": {
                            "url": url,
                            "database": "graphite",
                            "user_env": "TEST_CH_USER",
                            "password_env": "TEST_CH_PASSWORD",
                            "queries": {
                                "metric_points": {
                                    "sql": "SELECT timestamp, value FROM graphite.metrics WHERE metric = {metric:String} AND timestamp >= toDateTime({from:UInt64}) AND timestamp <= toDateTime({until:UInt64}) ORDER BY timestamp"
                                }
                            },
                        },
                    },
                )
            )
            with patch.dict(
                os.environ,
                {"TEST_CH_USER": "brownfield", "TEST_CH_PASSWORD": "secret"},
                clear=False,
            ):
                actual = query_storage(
                    target,
                    {
                        "action": "storage",
                        "id": "stored",
                        "metric": "a.b",
                        "from": -180,
                        "until": 0,
                    },
                    TIMEBASE,
                )

        self.assertEqual(actual, {"rows": [[-120, 1], [-60, 2.5]]})
        method, path, headers, body = requests[0]
        self.assertEqual(method, "POST")
        self.assertIn("FORMAT JSON", body)
        self.assertEqual(headers.get("x-clickhouse-user"), "brownfield")
        self.assertEqual(headers.get("x-clickhouse-key"), "secret")
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(path).query)
        self.assertEqual(query["database"], ["graphite"])
        self.assertEqual(query["param_metric"], ["a.b"])
        self.assertEqual(query["param_from"], [str(BASE - 180)])
        self.assertEqual(query["param_until"], [str(BASE)])

    def test_query_storage_requires_auth_environment(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            target = load_target(
                _write_target(
                    Path(temp_dir),
                    {
                        "schema": 1,
                        "name": "storage-auth-test",
                        "capabilities": ["storage"],
                        "storage": {
                            "url": "http://127.0.0.1:1",
                            "user_env": "MISSING_CH_USER",
                            "queries": {"metric_points": {"sql": "SELECT 1 AS value, 1 AS timestamp"}},
                        },
                    },
                )
            )
            with patch.dict(os.environ, {}, clear=True):
                with self.assertRaisesRegex(ObservationError, "MISSING_CH_USER"):
                    query_storage(
                        target,
                        {"action": "storage", "id": "s", "metric": "m", "from": 0, "until": 60},
                        TIMEBASE,
                    )


class ConfigCheckAdapterTests(unittest.TestCase):
    def _write_signal(self, directory: Path, content: str, expect: str) -> None:
        directory.mkdir(parents=True, exist_ok=True)
        fixture = {
            "schema": 1,
            "id": directory.name,
            "title": "Config check",
            "steps": [
                {
                    "action": "config_check",
                    "id": "check",
                    "file": "sample.conf",
                    "expect": expect,
                }
            ],
        }
        expected = {
            "schema": 1,
            "signal": directory.name,
            "observations": {"check": {"accepted": expect == "accept"}},
        }
        (directory / "fixture.json").write_text(json.dumps(fixture), encoding="utf-8")
        (directory / "expected.json").write_text(json.dumps(expected), encoding="utf-8")
        (directory / "sample.conf").write_text(content, encoding="utf-8")

    def test_config_check_accepts_and_rejects(self) -> None:
        code = (
            "import pathlib,sys; "
            "sys.exit(0 if pathlib.Path(sys.argv[1]).read_text().strip() == 'valid' else 1)"
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            target = load_target(
                _write_target(
                    root,
                    {
                        "schema": 1,
                        "name": "config-test",
                        "capabilities": ["config.check"],
                        "config_check": {
                            "command": [sys.executable, "-c", code, "{file}"]
                        },
                    },
                )
            )
            valid_signal = root / "valid-check"
            self._write_signal(valid_signal, "valid", "accept")
            signal = load_signal(valid_signal)
            actual = run_config_check(target, signal, signal.steps[0])
            self.assertTrue(actual["accepted"])
            self.assertEqual(
                compare_observation(
                    "check",
                    "config_check",
                    {"accepted": True},
                    actual,
                ),
                [],
            )

            invalid_signal = root / "invalid-check"
            self._write_signal(invalid_signal, "invalid", "reject")
            signal = load_signal(invalid_signal)
            actual = run_config_check(target, signal, signal.steps[0])
            self.assertFalse(actual["accepted"])
            self.assertEqual(actual["returncode"], 1)


if __name__ == "__main__":
    unittest.main()
