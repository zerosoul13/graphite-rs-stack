"""Unit tests for the ClickHouse incoming-data dashboard smoke check."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import sys
import tempfile
import unittest
import urllib.parse
from pathlib import Path

from tests.helpers import serve_http

ROOT = Path(__file__).resolve().parents[1]


def _load_smoke_module():
    scripts_dir = str(ROOT / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    path = ROOT / "scripts" / "clickhouse_dashboard_smoke.py"
    spec = importlib.util.spec_from_file_location("clickhouse_dashboard_smoke", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class DashboardStaticTests(unittest.TestCase):
    def setUp(self) -> None:
        self.smoke = _load_smoke_module()
        self.dashboard = self.smoke.load_dashboard()

    def test_static_validation_passes_for_repository_dashboard(self) -> None:
        self.assertEqual([], self.smoke.validate_static_files(self.dashboard))

    def test_panel_expectations_cover_every_query_panel_exactly(self) -> None:
        panels = self.smoke.query_panels(self.dashboard)
        titles = [str(panel["title"]) for panel in panels]
        self.assertCountEqual(titles, list(self.smoke.PANEL_EXPECTATIONS))
        self.assertEqual(19, len(panels))

    def test_text_panel_states_caveats_and_no_hardcoded_benchmark_numbers(self) -> None:
        text_panels = [
            panel
            for panel in self.dashboard["panels"]
            if panel.get("type") == "text"
        ]
        self.assertEqual(1, len(text_panels))
        content = text_panels[0]["options"]["content"]
        for term in (
            "live SQL",
            "ReplacingMergeTree",
            "single-node demo",
            "not a benchmark",
            "30-day TTL",
            "uniqExact(metric, timestamp)",
        ):
            self.assertIn(term, content)

    def test_win_panels_are_live_sql_not_static_values(self) -> None:
        win_panels = [
            panel
            for panel in self.smoke.query_panels(self.dashboard)
            if str(panel.get("title", "")).startswith("Win ·")
        ]
        self.assertGreaterEqual(len(win_panels), 3)
        for panel in win_panels:
            sql = panel["targets"][0]["rawSql"]
            self.assertIn("SELECT", sql.upper())
            self.assertTrue("system.parts" in sql or "graphite.metrics" in sql)
            self.assertNotIn("options", panel["targets"][0])

    def test_dashboard_has_datasource_variable_and_zero_hardcoded_refs(self) -> None:
        variable = self.smoke.find_datasource_variable(self.dashboard)
        self.assertIsNotNone(variable)
        self.assertEqual("datasource", variable["name"])
        self.assertEqual("datasource", variable["type"])
        self.assertEqual("grafana-clickhouse-datasource", variable["query"])
        self.assertEqual("ClickHouse datasource", variable["label"])
        self.assertEqual([], self.smoke.datasource_wiring_problems(self.dashboard))
        self.assertIn("metric_filter", self.smoke.dashboard_defaults(self.dashboard))

        refs = self.smoke.iter_datasource_refs(self.dashboard)
        self.assertEqual(39, len(refs))
        for path, ref in refs:
            self.assertEqual("${datasource}", ref.get("uid"), path)
            self.assertEqual("grafana-clickhouse-datasource", ref.get("type"), path)
        for panel in self.smoke.query_panels(self.dashboard):
            target = panel["targets"][0]
            self.assertEqual("${datasource}", target["datasource"]["uid"])
            self.assertEqual("grafana-clickhouse-datasource", target["datasource"]["type"])
            self.assertNotIn("grafana-demo", target["rawSql"])
            self.assertNotIn("brownfield-demo", target["rawSql"])
        serialized = json.dumps(self.dashboard)
        self.assertNotIn('"uid": "clickhouse"', serialized)
        self.assertNotIn('"name": "ClickHouse"', serialized)

    def test_datasource_wiring_rejects_hardcoded_uid_or_missing_variable(self) -> None:
        hardcoded = json.loads(json.dumps(self.dashboard))
        hardcoded["panels"][1]["targets"][0]["datasource"]["uid"] = "clickhouse"
        problems = self.smoke.datasource_wiring_problems(hardcoded)
        self.assertTrue(any("resolve through ${datasource}" in p for p in problems), problems)

        missing_variable = json.loads(json.dumps(self.dashboard))
        missing_variable["templating"]["list"] = [
            item
            for item in missing_variable["templating"]["list"]
            if item.get("name") != "datasource"
        ]
        problems = self.smoke.datasource_wiring_problems(missing_variable)
        self.assertTrue(
            any("exactly one datasource template variable" in p for p in problems), problems
        )


class HelperTests(unittest.TestCase):
    def setUp(self) -> None:
        self.smoke = _load_smoke_module()

    def test_interpolate_sql_uses_dashboard_textbox_default_and_escapes(self) -> None:
        dashboard = self.smoke.load_dashboard()
        defaults = self.smoke.dashboard_defaults(dashboard)
        self.assertEqual({"datasource": "", "metric_filter": ""}, defaults)
        lookup = next(
            panel
            for panel in self.smoke.query_panels(dashboard)
            if panel.get("title") == "Metric lookup / search"
        )
        sql = lookup["targets"][0]["rawSql"]
        self.assertIn("${metric_filter:singlequote}", sql)
        self.assertIn("''", self.smoke.interpolate_sql(sql, defaults))
        self.assertIn("'golden'", self.smoke.interpolate_sql(sql, {"metric_filter": "golden"}))
        self.assertIn(
            "'O\\'Reilly'",
            self.smoke.interpolate_sql(sql, {"metric_filter": "O'Reilly"}),
        )
        with self.assertRaises(self.smoke.SmokeFailure):
            self.smoke.interpolate_sql(sql, {})

    def test_rewrite_for_empty_table_rewrites_table_and_metadata_refs(self) -> None:
        sql = (
            "SELECT * FROM graphite.metrics WHERE $__timeFilter(timestamp) "
            "AND table = 'metrics'"
        )
        rewritten = self.smoke.rewrite_for_empty_table(sql, "empty_table")
        self.assertIn("graphite.empty_table", rewritten)
        self.assertIn("table = 'empty_table'", rewritten)
        self.assertNotIn("graphite.metrics", rewritten)
        with self.assertRaises(ValueError):
            self.smoke.rewrite_for_empty_table(sql, "bad name")

    def test_evaluate_result_checks_columns_rows_and_empty_shapes(self) -> None:
        def payload(fields, values, status=200, error=None):
            return {
                "results": {
                    "A": {
                        "status": status,
                        "error": error,
                        "frames": [
                            {
                                "schema": {"fields": [{"name": name} for name in fields]},
                                "data": {"values": values},
                            }
                        ],
                    }
                }
            }

        expected = {"columns": ["time", "value"], "empty": "zero_rows"}
        self.assertEqual(
            [],
            self.smoke.evaluate_result(payload(["time", "value"], [[1], [2]]), expected, "seeded"),
        )
        self.assertTrue(
            self.smoke.evaluate_result(payload(["time"], [[1]]), expected, "seeded")
        )
        self.assertEqual(
            [],
            self.smoke.evaluate_result(payload([], []), expected, "empty"),
        )
        self.assertTrue(
            self.smoke.evaluate_result(payload(["time", "value"], [[1], [2]]), expected, "empty")
        )
        zero_expected = {"columns": ["count"], "empty": "columns"}
        self.assertEqual(
            [],
            self.smoke.evaluate_result(payload(["count"], [[0]]), zero_expected, "empty"),
        )
        self.assertTrue(
            self.smoke.evaluate_result(payload(["count"], [[0]]), expected | {"columns": ["other"]}, "empty")
        )


class SmokeLiveFlowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.smoke = _load_smoke_module()
        self.dashboard = self.smoke.load_dashboard()
        self.defaults = self.smoke.dashboard_defaults(self.dashboard)

    def _sql_map(self, table: str | None = None) -> dict[str, str]:
        mapping: dict[str, str] = {}
        for panel in self.smoke.query_panels(self.dashboard):
            sql = self.smoke.interpolate_sql(panel["targets"][0]["rawSql"], self.defaults)
            if table:
                sql = self.smoke.rewrite_for_empty_table(sql, table)
            mapping[sql] = str(panel["title"])
        return mapping

    def _fake_stack(self, *, allow_write: bool = False, clickhouse_datasources=None):
        default_sql = self._sql_map()
        empty_sql = self._sql_map("metrics_dashboard_smoke_empty")
        if clickhouse_datasources is None:
            clickhouse_datasources = [{"uid": "clickhouse", "name": "ClickHouse"}]
        datasources = {
            str(item["uid"]): item for item in clickhouse_datasources
        }
        state = {
            "queries": [],
            "query_datasources": [],
            "clickhouse_admin": [],
            "write_probe": 0,
        }

        def datasource_payload(uid):
            return {
                "uid": uid,
                "name": datasources[uid].get("name", uid),
                "type": "grafana-clickhouse-datasource",
                "jsonData": {
                    "host": "clickhouse",
                    "port": 8123,
                    "protocol": "http",
                    "username": "grafana",
                    "defaultDatabase": "graphite",
                },
            }

        def grafana_handler(method, path, headers, body):
            parsed = urllib.parse.urlsplit(path)
            if parsed.path == "/api/health":
                return 200, {"database": "ok"}
            if parsed.path == "/api/datasources" and method == "GET":
                return 200, [datasource_payload(uid) for uid in datasources]
            if parsed.path.startswith("/api/datasources/uid/"):
                rest = parsed.path[len("/api/datasources/uid/") :]
                if rest.endswith("/health"):
                    uid = rest[: -len("/health")]
                    if uid in datasources:
                        return 200, {"status": "OK"}
                    return 404, {"message": "not found"}
                if rest in datasources:
                    return 200, datasource_payload(rest)
                return 404, {"message": "not found"}
            if parsed.path == "/api/dashboards/uid/clickhouse-incoming":
                return 200, {"dashboard": self.dashboard, "meta": {"provisioned": True}}
            if parsed.path == "/api/ds/query" and method == "POST":
                payload = json.loads(body.decode("utf-8"))
                raw_sql = payload["queries"][0]["rawSql"]
                state["queries"].append(raw_sql)
                state["query_datasources"].append(payload["queries"][0]["datasource"])
                title = default_sql.get(raw_sql) or empty_sql.get(raw_sql)
                if title is None and "positionCaseInsensitiveUTF8(metric, 'golden')" in raw_sql:
                    title = "Metric lookup / search"
                if title is None:
                    return 200, {
                        "results": {
                            "A": {
                                "status": 500,
                                "error": f"unexpected SQL in fake: {raw_sql[:80]}",
                                "frames": [],
                            }
                        }
                    }
                expected = self.smoke.PANEL_EXPECTATIONS[title]
                is_empty = "metrics_dashboard_smoke_empty" in raw_sql
                if is_empty and expected["empty"] == "zero_rows":
                    frame = {"schema": {"fields": []}, "data": {"values": []}}
                else:
                    fields = [{"name": name, "type": "string"} for name in expected["columns"]]
                    values = [[f"{name}-1"] for name in expected["columns"]]
                    frame = {"schema": {"fields": fields}, "data": {"values": values}}
                return 200, {
                    "results": {"A": {"status": 200, "error": None, "frames": [frame]}}
                }
            return 404, {"message": "not found"}

        def clickhouse_handler(method, path, headers, body):
            parsed = urllib.parse.urlsplit(path)
            user = headers.get("x-clickhouse-user", "")
            if parsed.path == "/ping":
                return 200, "Ok.\n"
            sql = body.decode("utf-8")
            if "CREATE TABLE graphite.metrics_dashboard_smoke_write_probe" in sql:
                state["write_probe"] += 1
                if allow_write:
                    state["clickhouse_admin"].append(sql)
                    return 200, ""
                return 500, "Code: 497. DB::Exception: grafana: Not enough privileges. ACCESS_DENIED"
            if user == "admin":
                state["clickhouse_admin"].append(sql)
                return 200, ""
            if "SELECT currentUser()" in sql:
                return 200, "grafana\n"
            if "system.parts" in sql:
                return 200, "0\n"
            return 500, "unexpected direct query for user " + user

        return grafana_handler, clickhouse_handler, state

    def _run_smoke(self, grafana_handler, clickhouse_handler, extra=()):
        with serve_http(grafana_handler) as grafana_url, serve_http(
            clickhouse_handler
        ) as clickhouse_url, tempfile.TemporaryDirectory(
            prefix="dashboard-smoke-"
        ) as tmp:
            report = Path(tmp) / "report.json"
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                code = self.smoke.main(
                    [
                        "--grafana-url",
                        grafana_url,
                        "--clickhouse-url",
                        clickhouse_url,
                        "--grafana-user",
                        "admin",
                        "--grafana-password",
                        "admin",
                        "--clickhouse-user",
                        "admin",
                        "--clickhouse-password",
                        "admin",
                        "--grafana-clickhouse-user",
                        "grafana",
                        "--grafana-clickhouse-password",
                        "secret",
                        "--wait-seconds",
                        "1",
                        "--report",
                        str(report),
                    ]
                    + list(extra)
                )
            payload = json.loads(report.read_text(encoding="utf-8")) if report.exists() else {}
        return code, output.getvalue(), payload

    def test_smoke_runs_seeded_and_empty_queries_and_readonly_probe(self) -> None:
        grafana_handler, clickhouse_handler, state = self._fake_stack()
        code, output, report = self._run_smoke(grafana_handler, clickhouse_handler)
        self.assertEqual(0, code, output)
        self.assertEqual("passed", report["status"])
        self.assertEqual(19, len(report["seeded"]))
        self.assertEqual(19, len(report["empty"]))
        self.assertTrue(all(entry["ok"] for entry in report["seeded"]))
        self.assertTrue(all(entry["ok"] for entry in report["empty"]))
        self.assertEqual(1, state["write_probe"])
        self.assertTrue(any("CREATE TABLE" in sql for sql in state["clickhouse_admin"]))
        self.assertTrue(any("DROP TABLE IF EXISTS graphite.metrics_dashboard_smoke_empty" in sql for sql in state["clickhouse_admin"]))
        self.assertEqual("clickhouse", report["datasource_variable"]["resolved_uid"])
        self.assertEqual(["clickhouse"], report["datasource_variable"]["options"])
        self.assertTrue(state["query_datasources"])
        self.assertTrue(
            all(ds["uid"] == "clickhouse" for ds in state["query_datasources"])
        )
        for marker in (
            "PASS static",
            "PASS datasource",
            "PASS datasource_variable",
            "PASS dashboard",
            "PASS seeded_queries",
            "PASS variable_filter",
            "PASS read_only_user",
            "PASS empty_queries",
        ):
            self.assertIn(marker, output)

    def test_smoke_resolves_variable_to_renamed_datasource(self) -> None:
        grafana_handler, clickhouse_handler, state = self._fake_stack(
            clickhouse_datasources=[
                {"uid": "clickhouse-renamed", "name": "Analytics CH"}
            ]
        )
        code, output, report = self._run_smoke(grafana_handler, clickhouse_handler)
        self.assertEqual(0, code, output)
        self.assertEqual(
            "clickhouse-renamed", report["datasource_variable"]["resolved_uid"]
        )
        self.assertEqual(
            ["clickhouse-renamed"], report["datasource_variable"]["options"]
        )
        self.assertTrue(state["query_datasources"])
        self.assertTrue(
            all(
                ds["uid"] == "clickhouse-renamed"
                for ds in state["query_datasources"]
            )
        )

    def test_smoke_lists_and_uses_multiple_clickhouse_datasources(self) -> None:
        grafana_handler, clickhouse_handler, state = self._fake_stack(
            clickhouse_datasources=[
                {"uid": "ch-zeta", "name": "Zeta ClickHouse"},
                {"uid": "ch-alpha", "name": "Alpha ClickHouse"},
            ]
        )
        code, output, report = self._run_smoke(grafana_handler, clickhouse_handler)
        self.assertEqual(0, code, output)
        self.assertEqual(
            ["ch-alpha", "ch-zeta"], report["datasource_variable"]["options"]
        )
        self.assertEqual(
            "ch-alpha", report["datasource_variable"]["resolved_uid"]
        )
        self.assertTrue(
            all(ds["uid"] == "ch-alpha" for ds in state["query_datasources"])
        )

    def test_smoke_fails_when_grafana_user_can_write(self) -> None:
        grafana_handler, clickhouse_handler, state = self._fake_stack(allow_write=True)
        code, output, report = self._run_smoke(grafana_handler, clickhouse_handler)
        self.assertNotEqual(0, code)
        self.assertEqual("failed", report["status"])
        self.assertIn("read-only user was able to CREATE TABLE", output)
        self.assertGreaterEqual(state["write_probe"], 1)

    def test_smoke_surfaces_query_column_failure(self) -> None:
        grafana_handler, clickhouse_handler, _ = self._fake_stack()

        def failing_grafana(method, path, headers, body):
            status, payload = grafana_handler(method, path, headers, body)
            if urllib.parse.urlsplit(path).path == "/api/ds/query":
                payload["results"]["A"]["frames"][0]["schema"]["fields"] = [
                    {"name": "wrong"}
                ]
            return status, payload

        code, output, report = self._run_smoke(failing_grafana, clickhouse_handler)
        self.assertNotEqual(0, code)
        self.assertEqual("failed", report["status"])
        self.assertIn("FAIL seeded /", output)
        self.assertTrue(any("columns" in error for error in report["errors"]))


def _load_verify_module():
    scripts_dir = str(ROOT / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    path = ROOT / "scripts" / "verify.py"
    spec = importlib.util.spec_from_file_location("stack_verify_for_dashboard", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class VerifyIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.smoke = _load_smoke_module()
        self.verify = _load_verify_module()
        self.dashboard = self.smoke.load_dashboard()
        self.panel = next(
            panel
            for panel in self.smoke.query_panels(self.dashboard)
            if panel.get("title") == "Metric lookup / search"
        )

    def test_verify_clickhouse_panel_branch_interpolates_variables_and_checks_columns(
        self,
    ) -> None:
        seen = []

        def handler(method, path, headers, body):
            payload = json.loads(body.decode("utf-8"))
            seen.append(payload)
            fields = [
                {"name": name}
                for name in self.smoke.PANEL_EXPECTATIONS["Metric lookup / search"]["columns"]
            ]
            return 200, {
                "results": {
                    "A": {
                        "status": 200,
                        "frames": [
                            {
                                "schema": {"fields": fields},
                                "data": {"values": [["golden.gauge.cpu"]]},
                            }
                        ],
                    }
                }
            }

        with serve_http(handler) as url:
            problems = self.verify.query_grafana_panel(
                url,
                {},
                "clickhouse",
                self.panel,
                "now-6h",
                "now",
                {"metric_filter": "cpu"},
                "renamed-ch",
            )
        self.assertEqual([], problems)
        self.assertEqual(1, len(seen))
        raw_sql = seen[0]["queries"][0]["rawSql"]
        self.assertIn("positionCaseInsensitiveUTF8(metric, 'cpu')", raw_sql)
        self.assertEqual("renamed-ch", seen[0]["queries"][0]["datasource"]["uid"])
        self.assertEqual("grafana-clickhouse-datasource", seen[0]["queries"][0]["datasource"]["type"])

    def test_verify_clickhouse_panel_branch_reports_column_mismatch(self) -> None:
        def handler(method, path, headers, body):
            return 200, {
                "results": {
                    "A": {
                        "status": 200,
                        "frames": [
                            {
                                "schema": {"fields": [{"name": "wrong"}]},
                                "data": {"values": [["x"]]},
                            }
                        ],
                    }
                }
            }

        with serve_http(handler) as url:
            problems = self.verify.query_grafana_panel(
                url,
                {},
                "clickhouse",
                self.panel,
                "now-6h",
                "now",
                {"metric_filter": ""},
                "clickhouse",
            )
        self.assertTrue(problems)
        self.assertIn("columns", problems[0])


if __name__ == "__main__":
    unittest.main()
