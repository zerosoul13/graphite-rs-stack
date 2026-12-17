#!/usr/bin/env python3
"""Extract readable conformance diffs and smoke failures from JSON reports.

CI runs this after the stack verification steps (including on failure) so the
uploaded artifact contains the actual expected/actual diffs instead of only the
one-line summary that the conformance runner prints.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, List, Optional

MAX_VALUE_CHARS = 2000


def _format_value(value: Any) -> str:
    try:
        rendered = json.dumps(value, ensure_ascii=False, sort_keys=True)
    except (TypeError, ValueError):
        rendered = repr(value)
    if len(rendered) > MAX_VALUE_CHARS:
        rendered = rendered[: MAX_VALUE_CHARS - 20] + "... (truncated)"
    return rendered


def _format_diff(diff: dict[str, Any]) -> List[str]:
    lines = [f"    DIFF kind={diff.get('kind', 'unknown')}"]
    if diff.get("path") is not None:
        lines.append(f"      path: {diff['path']}")
    if diff.get("message"):
        lines.append(f"      message: {diff['message']}")
    lines.append(f"      expected: {_format_value(diff.get('expected'))}")
    lines.append(f"      actual:   {_format_value(diff.get('actual'))}")
    return lines


def _conformance_lines(report: dict[str, Any]) -> List[str]:
    lines: List[str] = []
    summary = report.get("summary")
    if isinstance(summary, dict):
        lines.append(
            "summary: "
            + ", ".join(f"{key}={value}" for key, value in summary.items())
        )
    target = report.get("target")
    if isinstance(target, dict) and target.get("name"):
        profile = target.get("profile")
        suffix = f" (profile: {profile})" if profile else ""
        lines.append(f"target: {target['name']}{suffix}")

    failed_signals = [
        signal
        for signal in report.get("signals", [])
        if isinstance(signal, dict) and signal.get("status") in ("failed", "errored")
    ]
    if not failed_signals:
        lines.append("FAILED/ERRORED SIGNALS: none")
        return lines

    lines.append(f"FAILED/ERRORED SIGNALS: {len(failed_signals)}")
    for signal in failed_signals:
        lines.append(
            f"SIGNAL {signal.get('id', '<unknown>')} "
            f"status={signal.get('status')} title={signal.get('title', '')!r}"
        )
        if signal.get("error"):
            lines.append(f"  error: {signal['error']}")
        for observation in signal.get("observations", []):
            if not isinstance(observation, dict):
                continue
            if observation.get("status") not in ("failed", "errored"):
                continue
            lines.append(
                f"  OBSERVATION {observation.get('id', '<unknown>')} "
                f"kind={observation.get('kind', '<unknown>')} "
                f"status={observation.get('status')}"
            )
            if observation.get("error"):
                lines.append(f"    error: {observation['error']}")
            diffs = observation.get("diffs") or []
            for diff in diffs:
                if isinstance(diff, dict):
                    lines.extend(_format_diff(diff))
            if not diffs and observation.get("expected") is not None:
                lines.append(
                    f"    expected: {_format_value(observation.get('expected'))}"
                )
                lines.append(
                    f"    actual:   {_format_value(observation.get('actual'))}"
                )
    return lines


def _metric_smoke_lines(report: dict[str, Any]) -> List[str]:
    lines: List[str] = []
    summary = report.get("summary")
    if isinstance(summary, dict):
        lines.append(
            "summary: "
            + ", ".join(f"{key}={value}" for key, value in summary.items())
        )
    failed_checks = [
        check
        for check in report.get("checks", [])
        if isinstance(check, dict) and check.get("status") != "passed"
    ]
    if not failed_checks:
        lines.append("FAILED CHECKS: none")
        return lines
    lines.append(f"FAILED CHECKS: {len(failed_checks)}")
    for check in failed_checks:
        lines.append(
            f"CHECK {check.get('id', '<unknown>')} status={check.get('status')}"
        )
        if check.get("description"):
            lines.append(f"  description: {check['description']}")
        if check.get("detail"):
            lines.append(f"  detail: {check['detail']}")
        lines.append(f"  expected: {_format_value(check.get('expected'))}")
        lines.append(f"  actual:   {_format_value(check.get('actual'))}")
    return lines


def _generic_lines(report: dict[str, Any]) -> List[str]:
    lines = ["unrecognized report schema; top-level keys:"]
    lines.append("  " + ", ".join(sorted(str(key) for key in report)))
    return lines


def describe_report(path: Path) -> List[str]:
    lines = [f"== {path} =="]
    if not path.is_file():
        lines.append("report not found")
        return lines
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        lines.append(f"unable to read report: {error}")
        return lines
    if not isinstance(payload, dict):
        lines.append(f"unexpected report type: {type(payload).__name__}")
        return lines
    if "signals" in payload:
        lines.extend(_conformance_lines(payload))
    elif "checks" in payload:
        lines.extend(_metric_smoke_lines(payload))
    else:
        lines.extend(_generic_lines(payload))
    return lines


def build_diagnostics(paths: Iterable[Path]) -> str:
    lines = [
        "Brownfield Graphite CI diagnostics",
        "generated_at: "
        + datetime.now(tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    ]
    for path in paths:
        lines.append("")
        lines.extend(describe_report(path))
    return "\n".join(lines) + "\n"


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "reports",
        nargs="+",
        type=Path,
        help="conformance and/or metric-smoke JSON reports",
    )
    parser.add_argument(
        "--out",
        type=Path,
        help="write the diagnostics to this path instead of stdout",
    )
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    args = _parser().parse_args(argv)
    text = build_diagnostics(args.reports)
    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text, encoding="utf-8")
        print(f"Wrote diagnostics to {args.out}")
    else:
        print(text, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
