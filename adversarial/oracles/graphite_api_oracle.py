#!/usr/bin/env python3
"""Run the pinned graphite-api 1.1.3 oracle in-process against a request corpus.

Usage:
  python graphite_api_oracle.py --oracle-dir DIR --output FILE < payload.json

The payload is a JSON object with `now`, `metrics` (name/points), and
`requests` (id/params). Output is JSON: `{"results": {id: response}}`.
The oracle checkout and its Python dependencies are supplied by the caller;
this adapter pins the oracle's clock and file mtimes to `now` so responses are
deterministic, and stubs `cairocffi` because JSON rendering never touches Cairo.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import types
import urllib.parse


def install_cairo_stubs() -> None:
    try:
        import cairocffi  # noqa: F401
    except Exception:  # noqa: BLE001 - stub when native cairo is unavailable
        sys.modules["cairocffi"] = types.ModuleType("cairocffi")
        sys.modules["cairo"] = types.ModuleType("cairo")


def to_float(value) -> float:
    if isinstance(value, str):
        return float(value)
    return float(value)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--oracle-dir", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    payload = json.load(sys.stdin)

    install_cairo_stubs()
    sys.path.insert(0, os.path.abspath(args.oracle_dir))

    data_dir = tempfile.mkdtemp(prefix="adversarial-graphite-api-")
    whisper_dir = os.path.join(data_dir, "whisper")
    os.makedirs(whisper_dir)
    config_path = os.path.join(data_dir, "graphite-api.yaml")
    with open(config_path, "w", encoding="utf-8") as handle:
        handle.write(
            "finders:\n"
            "  - graphite_api.finders.whisper.WhisperFinder\n"
            "whisper:\n"
            "  directories:\n"
            f"    - {whisper_dir}\n"
            "time_zone: UTC\n"
            "logging:\n"
            "  version: 1\n"
            "  disable_existing_loggers: true\n"
            "  handlers:\n"
            "    quiet:\n"
            "      class: logging.NullHandler\n"
            "  loggers:\n"
            "    graphite_api:\n"
            "      handlers: [quiet]\n"
            "      propagate: false\n"
            "      level: CRITICAL\n"
        )
    os.environ["GRAPHITE_API_CONFIG"] = config_path

    stdout_buffer = io.StringIO()
    with contextlib.redirect_stdout(stdout_buffer), contextlib.redirect_stderr(stdout_buffer):
        import graphite_api.utils as oracle_utils

        # Flask 3 raises 415 from request.get_json() without a JSON content type;
        # graphite-api was written for Flask 0.x where it returned None.
        oracle_utils.request_json = lambda: None

        from graphite_api._vendor import whisper

        now = int(payload["now"])
        seed_now = max(now, max(
            (int(point[0]) for metric in payload.get("metrics", []) for point in metric.get("points", [])),
            default=now,
        ) + 60)
        original_time = whisper.time
        whisper.time = types.SimpleNamespace(time=lambda: seed_now)
        try:
            for metric in payload.get("metrics", []):
                if metric.get("invalid_tags") or metric.get("tagged"):
                    continue
                points = [(int(ts), to_float(value)) for ts, value in metric["points"]]
                if not points:
                    continue
                min_ts = min(ts for ts, _ in points)
                max_ts = max(ts for ts, _ in points)
                retention = max(3600, ((max_ts + 3600 - min_ts + 59) // 60) * 60)
                path = os.path.join(whisper_dir, metric["name"].replace(".", os.sep) + ".wsp")
                os.makedirs(os.path.dirname(path), exist_ok=True)
                whisper.create(path, [(60, retention // 60)], xFilesFactor=0.5, aggregationMethod="average")
                whisper.update_many(path, points)
        finally:
            whisper.time = original_time

        # Pin the reader clock to the corpus reference `now`.
        whisper.time = types.SimpleNamespace(time=lambda: now)
        from graphite_api.app import app

        client = app.test_client()
        results = {}
        for request in payload.get("requests", []):
            params = [(str(key), str(value)) for key, value in request.get("params", [])]
            if not any(key == "now" for key, _ in params):
                params.append(("now", str(now)))
            query = urllib.parse.urlencode(params, doseq=True)
            path = request.get("path", "/render")
            target = f"{path}?{query}" if query else path
            response = client.get(target)
            content_type = response.headers.get("Content-Type", "")
            raw_bytes = response.get_data()
            try:
                raw = raw_bytes.decode("utf-8")
            except UnicodeDecodeError:
                # Binary render formats (for example a PNG fallback for an
                # unknown format) are recorded losslessly as latin-1 text;
                # only status parity is scored for non-JSON responses.
                raw = raw_bytes.decode("latin-1")
            parsed = None
            if content_type.startswith("application/json") or content_type.startswith("text/javascript"):
                text = raw
                if content_type.startswith("text/javascript") and "(" in text and text.endswith(")"):
                    text = text[text.index("(") + 1 : -1]
                try:
                    parsed = json.loads(text)
                except ValueError:
                    parsed = None
            results[request["id"]] = {
                "status": response.status_code,
                "content_type": content_type,
                "body": raw,
                "json": parsed,
            }

    shutil.rmtree(data_dir, ignore_errors=True)
    with open(args.output, "w", encoding="utf-8") as handle:
        json.dump({"results": results}, handle, indent=2, sort_keys=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
