"""Unit checks for the DEF-001 stored +Inf / empty-window Compose regression."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import re
import sys
import tempfile
import unittest
import urllib.parse
from pathlib import Path

from tests.helpers import TcpSink, serve_http

ROOT = Path(__file__).resolve().parents[1]


def _load_render_regression_module():
    scripts_dir = str(ROOT / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    path = ROOT / "scripts" / "render_regression.py"
    spec = importlib.util.spec_from_file_location("render_regression", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class RenderRegressionTests(unittest.TestCase):
    def _handler(self, state):
        def handler(method, path, headers, body):
            parsed = urllib.parse.urlsplit(path)
            if parsed.path in ("/", ""):
                sql = body.decode("utf-8", errors="replace")
                bounds = [int(value) for value in re.findall(r"toDateTime\((\d+)\)", sql)]
                self.assertEqual(len(bounds), 2, sql)
                base = bounds[1] - 60
                state["base"] = base
                rows = [
                    {"ts": base - 60, "raw_value": "1", "infinite": 0},
                    {"ts": base, "raw_value": "inf", "infinite": 1},
                ]
                return 200, "".join(json.dumps(row) + "\n" for row in rows)
            if parsed.path == "/render":
                query = urllib.parse.parse_qs(parsed.query)
                target = query["target"][0]
                from_ts = int(query["from"][0])
                until_ts = int(query["until"][0])
                base = state["base"]
                if state["mode"] == "old_pin":
                    if from_ts == base - 120 and until_ts == base:
                        return 503, {
                            "error": (
                                f"{target}: ClickHouse returned a non-finite point value"
                            )
                        }
                    if from_ts == base - 3600 and until_ts == base - 3360:
                        return 200, []
                    return 404, {"error": "unexpected window in old-pin mock"}
                tags = {} if state.get("omit_tags_name") else {"name": target}
                if from_ts == base - 120 and until_ts == base:
                    return 200, [
                        {
                            "target": target,
                            "datapoints": [[1.0, base - 60], [None, base]],
                            "tags": tags,
                        }
                    ]
                if from_ts == base - 3600 and until_ts == base - 3360:
                    slots = [base - 3540, base - 3480, base - 3420, base - 3360]
                    return 200, [
                        {
                            "target": target,
                            "datapoints": [[None, slot] for slot in slots],
                            "tags": tags,
                        }
                    ]
                return 404, {"error": "unexpected window in fixed mock"}
            return 404, {"error": "not found"}

        return handler

    def _env(self, url: str) -> dict[str, str]:
        return {
            "CLICKHOUSE_URL": url,
            "GRAPHITE_API_URL": url,
            "CLICKHOUSE_DATABASE": "graphite",
            "CLICKHOUSE_TABLE": "metrics",
        }

    def _run_with_env(self, url: str, callback):
        previous = {key: os.environ.get(key) for key in self._env(url)}
        os.environ.update(self._env(url))
        try:
            return callback()
        finally:
            for key, value in previous.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value

    def test_regression_passes_for_fixed_render_behavior(self) -> None:
        module = _load_render_regression_module()
        state = {"mode": "fixed", "base": None}
        sink = TcpSink()
        try:
            with serve_http(self._handler(state)) as url:
                checks, context = self._run_with_env(
                    url,
                    lambda: module.execute_regression(
                        "127.0.0.1", sink.port, 3.0, metric_prefix="test.render"
                    ),
                )
        finally:
            sink.close()

        failed = [check for check in checks if check["status"] != "passed"]
        self.assertEqual(failed, [], json.dumps(checks, indent=2))
        self.assertEqual(
            {check["id"] for check in checks},
            {
                "carbon-send",
                "clickhouse-nonfinite-row",
                "render-inf-normalized",
                "render-empty-window-grid",
                "render-tags-name",
            },
        )
        self.assertTrue(context["metric"].startswith("test.render."))
        self.assertEqual(len(sink.messages), 1)
        lines = sink.messages[0].decode("utf-8").strip().splitlines()
        self.assertEqual(len(lines), 2)
        self.assertRegex(lines[1], rf"^{re.escape(context['metric'])} inf \d+$")

    def test_regression_fails_on_stale_pin_responses(self) -> None:
        module = _load_render_regression_module()
        state = {"mode": "old_pin", "base": None}
        sink = TcpSink()
        try:
            with serve_http(self._handler(state)) as url:
                checks, _ = self._run_with_env(
                    url,
                    lambda: module.execute_regression(
                        "127.0.0.1", sink.port, 3.0, metric_prefix="test.render"
                    ),
                )
        finally:
            sink.close()

        statuses = {check["id"]: check for check in checks}
        self.assertEqual(statuses["carbon-send"]["status"], "passed")
        self.assertEqual(statuses["clickhouse-nonfinite-row"]["status"], "passed")
        self.assertEqual(statuses["render-inf-normalized"]["status"], "failed")
        self.assertIn("HTTP 503", statuses["render-inf-normalized"]["detail"])
        self.assertIn("non-finite", statuses["render-inf-normalized"]["detail"])
        self.assertEqual(statuses["render-empty-window-grid"]["status"], "failed")
        detail = statuses["render-empty-window-grid"]["detail"]
        self.assertIn("empty-data window returned []", detail)
        self.assertIn("aligned null grid", detail)
        self.assertEqual(statuses["render-tags-name"]["status"], "failed")
        self.assertIn("HTTP 503", statuses["render-tags-name"]["detail"])

    def test_missing_tags_name_fails(self) -> None:
        module = _load_render_regression_module()
        state = {"mode": "fixed", "base": None, "omit_tags_name": True}
        sink = TcpSink()
        try:
            with serve_http(self._handler(state)) as url:
                checks, _ = self._run_with_env(
                    url,
                    lambda: module.execute_regression(
                        "127.0.0.1", sink.port, 3.0, metric_prefix="test.render"
                    ),
                )
        finally:
            sink.close()

        statuses = {check["id"]: check for check in checks}
        self.assertEqual(statuses["render-inf-normalized"]["status"], "passed")
        self.assertEqual(statuses["render-empty-window-grid"]["status"], "passed")
        self.assertEqual(statuses["render-tags-name"]["status"], "failed")
        detail = statuses["render-tags-name"]["detail"]
        self.assertIn("tags.name", detail)
        self.assertIn("tags={}", detail)

    def test_cli_writes_report_and_exits_nonzero_on_stale_pin(self) -> None:
        module = _load_render_regression_module()
        state = {"mode": "old_pin", "base": None}
        sink = TcpSink()
        try:
            with serve_http(self._handler(state)) as url:
                with tempfile.TemporaryDirectory() as temp_dir:
                    report_path = Path(temp_dir) / "render-regression.json"
                    stdout = io.StringIO()
                    stderr = io.StringIO()

                    def run():
                        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                            return module.main(
                                [
                                    "--carbon-host",
                                    "127.0.0.1",
                                    "--carbon-port",
                                    str(sink.port),
                                    "--wait-seconds",
                                    "0.3",
                                    "--report",
                                    str(report_path),
                                ]
                            )

                    code = self._run_with_env(url, run)
                    report = json.loads(report_path.read_text(encoding="utf-8"))
        finally:
            sink.close()
        self.assertEqual(code, 1)
        self.assertGreaterEqual(report["summary"]["failed"], 1)
        self.assertIn("FAIL render-regression", stderr.getvalue())
        self.assertIn("render-inf-normalized", stdout.getvalue())


if __name__ == "__main__":
    unittest.main()
