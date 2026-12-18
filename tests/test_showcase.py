from __future__ import annotations

import json
import os
import pickle
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts" / "showcase"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import workload as W  # noqa: E402


class WorkloadTests(unittest.TestCase):
    def test_query_dataset_is_deterministic_and_complete(self) -> None:
        anchor = 1_800_000_000
        first = W.query_dataset(42, anchor)
        second = W.query_dataset(42, anchor)
        self.assertEqual(first, second)
        self.assertEqual(len(first), W.QUERY_HOSTS * len(W.QUERY_METRICS) * W.QUERY_SLOTS)
        timestamps = {row[2] for row in first}
        self.assertEqual(len(timestamps), W.QUERY_SLOTS)
        self.assertEqual(max(timestamps), anchor)
        self.assertEqual(
            min(timestamps), anchor - (W.QUERY_SLOTS - 1) * W.STEP_SECONDS
        )
        protocols = {row[3] for row in first}
        self.assertEqual(protocols, {"plaintext", "pickle"})
        self.assertEqual(len({(row[0], row[2]) for row in first}), len(first))

    def test_query_window_matches_contract_grid(self) -> None:
        anchor = 1_800_000_000
        window = W.query_window(anchor)
        self.assertEqual(window["until"], anchor)
        self.assertEqual(window["from"], window["first"] - W.STEP_SECONDS)
        self.assertEqual(
            window["first"], anchor - (W.QUERY_SLOTS - 1) * W.STEP_SECONDS
        )

    def test_ingest_dataset_is_unique_deterministic_and_mixed_protocol(self) -> None:
        anchor = 1_800_000_000
        rows, warmup = W.ingest_dataset(
            7,
            anchor,
            rate=100,
            warmup_seconds=1.0,
            measure_seconds=2.0,
            cardinality=10,
            pickle_ratio=0.2,
        )
        again, warmup_again = W.ingest_dataset(
            7,
            anchor,
            rate=100,
            warmup_seconds=1.0,
            measure_seconds=2.0,
            cardinality=10,
            pickle_ratio=0.2,
        )
        self.assertEqual(rows, again)
        self.assertEqual(warmup, 100)
        self.assertEqual(warmup, warmup_again)
        self.assertEqual(len(rows), 300)
        self.assertEqual(len({(m, ts) for m, _v, ts, _p in rows}), 300)
        protocols = [row[3] for row in rows]
        self.assertIn("plaintext", protocols)
        self.assertIn("pickle", protocols)
        self.assertEqual(protocols.count("pickle"), 60)
        self.assertLessEqual(max(ts for _m, _v, ts, _p in rows), anchor - W.STEP_SECONDS)

    def test_ingest_dataset_rejects_insufficient_cardinality(self) -> None:
        with self.assertRaises(ValueError):
            W.ingest_dataset(
                1,
                1_800_000_000,
                rate=100_000,
                warmup_seconds=1.0,
                measure_seconds=1.0,
                cardinality=2,
            )

    def test_pickle_frame_is_carbon_wire_format(self) -> None:
        frame = W.pickle_frame([("a.b", 1.5, 100), ("c.d", 2.0, 200)])
        length = struct.unpack("!L", frame[:4])[0]
        self.assertEqual(length, len(frame) - 4)
        payload = pickle.loads(frame[4:])
        self.assertEqual(payload, [("a.b", (100, 1.5)), ("c.d", (200, 2.0))])

    def test_golden_rows_match_fixture_shape(self) -> None:
        anchor = 1_800_000_000
        rows = W.golden_signal_rows(anchor)
        self.assertEqual(len(rows), 80)
        self.assertTrue(all(row[3] == "plaintext" for row in rows))

    def test_compare_render_payloads_detects_mismatches(self) -> None:
        left = [{"target": "a", "datapoints": [[1.0, 100], [None, 160]]}]
        right = [{"target": "a", "datapoints": [[1.0, 100], [None, 160]]}]
        match, diffs = W.compare_render_payloads(left, right)
        self.assertTrue(match)
        self.assertEqual(diffs, [])
        changed = [{"target": "a", "datapoints": [[1.1, 100], [None, 160]]}]
        match, diffs = W.compare_render_payloads(left, changed)
        self.assertFalse(match)
        self.assertTrue(diffs)

    def test_latency_summary_percentiles(self) -> None:
        summary = W.summarize_latencies([1.0, 2.0, 3.0, 4.0, 5.0])
        self.assertEqual(summary["count"], 5)
        self.assertEqual(summary["p50_ms"], 3.0)
        self.assertEqual(summary["min_ms"], 1.0)
        self.assertEqual(summary["max_ms"], 5.0)


