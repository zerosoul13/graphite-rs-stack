from __future__ import annotations

import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "oracles" / "pins.json"


def _load_module():
    path = ROOT / "scripts" / "drift_watch.py"
    spec = importlib.util.spec_from_file_location("drift_watch", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _manifest_commits():
    payload = json.loads(MANIFEST.read_text(encoding="utf-8"))
    return {name: pin["commit"] for name, pin in payload["pins"].items()}


def _conformance_report(
    name: str,
    passed: int,
    failed: int = 0,
    errored: int = 0,
    skipped: int = 0,
    signals=None,
    exit_code: int = 0,
):
    if signals is None:
        signals = []
    return {
        "schema": 1,
        "suite_version": "0.1.0",
        "generated_at": "2026-12-17T07:17:00Z",
        "target": {"name": name, "profile": "graphite-web", "oracles": {}},
        "timebase": {},
        "execution": {},
        "summary": {
            "total": passed + failed + errored + skipped,
            "passed": passed,
            "failed": failed,
            "skipped": skipped,
            "errored": errored,
        },
        "signals": signals,
        "exit_code": exit_code,
    }


def _write_clean_reports(directory: Path) -> None:
    commits = _manifest_commits()
    reports = {
        "reference-graphite.json": _conformance_report("reference-graphite", 15, skipped=1),
        "legacy-graphite-api.json": _conformance_report(
            "legacy-graphite-api", 14, skipped=2
        ),
        "graphite-rs-stack.json": _conformance_report("graphite-rs-stack", 16),
        "graphite-api-rs.json": _conformance_report("graphite-api-rs", 13, skipped=2),
        "go-carbon-parity.json": {
            "schema_version": 1,
            "oracle": "v0.19.1",
            "oracle_commit": commits["go-carbon"],
            "scenarios": [],
            "deliberate_differences": [{"metric": "documented"}],
            "unexpected_differences": [],
            "summary": {
                "in_contract_scenarios": 9,
                "in_contract_passed": 9,
                "in_contract_failed": 0,
                "documented_differences": 4,
                "unexpected_differences": 0,
            },
        },
        "carbon-relay-parity.json": {
            "schema": 1,
            "name": "carbon-relay-rs",
            "oracle": "carbon-relay-ng v1.5.22",
            "oracle_commit": commits["carbon-relay-ng"],
            "exit_code": 0,
            "log": "carbon-relay-parity.log",
        },
        "oracle-pins.json": {
            "schema": 1,
            "status": "ok",
            "errors": [],
            "checks": [{"name": "manifest", "ok": True, "detail": "ok"}],
            "upstream": [
                {
                    "pin": "go-carbon",
                    "upstream": "go-graphite/go-carbon",
                    "pinned": "v0.19.1",
                    "latest": "v0.19.1",
                    "status": "pinned",
                    "detail": "latest stable tag is v0.19.1",
                }
            ],
            "upstream_drift": [],
        },
        "component-pins.json": {
            "schema": 1,
            "status": "ok",
            "errors": [],
            "checks": [
                {"component": "carbon-relay-rs", "status": "fresh"},
                {"component": "go-carbon-rs", "status": "fresh"},
                {"component": "graphite-api-rs", "status": "fresh"},
            ],
        },
        "adversarial.json": {
            "schema": 1,
            "tool": "adversarial-parity",
            "components": {},
            "summary": {},
            "gate": {
                "status": "passed",
                "checked": 233,
                "unexpected_count": 0,
                "unexpected": [],
                "accepted": {
                    "tracked": 25,
                    "out-of-scope": 6,
                    "deliberate-out-of-scope": 1,
                },
            },
        },
    }
    for filename, payload in reports.items():
        (directory / filename).write_text(
            json.dumps(payload, indent=2), encoding="utf-8"
        )


class DriftWatchTests(unittest.TestCase):
    def test_clean_run_passes(self) -> None:
        watch = _load_module()
        with tempfile.TemporaryDirectory() as directory:
            reports = Path(directory)
            _write_clean_reports(reports)
            summary, title, markdown = watch.build_summary(
                reports, MANIFEST, run_url="https://example.invalid/run/1",
                run_id="1", commit="abc", date="2026-12-17",
            )
            self.assertFalse(summary["regression"])
            self.assertFalse(summary["pin_mismatch"])
            self.assertFalse(summary["upstream_drift"])
            self.assertFalse(summary["needs_attention"])
            self.assertEqual(summary["overall"], "pass")
            self.assertIn("passed", title)
            self.assertIn("All scheduled conformance and oracle parity checks passed", markdown)

    def test_regression_renders_diff_and_issue_title(self) -> None:
        watch = _load_module()
        with tempfile.TemporaryDirectory() as directory:
            reports = Path(directory)
            _write_clean_reports(reports)
            failed_signals = [
                {
                    "id": "plaintext-gauge",
                    "title": "Plaintext gauge ingestion and query windows",
                    "status": "failed",
                    "observations": [
                        {
                            "id": "window",
                            "kind": "render",
                            "status": "failed",
                            "diffs": [
                                {
                                    "observation": "window",
                                    "kind": "value",
                                    "message": "value mismatch at offset -60",
                                    "path": "series[0].points[0]",
                                    "expected": 42.0,
                                    "actual": 41.0,
                                }
                            ],
                        }
                    ],
                }
            ]
            report = _conformance_report(
                "reference-graphite", 14, failed=1, skipped=1,
                signals=failed_signals, exit_code=1,
            )
            (reports / "reference-graphite.json").write_text(
                json.dumps(report), encoding="utf-8"
            )
            summary, title, markdown = watch.build_summary(
                reports, MANIFEST, run_url="https://example.invalid/run/2",
                run_id="2", commit="abc", date="2026-12-17",
            )
            self.assertTrue(summary["regression"])
            self.assertTrue(summary["needs_attention"])
            self.assertEqual(summary["overall"], "regression")
            self.assertTrue(title.startswith("[drift-watch] Nightly regression on 2026-12-17"))
            self.assertIn("reference-graphite", title)
            self.assertIn("plaintext-gauge", markdown)
            self.assertIn("value mismatch at offset -60", markdown)
            self.assertIn("series[0].points[0]", markdown)
            self.assertIn("expected: `42.0`; actual: `41.0`", markdown)

    def test_missing_report_is_regression(self) -> None:
        watch = _load_module()
        with tempfile.TemporaryDirectory() as directory:
            reports = Path(directory)
            _write_clean_reports(reports)
            (reports / "legacy-graphite-api.json").unlink()
            summary, title, markdown = watch.build_summary(
                reports, MANIFEST, date="2026-12-17"
            )
            self.assertTrue(summary["regression"])
            legacy = next(c for c in summary["checks"] if c["id"] == "legacy-graphite-api")
            self.assertEqual(legacy["status"], "missing")
            self.assertIn("legacy-graphite-api", title)
            self.assertIn("report not found", markdown)

    def test_go_carbon_parity_unexpected_diff_and_oracle_commit(self) -> None:
        watch = _load_module()
        with tempfile.TemporaryDirectory() as directory:
            reports = Path(directory)
            _write_clean_reports(reports)
            payload = json.loads((reports / "go-carbon-parity.json").read_text(encoding="utf-8"))
            payload["oracle_commit"] = "0" * 40
            payload["unexpected_differences"] = [
                {
                    "metric": "golden.gauge.cpu",
                    "kind": "oracle_subject_mismatch",
                    "counterexample": "tcp_plaintext_values: differs",
                }
            ]
            payload["summary"]["unexpected_differences"] = 1
            payload["summary"]["in_contract_failed"] = 1
            (reports / "go-carbon-parity.json").write_text(
                json.dumps(payload), encoding="utf-8"
            )
            summary, title, markdown = watch.build_summary(
                reports, MANIFEST, date="2026-12-17"
            )
            self.assertTrue(summary["regression"])
            parity = next(c for c in summary["checks"] if c["id"] == "go-carbon-parity")
            self.assertEqual(parity["status"], "failed")
            self.assertIn("unexpected difference", parity["error"])
            self.assertIn("manifest pins", parity["error"])
            self.assertIn("golden.gauge.cpu", markdown)
            self.assertIn("tcp_plaintext_values: differs", markdown)

    def test_carbon_relay_parity_failure_includes_log_excerpt(self) -> None:
        watch = _load_module()
        with tempfile.TemporaryDirectory() as directory:
            reports = Path(directory)
            _write_clean_reports(reports)
            (reports / "carbon-relay-parity.log").write_text(
                "running 12 tests\n"
                "test differential ... FAILED\n"
                "assertion `left == right` failed\n"
                "left: [1, 2]\n"
                "right: [1, 3]\n"
                "test result: FAILED. 11 passed; 1 failed\n",
                encoding="utf-8",
            )
            payload = json.loads(
                (reports / "carbon-relay-parity.json").read_text(encoding="utf-8")
            )
            payload["exit_code"] = 101
            (reports / "carbon-relay-parity.json").write_text(
                json.dumps(payload), encoding="utf-8"
            )
            summary, title, markdown = watch.build_summary(
                reports, MANIFEST, date="2026-12-17"
            )
            self.assertTrue(summary["regression"])
            relay = next(c for c in summary["checks"] if c["id"] == "carbon-relay-parity")
            self.assertEqual(relay["status"], "failed")
            self.assertIn("exited 101", relay["error"])
            self.assertIn("assertion `left == right` failed", markdown)
            self.assertIn("test differential ... FAILED", markdown)

    def test_pin_mismatch_sets_gate_without_conformance_regression(self) -> None:
        watch = _load_module()
        with tempfile.TemporaryDirectory() as directory:
            reports = Path(directory)
            _write_clean_reports(reports)
            payload = json.loads((reports / "oracle-pins.json").read_text(encoding="utf-8"))
            payload["status"] = "failed"
            payload["errors"] = ["target targets/legacy-graphite-api.json: stale commit"]
            (reports / "oracle-pins.json").write_text(json.dumps(payload), encoding="utf-8")
            summary, title, markdown = watch.build_summary(
                reports, MANIFEST, date="2026-12-17"
            )
            self.assertFalse(summary["regression"])
            self.assertTrue(summary["pin_mismatch"])
            self.assertTrue(summary["needs_attention"])
            self.assertEqual(summary["overall"], "regression")
            self.assertIn("oracle-pins", title)
            self.assertIn("stale commit", markdown)

    def test_component_pin_stale_report_sets_pin_mismatch(self) -> None:
        watch = _load_module()
        with tempfile.TemporaryDirectory() as directory:
            reports = Path(directory)
            _write_clean_reports(reports)
            payload = json.loads(
                (reports / "component-pins.json").read_text(encoding="utf-8")
            )
            payload["status"] = "failed"
            payload["errors"] = [
                "go-carbon-rs: stale pin: docker/go-carbon-rs.Dockerfile:GO_CARBON_RS_REF="
                + "a" * 40
                + " is 2 commit(s) behind reviewed main ("
                + "b" * 40
                + ")"
            ]
            (reports / "component-pins.json").write_text(
                json.dumps(payload), encoding="utf-8"
            )
            summary, title, markdown = watch.build_summary(
                reports, MANIFEST, date="2026-12-17"
            )
            self.assertFalse(summary["regression"])
            self.assertTrue(summary["pin_mismatch"])
            self.assertTrue(summary["needs_attention"])
            self.assertIn("component-pins", title)
            self.assertIn("stale pin", markdown)

    def test_adversarial_unexpected_divergence_is_regression(self) -> None:
        watch = _load_module()
        with tempfile.TemporaryDirectory() as directory:
            reports = Path(directory)
            _write_clean_reports(reports)
            payload = json.loads(
                (reports / "adversarial.json").read_text(encoding="utf-8")
            )
            payload["gate"] = {
                "status": "failed",
                "checked": 233,
                "unexpected_count": 1,
                "unexpected": [
                    {
                        "key": "cache:unexpected-divergence",
                        "component": "cache",
                        "id": "unexpected-divergence",
                        "verdict": "divergence",
                        "disposition": "divergence",
                        "reason": "divergence lacks an explicit tracked/deliberate disposition",
                    }
                ],
                "accepted": {
                    "tracked": 25,
                    "out-of-scope": 6,
                    "deliberate-out-of-scope": 1,
                },
            }
            (reports / "adversarial.json").write_text(
                json.dumps(payload), encoding="utf-8"
            )
            summary, title, markdown = watch.build_summary(
                reports, MANIFEST, date="2026-12-17"
            )
            self.assertTrue(summary["regression"])
            self.assertFalse(summary["pin_mismatch"])
            self.assertIn("adversarial", title)
            self.assertIn("unexpected divergence", markdown)
            self.assertIn("cache:unexpected-divergence", markdown)

    def test_upstream_drift_only_opens_issue_without_regression(self) -> None:
        watch = _load_module()
        with tempfile.TemporaryDirectory() as directory:
            reports = Path(directory)
            _write_clean_reports(reports)
            payload = json.loads((reports / "oracle-pins.json").read_text(encoding="utf-8"))
            drift = {
                "pin": "go-carbon",
                "upstream": "go-graphite/go-carbon",
                "pinned": "v0.19.1",
                "latest": "v0.20.0",
                "status": "newer",
                "detail": "upstream has newer stable tag v0.20.0 (pinned v0.19.1)",
            }
            payload["upstream"].append(drift)
            payload["upstream_drift"] = [drift]
            (reports / "oracle-pins.json").write_text(json.dumps(payload), encoding="utf-8")
            summary, title, markdown = watch.build_summary(
                reports, MANIFEST, date="2026-12-17"
            )
            self.assertFalse(summary["regression"])
            self.assertFalse(summary["pin_mismatch"])
            self.assertTrue(summary["upstream_drift"])
            self.assertTrue(summary["needs_attention"])
            self.assertEqual(summary["overall"], "drift")
            self.assertIn("Oracle pin drift on 2026-12-17: go-carbon", title)
            self.assertIn("v0.20.0", markdown)
            self.assertIn("explicit pin review", markdown)

    def test_cli_writes_summary_files(self) -> None:
        watch = _load_module()
        with tempfile.TemporaryDirectory() as directory:
            reports = Path(directory) / "reports"
            reports.mkdir()
            out = Path(directory) / "out"
            _write_clean_reports(reports)
            code = watch.main(
                [
                    "--reports-dir", str(reports),
                    "--out-dir", str(out),
                    "--manifest", str(MANIFEST),
                    "--run-url", "https://example.invalid/run/3",
                    "--run-id", "3",
                    "--commit", "abc",
                    "--date", "2026-12-17",
                ]
            )
            self.assertEqual(code, 0)
            for name in (
                "summary.json",
                "summary.md",
                "issue-title.txt",
                "issue-body.md",
            ):
                self.assertTrue((out / name).is_file(), name)
            summary = json.loads((out / "summary.json").read_text(encoding="utf-8"))
            self.assertEqual(summary["overall"], "pass")
            self.assertIn("passed", (out / "issue-title.txt").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
