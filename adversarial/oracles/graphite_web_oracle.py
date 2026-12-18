#!/usr/bin/env python3
"""Run the pinned graphite-web 1.1.10 render oracle in-process.

Modes:
  seed_query  seed a Whisper tree from `metrics`, register `tagged_names`, then
              answer `requests` (used for the API component).
  query_dir   query an existing Whisper tree at `whisper_dir` (written by the
              pinned go-carbon oracle) and answer `requests` (stack component).

Usage: python graphite_web_oracle.py --source-dir DIR --output FILE < payload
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

HERE = os.path.dirname(os.path.abspath(__file__))


def to_float(value) -> float:
    if isinstance(value, str):
        return float(value)
    return float(value)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source-dir", required=True, help="pinned graphite-web 1.1.10 source root")
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    payload = json.load(sys.stdin)

    mode = payload.get("mode", "seed_query")
    now = int(payload["now"])
    root = tempfile.mkdtemp(prefix="adversarial-graphite-web-")
    storage_dir = os.path.join(root, "storage")
    whisper_dir = payload.get("whisper_dir") if mode == "query_dir" else os.path.join(root, "whisper")
    conf_dir = os.path.join(root, "conf")
    for path in (
        os.path.join(storage_dir, "log", "webapp"),
        os.path.join(storage_dir, "lists"),
        conf_dir,
    ):
        os.makedirs(path, exist_ok=True)
    if mode != "query_dir":
        os.makedirs(whisper_dir, exist_ok=True)
    with open(os.path.join(conf_dir, "storage-schemas.conf"), "w", encoding="utf-8") as handle:
        handle.write("[default]\npattern = .*\nretentions = 60s:1h\n")
    with open(os.path.join(conf_dir, "storage-aggregation.conf"), "w", encoding="utf-8") as handle:
        handle.write("[default]\npattern = .*\nxFilesFactor = 0.5\naggregationMethod = average\n")
    with open(os.path.join(conf_dir, "carbon.conf"), "w", encoding="utf-8") as handle:
        handle.write("[cache]\nENABLE_UDP_LISTENER = False\n")

    os.environ["GW_STORAGE_DIR"] = storage_dir
    os.environ["GW_WHISPER_DIR"] = whisper_dir
    os.environ["GW_CONF_DIR"] = conf_dir
    os.environ["GRAPHITE_SETTINGS_MODULE"] = "gw_settings"
    os.environ["DJANGO_SETTINGS_MODULE"] = "graphite.settings"
    sys.path.insert(0, HERE)
    source_root = os.path.abspath(args.source_dir)
    webapp_dir = os.path.join(source_root, "webapp")
    if os.path.isdir(webapp_dir):
        source_root = webapp_dir
    sys.path.insert(0, source_root)
    try:
        import cairocffi  # noqa: F401
    except Exception:  # noqa: BLE001 - stub when native cairo is unavailable
        sys.modules["cairocffi"] = types.ModuleType("cairocffi")
        sys.modules["cairo"] = types.ModuleType("cairo")

    stdout_buffer = io.StringIO()
    with contextlib.redirect_stdout(stdout_buffer), contextlib.redirect_stderr(stdout_buffer):
        import whisper

        original_time = whisper.time
        seed_now = max(now, max(
            (int(point[0]) for metric in payload.get("metrics", []) for point in metric.get("points", [])),
            default=now,
        ) + 60)

        import django

        django.setup()
        from graphite.tags.utils import TaggedSeries

        if mode != "query_dir":
            whisper.time = types.SimpleNamespace(time=lambda: seed_now)
            try:
                for metric in payload.get("metrics", []):
                    if metric.get("invalid_tags"):
                        continue
                    name = metric["name"]
                    points = [(int(ts), to_float(value)) for ts, value in metric["points"]]
                    if not points:
                        continue
                    if ";" in name:
                        encoded = TaggedSeries.encode(name, sep=os.sep, hash_only=True)
                    else:
                        encoded = name.replace(".", os.sep)
                    path = os.path.join(whisper_dir, encoded + ".wsp")
                    os.makedirs(os.path.dirname(path), exist_ok=True)
                    min_ts = min(ts for ts, _ in points)
                    max_ts = max(ts for ts, _ in points)
                    retention = max(3600, ((max_ts + 3600 - min_ts + 59) // 60) * 60)
                    whisper.create(path, [(60, retention // 60)], xFilesFactor=0.5, aggregationMethod="average")
                    whisper.update_many(path, points)
            finally:
                whisper.time = original_time

        whisper.time = types.SimpleNamespace(time=lambda: now)
        import graphite.readers.whisper as web_reader

        web_reader.time = types.SimpleNamespace(time=lambda: now)
        web_reader.stat = lambda _path: types.SimpleNamespace(st_mtime=now)

        from django.core.management import call_command

        call_command("migrate", "tags", verbosity=0, interactive=False)
        from django.test import Client

        client = Client()
        for name in payload.get("tagged_names", []):
            client.post("/tags/tagSeries", {"path": name})

        results = {}
        for request in payload.get("requests", []):
            params = [(str(key), str(value)) for key, value in request.get("params", [])]
            if not any(key == "now" for key, _ in params):
                params.append(("now", str(now)))
            query = urllib.parse.urlencode(params, doseq=True)
            path = request.get("path", "/render")
            target = f"{path}?{query}" if query else path
            try:
                response = client.get(target)
            except Exception as error:  # noqa: BLE001 - match HTTP 500 from the real server
                results[request["id"]] = {
                    "status": 500,
                    "content_type": "text/plain",
                    "body": f"{type(error).__name__}: {error}",
                    "json": None,
                }
                continue
            content_type = response.get("Content-Type", "")
            raw = response.content.decode("utf-8", "replace")
            parsed = None
            if content_type.startswith("application/json"):
                try:
                    parsed = json.loads(raw)
                except ValueError:
                    parsed = None
            elif content_type.startswith("text/javascript") and "(" in raw and raw.endswith(")"):
                try:
                    parsed = json.loads(raw[raw.index("(") + 1 : -1])
                except ValueError:
                    parsed = None
            results[request["id"]] = {
                "status": response.status_code,
                "content_type": content_type,
                "body": raw,
                "json": parsed,
            }

    shutil.rmtree(root, ignore_errors=True)
    with open(args.output, "w", encoding="utf-8") as handle:
        json.dump({"results": results}, handle, indent=2, sort_keys=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
