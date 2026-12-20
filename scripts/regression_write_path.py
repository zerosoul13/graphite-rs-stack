#!/usr/bin/env python3
"""Always-on regression probe: documented write path must have zero rejections.

Sends valid points over both documented Carbon ingest paths:

* plaintext TCP 2003 -> carbon-relay-rs -> go-carbon-rs -> ClickHouse, and
* pickle TCP 2004 -> go-carbon-rs -> ClickHouse,

then asserts through Prometheus that relay and ingest rejection counters did
not move (rejections = 0), that accepted/row counters moved, and that both
series render through graphite-api.

``--inject-rejections`` is a QA fault-injection hook: it also writes one
malformed plaintext line through the relay and one malformed pickle frame
directly to ingest so the red path can be demonstrated with real counters.
"""

from __future__ import annotations

import argparse
import json
import math
import pickle
import socket
import struct
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from stacklib import body_snippet, env, http_request, service_urls

STEP_SECONDS = 60
DEFAULT_WAIT_SECONDS = 30.0
DEFAULT_SETTLE_SECONDS = 6.0
DEFAULT_POST_SETTLE_SECONDS = 6.0


class ProbeError(RuntimeError):
    pass


def utc_now() -> str:
    return datetime.now(tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _check(
    check_id: str,
    description: str,
    passed: bool,
    expected: Any,
    actual: Any,
    detail: str,
) -> Dict[str, Any]:
    return {
        "id": check_id,
        "description": description,
        "status": "passed" if passed else "failed",
        "expected": expected,
        "actual": actual,
        "detail": detail,
    }


def _prom_json(url: str, path: str, timeout: float = 10.0) -> Any:
    request = urllib.request.Request(f"{url.rstrip('/')}{path}", method="GET")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")[:500]
        raise ProbeError(f"HTTP {exc.code} from {url}{path}: {body}") from exc
    except (urllib.error.URLError, OSError, json.JSONDecodeError) as exc:
        raise ProbeError(f"request to {url}{path} failed: {exc}") from exc


def prometheus_query(base_url: str, expression: str, timeout: float = 10.0) -> List[Dict[str, Any]]:
    query = urllib.parse.urlencode({"query": expression})
    payload = _prom_json(base_url, f"/api/v1/query?{query}", timeout=timeout)
    if not isinstance(payload, dict) or payload.get("status") != "success":
        status = payload.get("status") if isinstance(payload, dict) else payload
        raise ProbeError(f"Prometheus query {expression!r} returned status {status!r}")
    result = payload.get("data", {}).get("result", [])
    return [item for item in result if isinstance(item, dict)] if isinstance(result, list) else []


def vector_series(base_url: str, expression: str) -> List[Dict[str, Any]]:
    series: List[Dict[str, Any]] = []
    for item in prometheus_query(base_url, expression):
        value = item.get("value")
        if not isinstance(value, list) or len(value) != 2:
            continue
        try:
            number = float(value[1])
        except (TypeError, ValueError):
            continue
        if not math.isfinite(number):
            continue
        series.append(
            {
                "metric": dict(item.get("metric") or {}),
                "value": number,
            }
        )
    return series


def vector_sum(base_url: str, expression: str) -> float:
    return sum(item["value"] for item in vector_series(base_url, expression))


def vector_total(expression: str, base_url: str) -> Dict[str, Any]:
    series = vector_series(base_url, expression)
    total = sum(item["value"] for item in series)
    return {
        "expression": expression,
        "value": total,
        "series": series,
    }


def build_workload(now: Optional[int] = None) -> Dict[str, Any]:
    timestamp = int(time.time() if now is None else now)
    base = (timestamp // STEP_SECONDS) * STEP_SECONDS
    suffix = timestamp * 1000
    plaintext_metric = f"regression.write_path.plaintext.{suffix}"
    pickle_metric = f"regression.write_path.pickle.{suffix}"
    return {
        "base": base,
        "from": base - 180,
        "until": base,
        "plaintext_metric": plaintext_metric,
        "pickle_metric": pickle_metric,
        "plaintext_points": [
            (plaintext_metric, 11.5, base - STEP_SECONDS),
            (plaintext_metric, 12.5, base),
        ],
        "pickle_points": [
            (pickle_metric, 21.5, base - STEP_SECONDS),
            (pickle_metric, 22.5, base),
        ],
    }


def encode_plaintext(points: Sequence[Tuple[str, float, int]]) -> bytes:
    return "".join(f"{name} {value!r} {ts}\n" for name, value, ts in points).encode("utf-8")


def encode_pickle(points: Sequence[Tuple[str, float, int]]) -> bytes:
    payload_points = [(name, (int(ts), value)) for name, value, ts in points]
    payload = pickle.dumps(payload_points, protocol=2)
    return struct.pack("!L", len(payload)) + payload


def send_payload(host: str, port: int, payload: bytes, timeout: float = 10.0) -> None:
    try:
        with socket.create_connection((host, port), timeout=timeout) as connection:
            connection.settimeout(timeout)
            connection.sendall(payload)
            try:
                connection.shutdown(socket.SHUT_WR)
            except OSError:
                pass
    except OSError as exc:
        raise ProbeError(f"could not send payload to {host}:{port}: {exc}") from exc


def render_check(
    render_url: str,
    workload: Dict[str, Any],
    metric: str,
    expected_values: Sequence[float],
) -> Tuple[bool, Any, str]:
    query = urllib.parse.urlencode(
        {
            "target": metric,
            "from": str(workload["from"]),
            "until": str(workload["until"]),
            "format": "json",
        }
    )
    response = http_request(f"{render_url}?{query}", timeout=10.0)
    if response.status != 200:
        return False, None, f"HTTP {response.status}: {body_snippet(response)}"
    try:
        payload = json.loads(response.body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        return False, None, f"invalid JSON: {exc}"
    if not isinstance(payload, list):
        return False, payload, f"expected a JSON list, got {type(payload).__name__}"
    found_values: List[float] = []
    for series in payload:
        if not isinstance(series, dict):
            continue
        for point in series.get("datapoints") or []:
            if not isinstance(point, list) or not point:
                continue
            value = point[0]
            if value is None:
                continue
            try:
                number = float(value)
            except (TypeError, ValueError):
                continue
            if not found_values or all(abs(number - existing) > 1e-9 for existing in found_values):
                found_values.append(number)
    expected = sorted(float(value) for value in expected_values)
    actual = sorted(found_values)
    matched = len(actual) == len(expected) and all(
        abs(a - b) <= 1e-9 for a, b in zip(actual, expected)
    )
    return matched, actual, f"series={len(payload)} values={actual}"


def wait_for_acceptance(
    prometheus_url: str,
    baseline: Dict[str, float],
    expected_total: int,
    wait_seconds: float,
    poll_interval: float = 0.5,
) -> Tuple[bool, Dict[str, Any]]:
    deadline = time.monotonic() + max(wait_seconds, 0.0)
    observations: Dict[str, Any] = {}
    while True:
        accepted_now = vector_total("sum(brownfield_ingest_points_accepted_total{job=\"go-carbon-rs\"})", prometheus_url)
        rows_now = vector_total(
            "sum(brownfield_ingest_clickhouse_rows_written_total{job=\"go-carbon-rs\"})", prometheus_url
        )
        relay_sent_now = vector_total("sum(carbon_relay_points_sent_total{job=\"carbon-relay-rs\"})", prometheus_url)
        observations = {
            "ingest_accepted": accepted_now,
            "rows_written": rows_now,
            "relay_sent": relay_sent_now,
        }
        accepted_delta = accepted_now["value"] - baseline["ingest_accepted"]
        rows_delta = rows_now["value"] - baseline["rows_written"]
        if accepted_delta >= expected_total and rows_delta >= expected_total:
            return True, observations
        if time.monotonic() >= deadline:
            return False, observations
        time.sleep(poll_interval)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prometheus", default=env("PROMETHEUS_URL", "http://127.0.0.1:9090"))
    parser.add_argument("--carbon-host", default=env("CARBON_HOST", "127.0.0.1"))
    parser.add_argument("--carbon-port", type=int, default=int(env("CARBON_PORT", "2003")))
    parser.add_argument("--pickle-port", type=int, default=int(env("PICKLE_PORT", "2004")))
    parser.add_argument(
        "--render-url",
        default=env("GRAPHITE_API_RENDER_URL", "http://127.0.0.1:8080/render"),
    )
    parser.add_argument("--wait-seconds", type=float, default=DEFAULT_WAIT_SECONDS)
    parser.add_argument("--settle-seconds", type=float, default=DEFAULT_SETTLE_SECONDS)
    parser.add_argument("--post-settle-seconds", type=float, default=DEFAULT_POST_SETTLE_SECONDS)
    parser.add_argument(
        "--inject-rejections",
        action="store_true",
        help="fault injection: also send malformed plaintext and pickle payloads",
    )
    parser.add_argument("--report", type=Path)
    parser.add_argument("--json", action="store_true")
    return parser


def run(args: argparse.Namespace) -> int:
    prometheus_url = args.prometheus
    checks: List[Dict[str, Any]] = []
    workload = build_workload()
    report: Dict[str, Any] = {
        "schema": 1,
        "kind": "write-path",
        "generated_at": utc_now(),
        "prometheus": prometheus_url,
        "endpoints": {
            "plaintext": f"{args.carbon_host}:{args.carbon_port}",
            "pickle": f"{args.carbon_host}:{args.pickle_port}",
            "render": args.render_url,
        },
        "injected_fault": "malformed-plaintext-and-pickle" if args.inject_rejections else None,
        "workload": {
            "base": workload["base"],
            "from": workload["from"],
            "until": workload["until"],
            "plaintext_metric": workload["plaintext_metric"],
            "pickle_metric": workload["pickle_metric"],
            "plaintext_points": len(workload["plaintext_points"]),
            "pickle_points": len(workload["pickle_points"]),
        },
        "checks": checks,
    }

    if args.settle_seconds > 0:
        time.sleep(args.settle_seconds)

    baseline: Dict[str, float] = {}
    try:
        baseline["relay_rejected"] = vector_sum(
            prometheus_url, "sum(carbon_relay_points_rejected_total{job=\"carbon-relay-rs\"})"
        )
        baseline["ingest_rejected"] = vector_sum(
            prometheus_url, "sum(brownfield_ingest_points_rejected_total{job=\"go-carbon-rs\"})"
        )
        baseline["relay_accepted"] = vector_sum(
            prometheus_url, "sum(carbon_relay_points_accepted_total{job=\"carbon-relay-rs\"})"
        )
        baseline["ingest_accepted"] = vector_sum(
            prometheus_url, "sum(brownfield_ingest_points_accepted_total{job=\"go-carbon-rs\"})"
        )
        baseline["rows_written"] = vector_sum(
            prometheus_url, "sum(brownfield_ingest_clickhouse_rows_written_total{job=\"go-carbon-rs\"})"
        )
        baseline["relay_sent"] = vector_sum(
            prometheus_url, "sum(carbon_relay_points_sent_total{job=\"carbon-relay-rs\"})"
        )
    except ProbeError as exc:
        checks.append(
            _check(
                "write-path-baseline",
                "Prometheus exposes relay and ingest counters.",
                False,
                "readable counters",
                None,
                str(exc),
            )
        )
        return _finish(report, args)

    report["baseline"] = {
        "totals": baseline,
        "relay_rejected": vector_total(
            "carbon_relay_points_rejected_total{job=\"carbon-relay-rs\"}", prometheus_url
        ),
        "ingest_rejected": vector_total(
            "brownfield_ingest_points_rejected_total{job=\"go-carbon-rs\"}", prometheus_url
        ),
    }
    checks.append(
        _check(
            "write-path-baseline",
            "Prometheus exposes relay and ingest counters.",
            True,
            "readable counters",
            baseline,
            "captured counter baseline",
        )
    )

    sends: List[Dict[str, Any]] = []
    send_errors: List[str] = []
    try:
        plaintext_payload = encode_plaintext(workload["plaintext_points"])
        send_payload(args.carbon_host, args.carbon_port, plaintext_payload)
        sends.append(
            {
                "path": "plaintext",
                "endpoint": f"{args.carbon_host}:{args.carbon_port}",
                "bytes": len(plaintext_payload),
                "points": len(workload["plaintext_points"]),
            }
        )
    except ProbeError as exc:
        send_errors.append(str(exc))

    try:
        pickle_payload = encode_pickle(workload["pickle_points"])
        send_payload(args.carbon_host, args.pickle_port, pickle_payload)
        sends.append(
            {
                "path": "pickle",
                "endpoint": f"{args.carbon_host}:{args.pickle_port}",
                "bytes": len(pickle_payload),
                "points": len(workload["pickle_points"]),
            }
        )
    except ProbeError as exc:
        send_errors.append(str(exc))

    if args.inject_rejections:
        injected = []
        bad_plaintext = b"regression.write_path.injected-invalid-line\n"
        try:
            send_payload(args.carbon_host, args.carbon_port, bad_plaintext)
            injected.append(
                {
                    "path": "plaintext",
                    "endpoint": f"{args.carbon_host}:{args.carbon_port}",
                    "payload": bad_plaintext.decode("utf-8"),
                }
            )
        except ProbeError as exc:
            send_errors.append(str(exc))
        bad_pickle = struct.pack("!L", 5) + b"hello"
        try:
            send_payload(args.carbon_host, args.pickle_port, bad_pickle)
            injected.append(
                {
                    "path": "pickle",
                    "endpoint": f"{args.carbon_host}:{args.pickle_port}",
                    "bytes": len(bad_pickle),
                    "payload_hex": bad_pickle.hex(),
                }
            )
        except ProbeError as exc:
            send_errors.append(str(exc))
        report["injected_payloads"] = injected

    report["workload"]["sends"] = sends
    checks.append(
        _check(
            "write-path-sends",
            "Plaintext (relay) and pickle (ingest) workloads were sent.",
            not send_errors,
            "2 successful sends",
            len(sends),
            "; ".join(send_errors) if send_errors else "sent plaintext and pickle payloads",
        )
    )

    expected_total = len(workload["plaintext_points"]) + len(workload["pickle_points"])
    accepted_ok = False
    try:
        accepted_ok, acceptance_observation = wait_for_acceptance(
            prometheus_url, baseline, expected_total, args.wait_seconds
        )
    except ProbeError as exc:
        acceptance_observation = {"error": str(exc)}
    report["acceptance_wait"] = acceptance_observation
    if args.post_settle_seconds > 0:
        time.sleep(args.post_settle_seconds)

    after: Dict[str, float] = {}
    try:
        after["relay_rejected"] = vector_sum(
            prometheus_url, "sum(carbon_relay_points_rejected_total{job=\"carbon-relay-rs\"})"
        )
        after["ingest_rejected"] = vector_sum(
            prometheus_url, "sum(brownfield_ingest_points_rejected_total{job=\"go-carbon-rs\"})"
        )
        after["relay_accepted"] = vector_sum(
            prometheus_url, "sum(carbon_relay_points_accepted_total{job=\"carbon-relay-rs\"})"
        )
        after["ingest_accepted"] = vector_sum(
            prometheus_url, "sum(brownfield_ingest_points_accepted_total{job=\"go-carbon-rs\"})"
        )
        after["rows_written"] = vector_sum(
            prometheus_url, "sum(brownfield_ingest_clickhouse_rows_written_total{job=\"go-carbon-rs\"})"
        )
        after["relay_sent"] = vector_sum(
            prometheus_url, "sum(carbon_relay_points_sent_total{job=\"carbon-relay-rs\"})"
        )
    except ProbeError as exc:
        checks.append(
            _check(
                "write-path-after",
                "Post-workload Prometheus counters are readable.",
                False,
                "readable counters",
                None,
                str(exc),
            )
        )
        return _finish(report, args)

    deltas = {key: after[key] - baseline[key] for key in after}
    report["after"] = {
        "totals": after,
        "relay_rejected": vector_total("carbon_relay_points_rejected_total{job=\"carbon-relay-rs\"}", prometheus_url),
        "ingest_rejected": vector_total(
            "brownfield_ingest_points_rejected_total{job=\"go-carbon-rs\"}", prometheus_url
        ),
    }
    report["deltas"] = deltas
    report["expected_acceptance"] = {
        "plaintext_points": len(workload["plaintext_points"]),
        "pickle_points": len(workload["pickle_points"]),
        "total_points": expected_total,
    }

    checks.append(
        _check(
            "write-path-relay-rejections",
            "carbon-relay-rs rejected no points during the write workload.",
            deltas["relay_rejected"] == 0,
            0,
            deltas["relay_rejected"],
            f"relay rejected delta {deltas['relay_rejected']:.0f}",
        )
    )
    checks.append(
        _check(
            "write-path-ingest-rejections",
            "go-carbon-rs rejected no points during the write workload.",
            deltas["ingest_rejected"] == 0,
            0,
            deltas["ingest_rejected"],
            f"ingest rejected delta {deltas['ingest_rejected']:.0f}",
        )
    )
    checks.append(
        _check(
            "write-path-accepted",
            "Relay and ingest accepted the valid plaintext and pickle points.",
            deltas["relay_accepted"] >= len(workload["plaintext_points"])
            and deltas["ingest_accepted"] >= expected_total,
            {
                "relay_accepted": len(workload["plaintext_points"]),
                "ingest_accepted": expected_total,
            },
            {
                "relay_accepted": deltas["relay_accepted"],
                "ingest_accepted": deltas["ingest_accepted"],
            },
            f"accepted deltas relay={deltas['relay_accepted']:.0f} "
            f"ingest={deltas['ingest_accepted']:.0f}; wait_ok={accepted_ok}",
        )
    )
    checks.append(
        _check(
            "write-path-rows-written",
            "ClickHouse rows-written counter moved by at least the valid point count.",
            deltas["rows_written"] >= expected_total,
            expected_total,
            deltas["rows_written"],
            f"rows-written delta {deltas['rows_written']:.0f}",
        )
    )

    for label, metric, expected_values in (
        ("plaintext", workload["plaintext_metric"], [11.5, 12.5]),
        ("pickle", workload["pickle_metric"], [21.5, 22.5]),
    ):
        try:
            ok, actual, detail = render_check(args.render_url, workload, metric, expected_values)
        except Exception as exc:  # noqa: BLE001 - report as failed check
            ok, actual, detail = False, None, str(exc)
        checks.append(
            _check(
                f"write-path-render-{label}",
                f"graphite-api renders the {label} write-path series with the sent values.",
                ok,
                sorted(expected_values),
                actual,
                detail,
            )
        )

    return _finish(report, args)


def _finish(report: Dict[str, Any], args: argparse.Namespace) -> int:
    checks = report["checks"]
    passed = sum(1 for check in checks if check["status"] == "passed")
    failed = len(checks) - passed
    report["summary"] = {"total": len(checks), "passed": passed, "failed": failed}
    report["status"] = "passed" if failed == 0 else "failed"
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(
            json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        for check in checks:
            print(f"{check['status'].upper():6} {check['id']}: {check['detail']}")
        print(f"Summary: {passed} passed, {failed} failed ({len(checks)} total)")
        if args.report:
            print(f"Report: {args.report}")
    return 0 if failed == 0 else 1


def main(argv: Optional[List[str]] = None) -> int:
    args = _parser().parse_args(argv)
    try:
        return run(args)
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
