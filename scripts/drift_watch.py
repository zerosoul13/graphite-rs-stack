#!/usr/bin/env python3
"""Summarize nightly conformance/parity reports and render drift alerts.

Reads the JSON reports downloaded by the nightly workflow, validates each
report's shape, checks runtime oracle commits against ``oracles/pins.json``,
and writes ``summary.json``, ``summary.md``, ``issue-title.txt``, and
``issue-body.md``. The workflow uses the summary to push report history and to
open or comment on a deduplicated GitHub issue.
"""

from __future__ import annotations

import argparse
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_MANIFEST = Path("oracles/pins.json")
MAX_DIFFS_PER_CHECK = 30
MAX_VALUE_CHARS = 400
MAX_LOG_EXCERPT_LINES = 60

EXPECTED_CHECKS: List[Dict[str, str]] = [
    {
        "id": "reference-graphite",
        "kind": "conformance",
        "file": "reference-graphite.json",
        "label": "Golden-signal conformance (graphite-web oracle)",
    },
    {
        "id": "legacy-graphite-api",
        "kind": "conformance",
        "file": "legacy-graphite-api.json",
        "label": "Golden-signal conformance (graphite-api oracle)",
    },
    {
        "id": "graphite-rs-stack",
        "kind": "conformance",
        "file": "graphite-rs-stack.json",
        "label": "Golden-signal conformance (Graphite Rust stack)",
    },
    {
        "id": "graphite-api-rs",
        "kind": "conformance",
        "file": "graphite-api-rs.json",
        "label": "Golden-signal conformance (graphite-api-rs)",
    },
    {
        "id": "go-carbon-parity",
        "kind": "go-carbon-parity",
        "file": "go-carbon-parity.json",
        "label": "go-carbon v0.19.1 oracle parity (go-carbon-rs)",
    },
    {
        "id": "carbon-relay-parity",
        "kind": "carbon-relay-parity",
        "file": "carbon-relay-parity.json",
        "label": "carbon-relay-ng v1.5.22 oracle parity (carbon-relay-rs)",
    },
    {
        "id": "oracle-pins",
        "kind": "oracle-pins",
        "file": "oracle-pins.json",
        "label": "Oracle pin consistency and upstream drift",
    },
    {
        "id": "component-pins",
        "kind": "component-pins",
        "file": "component-pins.json",
        "label": "Component pin freshness (reviewed component mains)",
    },
    {
        "id": "adversarial",
        "kind": "adversarial",
        "file": "adversarial.json",
        "label": "Adversarial oracle parity corpus (gated)",
    },
]


def _truncate(value: Any, limit: int = MAX_VALUE_CHARS) -> str:
    if isinstance(value, (dict, list)):
        text = json.dumps(value, ensure_ascii=False, sort_keys=True)
    elif value is None:
        return "null"
    else:
        text = str(value)
    if len(text) > limit:
        return text[: limit - 3] + "..."
    return text


def _load_json(path: Path) -> Tuple[Optional[Any], Optional[str]]:
    if not path.is_file():
        return None, "report not found"
    try:
        with path.open("r", encoding="utf-8") as handle:
            return json.load(handle), None
    except (OSError, ValueError) as exc:
        return None, f"invalid JSON: {exc}"


def _manifest_commits(manifest_path: Path) -> Dict[str, str]:
    payload, error = _load_json(manifest_path)
    if error or not isinstance(payload, dict):
        return {}
    commits: Dict[str, str] = {}
    for name, pin in (payload.get("pins") or {}).items():
        if isinstance(pin, dict) and isinstance(pin.get("commit"), str):
            commits[name] = pin["commit"]
    return commits


def _commit_matches(actual: Optional[str], expected: Optional[str]) -> bool:
    if not actual or not expected:
        return False
    return expected.startswith(actual) or actual.startswith(expected)


