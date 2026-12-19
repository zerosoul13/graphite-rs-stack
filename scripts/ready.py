#!/usr/bin/env python3
"""Wait until every Brownfield stack service answers its readiness endpoint."""

from __future__ import annotations

import concurrent.futures
import sys
import time
import urllib.parse
from typing import Callable

from stacklib import clickhouse_ping, env, http_request, service_urls


def require_http(url: str) -> None:
    response = http_request(url, timeout=3.0)
    if response.status != 200:
        raise RuntimeError(f"HTTP {response.status}")


def build_checks() -> list[tuple[str, Callable[[], None]]]:
    urls = service_urls()

    def check_clickhouse() -> None:
        if not clickhouse_ping():
            raise RuntimeError("ClickHouse /ping did not return Ok")

    def check_grafana() -> None:
        require_http(urls["grafana"] + "/api/health")

    def check_graphite_web() -> None:
        query = urllib.parse.urlencode({"format": "json", "query": "*"})
        require_http(urls["graphite_web"] + "/metrics/find?" + query)

    return [
        ("ClickHouse", check_clickhouse),
        ("ingest", lambda: require_http(urls["ingest"] + "/readyz")),
        ("carbon-relay", lambda: require_http(urls["carbon_relay"] + "/readyz")),
        ("graphite-api", lambda: require_http(urls["graphite_api"] + "/readyz")),
        ("graphite-web", check_graphite_web),
        (
            "graphite-web-exporter",
            lambda: require_http(urls["graphite_web_metrics"] + "/healthz"),
        ),
        ("prometheus", lambda: require_http(urls["prometheus"] + "/-/ready")),
        ("grafana", check_grafana),
        ("alloy", lambda: require_http(urls["alloy"] + "/-/ready")),
    ]


def main() -> int:
    timeout = float(env("READY_TIMEOUT_SECONDS", "240"))
    interval = 1.5
    deadline = time.monotonic() + timeout
    pending = dict(build_checks())
    last_errors: dict[str, str] = {}

    print("Waiting for stack services to become ready...", flush=True)
    with concurrent.futures.ThreadPoolExecutor(
        max_workers=max(1, len(pending))
    ) as executor:
        while pending:
            futures = {
                executor.submit(check): name for name, check in pending.items()
            }
            for future in concurrent.futures.as_completed(futures):
                name = futures[future]
                try:
                    future.result()
                except Exception as error:  # noqa: BLE001 - report service health
                    last_errors[name] = str(error)
                else:
                    last_errors.pop(name, None)
                    pending.pop(name, None)
                    print(f"  ready: {name}", flush=True)

            if not pending:
                break
            if time.monotonic() >= deadline:
                print(
                    f"Timed out after {timeout:.0f}s waiting for services:",
                    file=sys.stderr,
                )
                for name in sorted(pending):
                    print(f"  {name}: {last_errors.get(name, 'not ready')}", file=sys.stderr)
                return 1
            time.sleep(interval)

    print("All stack services are ready.", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
