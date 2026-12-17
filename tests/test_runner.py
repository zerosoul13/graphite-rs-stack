from __future__ import annotations

import contextlib
import io
import json
import tempfile
import threading
import time
import unittest
import urllib.parse
from pathlib import Path
from typing import List, Optional

from conformance.cli import main
from conformance.errors import GoldenError
from conformance.runner import run_suite, select_signals
from conformance.fixtures import discover_signals
from tests.helpers import TcpSink, serve_http

ROOT = Path(__file__).resolve().parents[1]
NOW = 1700000400


def _write_signal(
    signals_dir: Path,
    signal_id: str,
    points: List[List[int]],
    requires: Optional[List[str]] = None,
) -> None:
    directory = signals_dir / signal_id
    directory.mkdir(parents=True, exist_ok=True)
    fixture = {
        "schema": 1,
        "id": signal_id,
        "title": "Runner test signal",
        "tags": ["test"],
        "steps": [
            {
                "action": "ingest",
                "protocol": "plaintext",
                "points": [{"metric": "m.runner", "offset": -60, "value": 5}],
            },
            {
                "action": "render",
                "id": "window",
                "targets": ["m.runner"],
                "from": -120,
                "until": 0,
            },
        ],
        "expected": None,
    }
    if requires:
        fixture["requires"] = requires
    fixture.pop("expected")
    expected = {
        "schema": 1,
        "signal": signal_id,
        "observations": {"window": {"series": [{"name": "m.runner", "points": points}]}},
    }
    (directory / "fixture.json").write_text(json.dumps(fixture), encoding="utf-8")
    (directory / "expected.json").write_text(json.dumps(expected), encoding="utf-8")


class RunnerTests(unittest.TestCase):
    def _stack(self):
        sink = TcpSink()
        stored = {}
        lock = threading.Lock()

        def handler(method, path, headers, body):
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(path).query)
            targets = query.get("target", [])
            from_ts = int(query["from"][0])
            until_ts = int(query["until"][0])
            with lock:
                series = []
                for target in targets:
                    points = [
                        [value, timestamp]
                        for timestamp, value in sorted(stored.get(target, {}).items())
                        if from_ts < timestamp <= until_ts
                    ]
                    if points:
                        series.append({"target": target, "datapoints": points})
            return 200, series

        received = []

        def ingest_loop():
            deadline = time.monotonic() + 5.0
            seen = 0
            while time.monotonic() < deadline:
                while len(sink.messages) > seen:
                    data = sink.messages[seen]
                    seen += 1
                    received.append(data)
                    with lock:
                        for line in data.decode("utf-8").splitlines():
                            parts = line.split()
                            if len(parts) != 3:
                                continue
                            metric, value, timestamp = parts
                            stored.setdefault(metric, {})[int(timestamp)] = float(value)
                time.sleep(0.01)

        thread = threading.Thread(target=ingest_loop, daemon=True)
        thread.start()
        return sink, stored, lock, received, handler, thread

    def test_run_suite_pass_fail_skip_and_report(self) -> None:
        sink, stored, lock, received, handler, thread = self._stack()
        try:
            with tempfile.TemporaryDirectory() as temp_dir, serve_http(handler) as render_url:
                root = Path(temp_dir)
                target_path = root / "target.json"
                target_path.write_text(
                    json.dumps(
                        {
                            "schema": 1,
                            "name": "runner-test",
                            "capabilities": ["ingest.plaintext", "render"],
                            "carbon": {
                                "plaintext": {"host": "127.0.0.1", "port": sink.port}
                            },
                            "render": {"url": render_url + "/render", "style": "graphite"},
                            "settle_seconds": 0.1,
                            "poll_timeout_seconds": 0.3,
                            "timebase": {"alignment_seconds": 600, "lookback_seconds": 0},
                        }
                    ),
                    encoding="utf-8",
                )
                signals_dir = root / "signals"
                _write_signal(signals_dir, "passing", [[-60, 5]])
                report_path = root / "reports" / "report.json"
                report, exit_code = run_suite(
                    target_path,
                    signals_dir,
                    report_path,
                    no_lifecycle=True,
                    now=NOW,
                )
                self.assertEqual(exit_code, 0)
                self.assertEqual(report["summary"]["passed"], 1)
                self.assertEqual(report["exit_code"], 0)
                self.assertEqual(report["signals"][0]["status"], "passed")
                self.assertTrue(report_path.is_file())
                self.assertEqual(json.loads(report_path.read_text())["signals"][0]["id"], "passing")
                self.assertTrue(received)

                _write_signal(signals_dir, "passing", [[-60, 99]])
                report, exit_code = run_suite(
                    target_path,
                    signals_dir,
                    root / "reports" / "failed.json",
                    no_lifecycle=True,
                    now=NOW,
                )
                self.assertEqual(exit_code, 1)
                self.assertEqual(report["summary"]["failed"], 1)
                failed = report["signals"][0]
                self.assertEqual(failed["status"], "failed")
                self.assertEqual(failed["observations"][0]["diffs"][0]["kind"], "value_mismatch")

                skip_target = root / "skip-target.json"
                skip_target.write_text(
                    json.dumps({"schema": 1, "name": "skip-target", "capabilities": []}),
                    encoding="utf-8",
                )
                skip_signals = root / "skip-signals"
                _write_signal(skip_signals, "skip-me", [[-60, 5]], requires=["ingest.pickle"])
                report, exit_code = run_suite(
                    skip_target,
                    skip_signals,
                    root / "reports" / "skip.json",
                    no_lifecycle=True,
                    now=NOW,
                )
                self.assertEqual(exit_code, 0)
                self.assertEqual(report["summary"]["skipped"], 1)
                self.assertEqual(report["signals"][0]["status"], "skipped")
        finally:
            sink.close()
            thread.join(timeout=1)

    def test_selection_errors_for_unknown_signal(self) -> None:
        signals = discover_signals(ROOT / "signals")
        with self.assertRaisesRegex(GoldenError, "unknown signal id"):
            select_signals(signals, ["does-not-exist"], None)
        selected = select_signals(signals, ["function-counter"], None)
        self.assertEqual([signal.id for signal in selected], ["function-counter"])
        tagged = select_signals(signals, None, ["pickle"])
        self.assertTrue(all("pickle" in signal.tags for signal in tagged))

    def test_cli_exit_codes_and_output(self) -> None:
        output = io.StringIO()
        errors = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
            code = main(["run", "--target", "/does/not/exist.json"])
        self.assertEqual(code, 2)
        self.assertIn("target configuration not found", errors.getvalue())

        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = main(
                [
                    "list",
                    "--target",
                    str(ROOT / "targets" / "reference-graphite.json"),
                    "--signals",
                    str(ROOT / "signals"),
                ]
            )
        self.assertEqual(code, 0)
        self.assertIn("APPLICABLE", output.getvalue())


if __name__ == "__main__":
    unittest.main()
