from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import unittest
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path

from tests.helpers import serve_http

ROOT = Path(__file__).resolve().parents[1]


def _load_smoke_module():
    path = ROOT / "scripts" / "clickhouse_smoke.py"
    spec = importlib.util.spec_from_file_location("clickhouse_smoke", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ClickHouseSmokeTests(unittest.TestCase):
    def test_smoke_script_round_trips_rows_from_clickhouse_json(self) -> None:
        smoke = _load_smoke_module()
        requests = []

        def handler(method, path, headers, body):
            sql = body.decode("utf-8")
            requests.append((method, path, sql, headers))
            if method == "GET" and path.endswith("/ping"):
                return 200, "Ok.\n"
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(path).query)
            if "SELECT timestamp, value" in sql:
                param_from = int(query["param_from"][0])
                first = datetime.fromtimestamp(param_from + 60, tz=timezone.utc).strftime(
                    "%Y-%m-%d %H:%M:%S"
                )
                second = datetime.fromtimestamp(param_from + 120, tz=timezone.utc).strftime(
                    "%Y-%m-%d %H:%M:%S"
                )
                return 200, {
                    "data": [
                        {"timestamp": first, "value": 1.25},
                        {"timestamp": second, "value": 3.75},
                    ]
                }
            return 200, ""

        output = io.StringIO()
        with serve_http(handler) as url, contextlib.redirect_stdout(output):
            code = smoke.main(
                [
                    "--url",
                    url,
                    "--database",
                    "graphite",
                    "--table",
                    "smoke",
                    "--user",
                    "brownfield",
                    "--password",
                    "secret",
                    "--wait-seconds",
                    "1",
                ]
            )
        self.assertEqual(code, 0)
        result = json.loads(output.getvalue())
        self.assertEqual(result["status"], "passed")
        self.assertEqual(result["actual"], {"rows": [[-120, 1.25], [-60, 3.75]]})
        self.assertTrue(any("CREATE TABLE" in traffic[2] for traffic in requests))
        self.assertTrue(any("INSERT INTO" in traffic[2] for traffic in requests))
        self.assertTrue(any("DROP TABLE" in traffic[2] for traffic in requests))
        query_requests = [traffic for traffic in requests if "SELECT timestamp, value" in traffic[2]]
        self.assertTrue(query_requests)
        headers = query_requests[0][3]
        self.assertEqual(headers.get("x-clickhouse-user"), "brownfield")
        self.assertEqual(headers.get("x-clickhouse-key"), "secret")

    def test_smoke_rejects_unsafe_identifiers(self) -> None:
        smoke = _load_smoke_module()
        errors = io.StringIO()
        with contextlib.redirect_stderr(errors):
            code = smoke.main(["--database", "bad name", "--table", "smoke"])
        self.assertEqual(code, 2)
        self.assertIn("simple SQL identifier", errors.getvalue())


if __name__ == "__main__":
    unittest.main()
