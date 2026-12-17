from __future__ import annotations

import json
import os
import tempfile
import unittest
import urllib.parse
from pathlib import Path
from unittest.mock import patch

from conformance.errors import GoldenError, TargetConfigError
from conformance.target import load_target, preflight
from tests.helpers import serve_http

ROOT = Path(__file__).resolve().parents[1]


def _write_target(directory: Path, payload: dict) -> Path:
    path = directory / "target.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


class TargetTests(unittest.TestCase):
    def test_repository_targets_are_valid(self) -> None:
        reference = load_target(ROOT / "targets" / "reference-graphite.json")
        self.assertEqual(reference.profile, "graphite-web")
        self.assertIn("tags", reference.capabilities)
        self.assertIn("config.check", reference.capabilities)
        self.assertTrue(reference.lifecycle["compose_path"].is_file())

        clickhouse = load_target(ROOT / "targets" / "clickhouse-compose.json")
        self.assertEqual(clickhouse.capabilities, {"storage"})
        self.assertIn("metric_points", clickhouse.storage["queries"])

        rust = load_target(ROOT / "targets" / "rust-compose.example.json")
        self.assertEqual(rust.profile, "rust-compose")
        self.assertIn("storage", rust.capabilities)

        legacy = load_target(ROOT / "targets" / "legacy-graphite-api.example.json")
        self.assertEqual(legacy.profile, "graphite-api")
        self.assertNotIn("tags", legacy.capabilities)

    def test_unknown_capability_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = _write_target(
                Path(temp_dir),
                {"schema": 1, "name": "bad", "capabilities": ["unknown.capability"]},
            )
            with self.assertRaisesRegex(TargetConfigError, "unknown capabilities"):
                load_target(path)

    def test_config_check_requires_a_usable_placeholder(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            path = _write_target(
                Path(temp_dir),
                {
                    "schema": 1,
                    "name": "bad-config-check",
                    "capabilities": ["config.check"],
                    "config_check": {"command": ["go-carbon", "-check-config"]},
                },
            )
            with self.assertRaisesRegex(TargetConfigError, "must contain"):
                load_target(path)

    def test_render_preflight_adds_a_minimal_query(self) -> None:
        seen = {}

        def handler(method, path, headers, body):
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(path).query)
            seen.update(query)
            if "target" not in query:
                return 500, "missing target"
            return 200, []

        with tempfile.TemporaryDirectory() as temp_dir, serve_http(handler) as url:
            target = load_target(
                _write_target(
                    Path(temp_dir),
                    {
                        "schema": 1,
                        "name": "render-preflight",
                        "capabilities": ["render"],
                        "render": {"url": url + "/render", "style": "graphite"},
                    },
                )
            )
            preflight(target)
        self.assertEqual(seen["target"], ["gold.preflight.probe"])
        self.assertIn("from", seen)
        self.assertIn("until", seen)

    def test_storage_preflight_posts_select_one(self) -> None:
        requests = []

        def handler(method, path, headers, body):
            requests.append((method, path, headers, body))
            return 200, {"data": [{"1": 1}]}

        with tempfile.TemporaryDirectory() as temp_dir, serve_http(handler) as url:
            target = load_target(
                _write_target(
                    Path(temp_dir),
                    {
                        "schema": 1,
                        "name": "storage-preflight",
                        "capabilities": ["storage"],
                        "storage": {
                            "url": url,
                            "database": "graphite",
                            "user_env": "PREFLIGHT_CH_USER",
                            "password_env": "PREFLIGHT_CH_PASSWORD",
                            "queries": {
                                "metric_points": {"sql": "SELECT timestamp, value FROM graphite.metrics"}
                            },
                        },
                    },
                )
            )
            with patch.dict(
                os.environ,
                {"PREFLIGHT_CH_USER": "u", "PREFLIGHT_CH_PASSWORD": "p"},
                clear=False,
            ):
                preflight(target)
        method, path, headers, body = requests[0]
        self.assertEqual(method, "POST")
        self.assertEqual(body, b"SELECT 1 FORMAT JSON")
        self.assertEqual(headers.get("x-clickhouse-user"), "u")
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(path).query)
        self.assertEqual(query["database"], ["graphite"])

    def test_preflight_reports_unreachable_endpoint(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            target = load_target(
                _write_target(
                    Path(temp_dir),
                    {
                        "schema": 1,
                        "name": "unreachable",
                        "capabilities": ["ingest.plaintext"],
                        "carbon": {"plaintext": {"host": "127.0.0.1", "port": 1}},
                    },
                )
            )
            with self.assertRaisesRegex(GoldenError, "target preflight failed"):
                preflight(target)


if __name__ == "__main__":
    unittest.main()
