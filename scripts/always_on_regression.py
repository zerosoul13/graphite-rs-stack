#!/usr/bin/env python3
"""Build the always-on regression red/green artifact and file red defects.

The scheduled workflow runs four stages and feeds their JSON reports here:

1. ``golden-signals``: golden-signal conformance against the Compose stack;
2. ``write-path``: plaintext TCP 2003 + pickle TCP 2004 workload with zero
   relay/ingest rejections;
3. ``broad-query``: wildcard render query inside the latency budget;
4. ``oracle-parity``: golden-signal conformance against the pinned reference
   oracle, compared signal-for-signal with the stack report.

``collect`` writes one machine-readable artifact (``regression.json``) and a
human summary (``regression.md``) whose ``status`` is ``green`` or ``red``.
``file-defect`` turns a red artifact into a deduplicated GitHub defect issue
(or a local sink record when no token is configured) with severity and routing
labels. ``gate`` exits non-zero when the artifact is red.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from defect_filing import (
    Defect,
    DefectFiler,
    FIX_TASK_ROUTING,
    most_severe,
    normalize_severity,
    sanitize_label,
    utc_now,
)

STAGE_REPORTS: Tuple[Tuple[str, str, str, str], ...] = (
    (
        "golden-signals",
        "conformance.json",
        "Golden signals (stack conformance)",
        "16 golden-signal observations against the Compose stack",
    ),
    (
        "write-path",
        "write-path.json",
        "Write path (rejections = 0)",
        "Plaintext TCP 2003 and pickle TCP 2004 write path with zero relay/ingest rejections",
    ),
    (
        "broad-query",
        "broad-query.json",
        "Broad query (inside budget)",
        "Broad wildcard render query inside its latency budget",
    ),
    (
        "oracle-parity",
        "reference-graphite.json",
        "Parity vs pinned oracle",
        "Golden-signal conformance against the pinned reference oracle",
    ),
)

STAGE_COMMANDS: Dict[str, str] = {
    "golden-signals": (
        "python3 -m conformance run --target targets/graphite-rs-stack.json "
        "--no-lifecycle --report reports/regression/conformance.json"
    ),
    "write-path": (
        "python3 scripts/regression_write_path.py "
        "--report reports/regression/write-path.json"
    ),
    "broad-query": (
        "python3 scripts/regression_broad_query.py "
        "--report reports/regression/broad-query.json"
    ),
    "oracle-parity": (
        "python3 -m conformance run --target targets/reference-graphite.json "
        "--report reports/regression/reference-graphite.json"
    ),
}

CHECK_SEVERITY = {
    "golden-signals": "S2",
    "write-path": "S1",
    "broad-query": "S2",
    "oracle-parity": "S2",
}

STAGE_COMPONENT = {
    "golden-signals": "graphite-rs-stack",
    "write-path": "graphite-rs-stack",
    "broad-query": "graphite-api-rs",
    "oracle-parity": "graphite-rs-stack",
}


def _load_json(path: Path) -> Tuple[Optional[Any], Optional[str]]:
    if not path.is_file():
        return None, "report not found"
    try:
        return json.loads(path.read_text(encoding="utf-8")), None
    except (OSError, json.JSONDecodeError) as exc:
        return None, f"invalid JSON: {exc}"


def conformance_summary(payload: Any) -> Tuple[bool, Dict[str, Any], str]:
    """Return (passed, summary, detail) for a conformance report payload."""
    if not isinstance(payload, dict) or payload.get("schema") != 1:
        return False, {}, "conformance report schema is not 1"
    summary = payload.get("summary")
    signals = payload.get("signals")
    if not isinstance(summary, dict) or not isinstance(signals, list):
        return False, {}, "conformance report missing summary or signals"
    passed = int(summary.get("passed", 0) or 0)
    failed = int(summary.get("failed", 0) or 0)
    errored = int(summary.get("errored", 0) or 0)
    skipped = int(summary.get("skipped", 0) or 0)
    total = int(summary.get("total", 0) or 0)
    exit_code = payload.get("exit_code")
    ok = failed == 0 and errored == 0 and exit_code in (0, None) and passed > 0
    detail = (
        f"{passed}/{total} passed, {failed} failed, {errored} errored, "
        f"{skipped} skipped; exit {exit_code}"
    )
    return ok, {
        "total": total,
        "passed": passed,
        "failed": failed,
        "skipped": skipped,
        "errored": errored,
        "exit_code": exit_code,
        "signals": {
            str(signal.get("id")): str(signal.get("status"))
            for signal in signals
            if isinstance(signal, dict) and signal.get("id")
        },
    }, detail


def evaluate_golden_signals(path: Path) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    payload, error = _load_json(path)
    if error:
        return (
            {
                "id": "golden-signals",
                "label": "Golden signals (stack conformance)",
                "status": "failed",
                "severity": "S2",
                "component": "graphite-rs-stack",
                "expected": "golden-signal conformance passes with 0 failed and 0 errored signals",
                "actual": f"report unavailable: {error}",
                "detail": f"{path}: {error}",
            },
            {},
        )
    ok, summary, detail = conformance_summary(payload)
    check = {
        "id": "golden-signals",
        "label": "Golden signals (stack conformance)",
        "status": "passed" if ok else "failed",
        "severity": "S2",
        "component": "graphite-rs-stack",
        "expected": "0 failed, 0 errored, exit 0, at least one passed golden signal",
        "actual": detail,
        "detail": detail,
        "report": str(path),
        "summary": summary,
    }
    return check, summary


def evaluate_write_path(path: Path) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    payload, error = _load_json(path)
    if error:
        return (
            {
                "id": "write-path",
                "label": "Write path (rejections = 0)",
                "status": "failed",
                "severity": "S2",
                "component": "graphite-rs-stack",
                "expected": "write-path report present with zero relay/ingest rejections",
                "actual": f"report unavailable: {error}",
                "detail": f"{path}: {error}",
            },
            {},
        )
    if not isinstance(payload, dict) or payload.get("schema") != 1:
        detail = "write-path report schema is not 1"
        return (
            {
                "id": "write-path",
                "label": "Write path (rejections = 0)",
                "status": "failed",
                "severity": "S2",
                "component": "graphite-rs-stack",
                "expected": "write-path report schema 1",
                "actual": detail,
                "detail": detail,
                "report": str(path),
            },
            {},
        )
    checks = payload.get("checks")
    checks_by_id = {
        str(item.get("id")): item
        for item in checks
        if isinstance(item, dict) and item.get("id")
    } if isinstance(checks, list) else {}
    summary = payload.get("summary") if isinstance(payload.get("summary"), dict) else {}
    failed_checks = [
        str(item.get("id"))
        for item in checks
        if isinstance(item, dict) and item.get("status") != "passed"
    ] if isinstance(checks, list) else ["missing-checks"]
    rejections_failed = any(
        check_id in failed_checks
        for check_id in ("write-path-relay-rejections", "write-path-ingest-rejections")
    )
    ok = (
        payload.get("status") == "passed"
        and int(summary.get("failed", 1) or 0) == 0
        and not failed_checks
        and "write-path-relay-rejections" in checks_by_id
        and "write-path-ingest-rejections" in checks_by_id
    )
    deltas = payload.get("deltas") if isinstance(payload.get("deltas"), dict) else {}
    detail = (
        f"status={payload.get('status')}; failed checks={failed_checks or 'none'}; "
        f"relay_rejected_delta={deltas.get('relay_rejected')}; "
        f"ingest_rejected_delta={deltas.get('ingest_rejected')}"
    )
    component = "graphite-rs-stack"
    if rejections_failed:
        relay_failed = checks_by_id.get("write-path-relay-rejections", {}).get("status") != "passed"
        ingest_failed = checks_by_id.get("write-path-ingest-rejections", {}).get("status") != "passed"
        if relay_failed and not ingest_failed:
            component = "carbon-relay-rs"
        elif ingest_failed and not relay_failed:
            component = "go-carbon-rs"
    check = {
        "id": "write-path",
        "label": "Write path (rejections = 0)",
        "status": "passed" if ok else "failed",
        "severity": "S1" if (rejections_failed or payload.get("injected_fault")) else "S2",
        "component": component,
        "expected": "relay and ingest rejection deltas are 0 for the valid plaintext + pickle workload",
        "actual": detail,
        "detail": detail,
        "report": str(path),
        "summary": summary,
        "deltas": deltas,
        "failed_checks": failed_checks,
        "injected_fault": payload.get("injected_fault"),
    }
    return check, {
        "summary": summary,
        "deltas": deltas,
        "failed_checks": failed_checks,
        "injected_fault": payload.get("injected_fault"),
    }


def evaluate_broad_query(path: Path) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    payload, error = _load_json(path)
    if error:
        return (
            {
                "id": "broad-query",
                "label": "Broad query (inside budget)",
                "status": "failed",
                "severity": "S2",
                "component": "graphite-api-rs",
                "expected": "broad-query report present and inside latency budget",
                "actual": f"report unavailable: {error}",
                "detail": f"{path}: {error}",
            },
            {},
        )
    if not isinstance(payload, dict) or payload.get("schema") != 1:
        detail = "broad-query report schema is not 1"
        return (
            {
                "id": "broad-query",
                "label": "Broad query (inside budget)",
                "status": "failed",
                "severity": "S2",
                "component": "graphite-api-rs",
                "expected": "broad-query report schema 1",
                "actual": detail,
                "detail": detail,
                "report": str(path),
            },
            {},
        )
    checks = payload.get("checks")
    failed_checks = [
        str(item.get("id"))
        for item in checks
        if isinstance(item, dict) and item.get("status") != "passed"
    ] if isinstance(checks, list) else ["missing-checks"]
    summary = payload.get("summary") if isinstance(payload.get("summary"), dict) else {}
    ok = payload.get("status") == "passed" and int(summary.get("failed", 1) or 0) == 0 and not failed_checks
    detail = (
        f"status={payload.get('status')}; max_duration_seconds={payload.get('max_duration_seconds')}; "
        f"budget_seconds={payload.get('budget_seconds')}; failed checks={failed_checks or 'none'}"
    )
    check = {
        "id": "broad-query",
        "label": "Broad query (inside budget)",
        "status": "passed" if ok else "failed",
        "severity": "S2",
        "component": "graphite-api-rs",
        "expected": f"HTTP 200, all series returned, duration <= {payload.get('budget_seconds')}s",
        "actual": detail,
        "detail": detail,
        "report": str(path),
        "summary": summary,
        "max_duration_seconds": payload.get("max_duration_seconds"),
        "budget_seconds": payload.get("budget_seconds"),
        "failed_checks": failed_checks,
    }
    return check, {
        "summary": summary,
        "max_duration_seconds": payload.get("max_duration_seconds"),
        "budget_seconds": payload.get("budget_seconds"),
        "failed_checks": failed_checks,
        "wildcard_target": (payload.get("workload") or {}).get("wildcard_target"),
        "series_count": (payload.get("workload") or {}).get("series_count"),
    }


def evaluate_oracle_parity(
    path: Path,
    stack_report_path: Path,
    reference_target_path: Optional[Path] = None,
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    payload, error = _load_json(path)
    stack_payload, stack_error = _load_json(stack_report_path)
    pinned: Dict[str, Any] = {}
    if reference_target_path and reference_target_path.is_file():
        target_payload, _ = _load_json(reference_target_path)
        if isinstance(target_payload, dict):
            pinned = {
                "name": target_payload.get("name"),
                "oracles": target_payload.get("oracles") or {},
            }
    if error:
        return (
            {
                "id": "oracle-parity",
                "label": "Parity vs pinned oracle",
                "status": "failed",
                "severity": "S2",
                "component": "graphite-rs-stack",
                "expected": "pinned reference oracle conformance report present and passing",
                "actual": f"report unavailable: {error}",
                "detail": f"{path}: {error}",
                "pinned_oracle": pinned,
            },
            {"pinned_oracle": pinned},
        )
    ok_ref, ref_summary, ref_detail = conformance_summary(payload)
    mismatches: List[Dict[str, Any]] = []
    compared = 0
    if stack_error or not isinstance(stack_payload, dict):
        mismatches.append(
            {"signal": "*", "reason": f"stack conformance report unavailable: {stack_error}"}
        )
    else:
        _, stack_summary, _ = conformance_summary(stack_payload)
        ref_signals = ref_summary.get("signals") or {}
        stack_signals = stack_summary.get("signals") or {}
        for signal_id in sorted(set(ref_signals) | set(stack_signals)):
            if signal_id not in ref_signals:
                continue
            ref_status = ref_signals[signal_id]
            stack_status = stack_signals.get(signal_id)
            if ref_status == "passed":
                compared += 1
                if stack_status != "passed":
                    mismatches.append(
                        {
                            "signal": signal_id,
                            "reference_status": ref_status,
                            "stack_status": stack_status,
                            "reason": "signal passed on pinned oracle but not on the stack",
                        }
                    )
            elif ref_status in ("failed", "errored"):
                mismatches.append(
                    {
                        "signal": signal_id,
                        "reference_status": ref_status,
                        "stack_status": stack_status,
                        "reason": "pinned reference oracle report itself failed",
                    }
                )
    ok = ok_ref and not mismatches
    detail = (
        f"reference: {ref_detail}; common signals compared={compared}; "
        f"mismatches={len(mismatches)}"
    )
    check = {
        "id": "oracle-parity",
        "label": "Parity vs pinned oracle",
        "status": "passed" if ok else "failed",
        "severity": "S2",
        "component": "graphite-rs-stack",
        "expected": "pinned reference oracle and stack pass the same golden signals",
        "actual": detail,
        "detail": detail,
        "report": str(path),
        "pinned_oracle": pinned,
        "compared_signals": compared,
        "mismatches": mismatches,
        "reference": ref_summary,
    }
    return check, {
        "pinned_oracle": pinned,
        "compared_signals": compared,
        "mismatches": mismatches,
        "reference_summary": ref_summary,
    }


def _write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def report_markdown(artifact: Dict[str, Any]) -> str:
    status = artifact["status"]
    color = "GREEN" if status == "green" else "RED"
    lines = [
        f"# Always-on regression — {color}",
        "",
        f"- **Status:** `{status}`",
        f"- **Generated at:** `{artifact['generated_at']}`",
    ]
    run = artifact.get("run") or {}
    for key, label in (
        ("url", "Workflow run"),
        ("commit", "Commit"),
        ("date", "Date"),
    ):
        if run.get(key):
            lines.append(f"- **{label}:** {run[key]}")
    lines.extend(
        [
            "",
            "| Stage | Status | Severity | Detail |",
            "| --- | --- | --- | --- |",
        ]
    )
    for check in artifact["checks"]:
        detail = str(check.get("detail") or check.get("actual") or "").replace("|", "\\|")
        lines.append(
            f"| `{check['id']}` ({check['label']}) | {check['status']} | {check['severity']} | {detail} |"
        )
    lines.extend(["", "## Stage commands", ""])
    for stage, command in artifact.get("commands", {}).items():
        lines.append(f"- `{stage}`: `{command}`")
    defect = artifact.get("defect")
    if defect:
        lines.extend(
            [
                "",
                "## Defect",
                "",
                f"- **Title:** {defect['title']}",
                f"- **Severity:** `{defect['severity']}`",
                f"- **Routing:** `{defect['routing']}`",
                f"- **Component:** `{defect['component']}`",
                f"- **Fingerprint:** `{defect['fingerprint']}`",
                f"- **Expected:** {defect['expected']}",
                f"- **Actual:** {defect['actual']}",
                "",
                "The red run auto-files this defect with labels: "
                + ", ".join(f"`{label}`" for label in defect.get("labels", [])),
            ]
        )
    else:
        lines.extend(["", "All stages passed; no defect was filed."])
    lines.append("")
    return "\n".join(lines)


def build_defect(checks: Sequence[Dict[str, Any]], run: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    failed = [check for check in checks if check.get("status") != "passed"]
    if not failed:
        return None
    severity = most_severe([str(check.get("severity") or "S3") for check in failed])
    failed_ids = [str(check.get("id")) for check in failed]
    primary = failed[0]
    component = str(primary.get("component") or "graphite-rs-stack")
    fingerprint = "always-on-regression:" + "+".join(sorted(failed_ids))
    labels = [
        "defect",
        f"severity:{severity}",
        "route:fix-task" if severity in ("S1", "S2") else "route:triage",
        "source:always-on-regression",
        f"component:{sanitize_label(component)}",
    ]
    if severity in ("S1", "S2"):
        labels.append("status:todo")
    title = f"[defect][{severity}] Always-on regression red: {', '.join(failed_ids)}"
    expected = "; ".join(str(check.get("expected") or "") for check in failed)
    actual = "; ".join(
        f"{check.get('id')}: {check.get('actual') or check.get('detail')}" for check in failed
    )
    injected = [
        {"check": check.get("id"), "fault": check.get("injected_fault")}
        for check in failed
        if check.get("injected_fault")
    ]
    extra_labels: List[str] = []
    if injected:
        extra_labels.append("qa:fault-injection")
        labels = labels + extra_labels
    return {
        "title": title[:180],
        "summary": f"Scheduled always-on regression is red: {', '.join(failed_ids)} failed",
        "severity": severity,
        "routing": FIX_TASK_ROUTING if severity in ("S1", "S2") else "triage",
        "source": "always-on-regression",
        "component": component,
        "fingerprint": fingerprint,
        "expected": expected,
        "actual": actual,
        "labels": labels,
        "extra_labels": extra_labels,
        "run_url": run.get("url"),
        "commit": run.get("commit"),
        "generated_at": utc_now(),
        "evidence": {
            "failed_checks": failed_ids,
            "injected_faults": injected,
            "checks": [
                {
                    "id": check.get("id"),
                    "status": check.get("status"),
                    "severity": check.get("severity"),
                    "expected": check.get("expected"),
                    "actual": check.get("actual"),
                    "detail": check.get("detail"),
                    "report": check.get("report"),
                    "injected_fault": check.get("injected_fault"),
                }
                for check in failed
            ],
            "all_checks": [
                {
                    "id": check.get("id"),
                    "status": check.get("status"),
                    "detail": check.get("detail"),
                }
                for check in checks
            ],
            "run": run,
        },
    }


def collect(
    reports_dir: Path,
    out_dir: Path,
    run: Dict[str, Any],
    reference_target: Optional[Path] = None,
) -> Dict[str, Any]:
    checks: List[Dict[str, Any]] = []
    stage_details: Dict[str, Any] = {}

    golden_check, golden_info = evaluate_golden_signals(reports_dir / "conformance.json")
    checks.append(golden_check)
    stage_details["golden-signals"] = golden_info

    write_check, write_info = evaluate_write_path(reports_dir / "write-path.json")
    checks.append(write_check)
    stage_details["write-path"] = write_info

    broad_check, broad_info = evaluate_broad_query(reports_dir / "broad-query.json")
    checks.append(broad_check)
    stage_details["broad-query"] = broad_info

    parity_check, parity_info = evaluate_oracle_parity(
        reports_dir / "reference-graphite.json",
        reports_dir / "conformance.json",
        reference_target,
    )
    checks.append(parity_check)
    stage_details["oracle-parity"] = parity_info

    status = "green" if all(check["status"] == "passed" for check in checks) else "red"
    artifact: Dict[str, Any] = {
        "schema": 1,
        "kind": "always-on-regression",
        "status": status,
        "color": status,
        "generated_at": utc_now(),
        "run": run,
        "commands": dict(STAGE_COMMANDS),
        "checks": checks,
        "stages": stage_details,
        "defect": build_defect(checks, run),
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    _write_text(out_dir / "regression.json", json.dumps(artifact, indent=2, ensure_ascii=False) + "\n")
    markdown = report_markdown(artifact)
    _write_text(out_dir / "regression.md", markdown)
    if artifact["defect"]:
        defect = artifact["defect"]
        _write_text(out_dir / "issue-title.txt", defect["title"] + "\n")
        _write_text(
            out_dir / "issue-body.md",
            json.dumps(defect, indent=2, ensure_ascii=False) + "\n",
        )
    else:
        for stale in ("issue-title.txt", "issue-body.md"):
            stale_path = out_dir / stale
            if stale_path.exists():
                stale_path.unlink()
    return artifact


def file_defect_from_artifact(
    artifact_path: Path,
    repo: Optional[str],
    token: Optional[str],
    sink_dir: Optional[Path],
    dry_run: bool,
    api_base: Optional[str] = None,
) -> Dict[str, Any]:
    artifact, error = _load_json(artifact_path)
    if error or not isinstance(artifact, dict):
        raise RuntimeError(f"cannot read regression artifact {artifact_path}: {error}")
    if artifact.get("status") != "red":
        result = {
            "action": "none",
            "reason": f"regression status is {artifact.get('status')}; no defect filed",
        }
        result_path = artifact_path.parent / "defect-filing.json"
        result_path.write_text(
            json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        return result
    defect_payload = artifact.get("defect")
    if not isinstance(defect_payload, dict):
        raise RuntimeError("red artifact has no defect payload")
    defect = Defect.from_dict(defect_payload)
    filer = DefectFiler(
        repo=repo,
        token=token,
        api_base=api_base,
        sink_dir=sink_dir,
        dry_run=dry_run,
    )
    result = filer.file(defect)
    result_path = artifact_path.parent / "defect-filing.json"
    result_path.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return result


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    collect_parser = sub.add_parser("collect", help="build regression.json/regression.md")
    collect_parser.add_argument("--reports-dir", type=Path, required=True)
    collect_parser.add_argument("--out-dir", type=Path, required=True)
    collect_parser.add_argument("--run-url")
    collect_parser.add_argument("--run-id")
    collect_parser.add_argument("--commit")
    collect_parser.add_argument("--date")
    collect_parser.add_argument(
        "--reference-target", type=Path, default=Path("targets/reference-graphite.json")
    )

    file_parser = sub.add_parser("file-defect", help="file a defect if the artifact is red")
    file_parser.add_argument("--artifact", type=Path, required=True)
    file_parser.add_argument("--repo")
    file_parser.add_argument("--token")
    file_parser.add_argument("--api-base")
    file_parser.add_argument("--sink-dir", type=Path)
    file_parser.add_argument("--dry-run", action="store_true")

    gate_parser = sub.add_parser("gate", help="exit non-zero when the artifact is red")
    gate_parser.add_argument("--artifact", type=Path, required=True)
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    args = _parser().parse_args(argv)
    if args.command == "collect":
        run = {
            "url": args.run_url,
            "id": args.run_id,
            "commit": args.commit,
            "date": args.date,
        }
        artifact = collect(
            args.reports_dir,
            args.out_dir,
            run,
            reference_target=args.reference_target,
        )
        print(f"always-on regression: {artifact['status'].upper()}")
        print(report_markdown(artifact))
        return 0
    if args.command == "file-defect":
        result = file_defect_from_artifact(
            args.artifact,
            repo=args.repo,
            token=args.token,
            sink_dir=args.sink_dir,
            dry_run=args.dry_run,
            api_base=args.api_base,
        )
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0
    if args.command == "gate":
        artifact, error = _load_json(args.artifact)
        if error or not isinstance(artifact, dict):
            print(f"error: cannot read artifact {args.artifact}: {error}", file=sys.stderr)
            return 2
        status = artifact.get("status")
        print(f"always-on regression gate: {status}")
        return 0 if status == "green" else 1
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
