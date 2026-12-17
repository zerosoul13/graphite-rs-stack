from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load_diagnostics_module():
    path = ROOT / "scripts" / "collect_diagnostics.py"
    spec = importlib.util.spec_from_file_location("collect_diagnostics", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class CollectDiagnosticsTests(unittest.TestCase):
    def test_conformance_report_includes_failed_signal_diffs(self) -> None:
        diagnostics = _load_diagnostics_module()
        report = {
            "target": {"name": "graphite-rs-stack", "profile": "graphite-web"},
            "summary": {"total": 16, "passed": 15, "failed": 1, "errored": 0, "skipped": 0},
            "signals": [
                {
                    "id": "plaintext-gauge",
                    "title": "Plaintext gauge",
                    "status": "passed",
                    "observations": [],
                },
                {
                    "id": "function-combine",
                    "title": "Starter functions combine",
                    "status": "failed",
                    "observations": [
                        {
                            "id": "render-sum",
                            "kind": "render",
                            "status": "failed",
                            "diffs": [
                                {
                                    "kind": "value_mismatch",
                                    "message": "value mismatch at offset 0",
                                    "path": "series.0.points.0",
                                    "expected": 4.5,
                                    "actual": 4.0,
                                }
                            ],
                        }
                    ],
                },
            ],
        }
        with tempfile.TemporaryDirectory() as temp_dir:
            report_path = Path(temp_dir) / "graphite-rs-stack.json"
            report_path.write_text(json.dumps(report), encoding="utf-8")
            text = diagnostics.build_diagnostics([report_path])

        self.assertIn("summary: total=16, passed=15, failed=1", text)
        self.assertIn("FAILED/ERRORED SIGNALS: 1", text)
        self.assertIn("SIGNAL function-combine status=failed", text)
        self.assertIn("OBSERVATION render-sum kind=render status=failed", text)
        self.assertIn("DIFF kind=value_mismatch", text)
        self.assertIn("path: series.0.points.0", text)
        self.assertIn("expected: 4.5", text)
        self.assertIn("actual:   4.0", text)
        self.assertNotIn("SIGNAL plaintext-gauge", text)

    def test_metric_smoke_report_includes_failed_checks(self) -> None:
        diagnostics = _load_diagnostics_module()
        report = {
            "summary": {"total": 3, "passed": 2, "failed": 1},
            "checks": [
                {"id": "scrape-targets", "status": "passed", "detail": "ok"},
                {
                    "id": "ingest-counter-moved",
                    "status": "failed",
                    "description": "Counter moves",
                    "expected": ">= 3",
                    "actual": None,
                    "detail": "timed out",
                },
            ],
        }
        with tempfile.TemporaryDirectory() as temp_dir:
            report_path = Path(temp_dir) / "metric-smoke.json"
            report_path.write_text(json.dumps(report), encoding="utf-8")
            output_path = Path(temp_dir) / "out" / "diffs.txt"
            with contextlib.redirect_stdout(io.StringIO()):
                code = diagnostics.main([str(report_path), "--out", str(output_path)])
            text = output_path.read_text(encoding="utf-8")

        self.assertEqual(code, 0)
        self.assertIn("FAILED CHECKS: 1", text)
        self.assertIn("CHECK ingest-counter-moved status=failed", text)
        self.assertIn("detail: timed out", text)
        self.assertNotIn("CHECK scrape-targets", text)

    def test_missing_report_is_reported_without_failing(self) -> None:
        diagnostics = _load_diagnostics_module()
        text = diagnostics.build_diagnostics([Path("/nonexistent/report.json")])
        self.assertIn("report not found", text)


if __name__ == "__main__":
    unittest.main()
