#!/usr/bin/env python3
"""Build and file QA defect reports from automation.

A defect is a reproducible behaviour that contradicts the drop-in contract, a
README claim, or the pinned oracle. Automated runs (the scheduled always-on
regression and Prometheus alert triage) produce the same GitHub defect shape:

* title prefixed with severity, e.g. ``[defect][S2] ...``;
* labels ``defect``, ``severity:S1``..``severity:S4``, ``route:fix-task`` or
  ``route:triage``, ``source:...`` and ``component:...``;
* S1/S2 defects are routed straight to the fix queue (``route:fix-task`` and
  ``status:todo``). S3/S4 defects go to Product Owner triage
  (``route:triage``);
* a stable fingerprint marker in the issue body lets repeated runs update one
  open defect instead of opening duplicates.

The module uses only the Python standard library so it runs in the stack's
minimal containers and on CI runners without installs.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

DEFAULT_API_BASE = "https://api.github.com"
SEVERITIES = ("S1", "S2", "S3", "S4")
FIX_TASK_ROUTING = "fix-task"
TRIAGE_ROUTING = "triage"
DEFECT_LABEL = "defect"
FIX_QUEUE_LABEL = "route:fix-task"
TRIAGE_LABEL = "route:triage"
TODO_STATUS_LABEL = "status:todo"

LABEL_COLORS: Dict[str, str] = {
    "defect": "d73a4a",
    "severity:S1": "b60205",
    "severity:S2": "d93f0b",
    "severity:S3": "fbca04",
    "severity:S4": "0e8a16",
    "route:fix-task": "1d76db",
    "route:triage": "c5def5",
    "source:always-on-regression": "5319e7",
    "source:prometheus-alert": "6f42c1",
    "status:todo": "ededed",
}

LABEL_DESCRIPTIONS: Dict[str, str] = {
    "defect": "Reproducible behaviour contradicting the contract, README claim, or pinned oracle",
    "severity:S1": "S1 critical: data loss, silent wrong results, or a false green hiding an outage",
    "severity:S2": "S2 high: core path broken or common configuration/parity divergence",
    "severity:S3": "S3 medium: edge case or workaround exists",
    "severity:S4": "S4 low: documentation, cosmetic, or rare edge",
    "route:fix-task": "Routed straight to a fix task (S1/S2 bypass Product Owner triage)",
    "route:triage": "Routed to Product Owner triage (S3/S4)",
    "status:todo": "Queued as a tracked task",
    "source:always-on-regression": "Filed automatically by the scheduled always-on regression run",
    "source:prometheus-alert": "Filed automatically by Prometheus alert triage",
}

Transport = Callable[[str, str, Optional[Any]], Tuple[int, Any]]


def utc_now() -> str:
    return datetime.now(tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def normalize_severity(value: Any, default: str = "S3") -> str:
    if isinstance(value, str):
        raw = value.strip()
        upper = raw.upper()
        if upper in SEVERITIES:
            return upper
        aliases = {
            "CRITICAL": "S1",
            "HIGH": "S2",
            "MEDIUM": "S3",
            "WARNING": "S3",
            "LOW": "S4",
            "INFO": "S4",
        }
        if upper in aliases:
            return aliases[upper]
    return default


def severity_rank(severity: str) -> int:
    return SEVERITIES.index(normalize_severity(severity))


def most_severe(severities: Sequence[str]) -> str:
    ranked = [normalize_severity(value) for value in severities]
    if not ranked:
        return "S3"
    return min(ranked, key=severity_rank)


def route_for_severity(severity: str) -> str:
    """S1/S2 bypass triage and go straight to the fix queue."""
    return FIX_TASK_ROUTING if normalize_severity(severity) in ("S1", "S2") else TRIAGE_ROUTING


def normalize_routing(value: Any, severity: str) -> str:
    """Resolve routing, enforcing the S1/S2 straight-to-fix rule."""
    severity = normalize_severity(severity)
    if severity in ("S1", "S2"):
        return FIX_TASK_ROUTING
    if isinstance(value, str):
        cleaned = value.strip().lower().replace("_", "-")
        if cleaned in ("fix-task", "fix", "fix-queue"):
            return FIX_TASK_ROUTING
        if cleaned in ("triage", "po-triage", "product-owner"):
            return TRIAGE_ROUTING
    return route_for_severity(severity)


def sanitize_label(value: str, limit: int = 50) -> str:
    cleaned = " ".join(value.strip().split())
    if len(cleaned) > limit:
        cleaned = cleaned[:limit].rstrip()
    return cleaned


def labels_for(
    severity: str,
    routing: str,
    source: str,
    component: str,
    extra: Sequence[str] = (),
) -> List[str]:
    severity = normalize_severity(severity)
    routing = normalize_routing(routing, severity)
    labels = [
        DEFECT_LABEL,
        f"severity:{severity}",
        FIX_QUEUE_LABEL if routing == FIX_TASK_ROUTING else TRIAGE_LABEL,
        f"source:{source}",
        f"component:{component}",
    ]
    if routing == FIX_TASK_ROUTING:
        labels.append(TODO_STATUS_LABEL)
    labels.extend(extra)
    deduped: List[str] = []
    seen = set()
    for label in labels:
        cleaned = sanitize_label(str(label))
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            deduped.append(cleaned)
    return deduped


def label_color(name: str) -> str:
    if name in LABEL_COLORS:
        return LABEL_COLORS[name]
    if name.startswith("component:"):
        return "bfd4f2"
    # Deterministic fallback color from the label name.
    total = sum(ord(ch) for ch in name)
    return f"{total % 0xFFFFFF:06x}"


def label_description(name: str) -> str:
    if name in LABEL_DESCRIPTIONS:
        return LABEL_DESCRIPTIONS[name]
    if name.startswith("component:"):
        return "Defect component scope"
    return "Automated QA defect metadata"


@dataclass
class Defect:
    title: str
    severity: str
    routing: str
    source: str
    component: str
    fingerprint: str
    expected: str
    actual: str
    evidence: Dict[str, Any] = field(default_factory=dict)
    summary: str = ""
    run_url: Optional[str] = None
    commit: Optional[str] = None
    generated_at: str = field(default_factory=utc_now)
    extra_labels: List[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.severity = normalize_severity(self.severity)
        self.routing = normalize_routing(self.routing, self.severity)
        self.component = sanitize_label(self.component or "graphite-rs-stack")
        self.source = sanitize_label(self.source or "automated")
        self.title = self.title.strip()
        if not self.title.startswith("[defect]"):
            self.title = f"[defect][{self.severity}] {self.title}"
        if not self.summary:
            self.summary = self.title

    @property
    def labels(self) -> List[str]:
        return labels_for(
            self.severity,
            self.routing,
            self.source,
            self.component,
            self.extra_labels,
        )

    @property
    def marker(self) -> str:
        return f"<!-- defect-fingerprint: {self.fingerprint} -->"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "title": self.title,
            "summary": self.summary,
            "severity": self.severity,
            "routing": self.routing,
            "source": self.source,
            "component": self.component,
            "fingerprint": self.fingerprint,
            "expected": self.expected,
            "actual": self.actual,
            "evidence": self.evidence,
            "run_url": self.run_url,
            "commit": self.commit,
            "generated_at": self.generated_at,
            "labels": self.labels,
            "extra_labels": list(self.extra_labels),
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> "Defect":
        return cls(
            title=str(payload.get("title") or "Untitled defect"),
            severity=str(payload.get("severity") or "S3"),
            routing=str(payload.get("routing") or ""),
            source=str(payload.get("source") or "automated"),
            component=str(payload.get("component") or "graphite-rs-stack"),
            fingerprint=str(payload.get("fingerprint") or "unknown"),
            expected=str(payload.get("expected") or ""),
            actual=str(payload.get("actual") or ""),
            evidence=dict(payload.get("evidence") or {}),
            summary=str(payload.get("summary") or ""),
            run_url=payload.get("run_url"),
            commit=payload.get("commit"),
            generated_at=str(payload.get("generated_at") or utc_now()),
            extra_labels=[str(label) for label in payload.get("extra_labels") or []],
        )


def _format_evidence(evidence: Mapping[str, Any]) -> str:
    if not evidence:
        return "No structured evidence attached."
    rendered = json.dumps(evidence, indent=2, ensure_ascii=False, sort_keys=True)
    if len(rendered) > 12000:
        rendered = rendered[:12000] + "\n... (truncated; see the workflow artifact for full evidence)"
    return f"```json\n{rendered}\n```"


def build_issue_body(defect: Defect) -> str:
    routing_line = (
        "fix-task (straight to the fix queue; S1/S2 bypass Product Owner triage)"
        if defect.routing == FIX_TASK_ROUTING
        else "triage (Product Owner confirms and turns into a tracked task)"
    )
    lines = [
        defect.marker,
        f"# {defect.title}",
        "",
        "## Triage",
        "",
        f"- **Severity:** `{defect.severity}`",
        f"- **Routing:** `{defect.routing}` — {routing_line}",
        f"- **Source:** `{defect.source}`",
        f"- **Component:** `{defect.component}`",
        f"- **Fingerprint:** `{defect.fingerprint}`",
        f"- **Generated at:** `{defect.generated_at}`",
    ]
    if defect.commit:
        lines.append(f"- **Commit:** `{defect.commit}`")
    if defect.run_url:
        lines.append(f"- **Workflow run:** {defect.run_url}")
    lines.extend(
        [
            "",
            "## Expected vs actual",
            "",
            f"**Expected:** {defect.expected}",
            "",
            f"**Actual:** {defect.actual}",
            "",
            "## Evidence",
            "",
            _format_evidence(defect.evidence),
            "",
            "## Lifecycle",
            "",
            "- Automated defect: reproduce with the exact commands/run linked above, "
            "record the vault defect note, and keep this issue updated until the fix "
            "is verified on a green run.",
        ]
    )
    return "\n".join(lines) + "\n"


class GitHubError(RuntimeError):
    """Raised when the GitHub API returns an unexpected error."""


class DefectFiler:
    """File defects as GitHub issues with deduplication, or into a local sink."""

    def __init__(
        self,
        repo: Optional[str] = None,
        token: Optional[str] = None,
        api_base: Optional[str] = None,
        sink_dir: Optional[Path] = None,
        dry_run: bool = False,
        transport: Optional[Transport] = None,
    ) -> None:
        self.repo = repo or os.environ.get("DEFECT_REPO") or os.environ.get("GITHUB_REPOSITORY") or ""
        self.token = token if token is not None else (os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or "")
        self.api_base = (api_base or os.environ.get("GITHUB_API_URL") or DEFAULT_API_BASE).rstrip("/")
        self.sink_dir = Path(sink_dir) if sink_dir else None
        self.dry_run = dry_run
        self._transport = transport

    def _request(self, method: str, path: str, payload: Optional[Any] = None) -> Tuple[int, Any]:
        if self._transport is not None:
            return self._transport(method, path, payload)
        url = path if path.startswith("http") else f"{self.api_base}{path}"
        data = None
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "brownfield-graphite-qa-automation",
        }
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(url, data=data, headers=headers, method=method.upper())
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                raw = response.read().decode("utf-8", errors="replace")
                status = response.status
        except urllib.error.HTTPError as error:
            raw = error.read().decode("utf-8", errors="replace")
            status = error.code
        except (urllib.error.URLError, OSError) as error:
            raise GitHubError(f"GitHub request {method} {path} failed: {error}") from error
        try:
            body: Any = json.loads(raw) if raw.strip() else {}
        except json.JSONDecodeError:
            body = raw
        return status, body

    def _require_ok(self, method: str, path: str, payload: Optional[Any], status: int, body: Any) -> Any:
        if 200 <= status < 300:
            return body
        detail = body
        if isinstance(body, Mapping):
            detail = body.get("message") or body
        raise GitHubError(f"GitHub {method} {path} returned HTTP {status}: {detail}")

    def ensure_labels(self, labels: Sequence[str]) -> List[str]:
        """Create missing labels. Best-effort: a 403 must not hide the defect."""
        created: List[str] = []
        if not labels:
            return created
        status, body = self._request("GET", f"/repos/{self.repo}/labels?per_page=100")
        if status == 200 and isinstance(body, list):
            existing = {
                str(item.get("name"))
                for item in body
                if isinstance(item, Mapping) and item.get("name")
            }
            # Fetch more pages if the repository has more than 100 labels.
            page = 2
            while len(body) == 100 and page <= 5:
                more_status, more = self._request(
                    "GET", f"/repos/{self.repo}/labels?per_page=100&page={page}"
                )
                if more_status != 200 or not isinstance(more, list) or not more:
                    break
                existing.update(
                    str(item.get("name"))
                    for item in more
                    if isinstance(item, Mapping) and item.get("name")
                )
                page += 1
        elif status == 404:
            raise GitHubError(f"repository not found: {self.repo}")
        else:
            # Unknown list failure: try creating each label anyway and ignore 422.
            existing = set()

        for name in labels:
            if name in existing:
                continue
            create_status, create_body = self._request(
                "POST",
                f"/repos/{self.repo}/labels",
                {
                    "name": name,
                    "color": label_color(name),
                    "description": label_description(name),
                },
            )
            if 200 <= create_status < 300:
                created.append(name)
            elif create_status == 422:
                # Already exists (race or pagination miss); fine.
                continue
            else:
                # Do not fail the defect filing path because label creation was
                # disallowed; issue creation below reports any real failure.
                continue
        return created

    def _write_sink(self, defect: Defect, result: Dict[str, Any]) -> Optional[Path]:
        if self.sink_dir is None:
            return None
        self.sink_dir.mkdir(parents=True, exist_ok=True)
        safe = "".join(ch if ch.isalnum() or ch in "._-" else "-" for ch in defect.fingerprint)[:80]
        path = self.sink_dir / f"{safe}.json"
        record = {
            "schema": 1,
            "recorded_at": utc_now(),
            "defect": defect.to_dict(),
            "issue_body": build_issue_body(defect),
            "result": result,
        }
        path.write_text(json.dumps(record, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return path

    def _find_open_issue(self, marker: str) -> Optional[Dict[str, Any]]:
        # Query all open defect issues and match the stable fingerprint marker.
        query = urllib.parse.urlencode({"state": "open", "labels": DEFECT_LABEL, "per_page": 100})
        status, body = self._request("GET", f"/repos/{self.repo}/issues?{query}")
        if status != 200 or not isinstance(body, list):
            return None
        for item in body:
            if not isinstance(item, Mapping):
                continue
            if "pull_request" in item:
                continue
            issue_body = str(item.get("body") or "")
            if marker in issue_body:
                return dict(item)
        return None

    def file(self, defect: Defect) -> Dict[str, Any]:
        if self.dry_run:
            result = {
                "action": "dry_run",
                "labels": defect.labels,
                "title": defect.title,
                "severity": defect.severity,
                "routing": defect.routing,
            }
            sink_path = self._write_sink(defect, result)
            if sink_path:
                result["sink_path"] = str(sink_path)
            return result

        if not self.repo or not self.token:
            result = {
                "action": "recorded_sink",
                "reason": "no GitHub repository/token configured",
                "labels": defect.labels,
                "title": defect.title,
                "severity": defect.severity,
                "routing": defect.routing,
            }
            sink_path = self._write_sink(defect, result)
            if sink_path:
                result["sink_path"] = str(sink_path)
            return result

        created_labels = self.ensure_labels(defect.labels)
        body = build_issue_body(defect)
        existing = self._find_open_issue(defect.marker)
        if existing:
            number = int(existing["number"])
            comment = (
                f"## Defect recurrence — {defect.generated_at}\n\n"
                f"- Severity: `{defect.severity}` · routing: `{defect.routing}`\n"
                f"- Expected: {defect.expected}\n"
                f"- Actual: {defect.actual}\n"
                + (f"- Workflow run: {defect.run_url}\n" if defect.run_url else "")
                + "\n"
                + _format_evidence(defect.evidence)
                + "\n"
            )
            status, response = self._request(
                "POST", f"/repos/{self.repo}/issues/{number}/comments", {"body": comment}
            )
            self._require_ok("POST", f"/repos/{self.repo}/issues/{number}/comments", None, status, response)
            result = {
                "action": "updated",
                "issue_number": number,
                "issue_url": existing.get("html_url"),
                "labels": defect.labels,
                "title": defect.title,
                "severity": defect.severity,
                "routing": defect.routing,
                "created_labels": created_labels,
            }
        else:
            status, response = self._request(
                "POST",
                f"/repos/{self.repo}/issues",
                {"title": defect.title, "body": body, "labels": defect.labels},
            )
            issue = self._require_ok("POST", f"/repos/{self.repo}/issues", None, status, response)
            result = {
                "action": "created",
                "issue_number": issue.get("number") if isinstance(issue, Mapping) else None,
                "issue_url": issue.get("html_url") if isinstance(issue, Mapping) else None,
                "labels": defect.labels,
                "title": defect.title,
                "severity": defect.severity,
                "routing": defect.routing,
                "created_labels": created_labels,
            }
        sink_path = self._write_sink(defect, result)
        if sink_path:
            result["sink_path"] = str(sink_path)
        return result