def _parse_conformance(
    spec: Dict[str, str],
    path: Path,
    commits: Dict[str, str],
) -> Dict[str, Any]:
    check: Dict[str, Any] = {
        "id": spec["id"],
        "kind": spec["kind"],
        "label": spec["label"],
        "report_file": spec["file"],
        "status": "passed",
        "error": None,
        "summary": {},
        "diffs": [],
        "failed_signals": [],
        "oracle": None,
    }
    payload, error = _load_json(path)
    if error:
        check["status"] = "missing" if error == "report not found" else "error"
        check["error"] = error
        return check
    if not isinstance(payload, dict) or payload.get("schema") != 1:
        check["status"] = "error"
        check["error"] = "conformance report schema is not 1"
        return check
    summary = payload.get("summary")
    signals = payload.get("signals")
    if not isinstance(summary, dict) or not isinstance(signals, list):
        check["status"] = "error"
        check["error"] = "conformance report missing summary or signals"
        return check
    check["summary"] = {
        key: summary.get(key, 0)
        for key in ("total", "passed", "failed", "skipped", "errored")
    }
    check["exit_code"] = payload.get("exit_code")
    target = payload.get("target") or {}
    if isinstance(target, dict):
        check["oracle"] = target.get("oracles")
    failed = 0
    errored = 0
    diffs: List[Dict[str, Any]] = []
    failed_signals: List[Dict[str, Any]] = []
    for signal in signals:
        if not isinstance(signal, dict):
            continue
        status = signal.get("status")
        if status not in ("failed", "errored"):
            continue
        if status == "failed":
            failed += 1
        else:
            errored += 1
        observation_diffs: List[Dict[str, Any]] = []
        for observation in signal.get("observations") or []:
            if not isinstance(observation, dict):
                continue
            if observation.get("status") not in ("failed", "errored"):
                continue
            for diff in observation.get("diffs") or []:
                if not isinstance(diff, dict):
                    continue
                entry = {
                    "signal": signal.get("id"),
                    "observation": observation.get("id"),
                    "kind": diff.get("kind"),
                    "message": diff.get("message"),
                    "path": diff.get("path"),
                    "expected": diff.get("expected"),
                    "actual": diff.get("actual"),
                }
                observation_diffs.append(entry)
                diffs.append(entry)
        failed_signals.append(
            {
                "id": signal.get("id"),
                "title": signal.get("title"),
                "status": status,
                "reason": signal.get("reason"),
                "error": signal.get("error"),
                "diffs": observation_diffs,
            }
        )
    check["failed_signals"] = failed_signals
    check["diffs"] = diffs[:MAX_DIFFS_PER_CHECK]
    check["diff_count"] = len(diffs)
    failed_in_report = summary.get("failed", 0) or 0
    errored_in_report = summary.get("errored", 0) or 0
    exit_code = payload.get("exit_code")
    if (
        failed
        or errored
        or failed_in_report
        or errored_in_report
        or (exit_code is not None and exit_code != 0)
    ):
        check["status"] = "failed"
        detail = []
        if failed_in_report:
            detail.append(f"{failed_in_report} failed")
        if errored_in_report:
            detail.append(f"{errored_in_report} errored")
        if exit_code not in (None, 0):
            detail.append(f"exit_code {exit_code}")
        check["error"] = ", ".join(detail) if detail else "failed signals present"
    return check


def _parse_go_carbon_parity(
    spec: Dict[str, str],
    path: Path,
    commits: Dict[str, str],
) -> Dict[str, Any]:
    check: Dict[str, Any] = {
        "id": spec["id"],
        "kind": spec["kind"],
        "label": spec["label"],
        "report_file": spec["file"],
        "status": "passed",
        "error": None,
        "summary": {},
        "diffs": [],
        "oracle": None,
    }
    payload, error = _load_json(path)
    if error:
        check["status"] = "missing" if error == "report not found" else "error"
        check["error"] = error
        return check
    if not isinstance(payload, dict):
        check["status"] = "error"
        check["error"] = "parity report must be a JSON object"
        return check
    summary = payload.get("summary")
    if not isinstance(summary, dict):
        check["status"] = "error"
        check["error"] = "parity report missing summary"
        return check
    unexpected = payload.get("unexpected_differences")
    if not isinstance(unexpected, list):
        check["status"] = "error"
        check["error"] = "parity report missing unexpected_differences list"
        return check
    check["summary"] = summary
    check["oracle"] = {
        "version": payload.get("oracle"),
        "commit": payload.get("oracle_commit"),
    }
    check["diffs"] = unexpected[:MAX_DIFFS_PER_CHECK]
    check["diff_count"] = len(unexpected)
    problems: List[str] = []
    if unexpected:
        problems.append(f"{len(unexpected)} unexpected difference(s)")
    in_contract_failed = summary.get("in_contract_failed", 0) or 0
    if in_contract_failed:
        problems.append(f"{in_contract_failed} in-contract scenario(s) failed")
    reported_unexpected = summary.get("unexpected_differences", 0) or 0
    if reported_unexpected:
        problems.append(f"summary reports {reported_unexpected} unexpected difference(s)")
    expected_commit = commits.get("go-carbon")
    oracle_commit = payload.get("oracle_commit")
    if expected_commit and not _commit_matches(oracle_commit, expected_commit):
        problems.append(
            f"parity harness used oracle commit {oracle_commit!r}, manifest pins {expected_commit}"
        )
    if problems:
        check["status"] = "failed"
        check["error"] = "; ".join(problems)
    return check


