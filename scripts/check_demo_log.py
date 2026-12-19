#!/usr/bin/env python3
"""Assert that a `make demo` log matches the documented one-command quickstart."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

EXPECTED_CHECKS = (
    "ClickHouse",
    "Rust Graphite API",
    "graphite-web",
    "Prometheus",
    "Grafana",
    "Live ingestion",
)


def check_log(text: str, provider: str = "docker compose") -> list[str]:
    lines = text.splitlines()
    errors: list[str] = []

    selection_line = f"Starting the Brownfield Graphite stack with: {provider}"
    if selection_line not in lines:
        errors.append(f"missing Compose selection line: {selection_line!r}")

    pass_lines = [line for line in lines if line.startswith("PASS ")]
    expected_prefixes = [f"PASS {name}:" for name in EXPECTED_CHECKS]
    if len(pass_lines) != len(expected_prefixes):
        errors.append(
            f"expected {len(expected_prefixes)} PASS lines, found {len(pass_lines)}"
        )
    for prefix in expected_prefixes:
        if not any(line.startswith(prefix) for line in pass_lines):
            errors.append(f"missing {prefix!r} section")

    fail_lines = [line for line in lines if line.startswith("FAIL ")]
    if fail_lines:
        errors.append("found failure output: " + "; ".join(fail_lines[:3]))

    if "Verification passed." not in lines:
        errors.append("missing final 'Verification passed.' line")

    return errors


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log", type=Path, help="path to the captured `make demo` log")
    parser.add_argument(
        "--provider",
        default="docker compose",
        help="Compose command that `make demo` should report selecting",
    )
    args = parser.parse_args(argv)

    try:
        text = args.log.read_text(encoding="utf-8", errors="replace")
    except OSError as error:
        print(f"error: cannot read {args.log}: {error}", file=sys.stderr)
        return 1

    errors = check_log(text, provider=args.provider)
    if errors:
        for error in errors:
            print(f"error: {error}", file=sys.stderr)
        return 1

    print(f"make demo output OK ({args.log})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
