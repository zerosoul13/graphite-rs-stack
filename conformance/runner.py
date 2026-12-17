"""Golden-signal suite orchestration and report generation."""

from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import __version__
from .adapters.config_check import run_config_check
from .adapters.render import fetch_render
from .adapters.storage import query_storage
from .diff import compare_observation
from .errors import GoldenError, ObservationError
from .fixtures import Signal, discover_signals
from .lifecycle import LifecycleSession
from .models import ObservationResult, SignalResult, Timebase
from .target import Target, load_target, preflight
from .timebase import compute_timebase
from .transport import encode_ingest, send_tcp

REPORT_SCHEMA_VERSION = 1
OBSERVATION_POLL_SECONDS = 0.5


def _iso_utc(timestamp: int) -> str:
    return datetime.fromtimestamp(timestamp, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def required_capabilities(signal: Signal) -> List[str]:
    capabilities = set(signal.requires)
    for step in signal.steps:
        action = step["action"]
        if action == "ingest":
            capabilities.add("ingest." + step["protocol"])
        elif action == "render":
            capabilities.add("render")
        elif action == "config_check":
            capabilities.add("config.check")
        elif action == "storage":
            capabilities.add("storage")
    return sorted(capabilities)


def skip_reason(signal: Signal, target: Target) -> Optional[str]:
    if not signal.profile_applies(target.profile):
        return f"profile {target.profile!r} is not listed in {signal.profiles!r}"
    required = required_capabilities(signal)
    missing = [capability for capability in required if capability not in target.capabilities]
    if missing:
        return "target lacks required capabilities: " + ", ".join(missing)
    return None


def select_signals(
    signals: List[Signal],
    only: Optional[List[str]],
    tags: Optional[List[str]],
) -> List[Signal]:
    selected = list(signals)
    if only:
        requested = []
        for value in only:
            for item in value.split(","):
                item = item.strip()
                if item and item not in requested:
                    requested.append(item)
        by_id = {signal.id: signal for signal in signals}
        unknown = [signal_id for signal_id in requested if signal_id not in by_id]
        if unknown:
            raise GoldenError(f"unknown signal id(s): {', '.join(unknown)}")
        selected = [signal for signal in selected if signal.id in set(requested)]
    if tags:
        tag_set = set(tags)
        selected = [signal for signal in selected if tag_set.intersection(signal.tags)]
    if not selected:
        raise GoldenError("no signals matched the requested selection")
    return selected


def _fetch_observation(
    target: Target,
    signal: Signal,
    step: Dict[str, Any],
    timebase: Timebase,
) -> Dict[str, Any]:
    action = step["action"]
    if action == "render":
        return fetch_render(target, step, timebase)
    if action == "config_check":
        return run_config_check(target, signal, step)
    if action == "storage":
        return query_storage(target, step, timebase)
    raise ObservationError(f"unsupported observation action: {action}")


def _execute_observation(
    target: Target,
    signal: Signal,
    step: Dict[str, Any],
    expected: Dict[str, Any],
    timebase: Timebase,
) -> ObservationResult:
    started = time.monotonic()
    observation_id = step["id"]
    kind = step["action"]

    if kind == "config_check":
        try:
            actual = _fetch_observation(target, signal, step, timebase)
            diffs = compare_observation(observation_id, kind, expected, actual)
        except ObservationError as exc:
            return ObservationResult(
                id=observation_id,
                kind=kind,
                status="errored",
                duration_ms=int((time.monotonic() - started) * 1000),
                expected=expected,
                error=str(exc),
            )
        return ObservationResult(
            id=observation_id,
            kind=kind,
            status="passed" if not diffs else "failed",
            duration_ms=int((time.monotonic() - started) * 1000),
            diffs=diffs,
            expected=expected,
            actual=actual,
        )

    deadline = time.monotonic() + float(target.poll_timeout_seconds)
    last_actual: Optional[Dict[str, Any]] = None
    last_diffs = []
    last_error: Optional[str] = None
    while True:
        try:
            actual = _fetch_observation(target, signal, step, timebase)
            diffs = compare_observation(observation_id, kind, expected, actual)
            last_actual = actual
            last_diffs = diffs
            last_error = None
            if not diffs:
                return ObservationResult(
                    id=observation_id,
                    kind=kind,
                    status="passed",
                    duration_ms=int((time.monotonic() - started) * 1000),
                    diffs=[],
                    expected=expected,
                    actual=actual,
                )
        except ObservationError as exc:
            last_error = str(exc)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(OBSERVATION_POLL_SECONDS, remaining))

    if last_actual is None:
        return ObservationResult(
            id=observation_id,
            kind=kind,
            status="errored",
            duration_ms=int((time.monotonic() - started) * 1000),
            expected=expected,
            error=last_error or "observation failed without a response",
        )
    return ObservationResult(
        id=observation_id,
        kind=kind,
        status="failed",
        duration_ms=int((time.monotonic() - started) * 1000),
        diffs=last_diffs,
        expected=expected,
        actual=last_actual,
    )


