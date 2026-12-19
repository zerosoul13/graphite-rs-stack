#!/usr/bin/env python3
"""Prove the stack healthcheck is not false-green and recovers after faults.

Checks performed against a running Compose stack:

1. Baseline: ingest, carbon-relay, and graphite-api `/readyz` are 200 and
   (optionally) every Compose service reports healthy.
2. ClickHouse outage: stop the ClickHouse container, wait for ingest
   `/readyz` to turn 503 (and, with ``--require-container-health``, for the
   ingest container health to become ``unhealthy``), then start ClickHouse and
   wait for 200/healthy again.
3. Write-path outage while reads still work: rename the metrics table so a
   shallow ``SELECT 1`` ping would still succeed while writes/table access are
   broken. Wait for ingest and graphite-api `/readyz` to turn 503 (and both
   container healths to become unhealthy), rename the table back, then wait for
   200/healthy again on both.
4. Relay destination outage: stop the ingest container so the relay's
   configured TCP destination is unreachable. Wait for carbon-relay `/readyz`
   to turn 503 (and, with ``--require-container-health``, for the carbon-relay
   container health to become ``unhealthy``) while `/health` stays 200, then
   start ingest and wait for 200/healthy again.
5. Recovery: send a fresh metric through the documented Carbon TCP path and
   verify it lands in ClickHouse and is visible via graphite-api and Grafana.
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from ingestion_smoke import SmokeError, verify_live_ingestion
from stacklib import (
    body_snippet,
    clickhouse_request,
    env,
    http_request,
    service_urls,
    validate_identifier,
)

EXPECTED_SERVICES = (
    "clickhouse",
    "ingest",
    "carbon-relay",
    "graphite-api",
    "graphite-web",
    "graphite-web-exporter",
    "prometheus",
    "grafana",
    "alloy",
)


class GateError(RuntimeError):
    pass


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


def resolve_compose_cmd(explicit: Optional[str]) -> str:
    if explicit:
        return explicit
    for key in ("COMPOSE_CMD", "COMPOSE"):
        value = os.environ.get(key, "").strip()
        if value:
            return value
    for candidate in (["docker", "compose"], ["podman", "compose"], ["podman-compose"], ["docker-compose"]):
        try:
            result = subprocess.run(
                candidate + ["version"],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            continue
        if result.returncode == 0:
            return " ".join(candidate)
    raise GateError(
        "no working Compose command found; pass --compose-cmd or set COMPOSE"
    )


def compose_run(
    compose_cmd: str,
    compose_files: str,
    args: List[str],
    timeout: float = 120.0,
) -> subprocess.CompletedProcess[str]:
    command = shlex.split(compose_cmd) + shlex.split(compose_files) + args
    try:
        return subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise GateError(f"failed to run {' '.join(command)}: {error}") from error


def parse_compose_ps_json(text: str) -> List[Dict[str, Any]]:
    stripped = text.strip()
    if not stripped:
        return []
    try:
        payload = json.loads(stripped)
    except json.JSONDecodeError:
        entries: List[Dict[str, Any]] = []
        for line in stripped.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                parsed = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(parsed, dict):
                entries.append(parsed)
        return entries
    if isinstance(payload, dict):
        return [payload]
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    return []


def compose_health(
    compose_cmd: str, compose_files: str, timeout: float = 30.0
) -> Dict[str, str]:
    result = compose_run(
        compose_cmd, compose_files, ["ps", "--format", "json"], timeout=timeout
    )
    if result.returncode != 0:
        raise GateError(
            f"compose ps failed ({result.returncode}): {result.stderr.strip() or result.stdout.strip()}"
        )
    health: Dict[str, str] = {}
    for entry in parse_compose_ps_json(result.stdout):
        service = str(entry.get("Service") or entry.get("service") or "")
        if not service:
            continue
        status = entry.get("Health") or entry.get("health") or entry.get("Status") or ""
        health[service] = str(status).strip().lower()
    return health


def readyz(
    urls: Dict[str, str], service: str = "ingest"
) -> Tuple[Optional[int], str]:
    try:
        # go-carbon-rs and graphite-api-rs probe ClickHouse with their
        # configured timeouts (10s/15s), so allow more than that here.
        response = http_request(urls[service] + "/readyz", timeout=15.0)
        return response.status, body_snippet(response, 300)
    except Exception as error:  # noqa: BLE001 - collect as diagnostic
        return None, str(error)


def relay_readyz(urls: Dict[str, str]) -> Tuple[Optional[int], str]:
    try:
        response = http_request(urls["carbon_relay"] + "/readyz", timeout=5.0)
        return response.status, body_snippet(response, 300)
    except Exception as error:  # noqa: BLE001 - collect as diagnostic
        return None, str(error)


def relay_health(urls: Dict[str, str]) -> Tuple[Optional[int], str]:
    try:
        response = http_request(urls["carbon_relay"] + "/health", timeout=5.0)
        return response.status, body_snippet(response, 300)
    except Exception as error:  # noqa: BLE001 - collect as diagnostic
        return None, str(error)


def _wait_probe(
    probe: Any,
    name: str,
    expected: int,
    timeout: float,
) -> Tuple[int, str]:
    deadline = time.monotonic() + timeout
    last: Tuple[Optional[int], str] = (None, "no probe yet")
    while True:
        last = probe()
        if last[0] == expected:
            return expected, last[1]
        if time.monotonic() >= deadline:
            raise GateError(
                f"{name} did not return HTTP {expected} within {timeout:.0f}s "
                f"(last: HTTP {last[0]} {last[1]!r})"
            )
        time.sleep(0.5)


def wait_readyz(
    urls: Dict[str, str],
    expected: int,
    timeout: float,
    service: str = "ingest",
) -> Tuple[int, str]:
    label = service.replace("_", "-")
    return _wait_probe(
        lambda: readyz(urls, service), f"{label} /readyz", expected, timeout
    )


def wait_relay_readyz(
    urls: Dict[str, str], expected: int, timeout: float
) -> Tuple[int, str]:
    return _wait_probe(
        lambda: relay_readyz(urls), "carbon-relay /readyz", expected, timeout
    )

def wait_health(
    compose_cmd: str,
    compose_files: str,
    service: str,
    expected: str,
    timeout: float,
) -> str:
    deadline = time.monotonic() + timeout
    last: Dict[str, str] = {}
    while True:
        last = compose_health(compose_cmd, compose_files)
        if last.get(service) == expected:
            return expected
        if time.monotonic() >= deadline:
            raise GateError(
                f"container {service} health did not become {expected!r} within "
                f"{timeout:.0f}s (observed: {last.get(service)!r}; all: {last!r})"
            )
        time.sleep(1.0)


def wait_all_healthy(
    compose_cmd: str, compose_files: str, timeout: float
) -> Dict[str, str]:
    deadline = time.monotonic() + timeout
    last: Dict[str, str] = {}
    while True:
        last = compose_health(compose_cmd, compose_files)
        missing = [
            service for service in EXPECTED_SERVICES if last.get(service) != "healthy"
        ]
        if not missing:
            return last
        if time.monotonic() >= deadline:
            raise GateError(
                "not every service reports healthy within "
                f"{timeout:.0f}s: "
                + ", ".join(f"{service}={last.get(service)!r}" for service in missing)
            )
        time.sleep(1.0)


def rename_table(from_table: str, to_table: str) -> None:
    response = clickhouse_request(
        f"RENAME TABLE {from_table} TO {to_table}", timeout=15.0
    )
    if response.status != 200:
        raise GateError(
            f"RENAME TABLE {from_table} TO {to_table} failed (HTTP {response.status}): "
            f"{body_snippet(response)}"
        )


def execute_gate(
    compose_cmd: str,
    compose_files: str,
    timeout: float,
    require_container_health: bool,
    checks: List[Dict[str, Any]],
) -> None:
    urls = service_urls()
    database = validate_identifier(
        env("CLICKHOUSE_DATABASE", "graphite"), "CLICKHOUSE_DATABASE"
    )
    table = validate_identifier(env("CLICKHOUSE_TABLE", "metrics"), "CLICKHOUSE_TABLE")
    table_ref = f"`{database}`.`{table}`"
    hold = f"{table}_readiness_hold"
    hold_ref = f"`{database}`.`{hold}`"
    clickhouse_stopped = False
    table_renamed = False
    ingest_stopped = False

    try:
        status, body = wait_readyz(urls, 200, timeout)
        relay_status, relay_body = wait_relay_readyz(urls, 200, timeout)
        api_status, api_body = wait_readyz(
            urls, 200, timeout, service="graphite_api"
        )
        if require_container_health:
            observed = wait_all_healthy(compose_cmd, compose_files, max(timeout, 60.0))
            checks.append(
                _check(
                    "baseline-healthy",
                    "All Compose services, ingest, carbon-relay, and graphite-api /readyz report healthy.",
                    True,
                    "all healthy",
                    observed,
                    f"all {len(EXPECTED_SERVICES)} services healthy; ingest /readyz HTTP {status} "
                    f"{body!r}; carbon-relay /readyz HTTP {relay_status} {relay_body!r}; "
                    f"graphite-api /readyz HTTP {api_status} {api_body!r}",
                )
            )
        else:
            checks.append(
                _check(
                    "baseline-healthy",
                    "Ingest and carbon-relay /readyz report ready before faults are injected.",
                    True,
                    200,
                    status,
                    f"ingest /readyz HTTP {status} {body!r}; "
                    f"carbon-relay /readyz HTTP {relay_status} {relay_body!r}",
                )
            )
        checks.append(
            _check(
                "baseline-graphite-api-ready",
                "Graphite API /readyz reports ready before faults are injected.",
                True,
                200,
                api_status,
                f"graphite-api /readyz HTTP {api_status} {api_body!r}",
            )
        )

        # --- ClickHouse outage -------------------------------------------------
        stop = compose_run(compose_cmd, compose_files, ["stop", "clickhouse"])
        if stop.returncode != 0:
            raise GateError(
                f"compose stop clickhouse failed ({stop.returncode}): "
                f"{stop.stderr.strip() or stop.stdout.strip()}"
            )
        clickhouse_stopped = True
        status, body = wait_readyz(urls, 503, timeout)
        detail = f"ingest /readyz HTTP {status} {body!r} after ClickHouse stop"
        if require_container_health:
            wait_health(
                compose_cmd,
                compose_files,
                "ingest",
                "unhealthy",
                max(timeout, 45.0),
            )
            detail += "; container health unhealthy"
        checks.append(
            _check(
                "clickhouse-outage-unhealthy",
                "Stopping ClickHouse makes ingest /readyz (and container health) fail.",
                True,
                503,
                status,
                detail,
            )
        )
        start = compose_run(compose_cmd, compose_files, ["start", "clickhouse"])
        if start.returncode != 0:
            raise GateError(
                f"compose start clickhouse failed ({start.returncode}): "
                f"{start.stderr.strip() or start.stdout.strip()}"
            )
        clickhouse_stopped = False
        status, body = wait_readyz(urls, 200, max(timeout, 120.0))
        detail = f"ingest /readyz HTTP {status} {body!r} after ClickHouse restart"
        if require_container_health:
            wait_health(
                compose_cmd,
                compose_files,
                "ingest",
                "healthy",
                max(timeout, 60.0),
            )
            detail += "; container health healthy"
        checks.append(
            _check(
                "clickhouse-outage-recovery",
                "Restarting ClickHouse returns ingest to ready without a restart.",
                True,
                200,
                status,
                detail,
            )
        )

        # --- Write-path outage while reads still succeed ----------------------
        rename_table(table_ref, hold_ref)
        table_renamed = True
        status, body = wait_readyz(urls, 503, min(timeout, 20.0))
        detail = (
            f"ingest /readyz HTTP {status} {body!r} with {table} renamed "
            "(SELECT 1 would still succeed)"
        )
        if require_container_health:
            wait_health(
                compose_cmd,
                compose_files,
                "ingest",
                "unhealthy",
                max(timeout, 45.0),
            )
            detail += "; container health unhealthy"
        checks.append(
            _check(
                "write-path-unhealthy",
                "Renaming the metrics table makes ingest /readyz (and container health) fail.",
                True,
                503,
                status,
                detail,
            )
        )
        api_status, api_body = wait_readyz(
            urls, 503, min(timeout, 20.0), service="graphite_api"
        )
        api_detail = (
            f"graphite-api /readyz HTTP {api_status} {api_body!r} with {table} renamed "
            "(SELECT 1 would still succeed)"
        )
        if require_container_health:
            wait_health(
                compose_cmd,
                compose_files,
                "graphite-api",
                "unhealthy",
                max(timeout, 45.0),
            )
            api_detail += "; container health unhealthy"
        checks.append(
            _check(
                "write-path-api-unhealthy",
                "Renaming the metrics table makes graphite-api /readyz (and container health) fail.",
                True,
                503,
                api_status,
                api_detail,
            )
        )
        rename_table(hold_ref, table_ref)
        table_renamed = False
        status, body = wait_readyz(urls, 200, max(timeout, 30.0))
        detail = f"ingest /readyz HTTP {status} {body!r} after restoring {table}"
        if require_container_health:
            wait_health(
                compose_cmd,
                compose_files,
                "ingest",
                "healthy",
                max(timeout, 45.0),
            )
            detail += "; container health healthy"
        checks.append(
            _check(
                "write-path-recovery",
                "Restoring the metrics table returns ingest to ready and healthy.",
                True,
                200,
                status,
                detail,
            )
        )
        api_status, api_body = wait_readyz(
            urls, 200, max(timeout, 30.0), service="graphite_api"
        )
        api_detail = (
            f"graphite-api /readyz HTTP {api_status} {api_body!r} after restoring {table}"
        )
        if require_container_health:
            wait_health(
                compose_cmd,
                compose_files,
                "graphite-api",
                "healthy",
                max(timeout, 45.0),
            )
            api_detail += "; container health healthy"
        checks.append(
            _check(
                "write-path-api-recovery",
                "Restoring the metrics table returns graphite-api to ready and healthy.",
                True,
                200,
                api_status,
                api_detail,
            )
        )

        # --- Relay destination outage -----------------------------------------
        stop = compose_run(compose_cmd, compose_files, ["stop", "ingest"])
        if stop.returncode != 0:
            raise GateError(
                f"compose stop ingest failed ({stop.returncode}): "
                f"{stop.stderr.strip() or stop.stdout.strip()}"
            )
        ingest_stopped = True
        status, body = wait_relay_readyz(urls, 503, timeout)
        health_status, health_body = relay_health(urls)
        if health_status != 200:
            raise GateError(
                "carbon-relay /health liveness did not stay 200 during the destination outage "
                f"(got HTTP {health_status} {health_body!r})"
            )
        detail = (
            f"carbon-relay /readyz HTTP {status} {body!r} after ingest stop; "
            f"/health HTTP {health_status} {health_body!r}"
        )
        if require_container_health:
            wait_health(
                compose_cmd,
                compose_files,
                "carbon-relay",
                "unhealthy",
                max(timeout, 45.0),
            )
            detail += "; container health unhealthy"
        checks.append(
            _check(
                "relay-destination-outage-unhealthy",
                "Stopping ingest makes carbon-relay /readyz (and container health) fail while /health stays live.",
                True,
                503,
                status,
                detail,
            )
        )
        start = compose_run(compose_cmd, compose_files, ["start", "ingest"])
        if start.returncode != 0:
            raise GateError(
                f"compose start ingest failed ({start.returncode}): "
                f"{start.stderr.strip() or start.stdout.strip()}"
            )
        ingest_stopped = False
        ingest_status, ingest_body = wait_readyz(urls, 200, max(timeout, 60.0))
        status, body = wait_relay_readyz(urls, 200, max(timeout, 60.0))
        detail = (
            f"carbon-relay /readyz HTTP {status} {body!r} after ingest restart; "
            f"ingest /readyz HTTP {ingest_status} {ingest_body!r}"
        )
        if require_container_health:
            wait_health(
                compose_cmd,
                compose_files,
                "carbon-relay",
                "healthy",
                max(timeout, 45.0),
            )
            detail += "; container health healthy"
        checks.append(
            _check(
                "relay-destination-outage-recovery",
                "Restarting ingest returns carbon-relay to ready and healthy without a restart.",
                True,
                200,
                status,
                detail,
            )
        )

        # --- Fresh ingestion recovers -----------------------------------------
        summary = verify_live_ingestion(
            carbon_host=env("CARBON_HOST", "127.0.0.1"),
            carbon_port=int(env("CARBON_PORT", "2003")),
            wait_seconds=max(min(timeout, 30.0), 20.0),
        )
        checks.append(
            _check(
                "recovery-ingestion",
                "A fresh metric flows through the documented path after recovery.",
                True,
                "stored, rendered, visible in Grafana",
                "passed",
                summary,
            )
        )
        if require_container_health:
            observed = wait_all_healthy(compose_cmd, compose_files, max(timeout, 90.0))
            checks.append(
                _check(
                    "recovery-all-healthy",
                    "Every Compose service reports healthy again after recovery.",
                    True,
                    "all healthy",
                    observed,
                    f"all {len(EXPECTED_SERVICES)} services healthy after recovery",
                )
            )
    finally:
        cleanup_errors: List[str] = []
        if table_renamed:
            try:
                rename_table(hold_ref, table_ref)
            except Exception as error:  # noqa: BLE001 - best-effort cleanup
                cleanup_errors.append(f"restore table: {error}")
        if clickhouse_stopped:
            result = compose_run(compose_cmd, compose_files, ["start", "clickhouse"])
            if result.returncode != 0:
                cleanup_errors.append(
                    f"start clickhouse: {result.stderr.strip() or result.stdout.strip()}"
                )
        if ingest_stopped:
            result = compose_run(compose_cmd, compose_files, ["start", "ingest"])
            if result.returncode != 0:
                cleanup_errors.append(
                    f"start ingest: {result.stderr.strip() or result.stdout.strip()}"
                )
        if cleanup_errors:
            print(
                "WARNING readiness-gate cleanup: " + "; ".join(cleanup_errors),
                file=sys.stderr,
            )
    return None


def _finish(
    checks: List[Dict[str, Any]], args: argparse.Namespace, error: Optional[str]
) -> int:
    passed = sum(1 for check in checks if check["status"] == "passed")
    failed = len(checks) - passed + (1 if error else 0)
    report = {
        "schema": 1,
        "generated_at": datetime.now(tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "compose_cmd": args.compose_cmd,
        "require_container_health": args.require_container_health,
        "summary": {"total": passed + failed, "passed": passed, "failed": failed},
        "checks": checks,
    }
    if error:
        report["error"] = error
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
        if error:
            print(f"FAILED error: {error}")
        print(f"Summary: {passed} passed, {failed} failed ({passed + failed} total)")
        if args.report:
            print(f"Report: {args.report}")
    return 0 if failed == 0 else 1


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compose-cmd", help="Compose command (default: auto-detect/COMPOSE)")
    parser.add_argument(
        "--compose-files",
        default=env("COMPOSE_FILES", "-f compose.yaml"),
        help="Compose file flags (default: $COMPOSE_FILES or -f compose.yaml)",
    )
    parser.add_argument("--timeout", type=float, default=30.0)
    parser.add_argument(
        "--require-container-health",
        action="store_true",
        help="also assert Docker/Podman container health states (Docker Compose v2)",
    )
    parser.add_argument("--report", type=Path)
    parser.add_argument("--json", action="store_true")
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    args = _parser().parse_args(argv)
    checks: List[Dict[str, Any]] = []
    error: Optional[str] = None
    try:
        args.compose_cmd = resolve_compose_cmd(args.compose_cmd)
        execute_gate(
            args.compose_cmd,
            args.compose_files,
            args.timeout,
            args.require_container_health,
            checks,
        )
    except (GateError, SmokeError) as exc:
        error = str(exc)
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        error = f"{type(exc).__name__}: {exc}"
    return _finish(checks, args, error)


if __name__ == "__main__":
    raise SystemExit(main())