def _log_excerpt(log_path: Path) -> List[str]:
    if not log_path.is_file():
        return []
    try:
        text = log_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    lines = text.splitlines()
    interesting = [
        line
        for line in lines
        if any(
            marker in line
            for marker in (
                "FAILED",
                "failures:",
                "panicked",
                "assertion",
                "left:",
                "right:",
                "differs",
                "error:",
                "test result:",
            )
        )
    ]
    excerpt = interesting[-MAX_LOG_EXCERPT_LINES:]
    if not excerpt:
        excerpt = lines[-MAX_LOG_EXCERPT_LINES:]
    return excerpt


def _parse_carbon_relay_parity(
    spec: Dict[str, str],
    path: Path,
    commits: Dict[str, str],
) -> Dict[str, Any]:
    check: Dict[str, Any] = {
        "id": spec["id"],
        "kind": spec["kind"],
        "label": spec["label"],
        "report_file": spec["file"],
        "status": "passed",
        "error": None,
        "summary": {},
        "diffs": [],
        "oracle": None,
    }
    payload, error = _load_json(path)
    if error:
        check["status"] = "missing" if error == "report not found" else "error"
        check["error"] = error
        return check
    if not isinstance(payload, dict):
        check["status"] = "error"
        check["error"] = "parity report must be a JSON object"
        return check
    exit_code = payload.get("exit_code")
    if not isinstance(exit_code, int):
        check["status"] = "error"
        check["error"] = "parity report missing integer exit_code"
        return check
    log_name = payload.get("log")
    log_path = path.parent / log_name if isinstance(log_name, str) else None
    excerpt = _log_excerpt(log_path) if log_path else []
    check["summary"] = {
        "exit_code": exit_code,
        "log": log_name,
    }
    check["oracle"] = {
        "version": payload.get("oracle"),
        "commit": payload.get("oracle_commit"),
    }
    check["log_excerpt"] = excerpt
    problems: List[str] = []
    if exit_code != 0:
        problems.append(f"cargo test exited {exit_code}")
    expected_commit = commits.get("carbon-relay-ng")
    oracle_commit = payload.get("oracle_commit")
    if expected_commit and not _commit_matches(oracle_commit, expected_commit):
        problems.append(
            f"parity tests used oracle commit {oracle_commit!r}, manifest pins {expected_commit}"
        )
    if problems:
        check["status"] = "failed"
        check["error"] = "; ".join(problems)
        check["diffs"] = [
            {"kind": "exit_code", "message": problems[0], "log_excerpt": excerpt}
        ]
    return check


def _parse_oracle_pins(spec: Dict[str, str], path: Path) -> Dict[str, Any]:
    check: Dict[str, Any] = {
        "id": spec["id"],
        "kind": spec["kind"],
        "label": spec["label"],
        "report_file": spec["file"],
        "status": "passed",
        "error": None,
        "summary": {},
        "diffs": [],
        "upstream": [],
        "upstream_drift": [],
    }
    payload, error = _load_json(path)
    if error:
        check["status"] = "missing" if error == "report not found" else "error"
        check["error"] = error
        return check
    if not isinstance(payload, dict) or payload.get("schema") != 1:
        check["status"] = "error"
        check["error"] = "oracle pin report schema is not 1"
        return check
    errors = payload.get("errors") or []
    checks = payload.get("checks") or []
    upstream = payload.get("upstream") or []
    drift = payload.get("upstream_drift") or []
    check["summary"] = {
        "status": payload.get("status"),
        "errors": len(errors),
        "checks": len(checks),
        "upstream_checked": len(upstream),
        "upstream_drift": len(drift),
    }
    check["upstream"] = upstream
    check["upstream_drift"] = drift
    if payload.get("status") != "ok" or errors:
        check["status"] = "failed"
        check["error"] = "; ".join(str(item) for item in errors) or "pin check status is not ok"
        check["diffs"] = [{"kind": "pin", "message": str(item)} for item in errors]
    return check


