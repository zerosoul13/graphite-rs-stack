#!/usr/bin/env python3
"""Adversarial oracle-vs-Rust parity runner.

Runs a hostile, deterministic corpus against the pinned oracles and the Rust
drop-in binaries, compares normalized observables, and writes one evidence
artifact. Standard library only; oracle Python dependencies are supplied by
the caller (see adversarial/README.md).

Example (local pinned binaries):
  python3 adversarial/run.py --components all \
      --oracle-bin-dir /path/to/oracle/bins \
      --graphite-api-oracle-dir /path/to/graphite-api-1.1.3 \
      --graphite-web-src /path/to/graphite-web-1.1.10 \
      --python-api /path/to/graphite-api-venv/bin/python \
      --python-web /path/to/python3.9 \
      --python-web-site-packages /path/to/graphite-web-venv/lib/python3.9/site-packages \
      --go-carbon-rs /path/to/go-carbon-rs \
      --graphite-api-rs /path/to/graphite-api \
      --carbon-relay-rs /path/to/carbon-relay \
      --clickhouse-url http://127.0.0.1:8123 \
      --output reports/adversarial.json
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import json
import math
import os
import re
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
STACK_ROOT = ROOT.parent


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------

def free_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def wait_port(port: int, timeout: float = 10.0) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        try:
            sock = socket.create_connection(("127.0.0.1", port), 0.2)
            sock.close()
            return True
        except OSError:
            time.sleep(0.05)
    return False


def wait_http(url: str, timeout: float = 10.0) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        try:
            with urllib.request.urlopen(url, timeout=1) as response:
                if response.status < 500:
                    return True
        except Exception:  # noqa: BLE001
            time.sleep(0.1)
    return False


def ch_query(url: str, sql: str, body: bytes | None = None) -> str:
    data = (sql if body is None else body)
    headers = {"Content-Type": "text/plain; charset=utf-8"}
    user = os.environ.get("CLICKHOUSE_USER")
    password = os.environ.get("CLICKHOUSE_PASSWORD")
    if user:
        headers["X-ClickHouse-User"] = user
    if password:
        headers["X-ClickHouse-Key"] = password
    request = urllib.request.Request(
        url + "/",
        data=data.encode() if isinstance(data, str) else data,
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as error:
        raise RuntimeError(f"ClickHouse HTTP {error.code}: {error.read().decode('utf-8', 'replace')[:500]}") from error


def terminate(process: subprocess.Popen, timeout: float = 10.0) -> None:
    if process.poll() is not None:
        return
    try:
        process.send_signal(signal.SIGTERM)
    except OSError:
        pass
    try:
        process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def load_corpus(name: str) -> dict:
    return json.loads((ROOT / "corpus" / f"{name}.json").read_text(encoding="utf-8"))


def load_dispositions(path: Path | None = None) -> dict:
    resolved = path or (ROOT / "dispositions.json")
    if not resolved.exists():
        return {}
    return json.loads(resolved.read_text(encoding="utf-8"))


def oracle_pin_metadata(path: Path | None = None) -> dict[str, str]:
    """Build evidence oracle_pins from the pinned manifest (DEF-013).

    oracles/pins.json is the source of truth; pin strings are never
    hand-copied into the runner.
    """
    resolved = path or (STACK_ROOT / "oracles" / "pins.json")
    manifest = json.loads(resolved.read_text(encoding="utf-8"))
    pins = manifest.get("pins")
    if not isinstance(pins, dict) or not pins:
        raise ValueError(f"{resolved}: manifest has no pins")
    metadata: dict[str, str] = {}
    for name, pin in pins.items():
        if not isinstance(pin, dict):
            raise ValueError(f"{resolved}: pin {name!r} must be an object")
        version = pin.get("version")
        commit = pin.get("commit")
        if not isinstance(version, str) or not version:
            raise ValueError(f"{resolved}: pin {name!r} has no version")
        if not isinstance(commit, str) or len(commit) < 7:
            raise ValueError(f"{resolved}: pin {name!r} has no commit")
        metadata[name] = f"{version} ({commit[:7]})"
    return metadata


_PLACEHOLDER = re.compile(r"\{(BASE|NOW_FLOOR|NOW)\}([+-]\d+)?")


def substitute(text: str, base: int, now_floor: int, now: int | None = None) -> str:
    now_value = now_floor if now is None else now
    values = {"BASE": base, "NOW_FLOOR": now_floor, "NOW": now_value}

    def replace(match: re.Match) -> str:
        value = values[match.group(1)]
        if match.group(2):
            value += int(match.group(2))
        return str(value)

    text = _PLACEHOLDER.sub(replace, text)
    for count in (251, 252, 4096, 4097):
        text = text.replace(f"{{X{count}}}", "x" * count)
    return text


def materialize_params(params: dict, base: int, now: int) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    for key, value in params.items():
        values = value if isinstance(value, list) else [value]
        for item in values:
            if isinstance(item, str) and "@" in item:
                text = item
                for token, number in (("@BASE", base), ("@NOW_FLOOR", now), ("@NOW", now)):
                    pattern = re.compile(re.escape(token) + r"([+-]\d+)?")
                    text = pattern.sub(lambda m, n=number: str(n + (int(m.group(1)) if m.group(1) else 0)), text)
                pairs.append((str(key), text))
            else:
                pairs.append((str(key), str(item)))
    return pairs


def to_float(value):
    if isinstance(value, str):
        return float(value)
    return float(value)


def value_norm(value):
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return value
    if not math.isfinite(number):
        return None
    return number


# ---------------------------------------------------------------------------
# API component
# ---------------------------------------------------------------------------

def seed_clickhouse_api(url: str, database: str, dataset: list[dict]) -> None:
    ch_query(url, f"DROP DATABASE IF EXISTS {database} SYNC")
    ch_query(url, f"CREATE DATABASE {database}")
    ch_query(
        url,
        f"CREATE TABLE {database}.metrics ("
        "metric String, value Float64, timestamp DateTime('UTC'), "
        "received_at DateTime64(3,'UTC') DEFAULT now64(3)) "
        "ENGINE=ReplacingMergeTree(received_at) PARTITION BY toYYYYMM(timestamp) "
        "ORDER BY (metric, timestamp)",
    )
    rows = []
    for metric in dataset:
        for timestamp, value in metric["points"]:
            v = float(value) if not isinstance(value, str) else float(value)
            rows.append(f"{metric['name']}\t{v!r}\t{int(timestamp)}")
    # TSV accepts nan/inf tokens and semicolons in metric names.
    body = "INSERT INTO %s.metrics (metric,value,timestamp) FORMAT TSV\n%s\n" % (
        database,
        "\n".join(rows),
    )
    ch_query(url, body)


def run_oracle_adapter(
    python: str,
    script: Path,
    payload: dict,
    extra_args: list[str] | None = None,
    env_extra: dict | None = None,
) -> dict:
    temp_in = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False)
    temp_out = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False)
    temp_in.write(json.dumps(payload))
    temp_in.close()
    temp_out.close()
    env = os.environ.copy()
    if env_extra:
        env.update(env_extra)
    command = [python, str(script), *(extra_args or []), "--output", temp_out.name]
    try:
        with open(temp_in.name, "rb") as stdin_handle:
            result = subprocess.run(command, stdin=stdin_handle, capture_output=True, env=env, timeout=180)
        if result.returncode != 0:
            raise RuntimeError(
                f"oracle adapter {script.name} failed ({result.returncode}): "
                f"{result.stderr.decode('utf-8', 'replace')[-2000:]}"
            )
        return json.loads(Path(temp_out.name).read_text(encoding="utf-8"))["results"]
    finally:
        for path in (temp_in.name, temp_out.name):
            with contextlib.suppress(OSError):
                os.unlink(path)


def render_series(response: dict, profile: str) -> dict:
    """Normalize a render response into comparable series."""
    result = {
        "status": response.get("status"),
        "series": None,
        "tags_match": None,
        "error": None,
    }
    data = response.get("json")
    if result["status"] != 200:
        return result
    if not isinstance(data, list):
        result["error"] = "200 response is not a JSON list"
        return result
    series = []
    for item in data:
        if not isinstance(item, dict):
            result["error"] = "series entry is not an object"
            return result
        name = item.get("target")
        points = item.get("datapoints")
        if name is None or not isinstance(points, list):
            result["error"] = "series missing target/datapoints"
            return result
        normalized_points = []
        for point in points:
            if not isinstance(point, (list, tuple)) or len(point) != 2:
                result["error"] = "malformed datapoint"
                return result
            normalized_points.append((int(point[1]), value_norm(point[0])))
        series.append({
            "name": name,
            "points": normalized_points,
            "tags": item.get("tags") if isinstance(item.get("tags"), dict) else None,
        })
    series.sort(key=lambda item: item["name"])
    result["series"] = series
    return result


def series_equal(left: list | None, right: list | None, check_tags: bool) -> tuple[bool, bool | None]:
    if left is None or right is None:
        return False, None
    if len(left) != len(right):
        return False, None
    tags_match = True
    for a, b in zip(left, right):
        if a["name"] != b["name"] or len(a["points"]) != len(b["points"]):
            return False, None
        for (ts_a, value_a), (ts_b, value_b) in zip(a["points"], b["points"]):
            if ts_a != ts_b:
                return False, None
            if value_a is None or value_b is None:
                if value_a is not value_b:
                    return False, None
            elif not math.isclose(value_a, value_b, rel_tol=1e-6, abs_tol=1e-6):
                return False, None
        if a["tags"] != b["tags"]:
            tags_match = False
    if check_tags and not tags_match:
        return False, False
    return True, tags_match


def compare_render_case(
    oracle_response: dict,
    subject_response: dict,
    profile: str,
    check_tags: bool,
    out_of_scope: bool,
) -> dict:
    oracle_norm = render_series(oracle_response, profile)
    subject_norm = render_series(subject_response, profile)
    status_match = oracle_norm["status"] == subject_norm["status"]
    tags_match = None
    if not status_match:
        verdict = "divergence"
        detail = f"status {oracle_norm['status']} vs {subject_norm['status']}"
    elif oracle_norm["status"] != 200:
        verdict = "pass"
        detail = "both error responses"
    elif oracle_norm["error"] or subject_norm["error"]:
        verdict = "divergence"
        detail = f"parse error oracle={oracle_norm['error']} subject={subject_norm['error']}"
    else:
        matched, tags_match = series_equal(
            oracle_norm["series"], subject_norm["series"], check_tags
        )
        verdict = "pass" if matched else "divergence"
        detail = "series match" if matched else (
            "tags map differs" if tags_match is False and series_equal(
                oracle_norm["series"], subject_norm["series"], False
            )[0] else "series or values differ"
        )
    if out_of_scope:
        disposition = "out-of-scope"
    else:
        disposition = "pass" if verdict == "pass" else "divergence"
    return {
        "verdict": verdict,
        "disposition": disposition,
        "status_match": status_match,
        "tags_match": tags_match,
        "detail": detail,
    }


def run_api(args: argparse.Namespace) -> dict:
    corpus = load_corpus("api")
    base = int(corpus["base"])
    now = int(corpus["now"])
    database = "adversarial_api"
    dataset = [
        {
            **metric,
            "points": [[base + int(offset), value] for offset, value in metric["points"]],
        }
        for metric in corpus["dataset"]
    ]
    seed_clickhouse_api(args.clickhouse_url, database, dataset)

    cases = corpus["cases"]
    requests_payload = []
    for case in cases:
        pairs = materialize_params(case["params"], base, now)
        if not any(key == "now" for key, _ in pairs):
            pairs.append(("now", str(now)))
        requests_payload.append({"id": case["id"], "params": pairs})

    oracle_web = run_oracle_adapter(
        args.python_web,
        ROOT / "oracles" / "graphite_web_oracle.py",
        {
            "mode": "seed_query",
            "base": base,
            "now": now,
            "metrics": dataset,
            "tagged_names": [m["name"] for m in dataset if m.get("tagged")],
            "requests": requests_payload,
        },
        extra_args=["--source-dir", args.graphite_web_src],
        env_extra={"PYTHONPATH": args.python_web_site_packages},
    )
    oracle_legacy = run_oracle_adapter(
        args.python_api,
        ROOT / "oracles" / "graphite_api_oracle.py",
        {
            "base": base,
            "now": now,
            "metrics": dataset,
            "requests": requests_payload,
        },
        extra_args=["--oracle-dir", args.graphite_api_oracle_dir],
    )

    servers = {}
    for profile in ("graphite-web", "graphite-api"):
        port = free_port()
        env = os.environ.copy()
        env.update({
            "CLICKHOUSE_URL": args.clickhouse_url,
            "CLICKHOUSE_DATABASE": database,
            "CLICKHOUSE_TABLE": "metrics",
            "CLICKHOUSE_USER": os.environ.get("CLICKHOUSE_USER", "default"),
            "CLICKHOUSE_PASSWORD": os.environ.get("CLICKHOUSE_PASSWORD", ""),
            "HTTP_ADDR": f"127.0.0.1:{port}",
            "PROMETHEUS_ADDR": "",
            "GRAPHITE_API_PROFILE": profile,
        })
        log = tempfile.NamedTemporaryFile("w", suffix=".log", delete=False)
        process = subprocess.Popen(
            [args.graphite_api_rs], stdout=log, stderr=subprocess.STDOUT, env=env
        )
        if not wait_http(f"http://127.0.0.1:{port}/healthz", timeout=10):
            terminate(process)
            log.close()
            raise RuntimeError(f"graphite-api-rs ({profile}) did not start: {Path(log.name).read_text()[-1000:]}")
        servers[profile] = (process, port, log)

    results = []
    try:
        for case in cases:
            profiles = case.get("profiles", ["graphite-web", "graphite-api"])
            pairs = materialize_params(case["params"], base, now)
            if not any(key == "now" for key, _ in pairs):
                pairs.append(("now", str(now)))
            for profile in profiles:
                if profile == "graphite-web":
                    oracle_response = oracle_web[case["id"]]
                else:
                    oracle_response = oracle_legacy[case["id"]]
                process, port, _log = servers[profile]
                query = urllib.parse.urlencode(pairs, doseq=True)
                url = f"http://127.0.0.1:{port}/render?{query}"
                try:
                    with urllib.request.urlopen(url, timeout=30) as response:
                        body = response.read().decode("utf-8", "replace")
                        status = response.status
                        content_type = response.headers.get("Content-Type", "")
                except urllib.error.HTTPError as error:
                    body = error.read().decode("utf-8", "replace")
                    status = error.code
                    content_type = error.headers.get("Content-Type", "")
                subject_response = {"status": status, "content_type": content_type, "body": body}
                try:
                    subject_response["json"] = json.loads(body)
                except ValueError:
                    subject_response["json"] = None
                comparison = compare_render_case(
                    oracle_response,
                    subject_response,
                    profile,
                    check_tags=(profile == "graphite-web"),
                    out_of_scope=bool(case.get("out_of_scope")),
                )
                results.append({
                    "id": case["id"],
                    "profile": profile,
                    "input": {"params": [list(pair) for pair in pairs]},
                    "oracle": {
                        "status": oracle_response.get("status"),
                        "content_type": oracle_response.get("content_type"),
                        "body": oracle_response.get("body"),
                    },
                    "rust": {
                        "status": status,
                        "content_type": content_type,
                        "body": body,
                    },
                    "verdict": comparison["verdict"],
                    "disposition": comparison["disposition"],
                    "detail": comparison["detail"],
                    "tags_match": comparison["tags_match"],
                    "note": case.get("note"),
                })
    finally:
        for process, _port, log in servers.values():
            terminate(process)
            log.close()
            with contextlib.suppress(OSError):
                os.unlink(log.name)
        with contextlib.suppress(Exception):
            ch_query(args.clickhouse_url, f"DROP DATABASE IF EXISTS {database} SYNC")
    return {"cases": results}


# ---------------------------------------------------------------------------
# Cache component
# ---------------------------------------------------------------------------

def cache_config(
    schema_path: Path,
    whisper_dir: Path,
    tags_dir: Path,
    tcp_port: int,
    pickle_port: int,
    extra: str,
) -> str:
    return f'''[common]
user = ""
max-cpu = 1
metric-interval = "1m0s"
metric-endpoint = "local"
[whisper]
enabled = true
data-dir = "{whisper_dir}"
schemas-file = "{schema_path}"
workers = 1
max-updates-per-second = 0
sparse-create = false
physical-size-factor = 0.75
flock = false
compressed = false
hash-filenames = false
remove-empty-file = false
online-migration = false
[cache]
max-size = 1000000
write-strategy = "max"
bloom-size = 0
[udp]
listen = "127.0.0.1:{tcp_port}"
enabled = true
buffer-size = 0
[tcp]
listen = "127.0.0.1:{tcp_port}"
enabled = true
buffer-size = 0
[pickle]
listen = "127.0.0.1:{pickle_port}"
max-message-size = 67108864
enabled = true
buffer-size = 0
[tags]
enabled = true
tagdb-url = "http://127.0.0.1:1"
local-dir = "{tags_dir}"
tagdb-timeout = "50ms"
[carbonlink]
enabled = false
[grpc]
enabled = false
[carbonserver]
enabled = false
[dump]
enabled = false
[pprof]
listen = "127.0.0.1:0"
enabled = false
[prometheus]
enabled = false
endpoint = "/metrics"
[[logging]]
logger = ""
file = "stdout"
level = "error"
encoding = "console"
{extra}
'''


def run_cache(args: argparse.Namespace) -> dict:
    corpus = load_corpus("cache")
    reference_now = int(time.time())
    now_floor = reference_now - reference_now % 60
    base = now_floor - 600

    all_lines = []
    for case in corpus["cases"]:
        for line in case["lines"]:
            all_lines.append(substitute(line, base, now_floor, reference_now))
    payload = ("\n".join(all_lines) + "\n").encode("utf-8", "surrogateescape")

    work = Path(tempfile.mkdtemp(prefix="adversarial-cache-"))
    oracle_dir = work / "oracle"
    subject_dir = work / "subject"
    (oracle_dir / "whisper").mkdir(parents=True)
    (oracle_dir / "tags").mkdir(parents=True)
    subject_dir.mkdir(parents=True)
    schema_text = corpus["schema"]
    for directory in (oracle_dir, subject_dir):
        (directory / "storage-schemas.conf").write_text(schema_text, encoding="utf-8")
    oracle_tcp, oracle_pickle = free_port(), free_port()
    subject_tcp, subject_pickle = free_port(), free_port()
    database = f"adversarial_cache_{os.getpid()}_{int(time.time()) % 1000000}"
    ch_query(args.clickhouse_url, f"DROP DATABASE IF EXISTS {database} SYNC")
    ch_query(args.clickhouse_url, f"CREATE DATABASE {database}")
    oracle_conf = cache_config(
        oracle_dir / "storage-schemas.conf",
        oracle_dir / "whisper",
        oracle_dir / "tags",
        oracle_tcp,
        oracle_pickle,
        "",
    )
    extra = f'''[clickhouse]
url = "{args.clickhouse_url}"
database = "{database}"
table = "metrics"
batch-size = 1000
flush-interval = "100ms"
timeout = "5s"
connect-retries = 10
connect-retry-interval = "100ms"
ttl = "0s"
auto-migrate = true
'''
    subject_conf = cache_config(
        subject_dir / "storage-schemas.conf",
        oracle_dir / "whisper",
        oracle_dir / "tags",
        subject_tcp,
        subject_pickle,
        extra,
    )
    (oracle_dir / "go-carbon.conf").write_text(oracle_conf, encoding="utf-8")
    (subject_dir / "go-carbon.conf").write_text(subject_conf, encoding="utf-8")
    oracle_log = open(oracle_dir / "oracle.log", "w", encoding="utf-8")
    subject_log = open(subject_dir / "subject.log", "w", encoding="utf-8")
    processes = []
    try:
        oracle = subprocess.Popen(
            [str(args.oracle_bin_dir / "go-carbon"), "-config", str(oracle_dir / "go-carbon.conf")],
            stdout=oracle_log,
            stderr=subprocess.STDOUT,
        )
        subject = subprocess.Popen(
            [args.go_carbon_rs, "-config", str(subject_dir / "go-carbon.conf")],
            stdout=subject_log,
            stderr=subprocess.STDOUT,
        )
        processes = [oracle, subject]
        for port in (oracle_tcp, oracle_pickle, subject_tcp, subject_pickle):
            if not wait_port(port, 12):
                raise RuntimeError(f"go-carbon listener {port} did not start")
        for port in (oracle_tcp, subject_tcp):
            sock = socket.create_connection(("127.0.0.1", port), 5)
            sock.sendall(payload)
            sock.close()
        time.sleep(1.5)
        # Wait for ClickHouse rows and Whisper files to stabilize.
        deadline = time.time() + 15
        last = None
        stable = 0
        while time.time() < deadline:
            time.sleep(0.25)
            try:
                rows = ch_query(args.clickhouse_url, f"SELECT count() FROM {database}.metrics FINAL").strip()
            except Exception:  # noqa: BLE001
                rows = "0"
            files = sum(
                1 for _, _, names in os.walk(oracle_dir / "whisper") for name in names if name.endswith(".wsp")
            )
            if (rows, files) == last:
                stable += 1
            else:
                stable = 0
                last = (rows, files)
            if stable >= 4 and time.time() > deadline - 14:
                break
        time.sleep(1.0)
        for process in processes:
            terminate(process)
        processes = []
        oracle_log.close()
        subject_log.close()

        dump = subprocess.run(
            [
                str(args.oracle_bin_dir / "whisperdump"),
                "-root",
                str(oracle_dir / "whisper"),
                "-now",
                str(reference_now),
            ],
            capture_output=True,
            text=True,
            timeout=60,
        )
        if dump.returncode != 0:
            raise RuntimeError(f"whisperdump failed: {dump.stderr[-1000:]}")
        oracle_map: dict[str, dict[int, int]] = {}
        for series in json.loads(dump.stdout):
            archives = series.get("archives") or []
            points = archives[0].get("points") if archives else series.get("points", [])
            if not points:
                points = series.get("points", [])
            mapping = {int(point["timestamp"]): int(point["value_bits"]) for point in points}
            if mapping:
                oracle_map[series["name"]] = mapping
        rows = ch_query(
            args.clickhouse_url,
            f"SELECT metric, toUnixTimestamp(timestamp) AS ts, reinterpretAsUInt64(value) AS bits "
            f"FROM {database}.metrics FINAL ORDER BY metric, timestamp FORMAT JSONEachRow",
            body=None,
        )
        subject_map: dict[str, dict[int, int]] = {}
        for line in rows.splitlines():
            if not line.strip():
                continue
            row = json.loads(line)
            subject_map.setdefault(row["metric"], {})[int(row["ts"])] = int(row["bits"])
    finally:
        for process in processes:
            terminate(process)
        with contextlib.suppress(Exception):
            ch_query(args.clickhouse_url, f"DROP DATABASE IF EXISTS {database} SYNC")
        shutil.rmtree(work, ignore_errors=True)

    results = []
    for case in corpus["cases"]:
        prefix = case["prefix"]
        expected = {name: points for name, points in oracle_map.items() if name.startswith(prefix)}
        actual = {name: points for name, points in subject_map.items() if name.startswith(prefix)}
        matched = expected == actual
        results.append({
            "id": case["id"],
            "input": {"prefix": prefix, "lines": [
                substitute(line, base, now_floor, reference_now) for line in case["lines"]
            ]},
            "oracle": expected,
            "rust": actual,
            "verdict": "pass" if matched else "divergence",
            "disposition": "pass" if matched else "divergence",
            "detail": "stored points match" if matched else "stored series/values differ",
            "note": case.get("note"),
        })
    return {
        "timebase": {"reference_now": reference_now, "now_floor": now_floor, "base": base},
        "cases": results,
    }


# ---------------------------------------------------------------------------
# Relay component
# ---------------------------------------------------------------------------

class Sink:
    def __init__(self, port: int = 0):
        self.server = socket.socket()
        self.server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.server.bind(("127.0.0.1", port))
        self.server.listen(5)
        self.port = self.server.getsockname()[1]
        self.data = b""
        self.connections = 0
        self.lock = threading.Lock()
        self.stop = False
        self.thread = threading.Thread(target=self._accept, daemon=True)
        self.thread.start()

    def _accept(self) -> None:
        while not self.stop:
            try:
                self.server.settimeout(0.2)
                conn, _ = self.server.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            self.connections += 1
            threading.Thread(target=self._read, args=(conn,), daemon=True).start()

    def _read(self, conn: socket.socket) -> None:
        while True:
            try:
                chunk = conn.recv(65536)
            except OSError:
                break
            if not chunk:
                break
            with self.lock:
                self.data += chunk

    def lines(self) -> list[bytes]:
        with self.lock:
            data = self.data
        return [line for line in data.split(b"\n") if line]

    def close(self) -> None:
        self.stop = True
        with contextlib.suppress(OSError):
            self.server.close()


def relay_base_config(work: Path, listen: int, pickle: int, body: str, instrument: bool = True) -> str:
    text = f'''instance = "adv"
listen_addr = "127.0.0.1:{listen}"
pickle_addr = "127.0.0.1:{pickle}"
spool_dir = "{work}"
pid_file = "{work}/relay.pid"
log_level = "info"
bad_metrics_max_age = "24h"
'''
    if instrument:
        text += '[instrumentation]\ngraphite_addr = ""\ngraphite_interval = 10000\n'
    return text + body


def run_relay_config_case(binary: Path, body: str) -> dict:
    work = Path(tempfile.mkdtemp(prefix="adversarial-relay-cfg-"))
    listen, pickle = free_port(), free_port()
    config_path = work / "relay.ini"
    config_path.write_text(
        relay_base_config(work, listen, pickle, body).replace("{work}", str(work)),
        encoding="utf-8",
    )
    log_path = work / "relay.log"
    log = open(log_path, "w", encoding="utf-8")
    process = subprocess.Popen([str(binary), str(config_path)], stdout=log, stderr=subprocess.STDOUT)
    accepted = False
    deadline = time.time() + 1.5
    try:
        while time.time() < deadline:
            if process.poll() is not None:
                break
            try:
                probe = socket.create_connection(("127.0.0.1", listen), 0.1)
                probe.close()
                accepted = True
                break
            except OSError:
                time.sleep(0.05)
        if process.poll() is None:
            terminate(process, timeout=3)
        log.close()
        output = log_path.read_text(encoding="utf-8", errors="replace")
        return {
            "accepted": accepted,
            "exit_code": process.returncode,
            "log_tail": output.strip().splitlines()[-4:],
        }
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
        log.close()
        shutil.rmtree(work, ignore_errors=True)


def run_relay_wire_case(binary: Path, case: dict) -> dict:
    work = Path(tempfile.mkdtemp(prefix="adversarial-relay-wire-"))
    sinks = [Sink() for _ in range(int(case.get("sinks", 1)))]
    routes = case["routes"]
    for index, sink in enumerate(sinks):
        routes = routes.replace(f"{{sink{index}}}", str(sink.port))
    listen, pickle = free_port(), free_port()
    config_path = work / "relay.ini"
    config_path.write_text(relay_base_config(work, listen, pickle, routes), encoding="utf-8")
    log_path = work / "relay.log"
    log = open(log_path, "w", encoding="utf-8")
    process = subprocess.Popen([str(binary), str(config_path)], stdout=log, stderr=subprocess.STDOUT)
    try:
        deadline = time.time() + 5
        while time.time() < deadline and any(sink.connections == 0 for sink in sinks):
            if process.poll() is not None:
                break
            time.sleep(0.05)
        time.sleep(0.25)
        port = pickle if case.get("pickle_frames_hex") else listen
        sock = None
        deadline = time.time() + 5
        while time.time() < deadline:
            try:
                sock = socket.create_connection(("127.0.0.1", port), 0.3)
                break
            except OSError:
                if process.poll() is not None:
                    break
                time.sleep(0.05)
        if sock is not None:
            try:
                if case.get("pickle_frames_hex"):
                    for frame_hex in case["pickle_frames_hex"]:
                        sock.sendall(bytes.fromhex(frame_hex))
                else:
                    sock.sendall(case["input"].encode("utf-8", "surrogateescape"))
            except OSError:
                pass
            with contextlib.suppress(OSError):
                sock.shutdown(socket.SHUT_WR)
            sock.close()
        deadline = time.time() + 4
        last = sum(len(sink.lines()) for sink in sinks)
        since = time.time()
        while time.time() < deadline:
            time.sleep(0.1)
            current = sum(len(sink.lines()) for sink in sinks)
            if current != last:
                last = current
                since = time.time()
            if time.time() - since > 0.6:
                break
    finally:
        terminate(process, timeout=4)
        log.close()
        delivered = [
            [line.decode("latin-1") for line in sink.lines()] for sink in sinks
        ]
        for sink in sinks:
            sink.close()
        log_text = log_path.read_text(encoding="utf-8", errors="replace")
        shutil.rmtree(work, ignore_errors=True)
    return {"sinks": delivered, "log_tail": log_text.strip().splitlines()[-4:]}


def run_relay_outage_case(binary: Path, case: dict) -> dict:
    work = Path(tempfile.mkdtemp(prefix="adversarial-relay-outage-"))
    sink_port = free_port()
    listen, pickle = free_port(), free_port()
    routes = case["routes"].replace("{sink0}", str(sink_port))
    config_path = work / "relay.ini"
    config_path.write_text(relay_base_config(work, listen, pickle, routes), encoding="utf-8")
    log_path = work / "relay.log"
    log = open(log_path, "w", encoding="utf-8")
    process = subprocess.Popen([str(binary), str(config_path)], stdout=log, stderr=subprocess.STDOUT)
    sink = None
    try:
        deadline = time.time() + 5
        sock = None
        while time.time() < deadline:
            try:
                sock = socket.create_connection(("127.0.0.1", listen), 0.3)
                break
            except OSError:
                if process.poll() is not None:
                    break
                time.sleep(0.05)
        time.sleep(0.3)
        if sock is not None:
            payload = "\n".join(case["lines"]) + "\n"
            with contextlib.suppress(OSError):
                sock.sendall(payload.encode("utf-8", "surrogateescape"))
            with contextlib.suppress(OSError):
                sock.shutdown(socket.SHUT_WR)
            sock.close()
        time.sleep(0.8)
        sink = Sink(sink_port)
        deadline = time.time() + 6
        last = -1
        since = time.time()
        while time.time() < deadline:
            time.sleep(0.1)
            current = len(sink.lines())
            if current != last:
                last = current
                since = time.time()
            if last >= len(case["lines"]) or time.time() - since > 1.0:
                break
    finally:
        terminate(process, timeout=4)
        log.close()
        delivered = [line.decode("latin-1") for line in sink.lines()] if sink else []
        if sink:
            sink.close()
        log_text = log_path.read_text(encoding="utf-8", errors="replace")
        shutil.rmtree(work, ignore_errors=True)
    return {"delivered": delivered, "log_tail": log_text.strip().splitlines()[-4:]}


def run_relay(args: argparse.Namespace) -> dict:
    corpus = load_corpus("relay")
    results = []
    for case in corpus.get("config_cases", []):
        oracle = run_relay_config_case(args.oracle_bin_dir / "carbon-relay-ng", case["body"])
        subject = run_relay_config_case(Path(args.carbon_relay_rs), case["body"])
        matched = oracle["accepted"] == subject["accepted"]
        results.append({
            "id": f"config:{case['id']}",
            "kind": "config",
            "input": {"config_body": case["body"]},
            "oracle": {"accepted": oracle["accepted"], "exit_code": oracle["exit_code"], "log_tail": oracle["log_tail"]},
            "rust": {"accepted": subject["accepted"], "exit_code": subject["exit_code"], "log_tail": subject["log_tail"]},
            "verdict": "pass" if matched else "divergence",
            "disposition": "pass" if matched else "divergence",
            "detail": "startup accept/reject match" if matched else "startup accept/reject differ",
        })
    for case in corpus.get("wire_cases", []):
        if case.get("mode") == "outage":
            oracle = run_relay_outage_case(args.oracle_bin_dir / "carbon-relay-ng", case)
            subject = run_relay_outage_case(Path(args.carbon_relay_rs), case)
            matched = sorted(oracle["delivered"]) == sorted(subject["delivered"])
            deliberate = bool(case.get("deliberate"))
            results.append({
                "id": f"wire:{case['id']}",
                "kind": "wire-outage",
                "input": {"routes": case["routes"], "lines": case["lines"]},
                "oracle": oracle,
                "rust": subject,
                "verdict": "pass" if matched else ("deliberate_difference" if deliberate else "divergence"),
                "disposition": "pass" if matched else ("deliberate-out-of-scope" if deliberate else "divergence"),
                "detail": "replayed lines match" if matched else (
                    "documented burst-intake difference (ADR 0005)" if deliberate else "delivered sets differ"
                ),
                "note": case.get("note"),
            })
        else:
            oracle = run_relay_wire_case(args.oracle_bin_dir / "carbon-relay-ng", case)
            subject = run_relay_wire_case(Path(args.carbon_relay_rs), case)
            matched = oracle["sinks"] == subject["sinks"]
            results.append({
                "id": f"wire:{case['id']}",
                "kind": "wire",
                "input": {
                    "routes": case["routes"],
                    "input": case.get("input"),
                    "pickle_frames_hex": case.get("pickle_frames_hex"),
                },
                "oracle": oracle,
                "rust": subject,
                "verdict": "pass" if matched else "divergence",
                "disposition": "pass" if matched else "divergence",
                "detail": "sink lines match" if matched else "sink lines differ",
                "note": case.get("note"),
            })
    return {"cases": results}


# ---------------------------------------------------------------------------
# Stack component
# ---------------------------------------------------------------------------

def run_stack(args: argparse.Namespace) -> dict:
    corpus = load_corpus("stack")
    reference_now = int(time.time())
    now_floor = reference_now - reference_now % 60
    base = now_floor - 600
    payload_text = "\n".join(
        substitute(line, base, now_floor, reference_now) for line in corpus["lines"]
    ) + "\n"
    payload = payload_text.encode("utf-8", "surrogateescape")

    work = Path(tempfile.mkdtemp(prefix="adversarial-stack-"))
    oracle_dir = work / "oracle"
    subject_dir = work / "subject"
    (oracle_dir / "whisper").mkdir(parents=True)
    (oracle_dir / "tags").mkdir(parents=True)
    subject_dir.mkdir(parents=True)
    schema_text = "[default]\npattern = .*\nretentions = 60s:1h\n"
    for directory in (oracle_dir, subject_dir):
        (directory / "storage-schemas.conf").write_text(schema_text, encoding="utf-8")
    oracle_tcp, oracle_pickle = free_port(), free_port()
    subject_tcp, subject_pickle = free_port(), free_port()
    database = f"adversarial_stack_{os.getpid()}_{int(time.time()) % 1000000}"
    ch_query(args.clickhouse_url, f"DROP DATABASE IF EXISTS {database} SYNC")
    ch_query(args.clickhouse_url, f"CREATE DATABASE {database}")
    oracle_conf = cache_config(
        oracle_dir / "storage-schemas.conf",
        oracle_dir / "whisper",
        oracle_dir / "tags",
        oracle_tcp,
        oracle_pickle,
        "",
    )
    extra = f'''[clickhouse]
url = "{args.clickhouse_url}"
database = "{database}"
table = "metrics"
batch-size = 1000
flush-interval = "100ms"
timeout = "5s"
connect-retries = 10
connect-retry-interval = "100ms"
ttl = "0s"
auto-migrate = true
'''
    subject_conf = cache_config(
        subject_dir / "storage-schemas.conf",
        oracle_dir / "whisper",
        oracle_dir / "tags",
        subject_tcp,
        subject_pickle,
        extra,
    )
    (oracle_dir / "go-carbon.conf").write_text(oracle_conf, encoding="utf-8")
    (subject_dir / "go-carbon.conf").write_text(subject_conf, encoding="utf-8")
    oracle_log = open(oracle_dir / "oracle.log", "w", encoding="utf-8")
    subject_log = open(subject_dir / "subject.log", "w", encoding="utf-8")
    processes = []
    api_process = None
    api_log = None
    try:
        oracle = subprocess.Popen(
            [str(args.oracle_bin_dir / "go-carbon"), "-config", str(oracle_dir / "go-carbon.conf")],
            stdout=oracle_log,
            stderr=subprocess.STDOUT,
        )
        subject = subprocess.Popen(
            [args.go_carbon_rs, "-config", str(subject_dir / "go-carbon.conf")],
            stdout=subject_log,
            stderr=subprocess.STDOUT,
        )
        processes = [oracle, subject]
        for port in (oracle_tcp, oracle_pickle, subject_tcp, subject_pickle):
            if not wait_port(port, 12):
                raise RuntimeError(f"stack ingest listener {port} did not start")
        for port in (oracle_tcp, subject_tcp):
            sock = socket.create_connection(("127.0.0.1", port), 5)
            sock.sendall(payload)
            sock.close()
        time.sleep(1.5)
        deadline = time.time() + 15
        last = None
        stable = 0
        while time.time() < deadline:
            time.sleep(0.25)
            try:
                rows = ch_query(args.clickhouse_url, f"SELECT count() FROM {database}.metrics FINAL").strip()
            except Exception:  # noqa: BLE001
                rows = "0"
            files = sum(
                1 for _, _, names in os.walk(oracle_dir / "whisper") for name in names if name.endswith(".wsp")
            )
            if (rows, files) == last:
                stable += 1
            else:
                stable = 0
                last = (rows, files)
            if stable >= 4 and time.time() > deadline - 14:
                break
        time.sleep(1.0)
        for process in processes:
            terminate(process)
        processes = []
        oracle_log.close()
        subject_log.close()

        # Rust API over the ClickHouse database written by go-carbon-rs.
        api_port = free_port()
        api_env = os.environ.copy()
        api_env.update({
            "CLICKHOUSE_URL": args.clickhouse_url,
            "CLICKHOUSE_DATABASE": database,
            "CLICKHOUSE_TABLE": "metrics",
            "CLICKHOUSE_USER": os.environ.get("CLICKHOUSE_USER", "default"),
            "CLICKHOUSE_PASSWORD": os.environ.get("CLICKHOUSE_PASSWORD", ""),
            "HTTP_ADDR": f"127.0.0.1:{api_port}",
            "PROMETHEUS_ADDR": "",
            "GRAPHITE_API_PROFILE": "graphite-web",
        })
        api_log = tempfile.NamedTemporaryFile("w", suffix=".log", delete=False)
        api_process = subprocess.Popen(
            [args.graphite_api_rs], stdout=api_log, stderr=subprocess.STDOUT, env=api_env
        )
        if not wait_http(f"http://127.0.0.1:{api_port}/healthz", timeout=10):
            raise RuntimeError("graphite-api-rs did not start for stack queries")

        requests_payload = []
        for query in corpus["queries"]:
            pairs = materialize_params(query["params"], base, now_floor)
            if not any(key == "now" for key, _ in pairs):
                pairs.append(("now", str(now_floor)))
            requests_payload.append({"id": query["id"], "params": pairs})

        oracle_results = run_oracle_adapter(
            args.python_web,
            ROOT / "oracles" / "graphite_web_oracle.py",
            {
                "mode": "query_dir",
                "base": base,
                "now": now_floor,
                "whisper_dir": str(oracle_dir / "whisper"),
                "tagged_names": corpus.get("tagged_names", []),
                "requests": requests_payload,
            },
            extra_args=["--source-dir", args.graphite_web_src],
            env_extra={"PYTHONPATH": args.python_web_site_packages},
        )

        query_results = []
        for query, request in zip(corpus["queries"], requests_payload):
            query_string = urllib.parse.urlencode(request["params"], doseq=True)
            url = f"http://127.0.0.1:{api_port}/render?{query_string}"
            try:
                with urllib.request.urlopen(url, timeout=30) as response:
                    body = response.read().decode("utf-8", "replace")
                    status = response.status
                    content_type = response.headers.get("Content-Type", "")
            except urllib.error.HTTPError as error:
                body = error.read().decode("utf-8", "replace")
                status = error.code
                content_type = error.headers.get("Content-Type", "")
            subject_response = {"status": status, "content_type": content_type, "body": body}
            try:
                subject_response["json"] = json.loads(body)
            except ValueError:
                subject_response["json"] = None
            oracle_response = oracle_results[query["id"]]
            comparison = compare_render_case(
                oracle_response,
                subject_response,
                "graphite-web",
                check_tags=True,
                out_of_scope=False,
            )
            query_results.append({
                "id": query["id"],
                "input": {"params": [list(pair) for pair in request["params"]]},
                "oracle": {
                    "status": oracle_response.get("status"),
                    "content_type": oracle_response.get("content_type"),
                    "body": oracle_response.get("body"),
                },
                "rust": {"status": status, "content_type": content_type, "body": body},
                "verdict": comparison["verdict"],
                "disposition": comparison["disposition"],
                "detail": comparison["detail"],
                "tags_match": comparison["tags_match"],
            })
    finally:
        for process in processes:
            terminate(process)
        if api_process is not None:
            terminate(api_process)
        if api_log is not None:
            api_log.close()
            with contextlib.suppress(OSError):
                os.unlink(api_log.name)
        with contextlib.suppress(Exception):
            ch_query(args.clickhouse_url, f"DROP DATABASE IF EXISTS {database} SYNC")
        shutil.rmtree(work, ignore_errors=True)
    return {
        "timebase": {"reference_now": reference_now, "now_floor": now_floor, "base": base},
        "cases": query_results,
    }


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------

def add_common_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--components", default="all", help="comma-separated: api,cache,relay,stack,all")
    parser.add_argument("--output", default=str(STACK_ROOT / "reports" / "adversarial.json"))
    parser.add_argument(
        "--gate",
        action="store_true",
        help="exit non-zero when any divergence lacks an explicit tracked/deliberate/out-of-scope disposition",
    )
    parser.add_argument(
        "--gate-only",
        metavar="REPORT",
        help="evaluate the disposition gate against an existing evidence report and exit",
    )
    parser.add_argument(
        "--dispositions",
        default=str(ROOT / "dispositions.json"),
        help="disposition policy JSON (default: adversarial/dispositions.json)",
    )
    parser.add_argument("--oracle-bin-dir", default=os.environ.get("ADVERSARIAL_ORACLE_BIN_DIR"))
    parser.add_argument("--go-carbon-rs", default=os.environ.get("ADVERSARIAL_GO_CARBON_RS"))
    parser.add_argument("--graphite-api-rs", default=os.environ.get("ADVERSARIAL_GRAPHITE_API_RS"))
    parser.add_argument("--carbon-relay-rs", default=os.environ.get("ADVERSARIAL_CARBON_RELAY_RS"))
    parser.add_argument("--graphite-api-oracle-dir", default=os.environ.get("ADVERSARIAL_GRAPHITE_API_ORACLE_DIR"))
    parser.add_argument("--graphite-web-src", default=os.environ.get("ADVERSARIAL_GRAPHITE_WEB_SRC"))
    parser.add_argument("--python-api", default=os.environ.get("ADVERSARIAL_PYTHON_API"))
    parser.add_argument("--python-web", default=os.environ.get("ADVERSARIAL_PYTHON_WEB"))
    parser.add_argument("--python-web-site-packages", default=os.environ.get("ADVERSARIAL_PYTHON_WEB_SITE_PACKAGES"))
    parser.add_argument("--clickhouse-url", default=os.environ.get("CLICKHOUSE_URL", "http://127.0.0.1:8123"))


def require_args(args: argparse.Namespace, names: list[str]) -> None:
    missing = [name for name in names if not getattr(args, name)]
    if missing:
        raise SystemExit("missing required arguments: " + ", ".join("--" + name.replace("_", "-") for name in missing))


ACCEPTED_DIVERGENCE_DISPOSITIONS = {
    "tracked",
    "out-of-scope",
    "deliberate-out-of-scope",
}
ACCEPTED_DELIBERATE_DISPOSITIONS = {"deliberate-out-of-scope"}


def disposition_lookup(dispositions: dict, component: str, case: dict) -> dict | None:
    profile = case.get("profile")
    if profile:
        entry = dispositions.get(f"{component}:{profile}:{case['id']}")
        if entry:
            return entry
    return dispositions.get(f"{component}:{case['id']}")


def annotate_dispositions(output: dict, dispositions: dict) -> None:
    for component, data in output.get("components", {}).items():
        for case in data.get("cases", []):
            entry = disposition_lookup(dispositions, component, case)
            if not entry:
                continue
            case["disposition"] = entry.get("status", case.get("disposition"))
            if entry.get("note"):
                case["disposition_note"] = entry["note"]
            if entry.get("issue"):
                case["follow_up"] = entry["issue"]


def evaluate_gate(output: dict, dispositions: dict | None = None) -> dict:
    """Classify divergences as accepted dispositions or unexpected failures.

    A case that does not pass is accepted only when it carries an explicit
    disposition: ``tracked`` (with a follow-up issue and note),
    ``out-of-scope`` (with a note), or ``deliberate-out-of-scope`` (with a
    note). Everything else - including a ``fixed`` disposition that regressed
    or a divergence with no disposition - fails the gate.
    """
    if dispositions is None:
        dispositions = load_dispositions()
    unexpected: list[dict] = []
    accepted = {"tracked": 0, "out-of-scope": 0, "deliberate-out-of-scope": 0}
    checked = 0
    for component, data in sorted(output.get("components", {}).items()):
        for case in data.get("cases", []):
            checked += 1
            verdict = case.get("verdict")
            if verdict == "pass":
                continue
            profile = case.get("profile")
            key = (
                f"{component}:{profile}:{case['id']}"
                if profile
                else f"{component}:{case['id']}"
            )
            entry = disposition_lookup(dispositions, component, case)
            status = (
                entry.get("status")
                if isinstance(entry, dict)
                else case.get("disposition")
            )
            note = (
                (entry.get("note") if isinstance(entry, dict) else None)
                or case.get("disposition_note")
                or case.get("note")
            )
            issue = (
                (entry.get("issue") if isinstance(entry, dict) else None)
                or case.get("follow_up")
            )

            def reject(reason: str) -> None:
                unexpected.append({
                    "key": key,
                    "component": component,
                    "profile": profile,
                    "id": case.get("id"),
                    "verdict": verdict,
                    "disposition": status or "missing",
                    "reason": reason,
                    "detail": case.get("detail"),
                })

            if verdict == "deliberate_difference":
                if status not in ACCEPTED_DELIBERATE_DISPOSITIONS:
                    reject(
                        "deliberate difference lacks an explicit "
                        "deliberate-out-of-scope disposition"
                    )
                elif not note:
                    reject("deliberate disposition requires a note")
                else:
                    accepted[status] = accepted.get(status, 0) + 1
                continue
            if verdict != "divergence":
                reject(f"unrecognized verdict {verdict!r}")
                continue
            if status not in ACCEPTED_DIVERGENCE_DISPOSITIONS:
                if not status or status in ("divergence", "pass"):
                    reject("divergence lacks an explicit tracked/deliberate disposition")
                else:
                    reject(f"disposition {status!r} does not accept a current divergence")
                continue
            if status == "tracked" and not issue:
                reject("tracked disposition requires a follow-up issue")
                continue
            if not note:
                reject(f"{status} disposition requires a note")
                continue
            accepted[status] = accepted.get(status, 0) + 1
    return {
        "status": "passed" if not unexpected else "failed",
        "checked": checked,
        "unexpected_count": len(unexpected),
        "unexpected": unexpected,
        "accepted": accepted,
    }


def print_gate(gate: dict) -> None:
    print(
        "adversarial gate {status}: checked={checked} unexpected={unexpected} "
        "tracked={tracked} out_of_scope={out_of_scope} deliberate={deliberate}".format(
            status=gate["status"],
            checked=gate["checked"],
            unexpected=gate["unexpected_count"],
            tracked=gate["accepted"].get("tracked", 0),
            out_of_scope=gate["accepted"].get("out-of-scope", 0),
            deliberate=gate["accepted"].get("deliberate-out-of-scope", 0),
        )
    )
    for item in gate.get("unexpected", []):
        print(
            f"UNEXPECTED {item['key']} [{item['verdict']}/{item['disposition']}]: "
            f"{item['reason']}",
            file=sys.stderr,
        )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    add_common_args(parser)
    args = parser.parse_args()
    if args.gate_only:
        report_path = Path(args.gate_only)
        try:
            report = json.loads(report_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            print(f"cannot read evidence report {report_path}: {exc}", file=sys.stderr)
            return 2
        if not isinstance(report, dict) or not isinstance(report.get("components"), dict):
            print(f"invalid evidence report {report_path}: missing components", file=sys.stderr)
            return 2
        dispositions = load_dispositions(Path(args.dispositions))
        annotate_dispositions(report, dispositions)
        gate = evaluate_gate(report, dispositions)
        print_gate(gate)
        return 0 if gate["status"] == "passed" else 1
    if args.oracle_bin_dir:
        args.oracle_bin_dir = Path(args.oracle_bin_dir)
    components = (
        ["api", "cache", "relay", "stack"]
        if args.components == "all"
        else [part.strip() for part in args.components.split(",") if part.strip()]
    )
    output: dict = {
        "schema": 1,
        "tool": "adversarial-parity",
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "oracle_pins": oracle_pin_metadata(),
        "components": {},
    }
    if "api" in components:
        require_args(args, ["oracle_bin_dir", "graphite_api_rs", "graphite_api_oracle_dir",
                            "graphite_web_src", "python_api", "python_web",
                            "python_web_site_packages"])
        output["components"]["api"] = run_api(args)
    if "cache" in components:
        require_args(args, ["oracle_bin_dir", "go_carbon_rs"])
        output["components"]["cache"] = run_cache(args)
    if "relay" in components:
        require_args(args, ["oracle_bin_dir", "carbon_relay_rs"])
        output["components"]["relay"] = run_relay(args)
    if "stack" in components:
        require_args(args, ["oracle_bin_dir", "go_carbon_rs", "graphite_api_rs",
                            "graphite_web_src", "python_web", "python_web_site_packages"])
        output["components"]["stack"] = run_stack(args)

    dispositions = load_dispositions(Path(args.dispositions))
    annotate_dispositions(output, dispositions)
    summary = {}
    for component, data in output["components"].items():
        cases = data.get("cases", [])
        passed = sum(1 for case in cases if case["verdict"] == "pass")
        divergences = sum(1 for case in cases if case["verdict"] == "divergence")
        deliberate = sum(1 for case in cases if case["verdict"] == "deliberate_difference")
        summary[component] = {
            "total": len(cases),
            "passed": passed,
            "divergences": divergences,
            "deliberate_differences": deliberate,
        }
    gate = evaluate_gate(output, dispositions)
    output["summary"] = summary
    output["gate"] = gate
    Path(args.output).parent.mkdir(parents=True, exist_ok=True)
    Path(args.output).write_text(json.dumps(output, indent=2, sort_keys=False) + "\n", encoding="utf-8")
    print(json.dumps(summary, indent=2))
    if args.gate:
        print_gate(gate)
        return 0 if gate["status"] == "passed" else 1
    if gate["status"] != "passed":
        print(
            f"note: adversarial gate has {gate['unexpected_count']} unexpected divergence(s); "
            "run with --gate to fail the build",
            file=sys.stderr,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