class ShowcaseConfigTests(unittest.TestCase):
    def test_compose_overlay_pins_baseline_and_observability_services(self) -> None:
        overlay = (ROOT / "compose.showcase.yaml").read_text(encoding="utf-8")
        for token in (
            "baseline-go-carbon:",
            "baseline-graphite-web:",
            "baseline-graphite-web-exporter:",
            "alloy:",
            "loki:",
            "grafana/alloy:v1.23.0",
            "grafana/loki:3.7.11",
            "brownfield/go-carbon-baseline:0.19.1",
            "brownfield/graphite-web-baseline:1.1.10",
        ):
            self.assertIn(token, overlay)
        base = (ROOT / "compose.yaml").read_text(encoding="utf-8")
        self.assertIn("--web.enable-remote-write-receiver", base)
        self.assertIn("PROMETHEUS_CONFIG", base)
        self.assertIn("GRAFANA_PROVISIONING_DIR", base)

    def test_alloy_config_has_required_collectors(self) -> None:
        text = (ROOT / "deploy/showcase/alloy/config.alloy").read_text(encoding="utf-8")
        for token in (
            "prometheus.exporter.unix",
            "prometheus.exporter.process",
            "prometheus.exporter.cadvisor",
            "prometheus.scrape",
            "prometheus.remote_write",
            "loki.source.docker",
            "loki.write",
            "alloy-container-logs",
        ):
            self.assertIn(token, text)
        for job in (
            "alloy-host",
            "alloy-processes",
            "alloy-containers",
            "alloy-rust-stack",
            "alloy-whisper-stack",
        ):
            self.assertIn(job, text)

    def test_showcase_prometheus_has_all_expected_jobs(self) -> None:
        text = (ROOT / "deploy/showcase/prometheus/prometheus.yml").read_text(
            encoding="utf-8"
        )
        for job in (
            "prometheus",
            "carbon-relay-rs",
            "go-carbon-rs",
            "graphite-api-rs",
            "clickhouse",
            "graphite-web",
            "grafana",
            "baseline-go-carbon",
            "baseline-graphite-web",
            "alloy",
            "loki",
        ):
            self.assertIn(f"job_name: {job}\n", text)

    def test_showcase_dashboard_is_valid_and_covers_comparison_panels(self) -> None:
        path = ROOT / "deploy/showcase/grafana/dashboards/loadtest-showcase.json"
        dashboard = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(dashboard["uid"], "loadtest-showcase")
        panels = dashboard["panels"]
        titles = " ".join(panel.get("title", "").lower() for panel in panels)
        for needle in (
            "ingest throughput",
            "latency p50",
            "latency p95",
            "latency p99",
            "process cpu",
            "rss",
            "disk i/o",
            "clickhouse",
            "error",
            "queue",
            "logs",
            "alloy",
        ):
            self.assertIn(needle, titles)
        non_rows = [panel for panel in panels if panel.get("type") != "row"]
        self.assertGreaterEqual(len(non_rows), 20)
        for panel in non_rows:
            self.assertTrue(panel.get("targets"), panel.get("title"))
            for target in panel["targets"]:
                datasource = target.get("datasource") or panel.get("datasource")
                self.assertIn(datasource.get("type"), ("prometheus", "loki"))


class WhisperVerifyTests(unittest.TestCase):
    def test_clean_mode_removes_only_matching_prefix(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "whisper"
            (root / "golden" / "counter").mkdir(parents=True)
            (root / "showcase" / "host01").mkdir(parents=True)
            target = root / "golden" / "counter" / "requests.wsp"
            other = root / "showcase" / "host01" / "cpu.wsp"
            target.write_bytes(b"x")
            other.write_bytes(b"y")
            result = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPTS / "whisper_verify.py"),
                    "--clean",
                    "--root",
                    str(root),
                    "--prefix",
                    "golden.",
                ],
                capture_output=True,
                text=True,
                timeout=20,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            payload = json.loads(result.stdout)
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["removed_files"], 1)
            self.assertFalse(target.exists())
            self.assertTrue(other.exists())

    def test_count_mode_applies_window_filter_with_padding(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "whisper"
            (root / "golden").mkdir(parents=True)
            (root / "golden" / "metric.wsp").write_bytes(b"x")
            stub_dir = Path(temp) / "stubs"
            stub_dir.mkdir()
            (stub_dir / "whisper.py").write_text(
                "def fetch(path, start, end):\n"
                "    return ((990, 1230, 60), [1.0, 2.0, 3.0, 4.0])\n",
                encoding="utf-8",
            )
            env = os.environ.copy()
            env["PYTHONPATH"] = str(stub_dir)
            result = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPTS / "whisper_verify.py"),
                    "--root",
                    str(root),
                    "--prefix",
                    "golden.",
                    "--start",
                    "1000",
                    "--end",
                    "1060",
                ],
                capture_output=True,
                text=True,
                env=env,
                timeout=20,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            payload = json.loads(result.stdout)
            self.assertEqual(payload["files"], 1)
            # Points at 990 and 1110/1170 fall outside [1000, 1060); only 1050 counts.
            self.assertEqual(payload["points"], 1)


if __name__ == "__main__":
    unittest.main()