def _parse_component_pins(spec: Dict[str, str], path: Path) -> Dict[str, Any]:
    check: Dict[str, Any] = {
        "id": spec["id"],
        "kind": spec["kind"],
        "label": spec["label"],
        "report_file": spec["file"],
        "status": "passed",
        "error": None,
        "summary": {},
        "diffs": [],
    }
    payload, error = _load_json(path)
    if error:
        check["status"] = "missing" if error == "report not found" else "error"
        check["error"] = error
        return check
    if not isinstance(payload, dict) or payload.get("schema") != 1:
        check["status"] = "error"
        check["error"] = "component pin report schema is not 1"
        return check
    errors = payload.get("errors") or []
    checks = payload.get("checks") or []
    check["summary"] = {
        "status": payload.get("status"),
        "errors": len(errors),
        "checks": len(checks),
    }
    if payload.get("status") != "ok" or errors:
        check["status"] = "failed"
        check["error"] = "; ".join(str(item) for item in errors) or "pin check status is not ok"
        check["diffs"] = [{"kind": "pin", "message": str(item)} for item in errors]
    return check


def _parse_adversarial(spec: Dict[str, str], path: Path) -> Dict[str, Any]:
    check: Dict[str, Any] = {
        "id": spec["id"],
        "kind": spec["kind"],
        "label": spec["label"],
        "report_file": spec["file"],
        "status": "passed",
        "error": None,
        "summary": {},
        "diffs": [],
    }
    payload, error = _load_json(path)
    if error:
        check["status"] = "missing" if error == "report not found" else "error"
        check["error"] = error
        return check
    if not isinstance(payload, dict) or payload.get("schema") != 1:
        check["status"] = "error"
        check["error"] = "adversarial report schema is not 1"
        return check
    gate = payload.get("gate")
    if not isinstance(gate, dict):
        check["status"] = "error"
        check["error"] = "adversarial report missing gate section"
        return check
    unexpected = gate.get("unexpected") or []
    accepted = gate.get("accepted") or {}
    check["summary"] = {
        "checked": gate.get("checked", 0),
        "unexpected": gate.get("unexpected_count", len(unexpected)),
        "tracked": accepted.get("tracked", 0),
        "out_of_scope": accepted.get("out-of-scope", 0),
        "deliberate": accepted.get("deliberate-out-of-scope", 0),
    }
    if gate.get("status") != "passed" or unexpected or check["summary"]["unexpected"]:
        check["status"] = "failed"
        check["error"] = (
            f"{check['summary']['unexpected']} unexpected divergence(s) not covered by "
            "an explicit tracked/deliberate disposition"
        )
        diffs = []
        for item in unexpected:
            if not isinstance(item, dict):
                continue
            diffs.append(
                {
                    "kind": "unexpected-divergence",
                    "message": "{key} [{verdict}/{disposition}]: {reason}".format(
                        key=item.get("key"),
                        verdict=item.get("verdict"),
                        disposition=item.get("disposition"),
                        reason=item.get("reason"),
                    ),
                }
            )
        check["diffs"] = diffs[:MAX_DIFFS_PER_CHECK]
    return check