def _execute_signal(
    target: Target,
    signal: Signal,
    timebase: Timebase,
) -> SignalResult:
    started = time.monotonic()
    expected_observations = signal.selected_expected(target.profile)
    observations: List[ObservationResult] = []
    status = "passed"
    error: Optional[str] = None
    try:
        for step in signal.steps:
            action = step["action"]
            if action == "ingest":
                payload = encode_ingest(step, timebase.base)
                endpoint = target.carbon_endpoint(step["protocol"])
                send_tcp(endpoint, payload)
                if target.settle_seconds > 0:
                    time.sleep(target.settle_seconds)
            elif action == "wait":
                time.sleep(float(step["seconds"]))
            else:
                observation = _execute_observation(
                    target,
                    signal,
                    step,
                    expected_observations[step["id"]],
                    timebase,
                )
                observations.append(observation)
                if observation.status == "failed":
                    status = "failed"
                    break
                if observation.status == "errored":
                    status = "errored"
                    error = observation.error
                    break
    except ObservationError as exc:
        status = "errored"
        error = str(exc)
    except GoldenError as exc:
        status = "errored"
        error = str(exc)
    except OSError as exc:
        status = "errored"
        error = f"I/O error while executing signal: {exc}"
    return SignalResult(
        id=signal.id,
        title=signal.title,
        status=status,
        duration_ms=int((time.monotonic() - started) * 1000),
        profiles=signal.profiles,
        tags=signal.tags,
        observations=observations,
        reason=None,
        error=error,
    )


def _run_selected_signals(
    target: Target,
    selected: List[Signal],
    timebase: Timebase,
) -> List[SignalResult]:
    results: List[SignalResult] = []
    for signal in selected:
        reason = skip_reason(signal, target)
        if reason is not None:
            results.append(
                SignalResult(
                    id=signal.id,
                    title=signal.title,
                    status="skipped",
                    duration_ms=0,
                    profiles=signal.profiles,
                    tags=signal.tags,
                    reason=reason,
                )
            )
            continue
        results.append(_execute_signal(target, signal, timebase))
    return results


def _summary(results: List[SignalResult]) -> Dict[str, int]:
    summary = {"total": len(results), "passed": 0, "failed": 0, "skipped": 0, "errored": 0}
    for result in results:
        summary[result.status] = summary.get(result.status, 0) + 1
    return summary


def write_report(path: Path, report: Dict[str, Any]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + ".tmp")
        with temporary.open("w", encoding="utf-8") as handle:
            json.dump(report, handle, indent=2, ensure_ascii=False)
            handle.write("\n")
        os.replace(temporary, path)
    except OSError as exc:
        raise GoldenError(f"failed to write report {path}: {exc}") from exc


def run_suite(
    target_path: Path,
    signals_dir: Path,
    report_path: Path,
    only: Optional[List[str]] = None,
    tags: Optional[List[str]] = None,
    no_lifecycle: bool = False,
    now: Optional[int] = None,
) -> Tuple[Dict[str, Any], int]:
    target = load_target(target_path)
    signals = discover_signals(signals_dir.resolve())
    selected = select_signals(signals, only, tags)
    timebase = compute_timebase(
        now=now,
        alignment_seconds=target.alignment_seconds,
        lookback_seconds=target.lookback_seconds,
    )

    applicable = [signal for signal in selected if skip_reason(signal, target) is None]
    lifecycle_managed = bool(target.lifecycle is not None and not no_lifecycle and applicable)
    started_at = time.monotonic()
    if applicable and lifecycle_managed:
        with LifecycleSession(target):
            preflight(target)
            results = _run_selected_signals(target, selected, timebase)
    elif applicable:
        preflight(target)
        results = _run_selected_signals(target, selected, timebase)
    else:
        results = _run_selected_signals(target, selected, timebase)

    summary = _summary(results)
    exit_code = 0 if summary["failed"] == 0 and summary["errored"] == 0 else 1
    report: Dict[str, Any] = {
        "schema": REPORT_SCHEMA_VERSION,
        "suite_version": __version__,
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "target": {
            "name": target.name,
            "description": target.description,
            "profile": target.profile,
            "oracles": target.oracles,
            "capabilities": sorted(target.capabilities),
        },
        "timebase": {
            "base": timebase.base,
            "base_iso": _iso_utc(timebase.base),
            "alignment_seconds": timebase.alignment_seconds,
            "lookback_seconds": timebase.lookback_seconds,
        },
        "execution": {
            "lifecycle_managed": lifecycle_managed,
            "selected_signals": [signal.id for signal in selected],
            "duration_ms": int((time.monotonic() - started_at) * 1000),
        },
        "summary": summary,
        "signals": [result.to_dict() for result in results],
        "exit_code": exit_code,
    }
    write_report(report_path, report)
    return report, exit_code


def describe_selection(
    target_path: Path,
    signals_dir: Path,
    only: Optional[List[str]] = None,
    tags: Optional[List[str]] = None,
) -> List[Dict[str, Any]]:
    target = load_target(target_path)
    signals = discover_signals(signals_dir.resolve())
    selected = select_signals(signals, only, tags)
    descriptions = []
    for signal in selected:
        reason = skip_reason(signal, target)
        descriptions.append(
            {
                "id": signal.id,
                "title": signal.title,
                "status": "applicable" if reason is None else "skipped",
                "reason": reason,
                "required_capabilities": required_capabilities(signal),
                "profiles": signal.profiles,
                "tags": signal.tags,
            }
        )
    return descriptions
