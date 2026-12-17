from __future__ import annotations

import importlib.util
import json
import os
import sys
import tempfile
import unittest
import urllib.parse
from pathlib import Path

from tests.helpers import TcpSink, serve_http

ROOT = Path(__file__).resolve().parents[1]


def _load_verify_module():
    scripts_dir = str(ROOT / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    path = ROOT / "scripts" / "verify.py"
    spec = importlib.util.spec_from_file_location("stack_verify", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class VerifyPrimingTests(unittest.TestCase):
    def test_prime_grafana_workload_sends_two_waves_and_waits_for_scrapes(self) -> None:
        verify = _load_verify_module()
        paths: list[tuple[str, str]] = []
        calls: dict[str, int] = {}

        def handler(method, path, headers, body):
            parsed = urllib.parse.urlsplit(path)
            paths.append((method, parsed.path))
            if parsed.path in ("/render", "/metrics/find"):
                return 200, []
            if parsed.path == "/api/v1/query":
                expression = urllib.parse.parse_qs(parsed.query)["query"][0]
                calls[expression] = calls.get(expression, 0) + 1
                return 200, {
                    "status": "success",
                    "data": {
                        "resultType": "vector",
                        "result": [
                            {
                                "metric": {},
                                "value": [0, str(calls[expression])],
                            }
                        ],
                    },
                }
            return 404, {"error": "not found"}

        sink = TcpSink()
        previous_port = os.environ.get("CARBON_PORT")
        os.environ["CARBON_PORT"] = str(sink.port)
        try:
            with serve_http(handler) as url:
                urls = {
                    "prometheus": url,
                    "graphite_web": url,
                    "graphite_api": url,
                }
                window = {"from": 1000, "until": 2000, "step": 60}
                verify.prime_grafana_workload(urls, window)
        finally:
            if previous_port is None:
                os.environ.pop("CARBON_PORT", None)
            else:
                os.environ["CARBON_PORT"] = previous_port

        render_calls = [path for _, path in paths if path == "/render"]
        find_calls = [path for _, path in paths if path == "/metrics/find"]
        self.assertGreaterEqual(len(render_calls), 4)
        self.assertGreaterEqual(len(find_calls), 2)
        self.assertTrue(calls)
        self.assertGreaterEqual(len(sink.messages), 2)
        for message in sink.messages:
            lines = message.decode("utf-8").strip().splitlines()
            self.assertEqual(len(lines), 3)
            self.assertTrue(lines[0].startswith("verify.grafana.workload."))


if __name__ == "__main__":
    unittest.main()