def collect_checks(
    reports_dir: Path,
    manifest_path: Path,
) -> List[Dict[str, Any]]:
    commits = _manifest_commits(manifest_path)
    checks: List[Dict[str, Any]] = []
    for spec in EXPECTED_CHECKS:
        path = reports_dir / spec["file"]
        if spec["kind"] == "conformance":
            check = _parse_conformance(spec, path, commits)
        elif spec["kind"] == "go-carbon-parity":
            check = _parse_go_carbon_parity(spec, path, commits)
        elif spec["kind"] == "carbon-relay-parity":
            check = _parse_carbon_relay_parity(spec, path, commits)
        elif spec["kind"] == "oracle-pins":
            check = _parse_oracle_pins(spec, path)
        elif spec["kind"] == "component-pins":
            check = _parse_component_pins(spec, path)
        elif spec["kind"] == "adversarial":
            check = _parse_adversarial(spec, path)
        else:
            check = {
                "id": spec["id"],
                "kind": spec["kind"],
                "label": spec["label"],
                "report_file": spec["file"],
                "status": "error",
                "error": "unknown check kind",
                "diffs": [],
                "summary": {},
            }
        checks.append(check)
    return checks


def build_summary(
    reports_dir: Path,
    manifest_path: Path,
    run_url: str = "",
    run_id: str = "",
    commit: str = "",
    date: Optional[str] = None,
) -> Tuple[Dict[str, Any], str, str]:
    checks = collect_checks(reports_dir, manifest_path)
    regression = any(
        check["kind"]
        in ("conformance", "go-carbon-parity", "carbon-relay-parity", "adversarial")
        and check["status"] != "passed"
        for check in checks
    )
    pin_check = next(
        (check for check in checks if check["kind"] == "oracle-pins"), None
    )
    pin_mismatch = any(
        check["kind"] in ("oracle-pins", "component-pins")
        and check["status"] != "passed"
        for check in checks
    )
    upstream_drift_entries: List[Dict[str, Any]] = []
    if pin_check:
        upstream_drift_entries = list(pin_check.get("upstream_drift") or [])
    upstream_drift = bool(upstream_drift_entries)
    needs_attention = regression or pin_mismatch or upstream_drift
    if regression or pin_mismatch:
        overall = "regression"
    elif upstream_drift:
        overall = "drift"
    else:
        overall = "pass"
    date_text = date or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    failed_ids = [
        check["id"] for check in checks if check["status"] not in ("passed",)
    ]
    if regression or pin_mismatch:
        title = f"[drift-watch] Nightly regression on {date_text}: {', '.join(failed_ids)}"
    elif upstream_drift:
        pins = ", ".join(sorted({str(item.get("pin")) for item in upstream_drift_entries}))
        title = f"[drift-watch] Oracle pin drift on {date_text}: {pins}"
    else:
        title = f"[drift-watch] Nightly drift watch passed on {date_text}"
    summary: Dict[str, Any] = {
        "schema": 1,
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "date": date_text,
        "run_url": run_url,
        "run_id": run_id,
        "commit": commit,
        "overall": overall,
        "regression": regression,
        "pin_mismatch": pin_mismatch,
        "upstream_drift": upstream_drift,
        "needs_attention": needs_attention,
        "issue_title": title,
        "checks": checks,
        "upstream": pin_check.get("upstream", []) if pin_check else [],
    }
    markdown = render_markdown(summary)
    return summary, title, markdown


