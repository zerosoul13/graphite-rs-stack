from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, List, Optional

from tests.helpers import serve_http
from tests.test_alert_triage import FakeGitHub

ROOT = Path(__file__).resolve().parents[1]
SIGNALS = [
    "plaintext-gauge",
    "pickle-ingest",
    "timestamp-duplicates",
    "malformed-lines",
    "out-of-retention",
    "future-clipped",
    "tags-normalization",
    "function-combine",
    "function-transforms",
    "function-gaps",
    "function-counter",
    "function-summarize",
    "function-moving-average",
    "config-valid",
    "config-invalid",
    "clickhouse-stored-values",
]


def _load_module(name: str):
    scripts_dir = str(ROOT / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    if name in sys.modules:
        return sys.modules[name]
    path = ROOT / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _conformance_report(
    name: str,
    passed: List[str],
    skipped: Optional[List[str]] = None,
    failed: Optional[List[str]] = None,
    errored: Optional[List[str]] = None,
) -> Dict[str, Any]:
    skipped = skipped or []
    failed = failed or []
    errored = errored or []
    signals = []
    for signal_id in SIGNALS:
        if signal_id in failed:
            status = "failed"
        elif signal_id in errored:
            status = "errored"
        elif signal_id in skipped:
            status = "skipped"
        elif signal_id in passed:
            status = "passed"
        else:
            continue
        signals.append(
            {
                "id": signal_id,
                "title": signal_id,
                "status": status,
                "duration_ms": 1,
                "observations": [],
            }
        )
    return {
        "schema": 1,
        "suite_version": "0.1.0",
        "generated_at": "2026-12-20T06:37:00Z",
        "target": {"name": name, "profile": "graphite-web", "oracles": {}},
        "timebase": {},
        "execution": {},
        "summary": {
            "total": len(signals),
            "passed": len(passed),
            "failed": len(failed),
            "skipped": len(skipped),
            "errored": len(errored),
        },
        "signals": signals,
        "exit_code": 0 if not failed and not errored else 1,
    }


def _write_path_report(
    *,
    relay_rejected: float = 0,
    ingest_rejected: float = 0,
    passed: bool = True,
    injected_fault: Optional[str] = None,
) -> Dict[str, Any]:
    checks = [
        {
            "id": "write-path-relay-rejections",
            "description": "relay rejections",
            "status": "passed" if relay_rejected == 0 else "failed",
            "expected": 0,
            "actual": relay_rejected,
            "detail": f"relay rejected delta {relay_rejected}",
        },
        {
            "id": "write-path-ingest-rejections",
            "description": "ingest rejections",
            "status": "passed" if ingest_rejected == 0 else "failed",
            "expected": 0,
            "actual": ingest_rejected,
            "detail": f"ingest rejected delta {ingest_rejected}",
        },
    ]
    failed = sum(1 for check in checks if check["status"] != "passed")
    return {
        "schema": 1,
        "kind": "write-path",
        "generated_at": "2026-12-20T06:37:00Z",
        "injected_fault": injected_fault,
        "deltas": {
            "relay_rejected": relay_rejected,
            "ingest_rejected": ingest_rejected,
            "relay_accepted": 2,
            "ingest_accepted": 4,
            "rows_written": 4,
        },
        "checks": checks,
        "summary": {"total": len(checks), "passed": len(checks) - failed, "failed": failed},
        "status": "passed" if passed and failed == 0 else "failed",
    }


def _broad_query_report(*, passed: bool = True, duration: float = 0.25, budget: float = 10.0) -> Dict[str, Any]:
    checks = [
        {
            "id": "broad-query-budget",
            "description": "budget",
            "status": "passed" if passed else "failed",
            "expected": f"<= {budget}s",
            "actual": duration,
            "detail": f"max={duration}s budget={budget}s",
        }
    ]
    return {
        "schema": 1,
        "kind": "broad-query",
        "generated_at": "2026-12-20T06:37:00Z",
        "budget_seconds": budget,
        "max_duration_seconds": duration,
        "workload": {
            "wildcard_target": "regression.broad.123.*.value",
            "series_count": 200,
        },
        "checks": checks,
        "summary": {"total": 1, "passed": 1 if passed else 0, "failed": 0 if passed else 1},
        "status": "passed" if passed else "failed",
    }


def _write_reports(directory: Path, **overrides: Any) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    stack = overrides.get("stack") or _conformance_report(
        "graphite-rs-stack", passed=SIGNALS
    )
    reference = overrides.get("reference") or _conformance_report(
        "reference-graphite",
        passed=[signal for signal in SIGNALS if signal != "clickhouse-stored-values"],
        skipped=["clickhouse-stored-values"],
    )
    reports = {
        "conformance.json": stack,
        "reference-graphite.json": reference,
        "write-path.json": overrides.get("write_path") or _write_path_report(),
        "broad-query.json": overrides.get("broad_query") or _broad_query_report(),
    }
    for name, payload in reports.items():
        if payload is None:
            continue
        (directory / name).write_text(json.dumps(payload, indent=2), encoding="utf-8")


class AlwaysOnRegressionTests(unittest.TestCase):
    def _collect(self, reports: Path, out: Path):
        regression = _load_module("always_on_regression")
        code = regression.main(
            [
                "collect",
                "--reports-dir",
                str(reports),
                "--out-dir",
                str(out),
                "--reference-target",
                str(ROOT / "targets" / "reference-graphite.json"),
                "--run-url",
                "https://github.example/actions/runs/1",
                "--run-id",
                "1",
                "--commit",
                "abc123",
                "--date",
                "2026-12-20",
            ]
        )
        return regression, code

    def test_green_run_writes_green_artifact_and_gate_passes(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            reports = Path(temp_dir) / "reports"
            out = Path(temp_dir) / "out"
            _write_reports(reports)
            regression, code = self._collect(reports, out)
            self.assertEqual(code, 0)
            artifact = json.loads((out / "regression.json").read_text(encoding="utf-8"))
            self.assertEqual(artifact["status"], "green")
            self.assertEqual(artifact["color"], "green")
            self.assertIsNone(artifact["defect"])
            self.assertEqual(
                {check["id"]: check["status"] for check in artifact["checks"]},
                {
                    "golden-signals": "passed",
                    "write-path": "passed",
                    "broad-query": "passed",
                    "oracle-parity": "passed",
                },
            )
            markdown = (out / "regression.md").read_text(encoding="utf-8")
            self.assertIn("# Always-on regression — GREEN", markdown)
            self.assertIn("All stages passed; no defect was filed.", markdown)
            gate = regression.main(["gate", "--artifact", str(out / "regression.json")])
            self.assertEqual(gate, 0)

    def test_red_write_path_files_one_defect_with_severity_routing_and_dedupes(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            reports = Path(temp_dir) / "reports"
            out = Path(temp_dir) / "out"
            _write_reports(
                reports,
                write_path=_write_path_report(
                    relay_rejected=1, passed=False, injected_fault="malformed-plaintext-and-pickle"
                ),
            )
            regression, code = self._collect(reports, out)
            self.assertEqual(code, 0)
            artifact = json.loads((out / "regression.json").read_text(encoding="utf-8"))
            self.assertEqual(artifact["status"], "red")
            defect = artifact["defect"]
            self.assertEqual(defect["severity"], "S1")
            self.assertEqual(defect["routing"], "fix-task")
            self.assertEqual(defect["component"], "carbon-relay-rs")
            self.assertIn("status:todo", defect["labels"])
            self.assertIn("route:fix-task", defect["labels"])
            self.assertIn("# Always-on regression — RED", (out / "regression.md").read_text(encoding="utf-8"))
            self.assertEqual(
                regression.main(["gate", "--artifact", str(out / "regression.json")]),
                1,
            )

            github = FakeGitHub()
            with serve_http(github.handler) as url:
                for _ in range(2):
                    code = regression.main(
                        [
                            "file-defect",
                            "--artifact",
                            str(out / "regression.json"),
                            "--repo",
                            "zerosoul13/graphite-rs-stack",
                            "--token",
                            "test-token",
                            "--api-base",
                            url,
                            "--sink-dir",
                            str(out / "defects"),
                        ]
                    )
                    self.assertEqual(code, 0)
            self.assertEqual(len(github.issues), 1)
            self.assertEqual(len(github.comments), 1)
            issue = github.issues[0]
            self.assertTrue(issue["title"].startswith("[defect][S1] Always-on regression red"))
            labels = {label["name"] for label in issue["labels"]}
            for required in (
                "defect",
                "severity:S1",
                "route:fix-task",
                "source:always-on-regression",
                "component:carbon-relay-rs",
                "status:todo",
            ):
                self.assertIn(required, labels)
            self.assertIn("defect-fingerprint: always-on-regression:write-path", issue["body"])
            self.assertIn("relay_rejected_delta=1", issue["body"])

    def test_missing_report_is_red_and_files_sink_without_token(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            reports = Path(temp_dir) / "reports"
            out = Path(temp_dir) / "out"
            _write_reports(reports)
            (reports / "write-path.json").unlink()
            regression, code = self._collect(reports, out)
            self.assertEqual(code, 0)
            artifact = json.loads((out / "regression.json").read_text(encoding="utf-8"))
            self.assertEqual(artifact["status"], "red")
            write_check = next(
                check for check in artifact["checks"] if check["id"] == "write-path"
            )
            self.assertEqual(write_check["status"], "failed")
            self.assertIn("report not found", write_check["detail"])
            self.assertEqual(artifact["defect"]["severity"], "S2")
            self.assertEqual(artifact["defect"]["routing"], "fix-task")
            code = regression.main(
                [
                    "file-defect",
                    "--artifact",
                    str(out / "regression.json"),
                    "--repo",
                    "",
                    "--token",
                    "",
                    "--sink-dir",
                    str(out / "defects"),
                ]
            )
            self.assertEqual(code, 0)
            result = json.loads((out / "defect-filing.json").read_text(encoding="utf-8"))
            self.assertEqual(result["action"], "recorded_sink")
            self.assertTrue(list((out / "defects").glob("*.json")))

    def test_oracle_parity_mismatch_turns_run_red(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            reports = Path(temp_dir) / "reports"
            out = Path(temp_dir) / "out"
            stack = _conformance_report(
                "graphite-rs-stack",
                passed=[signal for signal in SIGNALS if signal != "function-summarize"],
                skipped=["function-summarize"],
            )
            _write_reports(reports, stack=stack)
            regression, code = self._collect(reports, out)
            self.assertEqual(code, 0)
            artifact = json.loads((out / "regression.json").read_text(encoding="utf-8"))
            self.assertEqual(artifact["status"], "red")
            checks = {check["id"]: check for check in artifact["checks"]}
            self.assertEqual(checks["golden-signals"]["status"], "passed")
            self.assertEqual(checks["oracle-parity"]["status"], "failed")
            self.assertEqual(checks["oracle-parity"]["mismatches"][0]["signal"], "function-summarize")
            self.assertIn("oracle-parity", artifact["defect"]["title"])

    def test_broad_query_budget_failure_is_red(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            reports = Path(temp_dir) / "reports"
            out = Path(temp_dir) / "out"
            _write_reports(
                reports,
                broad_query=_broad_query_report(passed=False, duration=0.5, budget=0.0),
            )
            regression, code = self._collect(reports, out)
            self.assertEqual(code, 0)
            artifact = json.loads((out / "regression.json").read_text(encoding="utf-8"))
            self.assertEqual(artifact["status"], "red")
            check = next(item for item in artifact["checks"] if item["id"] == "broad-query")
            self.assertEqual(check["status"], "failed")
            self.assertEqual(check["component"], "graphite-api-rs")

    def test_file_defect_on_green_artifact_is_a_noop(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            reports = Path(temp_dir) / "reports"
            out = Path(temp_dir) / "out"
            _write_reports(reports)
            regression, _ = self._collect(reports, out)
            github = FakeGitHub()
            with serve_http(github.handler) as url:
                code = regression.main(
                    [
                        "file-defect",
                        "--artifact",
                        str(out / "regression.json"),
                        "--repo",
                        "zerosoul13/graphite-rs-stack",
                        "--token",
                        "test-token",
                        "--api-base",
                        url,
                    ]
                )
            self.assertEqual(code, 0)
            self.assertEqual(github.issues, [])
            result = json.loads((out / "defect-filing.json").read_text(encoding="utf-8"))
            self.assertEqual(result["action"], "none")


if __name__ == "__main__":
    unittest.main()