def _render_check_details(check: Dict[str, Any]) -> List[str]:
    lines: List[str] = []
    status = check["status"].upper()
    header = f"### {check['label']} — {status}"
    lines.append(header)
    lines.append("")
    if check.get("error"):
        lines.append(f"- Error: `{_truncate(check['error'], 800)}`")
    if check["kind"] == "conformance" and check.get("failed_signals"):
        lines.append(
            "- Report summary: "
            + ", ".join(
                f"{key}={check['summary'].get(key, 0)}"
                for key in ("total", "passed", "failed", "skipped", "errored")
            )
        )
        for signal in check["failed_signals"]:
            lines.append(
                "- Signal `{id}` ({title}): {status}".format(
                    id=signal.get("id"),
                    title=signal.get("title"),
                    status=signal.get("status"),
                )
            )
            if signal.get("error"):
                lines.append(f"  - Error: `{_truncate(signal['error'])}`")
            if signal.get("reason"):
                lines.append(f"  - Reason: {_truncate(signal['reason'])}")
            for diff in (signal.get("diffs") or [])[:MAX_DIFFS_PER_CHECK]:
                message = _truncate(diff.get("message"), 300)
                lines.append(
                    f"  - Observation `{diff.get('observation')}` ({diff.get('kind')}): {message}"
                )
                if diff.get("path"):
                    lines.append(f"    - path: `{_truncate(diff['path'], 200)}`")
                lines.append(
                    f"    - expected: `{_truncate(diff.get('expected'))}`; "
                    f"actual: `{_truncate(diff.get('actual'))}`"
                )
            total = len(signal.get("diffs") or [])
            if total > MAX_DIFFS_PER_CHECK:
                lines.append(f"  - ... {total - MAX_DIFFS_PER_CHECK} more diff(s) in report")
    elif check["kind"] == "go-carbon-parity" and check.get("diffs"):
        for diff in check["diffs"][:MAX_DIFFS_PER_CHECK]:
            message = _truncate(
                diff.get("counterexample") or diff.get("message") or diff, 500
            )
            lines.append(f"- `{diff.get('metric') or diff.get('kind')}`: {message}")
    elif check["kind"] == "carbon-relay-parity" and check.get("log_excerpt"):
        lines.append("```text")
        lines.extend(check["log_excerpt"])
        lines.append("```")
    elif check["kind"] in ("oracle-pins", "component-pins", "adversarial") and check.get("diffs"):
        for diff in check["diffs"]:
            lines.append(f"- {diff.get('message')}")
    if check["kind"] == "oracle-pins" and check.get("upstream_drift"):
        lines.append("")
        lines.append("Upstream drift requiring explicit pin review:")
        lines.append("")
        lines.append("| Oracle | Pinned | Latest | Detail |")
        lines.append("| --- | --- | --- | --- |")
        for item in check["upstream_drift"]:
            lines.append(
                "| `{pin}` | `{pinned}` | `{latest}` | {detail} |".format(
                    pin=item.get("pin"),
                    pinned=item.get("pinned"),
                    latest=item.get("latest"),
                    detail=item.get("detail"),
                )
            )
    if check["kind"] in (
        "conformance",
        "go-carbon-parity",
        "carbon-relay-parity",
        "adversarial",
        "component-pins",
    ) and check["status"] != "passed":
        if not check.get("error") and not check.get("diffs"):
            lines.append("- No diff details were available in the report.")
    lines.append("")
    return lines


def render_markdown(summary: Dict[str, Any]) -> str:
    lines: List[str] = []
    lines.append(f"# Nightly parity & conformance drift watch — {summary['date']}")
    lines.append("")
    lines.append(f"- Overall: **{summary['overall']}**")
    lines.append(f"- Regression: **{'yes' if summary['regression'] else 'no'}**")
    lines.append(f"- Pin mismatch: **{'yes' if summary['pin_mismatch'] else 'no'}**")
    lines.append(f"- Upstream drift: **{'yes' if summary['upstream_drift'] else 'no'}**")
    if summary.get("run_url"):
        lines.append(f"- Workflow run: {summary['run_url']}")
    if summary.get("commit"):
        lines.append(f"- Commit: `{summary['commit']}`")
    lines.append("")
    lines.append("| Check | Status | Summary |")
    lines.append("| --- | --- | --- |")
    for check in summary["checks"]:
        summary_bits: List[str] = []
        if check["kind"] == "conformance" and check.get("summary"):
            summary_bits.append(
                "{passed}/{total} passed, {failed} failed, {errored} errored, {skipped} skipped".format(
                    passed=check["summary"].get("passed", 0),
                    total=check["summary"].get("total", 0),
                    failed=check["summary"].get("failed", 0),
                    errored=check["summary"].get("errored", 0),
                    skipped=check["summary"].get("skipped", 0),
                )
            )
            if check.get("exit_code") is not None:
                summary_bits.append(f"exit {check['exit_code']}")
        elif check["kind"] == "go-carbon-parity" and check.get("summary"):
            data = check["summary"]
            summary_bits.append(
                f"{data.get('in_contract_passed', '?')}/{data.get('in_contract_scenarios', '?')} "
                f"in-contract, {data.get('unexpected_differences', '?')} unexpected"
            )
        elif check["kind"] == "carbon-relay-parity" and check.get("summary"):
            summary_bits.append(f"exit {check['summary'].get('exit_code')}")
        elif check["kind"] == "oracle-pins" and check.get("summary"):
            data = check["summary"]
            summary_bits.append(
                f"errors={data.get('errors', 0)}, checks={data.get('checks', 0)}, "
                f"upstream drift={data.get('upstream_drift', 0)}"
            )
        elif check["kind"] == "component-pins" and check.get("summary"):
            data = check["summary"]
            summary_bits.append(
                f"errors={data.get('errors', 0)}, checks={data.get('checks', 0)}"
            )
        elif check["kind"] == "adversarial" and check.get("summary"):
            data = check["summary"]
            summary_bits.append(
                f"checked={data.get('checked', 0)}, unexpected={data.get('unexpected', 0)}, "
                f"tracked={data.get('tracked', 0)}, deliberate={data.get('deliberate', 0)}"
            )
        if check.get("error") and check["status"] != "passed":
            summary_bits.append(_truncate(check["error"], 200))
        lines.append(
            "| `{id}` | {status} | {summary} |".format(
                id=check["id"],
                status=check["status"],
                summary=_truncate("; ".join(summary_bits), 300),
            )
        )
    lines.append("")

    attention_checks = [
        check for check in summary["checks"] if check["status"] != "passed"
    ]
    pin_check = next(
        (check for check in summary["checks"] if check["kind"] == "oracle-pins"), None
    )
    if pin_check and pin_check.get("upstream_drift"):
        attention_checks.append(pin_check)
    if attention_checks:
        lines.append("## Details")
        lines.append("")
        seen = set()
        for check in attention_checks:
            if check["id"] in seen:
                continue
            seen.add(check["id"])
            lines.extend(_render_check_details(check))
    else:
        lines.append("## Details")
        lines.append("")
        lines.append("All scheduled conformance and oracle parity checks passed.")
        lines.append("")
    lines.append("## Report history and artifacts")
    lines.append("")
    lines.append("- Per-job JSON reports and logs are uploaded as `nightly-*` workflow artifacts.")
    lines.append(
        f"- Durable copies are committed to the `nightly-reports` branch under "
        f"`nightly/{summary['date']}/` (with `latest.json` at the branch root)."
    )
    lines.append("- Triage and pin-change steps: `docs/nightly-drift-watch.md`, `docs/oracle-matrix.md`.")
    lines.append("")
    return "\n".join(lines)


def write_outputs(out_dir: Path, summary: Dict[str, Any], title: str, markdown: str) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)

    def write_atomic(name: str, content: str) -> None:
        target = out_dir / name
        temporary = target.with_name(target.name + ".tmp")
        temporary.write_text(content, encoding="utf-8")
        os.replace(temporary, target)

    write_atomic("summary.json", json.dumps(summary, indent=2, ensure_ascii=False) + "\n")
    write_atomic("summary.md", markdown)
    write_atomic("issue-body.md", markdown)
    write_atomic("issue-title.txt", title + "\n")


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--reports-dir",
        type=Path,
        default=Path("reports/nightly"),
        help="directory containing downloaded nightly reports",
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=None,
        help="directory for summary files (default: reports-dir)",
    )
    parser.add_argument(
        "--manifest",
        type=Path,
        default=DEFAULT_MANIFEST,
        help="path to the oracle pin manifest",
    )
    parser.add_argument("--run-url", default="")
    parser.add_argument("--run-id", default="")
    parser.add_argument("--commit", default="")
    parser.add_argument("--date", default=None)
    args = parser.parse_args(argv)

    reports_dir = args.reports_dir.resolve()
    out_dir = args.out_dir.resolve() if args.out_dir else reports_dir
    manifest_path = args.manifest
    if not manifest_path.is_absolute():
        manifest_path = (Path.cwd() / manifest_path).resolve()
    if not manifest_path.is_file():
        fallback = ROOT / DEFAULT_MANIFEST
        if fallback.is_file():
            manifest_path = fallback
    summary, title, markdown = build_summary(
        reports_dir=reports_dir,
        manifest_path=manifest_path,
        run_url=args.run_url,
        run_id=args.run_id,
        commit=args.commit,
        date=args.date,
    )
    write_outputs(out_dir, summary, title, markdown)
    print(title)
    for check in summary["checks"]:
        print(f"  {check['status'].upper():8} {check['id']}: {check.get('error') or 'ok'}")
    print(
        "regression={regression} pin_mismatch={pin_mismatch} upstream_drift={upstream_drift} "
        "needs_attention={needs_attention}".format(**summary)
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
