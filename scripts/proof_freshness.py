#!/usr/bin/env python3
"""Proof-freshness gate for the README Proof Wall (BRO-11).

Checks that README status banners and compatibility matrices agree with
machine-readable evidence:

* conformance reports in ``reports/`` (generated date, results, oracle pins),
* oracle parity reports (go-carbon-rs ``reports/parity-report.json``),
* Lean 4 proof sources (theorem manifest, no ``sorry``/``admit``),
* pinned oracle versions/commits (contract, targets, Dockerfiles, READMEs),
* the committed evidence summary and the rendered README index table.

Hard failures (exit status 1) for anything missing, stale, failing, or for a
``Proven drop-in`` row without an implementation-refinement Lean proof.

Usage::

    python3 scripts/proof_freshness.py                     # check stack repo
    python3 scripts/proof_freshness.py --refresh           # regenerate summary + README block
    python3 scripts/proof_freshness.py --component relay --component-dir ../carbon-relay-rs
    python3 scripts/proof_freshness.py --component cache --component-dir . --base-ref origin/main
    python3 scripts/proof_freshness.py --lean-only

In CI, component directories not passed with ``--component-dir`` are cloned
from GitHub at the manifest's ``readme_ref`` into ``target/proof-components/``.
Pass ``--offline`` to forbid network access.
"""

from __future__ import annotations

import argparse
import datetime as _dt
from datetime import timezone as _timezone
import hashlib
import json
import os
import re
import subprocess
import sys
import urllib.parse
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

STATUSES = (
    "Proven drop-in",
    "Tested (proof pending)",
    "Partial",
    "Gap",
    "Out of scope",
)
STATUS_RE = re.compile(
    r"^\s*\*{0,2}\s*(Proven drop-in|Tested \(proof pending\)|Partial|Gap|Out of scope)\s*\*{0,2}"
)
CLAUSE_TABLE_COLUMNS = (
    "clause",
    "requirement",
    "proof obligation",
    "lean model",
    "refinement",
    "evidence",
    "status",
)
PROOF_OBLIGATIONS = (
    "refinement (pure)",
    "refinement (stateful)",
    "none (out of scope for this component)",
)
DEFAULT_REFINEMENT_MANIFEST = "proofs/lean/refinement-manifest.json"
BANNER_RE = re.compile(r"\*\*Status:\s*(.+?)\*\*")
DATE_RE = re.compile(r"Proof last verified\s+`?(\d{4}-\d{2}-\d{2})`?")
HEX40_RE = re.compile(r"\b[0-9a-f]{40}\b")
VERSION_RE = re.compile(r"\bv?\d+\.\d+\.\d+\b")
INLINE_CODE_RE = re.compile(r"`([^`]+)`")
SKIP_DIRS = {".git", ".lake", "__pycache__", "target", "node_modules", "aeneas-lean"}


class Context:
    def __init__(self, stack_dir: Path, manifest: Dict[str, Any], today: _dt.date) -> None:
        self.stack = stack_dir
        self.manifest = manifest
        self.today = today
        self.errors: List[Dict[str, str]] = []
        self.notes: List[str] = []
        self.reports: Dict[str, Dict[str, Any]] = {}
        self.report_failures: Dict[str, str] = {}
        self.parity: Dict[str, Dict[str, Any]] = {}
        self.lean_scopes: Dict[str, Dict[str, Any]] = {}
        self.lean_names: Set[str] = set()
        self.tests: Dict[str, Dict[str, Any]] = {}
        self.contract_text = ""
        self.component_data: Dict[str, Dict[str, Any]] = {}

    def error(self, check: str, message: str) -> None:
        self.errors.append({"check": check, "message": message})


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def parse_iso_date(value: str) -> Optional[_dt.date]:
    if not value:
        return None
    try:
        return _dt.date.fromisoformat(value[:10])
    except ValueError:
        return None


def parse_iso_datetime(value: Any) -> Optional[_dt.datetime]:
    if not value:
        return None
    text = str(value).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = _dt.datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=_timezone.utc)
    return parsed.astimezone(_timezone.utc)


def short_commit(commit: str) -> str:
    return commit[:7]


def path_matches(path: str, patterns: Sequence[str]) -> bool:
    for pattern in patterns:
        if pattern.endswith("/"):
            if path.startswith(pattern):
                return True
        elif path == pattern or path.startswith(pattern):
            return True
    return False


def iter_files(root: Path, patterns: Sequence[str]) -> List[Path]:
    files: List[Path] = []
    for pattern in patterns:
        target = root / pattern.rstrip("/")
        if any(ch in pattern for ch in "*?["):
            candidates = root.glob(pattern)
        elif pattern.endswith("/"):
            candidates = [target] if target.is_dir() else []
        elif target.is_dir():
            candidates = [target]
        elif target.exists():
            candidates = [target]
        else:
            candidates = []
        for candidate in candidates:
            if candidate.is_file():
                files.append(candidate)
            elif candidate.is_dir():
                for dirpath, dirnames, filenames in os.walk(candidate):
                    dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
                    for filename in sorted(filenames):
                        files.append(Path(dirpath) / filename)
    seen: Set[Path] = set()
    unique: List[Path] = []
    for item in sorted(files):
        if item not in seen and item.is_file():
            seen.add(item)
            unique.append(item)
    return unique


def fingerprint(root: Path, patterns: Sequence[str]) -> str:
    h = hashlib.sha256()
    for path in iter_files(root, patterns):
        try:
            rel = path.relative_to(root).as_posix()
        except ValueError:
            rel = path.as_posix()
        h.update(rel.encode("utf-8"))
        h.update(b"\0")
        h.update(sha256_file(path).encode("ascii"))
        h.update(b"\n")
    return h.hexdigest()


def git_output(args: Sequence[str], cwd: Path) -> Optional[str]:
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=str(cwd),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            check=False,
        )
    except OSError:
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout.strip()


def git_changed_files(repo: Path, base_ref: str) -> Optional[List[str]]:
    for spec in (f"{base_ref}...HEAD", f"{base_ref}..HEAD", f"{base_ref}.."):
        out = git_output(["diff", "--name-only", spec], repo)
        if out is not None:
            return [line.strip() for line in out.splitlines() if line.strip()]
    return None


def git_last_commit_date(repo: Path, paths: Sequence[str]) -> Optional[str]:
    if not (repo / ".git").exists() and not (repo / ".git").is_file():
        return None
    out = git_output(["log", "-1", "--format=%cs", "--", *paths], repo)
    return out or None


# ---------------------------------------------------------------------------
# Manifest, oracle pins, reports, parity, Lean
# ---------------------------------------------------------------------------


def load_manifest(stack_dir: Path, errors: List[Dict[str, str]]) -> Dict[str, Any]:
    path = stack_dir / "docs" / "proof-wall.json"
    if not path.is_file():
        raise SystemExit(f"proof-wall manifest missing: {path}")
    try:
        manifest = load_json(path)
    except Exception as exc:  # pragma: no cover - configuration error path
        raise SystemExit(f"cannot read {path}: {exc}")
    if manifest.get("schema_version") != 1:
        raise SystemExit(f"unsupported proof-wall schema_version in {path}")
    return manifest


def validate_contract_pins(ctx: Context) -> None:
    path = ctx.stack / "docs" / "contract" / "drop-in.md"
    if not path.is_file():
        ctx.error("oracle-pin", "missing docs/contract/drop-in.md")
        return
    text = path.read_text(encoding="utf-8")
    ctx.contract_text = text
    parsed: Dict[str, Tuple[str, str]] = {}
    for line in text.splitlines():
        if not line.strip().startswith("|"):
            continue
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) < 3:
            continue
        name_cell = cells[0]
        version_match = re.search(r"`([^`]+)`", cells[1])
        commit_match = HEX40_RE.search(cells[2])
        if not version_match or not commit_match:
            continue
        name = name_cell.replace("`", "").strip()
        if "go-carbon" in name:
            key = "go-carbon"
        elif "graphite-web" in name.lower():
            key = "Graphite-web"
        elif "graphite-api" in name.lower():
            key = "graphite-api"
        elif "whisper" in name.lower():
            key = "Whisper"
        elif "relay" in name.lower():
            key = "carbon-relay-ng"
        else:
            continue
        parsed[key] = (version_match.group(1), commit_match.group(0))

    required = ["go-carbon", "Graphite-web", "Whisper", "graphite-api"]
    for key in required:
        canonical = ctx.manifest["oracles"].get(key)
        if not canonical:
            continue
        found = parsed.get(key)
        if not found:
            ctx.error("oracle-pin", f"contract is missing pinned oracle row for {key}")
            continue
        if found[0] != canonical["version"] or found[1] != canonical["commit"]:
            ctx.error(
                "oracle-pin",
                "contract pin for {0} is {1} ({2}) but manifest pins {3} ({4})".format(
                    key, found[0], found[1], canonical["version"], canonical["commit"]
                ),
            )


def validate_oracle_manifest(ctx: Context) -> None:
    """Cross-check the manifest pins against the shared oracles/pins.json."""
    path = ctx.stack / "oracles" / "pins.json"
    if not path.is_file():
        return
    try:
        data = load_json(path)
    except Exception as exc:
        ctx.error("oracle-pin", f"cannot parse oracles/pins.json: {exc}")
        return
    pins = data.get("pins", {})
    mapping = {
        "carbon-relay-ng": "carbon-relay-ng",
        "go-carbon": "go-carbon",
        "Graphite-web": "graphite-web",
        "graphite-api": "graphite-api",
        "Whisper": "whisper",
    }
    for key, pin_name in mapping.items():
        canonical = ctx.manifest["oracles"].get(key)
        if not canonical:
            continue
        pin = pins.get(pin_name)
        if not isinstance(pin, dict):
            ctx.error(
                "oracle-pin",
                f"oracles/pins.json has no pin entry for {pin_name}",
            )
            continue
        if pin.get("version") != canonical["version"] or pin.get("commit") != canonical["commit"]:
            ctx.error(
                "oracle-pin",
                "oracles/pins.json pins {0} at {1} ({2}) but proof-wall.json records "
                "{3} ({4})".format(
                    pin_name,
                    pin.get("version"),
                    pin.get("commit"),
                    canonical["version"],
                    canonical["commit"],
                ),
            )


def validate_target_pins(ctx: Context) -> None:
    for entry in ctx.manifest.get("target_oracles", []):
        path = ctx.stack / entry["path"]
        if not path.is_file():
            ctx.error("oracle-pin", f"target file missing: {entry['path']}")
            continue
        try:
            data = load_json(path)
        except Exception as exc:
            ctx.error("oracle-pin", f"cannot parse {entry['path']}: {exc}")
            continue
        oracles = data.get("oracles", {})
        for target_key, canonical_key in entry.get("oracles", {}).items():
            canonical = ctx.manifest["oracles"].get(canonical_key)
            if not canonical:
                continue
            value = oracles.get(target_key)
            if not isinstance(value, str):
                ctx.error(
                    "oracle-pin",
                    f"{entry['path']} does not pin oracle {target_key!r}",
                )
                continue
            version = value.split("(", 1)[0].strip()
            commit_match = HEX40_RE.search(value)
            commit = commit_match.group(0) if commit_match else None
            if version != canonical["version"] or commit != canonical["commit"]:
                ctx.error(
                    "oracle-pin",
                    "{0} pins {1}={2!r} but the canonical pin is {3} ({4})".format(
                        entry["path"],
                        target_key,
                        value,
                        canonical["version"],
                        canonical["commit"],
                    ),
                )


def validate_dockerfile_pins(ctx: Context) -> Dict[str, Dict[str, str]]:
    pins: Dict[str, Dict[str, str]] = {}
    for comp in ctx.manifest.get("components", []):
        pin = comp.get("code_pin")
        if not pin:
            continue
        path = ctx.stack / pin["dockerfile"]
        if not path.is_file():
            ctx.error("oracle-pin", f"{comp['name']}: missing {pin['dockerfile']}")
            continue
        match = re.search(
            r"ARG\s+" + re.escape(pin["arg"]) + r"=([0-9a-f]{40})",
            path.read_text(encoding="utf-8"),
        )
        if not match:
            ctx.error(
                "oracle-pin",
                f"{comp['name']}: {pin['detail'] if 'detail' in pin else pin['arg']} "
                f"not pinned in {pin['dockerfile']}",
            )
            continue
        value = match.group(1)
        if value != pin["value"]:
            ctx.error(
                "oracle-pin",
                "{0}: {1} pins {2} but proof-wall.json records {3}".format(
                    comp["name"], pin["dockerfile"], value, pin["value"]
                ),
            )
        pins[comp["name"]] = {
            "dockerfile": pin["dockerfile"],
            "arg": pin["arg"],
            "value": value,
        }
    return pins


def _oracle_lookup(ctx: Context) -> Dict[str, str]:
    lookup: Dict[str, str] = {}
    for canonical in ctx.manifest["oracles"]:
        lookup[canonical.lower()] = canonical
    lookup["graphite-web"] = "Graphite-web"
    lookup["graphite_api"] = "graphite-api"
    lookup["carbon-relay-ng"] = "carbon-relay-ng"
    return lookup


def _report_claimed_commits(data: Dict[str, Any]) -> List[Tuple[str, str]]:
    """Return (source, full_commit) pairs a report explicitly claims to have measured."""
    claims: List[Tuple[str, str]] = []
    commit = data.get("commit")
    if isinstance(commit, str) and HEX40_RE.fullmatch(commit.strip()):
        claims.append(("commit", commit.strip()))
    target = data.get("target")
    if isinstance(target, dict) and isinstance(target.get("oracles"), dict):
        for key, raw in target["oracles"].items():
            if not isinstance(raw, str):
                continue
            for match in HEX40_RE.finditer(raw):
                claims.append((f"target.oracles.{key}", match.group(0)))
    return claims


def _component_pin_commits(ctx: Context) -> Dict[str, str]:
    commits: Dict[str, str] = {}
    for comp in ctx.manifest.get("components", []):
        pin = comp.get("code_pin", {}) or {}
        value = pin.get("value")
        if value:
            commits[value] = comp["name"]
    timestamps = ctx.manifest.get("component_pin_timestamps") or {}
    if isinstance(timestamps, dict):
        for comp_name, entries in timestamps.items():
            if isinstance(entries, dict):
                for sha in entries:
                    commits.setdefault(sha, comp_name)
    return commits


def validate_report_oracles(ctx: Context, report_id: str, oracles: Dict[str, Any]) -> None:
    lookup = _oracle_lookup(ctx)
    component_commits = _component_pin_commits(ctx)
    for key, raw in oracles.items():
        if not isinstance(raw, str):
            continue
        canonical_key = lookup.get(key.lower())
        if not canonical_key:
            continue
        canonical = ctx.manifest["oracles"][canonical_key]
        version_match = VERSION_RE.search(raw)
        commit_match = HEX40_RE.search(raw)
        version = version_match.group(0) if version_match else None
        commit = commit_match.group(0) if commit_match else None
        if canonical_key == "graphite-api" and commit and commit in component_commits:
            # Some local reports label the Rust port's pinned commit under the
            # `graphite-api` oracle key; accept it only when it matches a pin.
            if version and version != canonical["version"]:
                ctx.error(
                    "oracle-pin",
                    f"report {report_id}: graphite-api version {version} does not match "
                    f"{canonical['version']}",
                )
            continue
        if version is None and commit is None:
            ctx.error(
                "oracle-pin",
                f"report {report_id}: oracle {key} value {raw!r} has no version or commit",
            )
            continue
        if version and version != canonical["version"]:
            ctx.error(
                "oracle-pin",
                f"report {report_id}: oracle {key} version {version} does not match "
                f"canonical {canonical['version']}",
            )
        if commit and commit != canonical["commit"]:
            ctx.error(
                "oracle-pin",
                f"report {report_id}: oracle {key} commit {commit} does not match "
                f"canonical {canonical['commit']}",
            )


def load_reports(ctx: Context) -> None:
    for entry in ctx.manifest.get("reports", []):
        report_id = entry["id"]
        path = ctx.stack / entry["path"]
        if not path.is_file():
            ctx.error("report", f"report {report_id} missing: {entry['path']}")
            continue
        try:
            data = load_json(path)
        except Exception as exc:
            ctx.error("report", f"report {report_id} is not valid JSON: {exc}")
            continue
        generated_at = data.get("generated_at")
        generated_date = parse_iso_date(str(generated_at)) if generated_at else None
        if generated_date is None:
            ctx.error(
                "report",
                f"report {report_id} ({entry['path']}) has no parseable generated_at date",
            )
        max_age = int(entry.get("max_age_days", ctx.manifest.get("max_age_days", 14)))
        if generated_date is not None:
            age = (ctx.today - generated_date).days
            if age > max_age:
                ctx.error(
                    "stale-evidence",
                    f"report {report_id} ({entry['path']}) is {age} days old "
                    f"(limit {max_age}); regenerate it and refresh the evidence summary",
                )
            if age < 0:
                ctx.error(
                    "report",
                    f"report {report_id} generated_at {generated_at} is in the future",
                )
        info: Dict[str, Any] = {
            "id": report_id,
            "path": entry["path"],
            "kind": entry.get("kind", "conformance"),
            "sha256": sha256_file(path),
            "generated_at": generated_at,
            "generated_date": generated_date.isoformat() if generated_date else None,
            "components": list(entry.get("components", [])),
            "target_oracles": {},
            "summary": None,
            "signals": {},
            "claimed_commits": _report_claimed_commits(data),
            "pin_refresh": data.get("pin_refresh"),
            "raw_results": data.get("results") if isinstance(data.get("results"), dict) else {},
        }
        if info["kind"] == "conformance":
            summary = data.get("summary")
            if not isinstance(summary, dict):
                ctx.error("report", f"report {report_id} has no summary object")
            else:
                keys = ("total", "passed", "failed", "skipped", "errored")
                missing = [k for k in keys if not isinstance(summary.get(k), int)]
                if missing:
                    ctx.error(
                        "report",
                        f"report {report_id} summary missing integer fields: {missing}",
                    )
                else:
                    if summary["total"] != (
                        summary["passed"]
                        + summary["failed"]
                        + summary["skipped"]
                        + summary["errored"]
                    ):
                        ctx.error(
                            "report",
                            f"report {report_id} summary totals do not add up: {summary}",
                        )
                    if summary["failed"] > 0 or summary["errored"] > 0:
                        ctx.error(
                            "report",
                            f"report {report_id} ({entry['path']}) is failing: "
                            f"{summary['failed']} failed, {summary['errored']} errored",
                        )
                info["summary"] = summary
            signals = data.get("signals")
            if isinstance(signals, list):
                for signal in signals:
                    if isinstance(signal, dict) and signal.get("id"):
                        info["signals"][signal["id"]] = signal.get("status")
                failed_signals = [
                    sid
                    for sid, status in info["signals"].items()
                    if status in ("failed", "errored")
                ]
                if failed_signals:
                    ctx.error(
                        "report",
                        f"report {report_id} has failing signals: {failed_signals}",
                    )
            target = data.get("target") or {}
            info["target"] = target.get("name")
            info["profile"] = target.get("profile")
            if isinstance(target.get("oracles"), dict):
                info["target_oracles"] = target["oracles"]
                validate_report_oracles(ctx, report_id, target["oracles"])
        elif info["kind"] == "golden":
            commit = data.get("commit")
            if not isinstance(commit, str) or not HEX40_RE.fullmatch(commit):
                ctx.error("report", f"report {report_id} has no full component commit")
            else:
                pin_refresh = data.get("pin_refresh")
                known_pins = _component_pin_commits(ctx)
                for comp in ctx.manifest.get("components", []):
                    if comp["name"] in info["components"]:
                        expected = comp.get("code_pin", {}).get("value")
                        if expected and commit != expected:
                            historical = (
                                isinstance(pin_refresh, dict)
                                and pin_refresh.get("status") == "not-rerun"
                                and pin_refresh.get("current_pin") == expected
                                and commit in known_pins
                            )
                            if not historical:
                                ctx.error(
                                    "oracle-pin",
                                    f"report {report_id} commit {commit} does not match "
                                    f"{comp['name']} pin {expected}",
                                )
            results = data.get("results")
            if not isinstance(results, dict) or not results:
                ctx.error("report", f"report {report_id} has no recorded results")
        else:
            ctx.error("report", f"report {report_id} has unknown kind {info['kind']!r}")
        ctx.reports[report_id] = info


def _lookup_pin_timestamp(
    ctx: Context, sha: str, component_dirs: Dict[str, Path]
) -> Optional[str]:
    timestamps = ctx.manifest.get("component_pin_timestamps") or {}
    if isinstance(timestamps, dict):
        for entries in timestamps.values():
            if isinstance(entries, dict) and isinstance(entries.get(sha), str):
                return entries[sha]
    lowered = sha.lower()
    if lowered != sha and isinstance(timestamps, dict):
        for entries in timestamps.values():
            if isinstance(entries, dict) and isinstance(entries.get(lowered), str):
                return entries[lowered]
    for directory in component_dirs.values():
        if not directory.is_dir():
            continue
        if not ((directory / ".git").exists() or (directory / ".git").is_file()):
            continue
        out = git_output(["show", "-s", "--format=%cI", sha], directory)
        if out:
            return out
    return None


_UNVERIFIED_RE = re.compile(r"\bunverified\b|\bnot\s+re-?run\b", re.IGNORECASE)


def _result_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        parts = [str(item) for item in value.values()]
        if value.get("status") is not None:
            parts.append(str(value.get("status")))
        return " ".join(parts)
    return str(value)


def _check_result(results: Dict[str, Any], name: str) -> Tuple[Optional[str], Any]:
    for key in (f"check_{name}", name):
        if key in results:
            return key, results[key]
    return None, None


def validate_report_provenance(
    ctx: Context, component_dirs: Dict[str, Path]
) -> None:
    """Guard report provenance against silent pin reattribution.

    * A report that claims a pinned component commit must have a ``generated_at``
      at or after that commit's timestamp.
    * A report declaring ``pin_refresh.status`` must agree with the commit it
      claims and with the recorded check results: ``not-rerun`` reports must not
      cite the current pin, while ``rerun`` reports must cite it and must not
      label declared re-run checks unverified (or not-rerun checks as passing).
    """
    raw_timestamps = ctx.manifest.get("component_pin_timestamps")
    if raw_timestamps is not None and not isinstance(raw_timestamps, dict):
        ctx.error(
            "provenance",
            "docs/proof-wall.json component_pin_timestamps must be an object",
        )
    for report_id, info in ctx.reports.items():
        generated_at = info.get("generated_at")
        generated_dt = parse_iso_datetime(generated_at)
        claims = info.get("claimed_commits") or []
        for source, sha in claims:
            timestamp_raw = _lookup_pin_timestamp(ctx, sha, component_dirs)
            if timestamp_raw is None:
                continue
            timestamp = parse_iso_datetime(timestamp_raw)
            if timestamp is None:
                ctx.error(
                    "provenance",
                    f"report {report_id}: cannot parse pin timestamp {timestamp_raw!r} "
                    f"for claimed commit {sha}",
                )
                continue
            if generated_dt is not None and generated_dt < timestamp:
                ctx.error(
                    "provenance",
                    f"report {report_id} ({info['path']}) claims {source} commit {sha} "
                    f"(committed {timestamp_raw}) but generated_at {generated_at} "
                    "predates it; keep the historical pin or re-run at that commit",
                )
        pin_refresh = info.get("pin_refresh")
        if pin_refresh is None:
            continue
        if not isinstance(pin_refresh, dict):
            ctx.error(
                "provenance",
                f"report {report_id}: pin_refresh must be an object, got "
                f"{type(pin_refresh).__name__}",
            )
            continue
        current_pin = pin_refresh.get("current_pin")
        status = pin_refresh.get("status")
        if not isinstance(current_pin, str) or not HEX40_RE.fullmatch(current_pin):
            ctx.error(
                "provenance",
                f"report {report_id}: pin_refresh.current_pin must be a full 40-char commit",
            )
            continue
        if status not in ("rerun", "not-rerun"):
            ctx.error(
                "provenance",
                f"report {report_id}: pin_refresh.status must be 'rerun' or 'not-rerun', "
                f"got {status!r}",
            )
            continue
        for field in ("rerun_checks", "not_rerun_checks"):
            value = pin_refresh.get(field)
            if value is not None and (
                not isinstance(value, list) or not all(isinstance(item, str) for item in value)
            ):
                ctx.error(
                    "provenance",
                    f"report {report_id}: pin_refresh.{field} must be a list of check names",
                )
        claimed_shas = {sha for _source, sha in claims}
        if status == "not-rerun":
            if current_pin in claimed_shas:
                ctx.error(
                    "provenance",
                    f"report {report_id} claims current pin {current_pin} but "
                    "pin_refresh.status is 'not-rerun'",
                )
            continue
        if current_pin not in claimed_shas:
            ctx.error(
                "provenance",
                f"report {report_id} declares pin_refresh.status='rerun' for "
                f"{current_pin} but its commit/oracle metadata does not cite that commit",
            )
        timestamp_raw = _lookup_pin_timestamp(ctx, current_pin, component_dirs)
        if timestamp_raw is not None:
            timestamp = parse_iso_datetime(timestamp_raw)
            if (
                timestamp is not None
                and generated_dt is not None
                and generated_dt < timestamp
            ):
                ctx.error(
                    "provenance",
                    f"report {report_id} declares a re-run at {current_pin} "
                    f"(committed {timestamp_raw}) but generated_at {generated_at} "
                    "predates the commit",
                )
        results = info.get("raw_results") or {}
        for name in pin_refresh.get("rerun_checks") or []:
            key, value = _check_result(results, name)
            if key and _UNVERIFIED_RE.search(_result_text(value)):
                ctx.error(
                    "provenance",
                    f"report {report_id} lists {name!r} as re-run but {key} says "
                    "it is unverified/not re-run",
                )
        for name in pin_refresh.get("not_rerun_checks") or []:
            key, value = _check_result(results, name)
            if key is None:
                continue
            if not _UNVERIFIED_RE.search(_result_text(value)):
                ctx.error(
                    "provenance",
                    f"report {report_id} lists {name!r} as not re-run but {key} "
                    "records a result without an unverified/not-rerun marker",
                )


def load_parity(ctx: Context, component_dirs: Dict[str, Path]) -> None:
    for entry in ctx.manifest.get("parity_reports", []):
        component = entry["component"]
        comp_dir = component_dirs.get(component)
        if comp_dir is None:
            continue
        path = comp_dir / entry["path"]
        if not path.is_file():
            ctx.error(
                "parity",
                f"{component}: parity report missing at {entry['path']}",
            )
            continue
        try:
            data = load_json(path)
        except Exception as exc:
            ctx.error("parity", f"{component}: cannot parse {entry['path']}: {exc}")
            continue
        oracle_key = entry.get("oracle", "go-carbon")
        canonical = ctx.manifest["oracles"].get(oracle_key, {})
        oracle_commit = data.get("oracle_commit")
        if canonical and oracle_commit != canonical.get("commit"):
            ctx.error(
                "oracle-pin",
                f"parity report for {component} is against {oracle_commit}, not pinned "
                f"{canonical.get('commit')}",
            )
        summary = data.get("summary")
        scenarios = data.get("scenarios", [])
        if not isinstance(summary, dict):
            ctx.error("parity", f"{component}: parity report has no summary")
            summary = {}
        if not isinstance(scenarios, list):
            ctx.error("parity", f"{component}: parity report scenarios is not a list")
            scenarios = []
        in_contract = [s for s in scenarios if s.get("scope") == "in_contract"]
        in_contract_failed = [s for s in in_contract if s.get("status") != "pass"]
        in_contract_passed = len(in_contract) - len(in_contract_failed)
        if in_contract_failed:
            ctx.error(
                "parity",
                f"{component}: in-contract parity scenarios failed: "
                f"{[s.get('name') for s in in_contract_failed]}",
            )
        if summary.get("in_contract_scenarios") != len(in_contract):
            ctx.error(
                "parity",
                f"{component}: parity summary in_contract_scenarios="
                f"{summary.get('in_contract_scenarios')} but {len(in_contract)} scenarios present",
            )
        if summary.get("in_contract_passed") != in_contract_passed:
            ctx.error(
                "parity",
                f"{component}: parity summary in_contract_passed="
                f"{summary.get('in_contract_passed')} but {in_contract_passed} passed",
            )
        if summary.get("in_contract_failed") not in (0, None):
            ctx.error(
                "parity",
                f"{component}: parity report records in-contract failures: "
                f"{summary.get('in_contract_failed')}",
            )
        unexpected = data.get("unexpected_differences")
        if unexpected is None:
            unexpected = summary.get("unexpected_differences", 0)
        if summary.get("unexpected_differences", 0) != 0 or unexpected not in ([], 0):
            ctx.error(
                "parity",
                f"{component}: parity report has unexpected differences: {unexpected!r}",
            )
        deliberate = data.get("deliberate_differences", [])
        if summary.get("documented_differences") != len(deliberate):
            ctx.error(
                "parity",
                f"{component}: parity summary documented_differences="
                f"{summary.get('documented_differences')} but {len(deliberate)} recorded",
            )
        ctx.parity[component] = {
            "component": component,
            "path": entry["path"],
            "sha256": sha256_file(path),
            "oracle": data.get("oracle"),
            "oracle_commit": oracle_commit,
            "summary": summary,
            "scenarios": {
                s.get("name"): {
                    "scope": s.get("scope"),
                    "status": s.get("status"),
                }
                for s in scenarios
                if s.get("name")
            },
        }


def scan_lean_dir(root: Path, rel_dir: str) -> Dict[str, Any]:
    base = root / rel_dir
    files: Dict[str, str] = {}
    theorems: Set[str] = set()
    declarations: Set[str] = set()
    sorry_count = 0
    native_decide_count = 0
    if base.is_dir():
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
            for filename in sorted(filenames):
                if not filename.endswith(".lean"):
                    continue
                path = Path(dirpath) / filename
                rel = path.relative_to(base).as_posix()
                text = path.read_text(encoding="utf-8")
                files[rel] = sha256_text(text)
                for line in text.splitlines():
                    stripped = line.strip()
                    if stripped.startswith("--"):
                        continue
                    match = re.match(
                        r"^(?:private\s+|protected\s+)?(theorem|lemma|def)\s+([A-Za-z0-9_'.]+)",
                        stripped,
                    )
                    if match:
                        declarations.add(match.group(2))
                        if match.group(1) in ("theorem", "lemma"):
                            theorems.add(match.group(2))
                    if re.search(r"\bsorry\b|\badmit\b", line):
                        sorry_count += 1
                    native_decide_count += len(re.findall(r"\bnative_decide\b", line))
    return {
        "dir": rel_dir,
        "files": files,
        "theorems": sorted(theorems),
        "declarations": sorted(declarations),
        "theorem_count": len(theorems),
        "declaration_count": len(declarations),
        "sorry_count": sorry_count,
        "native_decide_count": native_decide_count,
    }


def load_lean(ctx: Context, component_dirs: Dict[str, Path]) -> None:
    lean_cfg = ctx.manifest.get("lean", {})
    scope_dirs: Dict[str, Tuple[Path, str]] = {}
    stack_cfg = lean_cfg.get("stack")
    if stack_cfg:
        scope_dirs[stack_cfg["scope"]] = (ctx.stack, stack_cfg["dir"])
    for comp_name, cfg in lean_cfg.get("components", {}).items():
        if cfg.get("stack_scope"):
            continue
        comp_dir = component_dirs.get(comp_name)
        if comp_dir is None:
            continue
        scope_dirs[cfg["scope"]] = (comp_dir, cfg["dir"])
    for scope, (root, rel_dir) in scope_dirs.items():
        scan = scan_lean_dir(root, rel_dir)
        if not scan["files"]:
            ctx.error("lean", f"{scope}: no Lean proof sources under {rel_dir or '.'}")
        if scan["sorry_count"]:
            ctx.error(
                "lean",
                f"{scope}: Lean sources contain {scan['sorry_count']} 'sorry'/'admit' "
                "occurrence(s); an unproved placeholder is not evidence",
            )
        if not scan["theorems"]:
            ctx.error("lean", f"{scope}: no theorem declarations found under {rel_dir}")
        ctx.lean_scopes[scope] = scan
        ctx.lean_names.update(scan["declarations"])
    # Cross-check every manifest scope exists.
    if stack_cfg and stack_cfg["scope"] not in ctx.lean_scopes:
        ctx.error("lean", "stack Lean proof scope was not scanned")
    for comp in ctx.manifest.get("components", []):
        if comp.get("lean_proof_level", "none") == "none":
            continue
        if comp["name"] not in component_dirs:
            continue
        cfg = lean_cfg.get("components", {}).get(comp["name"])
        if not cfg:
            ctx.error("lean", f"{comp['name']}: lean_proof_level set but no Lean config")
            continue
        scope = cfg.get("stack_scope") or cfg["scope"]
        if scope not in ctx.lean_scopes:
            ctx.error("lean", f"{comp['name']}: Lean proof scope {scope!r} not available")


# ---------------------------------------------------------------------------
# Component README parsing and validation
# ---------------------------------------------------------------------------


def split_markdown_row(line: str) -> List[str]:
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    return [cell.strip() for cell in stripped.split("|")]


def parse_matrix_tables(text: str) -> List[Dict[str, Any]]:
    lines = text.splitlines()
    tables: List[Dict[str, Any]] = []
    index = 0
    while index < len(lines):
        if not lines[index].strip().startswith("|"):
            index += 1
            continue
        start = index
        block: List[str] = []
        while index < len(lines) and lines[index].strip().startswith("|"):
            block.append(lines[index])
            index += 1
        if len(block) < 3:
            continue
        header = split_markdown_row(block[0])
        lower_header = [cell.lower() for cell in header]
        if not any("status" in cell for cell in lower_header):
            continue
        if not any(
            any(word in cell for word in ("capability", "surface", "clause", "area", "rust", "oracle"))
            for cell in lower_header
        ):
            continue
        separator = split_markdown_row(block[1])
        if not all(re.fullmatch(r":?-{2,}:?", cell or "-") for cell in separator):
            continue
        rows: List[Dict[str, Any]] = []
        for offset, raw in enumerate(block[2:], start=start + 3):
            cells = split_markdown_row(raw)
            if not cells or not any(cells):
                continue
            status_index = next(
                (i for i, cell in enumerate(header) if "status" in cell.lower()), None
            )
            if status_index is None or status_index >= len(cells):
                continue
            status_cell = cells[status_index]
            match = STATUS_RE.match(status_cell)
            raw_status = None
            if match:
                raw_status = match.group(1)
                remainder = status_cell[match.end():].strip()
                status_text = (raw_status + " " + remainder).strip()
            else:
                status_text = status_cell
            evidence_parts = []
            domain_parts = []
            for cell_index, cell in enumerate(cells):
                if cell_index == status_index:
                    continue
                head = header[cell_index].lower() if cell_index < len(header) else ""
                if any(word in head for word in ("evidence", "note", "compat", "status")):
                    evidence_parts.append(cell)
                else:
                    domain_parts.append(cell)
            if match:
                evidence_parts.append(remainder)
            rows.append(
                {
                    "line": offset,
                    "cells": cells,
                    "capability": cells[0] if cells else "",
                    "status": raw_status,
                    "status_cell": status_text,
                    "evidence_text": " | ".join(part for part in evidence_parts if part),
                    "domain_text": " | ".join(part for part in domain_parts if part),
                }
            )
        tables.append({"start_line": start + 1, "header": header, "rows": rows})
    return tables


def parse_banner(text: str) -> Tuple[Optional[str], Optional[str], Optional[str]]:
    lines = text.splitlines()
    for line in lines[:80]:
        match = BANNER_RE.search(line)
        if not match:
            continue
        banner = match.group(1)
        if re.search(r"\bReleased\b", banner):
            level = "Released"
        elif "Partial slice" in banner:
            level = "Partial slice"
        elif "Not yet proven drop-in" in banner:
            level = "Not yet proven drop-in"
        else:
            level = None
        date_match = DATE_RE.search(line)
        return level, banner, date_match.group(1) if date_match else None
    return None, None, None


def derive_banner(rows: Sequence[Dict[str, Any]]) -> str:
    in_scope = [row for row in rows if row["status"] != "Out of scope"]
    proven = sum(1 for row in rows if row["status"] == "Proven drop-in")
    tested = sum(1 for row in rows if row["status"] == "Tested (proof pending)")
    if in_scope and proven == len(in_scope):
        return "Released"
    if proven + tested > 0:
        return "Partial slice"
    return "Not yet proven drop-in"


def scan_test_symbols(comp_dir: Path, test_roots: Sequence[str]) -> Dict[str, Any]:
    modules: Set[str] = set()
    fn_files: Dict[str, Set[str]] = {}
    fn_names: Set[str] = set()
    files = iter_files(comp_dir, test_roots)
    for path in files:
        rel = path.relative_to(comp_dir).as_posix()
        if rel.endswith(".rs"):
            modules.add(path.stem)
            text = path.read_text(encoding="utf-8")
            names = set(re.findall(r"\bfn\s+([a-zA-Z_][a-zA-Z0-9_]*)", text))
            fn_names.update(names)
            fn_files[rel] = names
    return {
        "modules": sorted(modules),
        "fn_names": sorted(fn_names),
        "fn_files": {k: sorted(v) for k, v in sorted(fn_files.items())},
        "files": [p.relative_to(comp_dir).as_posix() for p in files],
    }


def resolve_relay_symbol(comp_dir: Path, info: Dict[str, Any], token: str) -> Optional[str]:
    if "::" in token:
        file_part, fn = token.split("::", 1)
        candidates = [
            path
            for path in info["fn_files"]
            if Path(path).stem == file_part and fn in info["fn_files"][path]
        ]
        if candidates:
            return f"test:{token}"
        return None
    if token in info["modules"] or token in info["fn_names"]:
        return f"test:{token}"
    return None


def component_config(manifest: Dict[str, Any], selector: str) -> Dict[str, Any]:
    for comp in manifest.get("components", []):
        if selector in (comp.get("id"), comp.get("name"), comp.get("repo")):
            return comp
    raise SystemExit(f"unknown component {selector!r}; expected one of relay, cache, api")


def resolve_component_dirs(
    ctx: Context,
    overrides: Dict[str, Path],
    selectors: Optional[Sequence[str]],
    offline: bool,
) -> Dict[str, Path]:
    result: Dict[str, Path] = {}
    cache_root = ctx.stack / "target" / "proof-components"
    for comp in ctx.manifest.get("components", []):
        name = comp["name"]
        if selectors and comp["id"] not in selectors and name not in selectors:
            continue
        override = overrides.get(name) or overrides.get(comp["id"])
        if override is not None:
            if not override.is_dir():
                ctx.error("component", f"{name}: component directory not found: {override}")
            else:
                result[name] = override
            continue
        dest = cache_root / name
        if not dest.is_dir():
            if offline:
                ctx.error(
                    "component",
                    f"{name}: no local checkout (pass --component-dir {comp['id']}=PATH "
                    "or allow network access)",
                )
                continue
            url = f"https://github.com/{comp['repo']}.git"
            ref = comp.get("readme_ref", "main")
            dest.parent.mkdir(parents=True, exist_ok=True)
            pinned_commit = bool(re.fullmatch(r"[0-9a-f]{40}", str(ref)))
            if pinned_commit:
                clone = subprocess.run(
                    ["git", "clone", "--quiet", url, str(dest)],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
                if clone.returncode == 0:
                    checkout = subprocess.run(
                        ["git", "-C", str(dest), "checkout", "--quiet", ref],
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        text=True,
                    )
                    if checkout.returncode != 0:
                        clone = checkout
            else:
                clone = subprocess.run(
                    ["git", "clone", "--quiet", "--branch", ref, url, str(dest)],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
            if clone.returncode != 0:
                ctx.error(
                    "component",
                    f"{name}: could not clone {url} at {ref}: {clone.stderr.strip()}",
                )
                continue
        result[name] = dest
    return result


def find_named_file(roots: Sequence[Path], filename: str) -> bool:
    for root in roots:
        if not root or not root.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
            if filename in filenames:
                return True
    return False


def resolve_token(
    ctx: Context,
    comp: Dict[str, Any],
    comp_dir: Path,
    token: str,
    row_status: str,
) -> Tuple[Optional[str], Optional[str]]:
    """Resolve an inline-code token to an evidence category.

    Returns ``(category, error)``. ``category`` is None when the token is not
    an evidence reference (e.g. a config literal) or when it is unresolved for
    a non-evidence-like shape.
    """
    token = token.strip()
    if not token:
        return None, None
    # Exact Lean declaration names (may be camelCase).
    if token in ctx.lean_names:
        return "lean", None
    # Contract clause ids are checked against the stack contract text.
    if re.fullmatch(r"DROP-[A-Z0-9-]+", token) or token.startswith("DROP-"):
        if ctx.contract_text and token in ctx.contract_text:
            return "contract-clause", None
        return None, None
    # Known signal ids (with hyphen) and signal globs.
    signal_ids = ctx.signal_ids
    if token in signal_ids:
        status = ctx.signal_status.get(token)
        if status == "passed":
            return "signal", None
        return None, (
            f"conformance signal `{token}` is {status or 'not present in any report'}"
        )
    if token.endswith("*") and len(token) > 1:
        prefix = token[:-1]
        matched = [sid for sid in signal_ids if sid.startswith(prefix)]
        if matched:
            bad = [
                sid for sid in matched if ctx.signal_status.get(sid) != "passed"
            ]
            if bad:
                return None, (
                    f"conformance signals matching `{token}` are not all passing: "
                    f"{bad}"
                )
            return "signal", None
        lean_matches = [name for name in ctx.lean_names if name.startswith(prefix)]
        if lean_matches:
            return "lean", None
    # Parity scenarios.
    parity_info = ctx.parity.get(comp.get("parity_component", comp["name"]))
    if parity_info and token in parity_info["scenarios"]:
        scenario = parity_info["scenarios"][token]
        if scenario["status"] in ("pass", "documented_difference"):
            return "parity", None
        return None, (
            f"parity scenario `{token}` status is {scenario['status']!r}"
        )
    # File paths and file names.
    looks_file = (
        "/" in token
        or token.endswith((".rs", ".py", ".md", ".json", ".lean", ".toml"))
    )
    if looks_file:
        candidate = comp_dir / token
        if candidate.is_file():
            return "file", None
        if token.endswith(".lean") and find_named_file([comp_dir / "proofs", ctx.stack / "proofs"], Path(token).name):
            return "lean", None
        if find_named_file([comp_dir, ctx.stack], Path(token).name):
            return "file", None
        # docs/adr/... style paths are also accepted from the stack repo.
        if (ctx.stack / token).is_file():
            return "file", None
        return None, f"evidence file `{token}` not found"
    # Test symbols (crates).
    if "::" in token:
        resolved = resolve_relay_symbol(comp_dir, ctx.tests.get(comp["name"], {}), token)
        if resolved:
            return "test", None
        return None, f"evidence test `{token}` not found"
    # Pure lowercase snake_case / simple identifiers are evidence names.
    if re.fullmatch(r"[a-z][a-z0-9_]*", token):
        symbol = resolve_relay_symbol(comp_dir, ctx.tests.get(comp["name"], {}), token)
        if symbol:
            return "test", None
        if token in ctx.lean_names:
            return "lean", None
        return None, f"evidence reference `{token}` not found in tests, Lean proofs, signals, or parity scenarios"
    return None, None


def component_evidence_date(
    ctx: Context,
    comp: Dict[str, Any],
    comp_dir: Path,
    report_ids: Sequence[str],
) -> Optional[str]:
    dates: List[str] = []
    for report_id in report_ids:
        report = ctx.reports.get(report_id)
        if report and report.get("generated_date"):
            dates.append(report["generated_date"])
    parity_entry = next(
        (p for p in ctx.manifest.get("parity_reports", []) if p["component"] == comp["name"]),
        None,
    )
    if parity_entry:
        date = git_last_commit_date(comp_dir, [parity_entry["path"]])
        if date:
            dates.append(date)
    # Component-local Lean proofs (graphite-api-rs).
    cfg = ctx.manifest.get("lean", {}).get("components", {}).get(comp["name"])
    if cfg and cfg.get("dir"):
        date = git_last_commit_date(comp_dir, [cfg["dir"]])
        if date:
            dates.append(date)
    # Relay parity tests and contract/ADR citations are the behavioural evidence.
    if comp.get("evidence_kind") == "parity_tests":
        roots = list(comp.get("test_roots", [])) + ["docs/contract", "docs/adr"]
        date = git_last_commit_date(comp_dir, roots) if roots else None
        if date:
            dates.append(date)
    if not dates:
        return None
    return max(dates)


def parse_clause_tables(text: str) -> List[Dict[str, Any]]:
    """Parse tables whose header is exactly the clause proof-status schema."""
    lines = text.splitlines()
    tables: List[Dict[str, Any]] = []
    index = 0
    while index < len(lines):
        if not lines[index].strip().startswith("|"):
            index += 1
            continue
        start = index
        block: List[str] = []
        while index < len(lines) and lines[index].strip().startswith("|"):
            block.append(lines[index])
            index += 1
        if len(block) < 3:
            continue
        header = tuple(cell.strip().lower() for cell in split_markdown_row(block[0]))
        if header != CLAUSE_TABLE_COLUMNS:
            continue
        separator = split_markdown_row(block[1])
        if not all(re.fullmatch(r":?-{2,}:?", cell or "-") for cell in separator):
            continue
        rows: List[Dict[str, Any]] = []
        for offset, raw in enumerate(block[2:], start=start + 3):
            cells = split_markdown_row(raw)
            if not cells or not any(cells):
                continue
            if len(cells) != len(CLAUSE_TABLE_COLUMNS):
                rows.append(
                    {
                        "line": offset,
                        "error": f"expected {len(CLAUSE_TABLE_COLUMNS)} cells, got {len(cells)}",
                    }
                )
                continue
            fields = {
                name: cells[cell_index]
                for cell_index, name in enumerate(CLAUSE_TABLE_COLUMNS)
            }
            status_cell = fields["status"]
            match = STATUS_RE.match(status_cell)
            rows.append(
                {
                    "line": offset,
                    "cells": cells,
                    "fields": fields,
                    "clause": fields["clause"].strip().strip("`").strip(),
                    "status": match.group(1) if match else None,
                    "status_cell": status_cell,
                }
            )
        tables.append({"start_line": start + 1, "header": header, "rows": rows})
    return tables


def _local_link_exists(table_path: Path, target: str, comp_dir: Path, stack_dir: Path) -> bool:
    candidates = [
        table_path.parent / target,
        comp_dir / target,
        stack_dir / target,
    ]
    return any(candidate.is_file() for candidate in candidates)


def validate_refinement_manifest_entries(
    ctx: Context,
    comp: Dict[str, Any],
    comp_dir: Path,
    name: str,
) -> None:
    """Validate every refinement-manifest entry for a component.

    The entry must resolve its refinement theorem and model theorems to Lean
    declarations in the checked-out proof scopes, list non-empty TCB
    assumptions, and match the current SHA-256 of every Rust source file.
    """
    manifest_rel = comp.get("refinement_manifest", DEFAULT_REFINEMENT_MANIFEST)
    manifest_path = ctx.stack / manifest_rel
    if not manifest_path.is_file():
        return
    try:
        manifest = load_json(manifest_path)
    except Exception as exc:
        ctx.error("refinement-manifest", f"cannot parse {manifest_rel}: {exc}")
        return
    entries = (
        manifest.get("components", {})
        .get(name, {})
        .get("clauses", {})
    )
    if entries is None:
        return
    if not isinstance(entries, dict):
        ctx.error("refinement-manifest", f"{manifest_rel}: {name} clauses must be a mapping")
        return
    for clause, entry in sorted(entries.items()):
        if not isinstance(entry, dict):
            ctx.error(
                "refinement-manifest",
                f"{name}: refinement manifest clause {clause} entry must be an object",
            )
            continue
        theorem = entry.get("refinement_theorem")
        if not isinstance(theorem, str) or not theorem.startswith("refines_"):
            ctx.error(
                "refinement-manifest",
                f"{name}: clause {clause} refinement_theorem must be a refines_* theorem name",
            )
        elif theorem not in ctx.lean_names:
            ctx.error(
                "refinement-manifest",
                f"{name}: clause {clause} refinement theorem {theorem!r} is not "
                "declared in the Lean proof scopes",
            )
        model_theorems = entry.get("model_theorems")
        if not isinstance(model_theorems, list) or not model_theorems:
            ctx.error(
                "refinement-manifest",
                f"{name}: clause {clause} refinement entry has no model_theorems",
            )
        else:
            for model_theorem in model_theorems:
                if not isinstance(model_theorem, str) or model_theorem not in ctx.lean_names:
                    ctx.error(
                        "refinement-manifest",
                        f"{name}: clause {clause} model theorem {model_theorem!r} is not "
                        "declared in the Lean proof scopes",
                    )
        tcb = entry.get("tcb_assumptions")
        if not isinstance(tcb, list) or not tcb or not all(
            isinstance(item, str) and item.strip() for item in tcb
        ):
            ctx.error(
                "refinement-manifest",
                f"{name}: clause {clause} refinement entry has no tcb_assumptions",
            )
        source_files = entry.get("source_files")
        if not isinstance(source_files, dict) or not source_files:
            ctx.error(
                "refinement-manifest",
                f"{name}: clause {clause} refinement entry has no source_files",
            )
        else:
            for rel_path, digest in sorted(source_files.items()):
                source_file = comp_dir / rel_path
                if not source_file.is_file():
                    ctx.error(
                        "refinement-manifest",
                        f"{name}: clause {clause} source file {rel_path} not found",
                    )
                elif not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
                    ctx.error(
                        "refinement-manifest",
                        f"{name}: clause {clause} source file {rel_path} hash must be "
                        "a 64-character sha256",
                    )
                elif sha256_file(source_file) != digest:
                    ctx.error(
                        "refinement-manifest",
                        f"{name}: clause {clause} source file {rel_path} hash drifted "
                        "from the refinement manifest",
                    )


def validate_clause_table(
    ctx: Context,
    comp: Dict[str, Any],
    comp_dir: Path,
    name: str,
    implementation_refinement: bool,
    lean_proof_level: str,
) -> Optional[Dict[str, Any]]:
    cfg = comp.get("clause_table")
    if not cfg:
        return None
    path = cfg.get("path", "docs/proof-status.md")
    table_path = comp_dir / path
    expected = [str(clause).strip().strip("`") for clause in cfg.get("clauses", [])]
    if not table_path.is_file():
        ctx.error("clause-table", f"{name}: missing clause proof-status table {path}")
        return {"path": path, "row_count": 0, "clause_count": len(expected), "status_counts": {}}
    if not expected:
        ctx.error("clause-table", f"{name}: manifest clause_table has no clauses")
    if len(set(expected)) != len(expected):
        ctx.error("clause-table", f"{name}: manifest clause_table has duplicate clauses")
    source = cfg.get("source")
    if source:
        source_path = comp_dir / source
        if not source_path.is_file():
            source_path = ctx.stack / source
        if not source_path.is_file():
            ctx.error("clause-table", f"{name}: clause source {source} not found")
        else:
            source_text = source_path.read_text(encoding="utf-8")
            missing_source = [clause for clause in expected if clause not in source_text]
            if missing_source:
                ctx.error(
                    "clause-table",
                    f"{name}: clause ids missing from contract {source}: {missing_source}",
                )
    text = table_path.read_text(encoding="utf-8")
    tables = parse_clause_tables(text)
    if not tables:
        ctx.error(
            "clause-table",
            f"{name}: {path} has no clause proof-status table with columns "
            f"{' | '.join(CLAUSE_TABLE_COLUMNS)}",
        )
        return {"path": path, "row_count": 0, "clause_count": len(expected), "status_counts": {}}
    if len(tables) > 1:
        ctx.error(
            "clause-table",
            f"{name}: {path} has {len(tables)} clause proof-status tables; expected one",
        )
    rows: List[Dict[str, Any]] = []
    for table in tables:
        for row in table["rows"]:
            if "error" in row:
                ctx.error(
                    "clause-table",
                    f"{name}: {path}:{row['line']}: {row['error']}",
                )
            else:
                rows.append(row)

    expected_set = set(expected)
    seen: List[str] = []
    counts = {status: 0 for status in STATUSES}
    manifest_rel = comp.get("refinement_manifest", DEFAULT_REFINEMENT_MANIFEST)
    refinement_manifest: Any = None
    refinement_manifest_loaded = False
    fixtures_exist = bool(iter_files(comp_dir, ["fixtures/golden/"]))
    integration_tests_exist = any(
        path_.relative_to(comp_dir).as_posix().startswith(("crates/", "tests/"))
        and "tests" in path_.relative_to(comp_dir).as_posix()
        for path_ in iter_files(comp_dir, ["crates/", "tests/"])
        if path_.suffix == ".rs"
    )

    for row in rows:
        line = row["line"]
        clause = row["clause"]
        fields = row["fields"]
        status = row["status"]
        if not clause:
            ctx.error("clause-table", f"{name}: {path}:{line}: empty Clause cell")
            continue
        seen.append(clause)
        if status is None:
            ctx.error(
                "clause-table",
                f"{name}: {path}:{line} ({clause}): status {row['status_cell']!r} is "
                "outside the five canonical statuses",
            )
            continue
        counts[status] += 1
        requirement = fields["requirement"].strip()
        if not requirement:
            ctx.error(
                "clause-table",
                f"{name}: {path}:{line} ({clause}): empty Requirement cell",
            )
        obligation = re.sub(r"\s+", " ", fields["proof obligation"].strip().lower())
        if obligation not in PROOF_OBLIGATIONS:
            ctx.error(
                "clause-table",
                f"{name}: {path}:{line} ({clause}): proof obligation "
                f"{fields['proof obligation']!r} must be one of "
                f"{', '.join(repr(item) for item in PROOF_OBLIGATIONS)}",
            )
        elif status == "Out of scope" and not obligation.startswith("none"):
            ctx.error(
                "clause-table",
                f"{name}: {path}:{line} ({clause}): Out of scope clause must use "
                "'none (out of scope for this component)'",
            )
        elif status != "Out of scope" and obligation.startswith("none"):
            ctx.error(
                "clause-table",
                f"{name}: {path}:{line} ({clause}): in-scope clause cannot use an "
                "out-of-scope proof obligation",
            )

        row_text = " | ".join(row["cells"])
        evidence = fields["evidence"]
        domain_tokens = set(
            INLINE_CODE_RE.findall(
                requirement
                + " | "
                + fields["lean model"]
                + " | "
                + fields["refinement"]
            )
        )
        strict = status in ("Tested (proof pending)", "Proven drop-in")
        resolved: List[str] = []
        for token in INLINE_CODE_RE.findall(evidence):
            category, error = resolve_token(ctx, comp, comp_dir, token, status)
            if error:
                if strict and token not in domain_tokens and not token.startswith("refines_"):
                    ctx.error("clause-table", f"{name}: {path}:{line} ({clause}): {error}")
            elif category:
                resolved.append(category)
        for link in re.findall(r"\]\(([^)]+)\)", row_text):
            if link.startswith(("http://", "https://", "#")):
                continue
            target = link.split("#", 1)[0]
            if target and not _local_link_exists(table_path, target, comp_dir, ctx.stack):
                ctx.error(
                    "clause-table",
                    f"{name}: {path}:{line} ({clause}): linked file {link!r} does not exist",
                )
        if re.search(r"golden\s+fixture", evidence, re.IGNORECASE) and fixtures_exist:
            resolved.append("fixture")
        if re.search(r"(unit|integration)\s+test", evidence, re.IGNORECASE) and (
            integration_tests_exist or ctx.tests.get(name, {}).get("fn_names")
        ):
            resolved.append("test")
        resolved = sorted(set(resolved))

        lean_cell = fields["lean model"]
        lean_evidence: List[str] = []
        for token in INLINE_CODE_RE.findall(lean_cell):
            category, _error = resolve_token(ctx, comp, comp_dir, token, status)
            if category == "lean":
                lean_evidence.append(token)
        if "none" not in lean_cell.lower() and not lean_evidence:
            if not any(token.endswith(".lean") for token in INLINE_CODE_RE.findall(lean_cell)):
                ctx.error(
                    "clause-table",
                    f"{name}: {path}:{line} ({clause}): Lean model cell cites no "
                    "resolvable Lean theorem or file",
                )

        if status == "Proven drop-in":
            if not implementation_refinement or lean_proof_level != "implementation":
                ctx.error(
                    "false-proven",
                    f"{name}: {path}:{line} ({clause}) is labelled 'Proven drop-in' "
                    f"but {name} has no Lean implementation-refinement proof "
                    f"(lean_proof_level={lean_proof_level!r})",
                )
            refinement_cell = fields["refinement"]
            refinement_tokens: List[str] = []
            for token in INLINE_CODE_RE.findall(refinement_cell):
                category, _error = resolve_token(ctx, comp, comp_dir, token, status)
                if category == "lean":
                    refinement_tokens.append(token)
            refines = [token for token in refinement_tokens if token.startswith("refines_")]
            if not refines:
                ctx.error(
                    "false-proven",
                    f"{name}: {path}:{line} ({clause}) is labelled 'Proven drop-in' "
                    "without citing a resolvable refines_* Lean theorem in Refinement",
                )
            if not any(c in ("signal", "parity", "test", "fixture") for c in resolved):
                ctx.error(
                    "false-proven",
                    f"{name}: {path}:{line} ({clause}) is labelled 'Proven drop-in' "
                    "without passing behavioural evidence",
                )
            if not lean_evidence:
                ctx.error(
                    "false-proven",
                    f"{name}: {path}:{line} ({clause}) is labelled 'Proven drop-in' "
                    "without a resolvable Lean model theorem",
                )
            if not refinement_manifest_loaded:
                refinement_manifest_loaded = True
                manifest_path = ctx.stack / manifest_rel
                if not manifest_path.is_file():
                    ctx.error(
                        "refinement-manifest",
                        f"{name}: {path}:{line} ({clause}) is Proven drop-in but "
                        f"{manifest_rel} is missing",
                    )
                else:
                    try:
                        refinement_manifest = load_json(manifest_path)
                    except Exception as exc:
                        ctx.error(
                            "refinement-manifest",
                            f"cannot parse {manifest_rel}: {exc}",
                        )
            if refinement_manifest is not None:
                entries = (
                    refinement_manifest.get("components", {})
                    .get(name, {})
                    .get("clauses", {})
                )
                entry = entries.get(clause) if isinstance(entries, dict) else None
                if not isinstance(entry, dict):
                    ctx.error(
                        "refinement-manifest",
                        f"{name}: clause {clause} is Proven drop-in but has no entry "
                        f"in {manifest_rel}",
                    )
                else:
                    theorem = entry.get("refinement_theorem")
                    if theorem not in refines or theorem not in ctx.lean_names:
                        ctx.error(
                            "refinement-manifest",
                            f"{name}: clause {clause} refinement manifest theorem "
                            f"{theorem!r} does not match a cited resolvable "
                            f"refines_* theorem ({refines})",
                        )
                    source_files = entry.get("source_files")
                    if not isinstance(source_files, dict) or not source_files:
                        ctx.error(
                            "refinement-manifest",
                            f"{name}: clause {clause} refinement entry has no source_files",
                        )
                    else:
                        for rel_path, digest in sorted(source_files.items()):
                            source_file = comp_dir / rel_path
                            if not source_file.is_file():
                                ctx.error(
                                    "refinement-manifest",
                                    f"{name}: clause {clause} source file {rel_path} not found",
                                )
                            elif not isinstance(digest, str) or not re.fullmatch(
                                r"[0-9a-f]{64}", digest
                            ):
                                ctx.error(
                                    "refinement-manifest",
                                    f"{name}: clause {clause} source file {rel_path} "
                                    "hash must be a 64-character sha256",
                                )
                            elif sha256_file(source_file) != digest:
                                ctx.error(
                                    "refinement-manifest",
                                    f"{name}: clause {clause} source file {rel_path} "
                                    "hash drifted from the refinement manifest",
                                )
        elif status == "Tested (proof pending)":
            if not resolved and not lean_evidence:
                ctx.error(
                    "clause-table",
                    f"{name}: {path}:{line} ({clause}) is 'Tested (proof pending)' "
                    "but cites no checkable evidence",
                )
        elif status == "Partial":
            if not evidence.strip():
                ctx.error(
                    "clause-table",
                    f"{name}: {path}:{line} ({clause}) is Partial but carries no evidence note",
                )
            elif not re.search(
                r"(https?://|#\d+|ADR\s+\d{4}|docs/|contract|BRO-\d+)", row_text
            ):
                ctx.error(
                    "clause-table",
                    f"{name}: {path}:{line} ({clause}) is Partial without a "
                    "tracking issue, ADR, or contract link",
                )
        elif status == "Gap":
            if not re.search(
                r"(https?://|#\d+|ADR\s+\d{4}|docs/|contract|BRO-\d+)", row_text
            ):
                ctx.error(
                    "clause-table",
                    f"{name}: {path}:{line} ({clause}) is a Gap without a "
                    "tracking issue, ADR, or contract link",
                )
        elif status == "Out of scope":
            if not re.search(
                r"(https?://|ADR\s+\d{4}|docs/|contract|outside|excluded|another component|"
                r"not a drop-in|by design|owned|separate|bench)",
                row_text,
                re.IGNORECASE,
            ):
                ctx.error(
                    "clause-table",
                    f"{name}: {path}:{line} ({clause}) is Out of scope without "
                    "an ADR or contract citation",
                )

    duplicates = sorted({clause for clause in seen if seen.count(clause) > 1})
    if duplicates:
        ctx.error(
            "clause-table",
            f"{name}: {path} has duplicate clause row(s): {duplicates}",
        )
    missing = [clause for clause in expected if clause not in set(seen)]
    if missing:
        ctx.error(
            "clause-table",
            f"{name}: {path} is missing clause row(s): {missing}",
        )
    extra = [clause for clause in seen if clause not in expected_set]
    if extra:
        ctx.error(
            "clause-table",
            f"{name}: {path} has clause row(s) not listed in the manifest: {extra}",
        )
    return {
        "path": path,
        "row_count": len(rows),
        "clause_count": len(expected),
        "status_counts": counts,
        "clauses": sorted(set(seen)),
    }


def validate_component(
    ctx: Context,
    comp: Dict[str, Any],
    comp_dir: Path,
) -> Dict[str, Any]:
    name = comp["name"]
    readme_path = comp_dir / "README.md"
    if not readme_path.is_file():
        ctx.error("component", f"{name}: README.md missing in {comp_dir}")
        return {}
    text = readme_path.read_text(encoding="utf-8")

    # --- Banner ---------------------------------------------------------
    banner_level, banner_text, banner_date = parse_banner(text)
    if banner_text is None:
        ctx.error(
            "banner",
            f"{name}: README has no '**Status: ...**' proof-status banner",
        )
    elif banner_level is None:
        ctx.error(
            "banner",
            f"{name}: unrecognised banner level in {banner_text!r}; use Released, "
            "Partial slice, or Not yet proven drop-in",
        )
    if banner_date is None:
        ctx.error(
            "banner",
            f"{name}: banner is missing 'Proof last verified YYYY-MM-DD'",
        )

    # --- Matrix ---------------------------------------------------------
    tables = parse_matrix_tables(text)
    if not tables:
        ctx.error(
            "matrix",
            f"{name}: README has no compatibility matrix table with a Status column",
        )
        rows: List[Dict[str, Any]] = []
    else:
        rows = [row for table in tables for row in table["rows"]]
    counts = {status: 0 for status in STATUSES}
    unknown_rows: List[int] = []
    for row in rows:
        if row["status"] is None:
            unknown_rows.append(row["line"])
            continue
        counts[row["status"]] += 1
    if unknown_rows:
        bad_examples = [
            row["status_cell"]
            for row in rows
            if row["status"] is None
        ][:3]
        ctx.error(
            "vocabulary",
            f"{name}: {len(unknown_rows)} matrix row(s) use status text outside the "
            f"five canonical statuses (lines {unknown_rows[:6]}): {bad_examples}",
        )
    derived = derive_banner(rows) if rows else "Not yet proven drop-in"
    if banner_level and banner_level != derived:
        ctx.error(
            "banner",
            f"{name}: banner claims {banner_level!r} but matrix evidence derives "
            f"{derived!r} ({counts['Proven drop-in']} proven, "
            f"{counts['Tested (proof pending)']} tested, {counts['Partial']} partial, "
            f"{counts['Gap']} gap, {counts['Out of scope']} out of scope)",
        )

    # --- Oracle pin in README ------------------------------------------
    oracle_key = comp["oracle"]
    canonical = ctx.manifest["oracles"].get(oracle_key, {})
    if canonical:
        version = canonical["version"]
        commit = canonical["commit"]
        normalized_text = text.replace("`", "")
        if version not in normalized_text:
            ctx.error(
                "oracle-pin",
                f"{name}: README does not state pinned oracle version {version} "
                f"({oracle_key})",
            )
        if short_commit(commit) not in normalized_text:
            ctx.error(
                "oracle-pin",
                f"{name}: README does not state pinned oracle commit "
                f"{short_commit(commit)} ({oracle_key})",
            )

    # --- Evidence date --------------------------------------------------
    report_ids = list(comp.get("signal_reports", []))
    evidence_date = component_evidence_date(ctx, comp, comp_dir, report_ids)
    if banner_date and evidence_date and banner_date != evidence_date:
        ctx.error(
            "banner",
            f"{name}: banner 'Proof last verified {banner_date}' does not match newest "
            f"evidence date {evidence_date}",
        )
    if banner_date:
        try:
            banner_day = _dt.date.fromisoformat(banner_date)
        except ValueError:
            ctx.error("banner", f"{name}: invalid proof date {banner_date!r}")
            banner_day = None
        if banner_day is not None:
            max_age = int(ctx.manifest.get("max_age_days", 14))
            age = (ctx.today - banner_day).days
            if age > max_age:
                ctx.error(
                    "stale-evidence",
                    f"{name}: README proof date {banner_date} is {age} days old "
                    f"(limit {max_age}); re-run evidence and refresh the proof wall",
                )
            if age < 0:
                ctx.error("banner", f"{name}: banner proof date {banner_date} is in the future")

    # --- Row evidence ---------------------------------------------------
    implementation_refinement = bool(comp.get("implementation_refinement"))
    lean_proof_level = comp.get("lean_proof_level", "none")
    fixtures_exist = bool(iter_files(comp_dir, ["fixtures/golden/"]))
    integration_tests_exist = any(
        path.relative_to(comp_dir).as_posix().startswith(("crates/", "tests/"))
        and "tests" in path.relative_to(comp_dir).as_posix()
        for path in iter_files(comp_dir, ["crates/", "tests/"])
        if path.suffix == ".rs"
    )
    total_resolved = 0
    for row in rows:
        status = row["status"]
        evidence = row["evidence_text"]
        line = row["line"]
        capability = row["capability"]
        capabilities_text = " | ".join(row["cells"])
        resolved: List[str] = []
        strict_tokens = status in ("Tested (proof pending)", "Proven drop-in")
        domain_tokens = set(INLINE_CODE_RE.findall(row.get("domain_text", "")))
        for token in INLINE_CODE_RE.findall(evidence):
            category, error = resolve_token(ctx, comp, comp_dir, token, status)
            if error:
                # Code/domain identifiers that also appear in the capability,
                # oracle, or Rust columns are prose, not evidence references.
                if strict_tokens and token not in domain_tokens:
                    ctx.error(
                        "evidence",
                        f"{name}: line {line} ({capability[:50]}): {error}",
                    )
            elif category:
                resolved.append(category)
        # ADR references like "ADR 0005".
        for adr in re.findall(r"ADR\s+(\d{4})", capabilities_text):
            matches = list((comp_dir / "docs" / "adr").glob(f"{adr}-*.md")) if (
                comp_dir / "docs" / "adr"
            ).is_dir() else []
            if not matches:
                ctx.error(
                    "evidence",
                    f"{name}: line {line}: ADR {adr} cited but docs/adr/{adr}-*.md not found",
                )
            else:
                resolved.append("adr")
        # Local markdown links in the row.
        for link in re.findall(r"\]\(([^)]+)\)", capabilities_text):
            if link.startswith(("http://", "https://", "#")):
                if link.startswith(("http://", "https://")):
                    parsed = urllib.parse.urlsplit(link)
                    if not parsed.netloc:
                        ctx.error("evidence", f"{name}: line {line}: malformed URL {link!r}")
                continue
            target = link.split("#", 1)[0]
            if target and not (comp_dir / target).is_file() and not (ctx.stack / target).is_file():
                ctx.error(
                    "evidence",
                    f"{name}: line {line}: linked file {link!r} does not exist",
                )
        # Generic prose evidence backed by files in the component.
        if re.search(r"golden\s+fixture", evidence, re.IGNORECASE) and fixtures_exist:
            resolved.append("fixture")
        if re.search(r"integration\s+test", evidence, re.IGNORECASE) and integration_tests_exist:
            resolved.append("test")
        if re.search(r"unit\s+test", evidence, re.IGNORECASE) and ctx.tests.get(name, {}).get("fn_names"):
            resolved.append("test")
        resolved = sorted(set(resolved))
        total_resolved += len(resolved)

        if status == "Proven drop-in":
            behavioural = [c for c in resolved if c in ("signal", "parity", "test", "fixture")]
            if not implementation_refinement or lean_proof_level != "implementation":
                ctx.error(
                    "false-proven",
                    f"{name}: line {line} ({capability[:50]}) is labelled 'Proven drop-in' "
                    f"but {name} has no Lean implementation-refinement proof "
                    f"(lean_proof_level={lean_proof_level!r})",
                )
            if not behavioural:
                ctx.error(
                    "false-proven",
                    f"{name}: line {line} ({capability[:50]}) is labelled 'Proven drop-in' "
                    "without passing behavioural evidence",
                )
            if not any(c == "lean" for c in resolved) and not implementation_refinement:
                ctx.error(
                    "false-proven",
                    f"{name}: line {line} ({capability[:50]}) is labelled 'Proven drop-in' "
                    "without citing a Lean theorem",
                )
        elif status == "Tested (proof pending)":
            if not resolved:
                ctx.error(
                    "evidence",
                    f"{name}: line {line} ({capability[:50]}) is 'Tested (proof pending)' "
                    "but cites no checkable evidence",
                )
        elif status == "Gap":
            if not re.search(
                r"(https?://|#\d+|ADR\s+\d{4}|docs/|contract|BRO-\d+)", capabilities_text
            ):
                ctx.error(
                    "links",
                    f"{name}: line {line} ({capability[:50]}) is a Gap without a "
                    "tracking issue, ADR, or contract link",
                )
        elif status == "Out of scope":
            if not re.search(
                r"(https?://|ADR\s+\d{4}|docs/|contract|outside|excluded|another component|"
                r"not a drop-in|by design|owned|separate|bench)",
                capabilities_text,
                re.IGNORECASE,
            ):
                ctx.error(
                    "links",
                    f"{name}: line {line} ({capability[:50]}) is Out of scope without "
                    "an ADR or contract citation",
                )
        elif status == "Partial":
            if not evidence.strip():
                ctx.error(
                    "evidence",
                    f"{name}: line {line} ({capability[:50]}) is Partial but carries no note",
                )
            elif not re.search(
                r"(https?://|#\d+|ADR\s+\d{4}|docs/|contract|BRO-\d+)", capabilities_text
            ):
                ctx.error(
                    "links",
                    f"{name}: line {line} ({capability[:50]}) is Partial without a "
                    "tracking issue, ADR, or contract link",
                )

    validate_refinement_manifest_entries(ctx, comp, comp_dir, name)
    clause_table = validate_clause_table(
        ctx, comp, comp_dir, name, implementation_refinement, lean_proof_level
    )

    # --- Behaviour fingerprint -----------------------------------------
    behavior_fingerprint = fingerprint(comp_dir, comp.get("behavior_paths", []))

    # --- Report claim cross-checks -------------------------------------
    validate_readme_claims(ctx, name, text)

    lean_cfg = ctx.manifest.get("lean", {}).get("components", {}).get(comp["name"])
    lean_scope = None
    if lean_cfg:
        lean_scope = lean_cfg.get("stack_scope") or lean_cfg.get("scope")
    lean_info = ctx.lean_scopes.get(lean_scope) if lean_scope else None
    return {
        "name": name,
        "repo": comp["repo"],
        "readme_ref": comp.get("readme_ref", "main"),
        "readme_sha256": sha256_text(text),
        "pinned_code_commit": comp.get("code_pin", {}).get("value"),
        "banner": derived,
        "banner_claimed": banner_level,
        "banner_date": banner_date,
        "evidence_date": evidence_date,
        "oracle": comp["oracle"],
        "oracle_version": canonical.get("version"),
        "oracle_commit": canonical.get("commit"),
        "lean_proof_level": lean_proof_level,
        "implementation_refinement": implementation_refinement,
        "lean_scope": lean_scope,
        "lean_theorem_count": lean_info["theorem_count"] if lean_info else 0,
        "matrix_link": comp.get("matrix_link"),
        "row_counts": counts,
        "row_count": len(rows),
        "resolved_evidence_references": total_resolved,
        "evidence_reports": report_ids,
        "behavior_fingerprint": behavior_fingerprint,
        "clause_table": clause_table,
        "north_star": comp.get("north_star", "pending BRO-15 baseline"),
    }


def validate_readme_claims(ctx: Context, name: str, text: str) -> None:
    conformance = [r for r in ctx.reports.values() if r["kind"] == "conformance" and r["summary"]]
    parity_reports = list(ctx.parity.values())
    for match in re.finditer(
        r"(\d+)\s+passed,\s+(\d+)\s+failed,\s+(\d+)\s+errored,\s+(\d+)\s+skipped", text
    ):
        claim = tuple(int(g) for g in match.groups())
        if not any(
            (
                r["summary"].get("passed"),
                r["summary"].get("failed"),
                r["summary"].get("errored"),
                r["summary"].get("skipped"),
            )
            == claim
            for r in conformance
        ):
            ctx.error(
                "claim",
                f"{name}: README claims {claim[0]} passed/{claim[1]} failed/"
                f"{claim[2]} errored/{claim[3]} skipped, which matches no conformance report",
            )
    for match in re.finditer(
        r"(\d+)\s+passed,\s+(\d+)\s+failed,\s+(\d+)\s+skipped", text
    ):
        claim = tuple(int(g) for g in match.groups())
        if not any(
            (
                r["summary"].get("passed"),
                r["summary"].get("failed"),
                r["summary"].get("skipped"),
            )
            == claim
            for r in conformance
        ):
            ctx.error(
                "claim",
                f"{name}: README claims {claim[0]} passed/{claim[1]} failed/"
                f"{claim[2]} skipped, which matches no conformance report",
            )
    for match in re.finditer(r"(\d+)/(\d+)\s+in-contract scenarios pass", text):
        passed, total = int(match.group(1)), int(match.group(2))
        if not any(
            p["summary"].get("in_contract_passed") == passed
            and p["summary"].get("in_contract_scenarios") == total
            for p in parity_reports
        ):
            ctx.error(
                "claim",
                f"{name}: README claims {passed}/{total} in-contract parity scenarios "
                "pass, which does not match the recorded parity report",
            )
    for match in re.finditer(r"(\d+)\s+documented deliberate differences", text):
        claim = int(match.group(1))
        if not any(p["summary"].get("documented_differences") == claim for p in parity_reports):
            ctx.error(
                "claim",
                f"{name}: README claims {claim} documented deliberate differences, "
                "which does not match the recorded parity report",
            )
    for match in re.finditer(r"(\d+)\s+unexpected differences", text):
        claim = int(match.group(1))
        if not any(p["summary"].get("unexpected_differences") == claim for p in parity_reports):
            ctx.error(
                "claim",
                f"{name}: README claims {claim} unexpected differences, which does "
                "not match the recorded parity report",
            )
    for match in re.finditer(r"(\d+)/(\d+)\s+applicable signals", text):
        passed, applicable = int(match.group(1)), int(match.group(2))
        if not any(
            r["summary"].get("passed") == passed
            and r["summary"].get("total", 0) - r["summary"].get("skipped", 0) == applicable
            for r in conformance
        ):
            ctx.error(
                "claim",
                f"{name}: README claims {passed}/{applicable} applicable signals pass, "
                "which does not match any recorded conformance report",
            )


# ---------------------------------------------------------------------------
# Stack README / evidence summary
# ---------------------------------------------------------------------------


def validate_stack_readme_oracles(ctx: Context) -> None:
    path = ctx.stack / "README.md"
    if not path.is_file():
        ctx.error("stack-readme", "stack README.md is missing")
        return
    text = path.read_text(encoding="utf-8")
    for key in ("carbon-relay-ng", "go-carbon", "Graphite-web", "graphite-api", "Whisper"):
        canonical = ctx.manifest["oracles"].get(key)
        if not canonical:
            continue
        if canonical["version"] not in text:
            ctx.error(
                "oracle-pin",
                f"stack README does not state pinned oracle {key} version {canonical['version']}",
            )
        if short_commit(canonical["commit"]) not in text:
            ctx.error(
                "oracle-pin",
                f"stack README does not state pinned oracle {key} commit "
                f"{short_commit(canonical['commit'])}",
            )


def latest_report_cell(ctx: Context, comp: Dict[str, Any], summary: Dict[str, Any]) -> str:
    parts: List[str] = []
    name = comp["name"]
    report_ids: List[str] = []
    for report_id in comp.get("signal_reports", []):
        if report_id not in report_ids:
            report_ids.append(report_id)
    preferred = ["stack", "api-single"]
    ordered = [rid for rid in preferred if rid in report_ids]
    if not ordered:
        ordered = report_ids[:1]
    for report_id in ordered:
        report = ctx.reports.get(report_id)
        if not report or not report.get("summary"):
            continue
        s = report["summary"]
        passed = s.get("passed")
        total = s.get("total")
        cell = f"{passed}/{total} passed (`{report['path']}`)"
        if report_id == "api-single" and s.get("skipped"):
            cell += f"; {passed}/{total - s['skipped']} applicable"
        parts.append(cell)
    if name == "go-carbon-rs":
        parity = ctx.parity.get("go-carbon-rs")
        if parity:
            s = parity["summary"]
            parts.append(
                f"parity {s.get('in_contract_passed')}/{s.get('in_contract_scenarios')} "
                "in-contract pass (component `reports/parity-report.json`)"
            )
    if name == "carbon-relay-rs":
        tests = ctx.tests.get(name, {})
        modules = tests.get("modules", [])
        parts.append(f"parity tests: {len(modules)} modules (no stored report)")
    return "; ".join(parts) if parts else "no report"


def refined_clauses(ctx: Context, comp: Dict[str, Any]) -> List[str]:
    manifest_rel = comp.get("refinement_manifest", DEFAULT_REFINEMENT_MANIFEST)
    manifest_path = ctx.stack / manifest_rel
    if not manifest_path.is_file():
        return []
    try:
        manifest = load_json(manifest_path)
    except Exception:
        return []
    clauses = (
        manifest.get("components", {}).get(comp["name"], {}).get("clauses", {})
    )
    if not isinstance(clauses, dict):
        return []
    return sorted(clauses)


def render_evidence_block(
    ctx: Context,
    component_data: Dict[str, Dict[str, Any]],
    verified_at: str,
    passed: bool = True,
) -> str:
    lines = [
        ctx.manifest["readme_markers"]["start"],
        f"**Proof-freshness check: {'PASS' if passed else 'FAIL'}** — verified {verified_at}. "
        "Local command: `python3 scripts/proof_freshness.py` (`make proof-check`); "
        "refresh with `make proof-refresh`.",
        "",
        "| Component | Status banner | Matrix link | Latest conformance/parity report | Lean proof status | North-star score |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for comp in ctx.manifest.get("components", []):
        data = component_data.get(comp["name"], {})
        banner = data.get("banner", "unknown")
        link = comp.get("matrix_link", "")
        matrix_link = f"[README]({link})" if link else "README"
        report_cell = latest_report_cell(ctx, comp, data)
        lean_level = comp.get("lean_proof_level", "none")
        lean_cfg = ctx.manifest.get("lean", {}).get("components", {}).get(comp["name"])
        lean_scope = None
        if lean_cfg:
            lean_scope = lean_cfg.get("stack_scope") or lean_cfg.get("scope")
        elif lean_level != "none":
            stack_cfg = ctx.manifest.get("lean", {}).get("stack")
            if stack_cfg:
                lean_scope = stack_cfg.get("scope")
        scan = ctx.lean_scopes.get(lean_scope) if lean_scope else None
        scan_prefix = ""
        stack_scope = ctx.manifest.get("lean", {}).get("stack", {}).get("scope")
        if lean_scope and stack_scope and lean_scope == stack_scope:
            scan_prefix = "stack Lean: "
        scan_counts: List[str] = []
        if scan:
            if scan.get("theorem_count"):
                scan_counts.append(f"{scan['theorem_count']} theorems/lemmas")
            scan_counts.append(f"{scan.get('sorry_count', 0)} `sorry`")
            if scan.get("native_decide_count"):
                scan_counts.append(f"{scan['native_decide_count']} `native_decide`")
        if lean_level == "none":
            lean_cell = "none"
        elif comp.get("implementation_refinement"):
            clauses = refined_clauses(ctx, comp)
            detail = (
                f" ({scan_prefix}{', '.join(scan_counts)})" if scan_counts else ""
            )
            if clauses:
                clause_list = ", ".join(f"`{clause}`" for clause in clauses)
                lean_cell = (
                    f"implementation refinement proved for {clause_list} only; "
                    f"other clauses model-level specification checks{detail}"
                )
            else:
                lean_cell = f"implementation refinement proved{detail}"
        else:
            detail = (
                f" — {scan_prefix}{', '.join(scan_counts)}" if scan_counts else ""
            )
            lean_cell = (
                f"model-level specification checks only{detail}; "
                "implementation refinement not proved"
            )
        north_star = comp.get("north_star", "pending BRO-15 baseline")
        lines.append(
            f"| {comp['name']} | {banner} | {matrix_link} | {report_cell} | "
            f"{lean_cell} | {north_star} |"
        )
    oracle_parts = []
    for key in ("carbon-relay-ng", "go-carbon", "Graphite-web", "graphite-api", "Whisper"):
        oracle = ctx.manifest["oracles"].get(key)
        if oracle:
            oracle_parts.append(
                f"`{key}` {oracle['version']} (`{short_commit(oracle['commit'])}`)"
            )
    lines.append("")
    lines.append("Pinned oracles: " + ", ".join(oracle_parts) + ".")
    lines.append(ctx.manifest["readme_markers"]["end"])
    return "\n".join(lines)


def build_summary(
    ctx: Context,
    component_data: Dict[str, Dict[str, Any]],
    pins: Dict[str, Dict[str, str]],
    verified_at: str,
    generated_at: str,
) -> Dict[str, Any]:
    behavior_fp = fingerprint(
        ctx.stack,
        ctx.manifest.get("behavior_paths", []),
    )
    reports = []
    for report_id in sorted(ctx.reports):
        report = ctx.reports[report_id]
        reports.append(
            {
                "id": report_id,
                "path": report["path"],
                "kind": report["kind"],
                "sha256": report["sha256"],
                "generated_at": report["generated_at"],
                "summary": report["summary"],
                "signals": report["signals"],
                "components": report["components"],
                "target_oracles": report["target_oracles"],
            }
        )
    parity = []
    for component in sorted(ctx.parity):
        info = ctx.parity[component]
        parity.append(
            {
                "component": component,
                "path": info["path"],
                "sha256": info["sha256"],
                "oracle": info["oracle"],
                "oracle_commit": info["oracle_commit"],
                "summary": info["summary"],
                "scenarios": info["scenarios"],
            }
        )
    lean_manifests = []
    for scope in sorted(ctx.lean_scopes):
        scan = ctx.lean_scopes[scope]
        lean_manifests.append(
            {
                "scope": scope,
                "dir": scan["dir"],
                "files": scan["files"],
                "theorems": scan["theorems"],
                "theorem_count": scan["theorem_count"],
                "declaration_count": scan["declaration_count"],
                "sorry_count": scan["sorry_count"],
                "native_decide_count": scan["native_decide_count"],
            }
        )
    lean_cfg = ctx.manifest.get("lean", {})
    any_impl = bool(lean_cfg.get("stack", {}).get("implementation_refinement")) or any(
        bool(cfg.get("implementation_refinement"))
        for cfg in lean_cfg.get("components", {}).values()
    )
    components = {}
    for comp in ctx.manifest.get("components", []):
        data = component_data.get(comp["name"])
        if not data:
            continue
        entry = dict(data)
        entry.pop("readme_sha256", None)
        components[comp["name"]] = {
            "name": data["name"],
            "repo": data["repo"],
            "readme_ref": data["readme_ref"],
            "readme_sha256": data["readme_sha256"],
            "pinned_code_commit": data["pinned_code_commit"],
            "banner": data["banner"],
            "banner_date": data["banner_date"],
            "evidence_date": data["evidence_date"],
            "oracle": data["oracle"],
            "lean_proof_level": data["lean_proof_level"],
            "implementation_refinement": data["implementation_refinement"],
            "lean_scope": data["lean_scope"],
            "lean_theorem_count": data["lean_theorem_count"],
            "row_counts": data["row_counts"],
            "row_count": data["row_count"],
            "behavior_fingerprint": data["behavior_fingerprint"],
            "clause_table": data.get("clause_table"),
            "evidence_reports": data["evidence_reports"],
        }
    reports_fp = sha256_text(
        "\n".join(
            f"{r['id']}:{r['sha256']}"
            for r in reports
        )
        + "\n"
        + "\n".join(f"{p['component']}:{p['sha256']}" for p in parity)
    )
    lean_fp = sha256_text(
        "\n".join(
            f"{m['scope']}:{k}:{v}"
            for m in lean_manifests
            for k, v in sorted(m["files"].items())
        )
    )
    summary = {
        "schema_version": 1,
        "generated_by": "scripts/proof_freshness.py",
        "generated_at": generated_at,
        "verified_at": verified_at,
        "oracles": ctx.manifest["oracles"],
        "pins": pins,
        "reports": reports,
        "parity": parity,
        "lean": {
            "proof_level": "implementation" if any_impl else "model",
            "implementation_refinement": any_impl,
            "manifests": lean_manifests,
        },
        "components": components,
        "fingerprints": {
            "behavior": behavior_fp,
            "reports": reports_fp,
            "lean": lean_fp,
        },
    }
    return summary


def compare_summaries(committed: Dict[str, Any], computed: Dict[str, Any]) -> List[str]:
    diffs: List[str] = []
    for key in sorted(set(committed) | set(computed)):
        if key in ("generated_at",):
            continue
        if committed.get(key) != computed.get(key):
            diffs.append(key)
    return diffs


def update_readme_block(stack_dir: Path, markers: Dict[str, str], block: str) -> None:
    path = stack_dir / "README.md"
    text = path.read_text(encoding="utf-8")
    start = markers["start"]
    end = markers["end"]
    if start not in text or end not in text:
        raise SystemExit(
            f"stack README.md must contain the markers {start!r} and {end!r}"
        )
    before, rest = text.split(start, 1)
    _old, after = rest.split(end, 1)
    new_text = before + block + after
    path.write_text(new_text, encoding="utf-8")


def read_evidence_block(stack_dir: Path, markers: Dict[str, str]) -> Optional[str]:
    path = stack_dir / "README.md"
    if not path.is_file():
        return None
    text = path.read_text(encoding="utf-8")
    start = markers["start"]
    end = markers["end"]
    if start not in text or end not in text:
        return None
    return text.split(start, 1)[1].split(end, 1)[0]


def refresh_evidence_block(stack_dir: Path, markers: Dict[str, str], block: str) -> None:
    path = stack_dir / "README.md"
    text = path.read_text(encoding="utf-8")
    start = markers["start"]
    end = markers["end"]
    if start not in text or end not in text:
        raise SystemExit(
            f"stack README.md must contain the markers {start!r} and {end!r}"
        )
    before = text.split(start, 1)[0]
    after = text.split(end, 1)[1]
    path.write_text(before + block + after, encoding="utf-8")


# ---------------------------------------------------------------------------
# Main flows
# ---------------------------------------------------------------------------


def prepare_context(
    stack_dir: Path,
    today: _dt.date,
    component_dirs: Dict[str, Path],
    selectors: Optional[Sequence[str]] = None,
    offline: bool = False,
) -> Tuple[Context, Dict[str, Dict[str, str]], Dict[str, Path]]:
    manifest = load_manifest(stack_dir, [])
    ctx = Context(stack_dir, manifest, today)
    validate_contract_pins(ctx)
    validate_oracle_manifest(ctx)
    validate_target_pins(ctx)
    pins = validate_dockerfile_pins(ctx)
    load_reports(ctx)
    dirs = resolve_component_dirs(ctx, component_dirs, selectors, offline)
    validate_report_provenance(ctx, dirs)
    load_parity(ctx, dirs)
    load_lean(ctx, dirs)
    # Signal status across reports.
    ctx.signal_ids = set()
    signals_root = ctx.stack / "signals"
    if signals_root.is_dir():
        for child in sorted(signals_root.iterdir()):
            if child.is_dir():
                ctx.signal_ids.add(child.name)
    ctx.signal_status: Dict[str, str] = {}
    for report in ctx.reports.values():
        if report["kind"] != "conformance":
            continue
        for sid, status in report["signals"].items():
            ctx.signal_ids.add(sid)
            if status in ("failed", "errored"):
                ctx.signal_status[sid] = status
            elif status == "passed":
                ctx.signal_status[sid] = "passed"
            else:
                ctx.signal_status.setdefault(sid, status)
    # Component test symbols for parity-test READMEs.
    for comp in manifest.get("components", []):
        comp_dir = dirs.get(comp["name"])
        if comp_dir is None:
            continue
        if comp.get("evidence_kind") == "parity_tests":
            ctx.tests[comp["name"]] = scan_test_symbols(
                comp_dir, comp.get("test_roots", ["crates/"])
            )
        else:
            ctx.tests[comp["name"]] = scan_test_symbols(comp_dir, ["crates/", "tests/"])
    return ctx, pins, dirs


def check_diff_rule(
    ctx: Context,
    repo: Path,
    base_ref: str,
    behavior_paths: Sequence[str],
    evidence_paths: Sequence[str],
    label: str,
) -> None:
    changed = git_changed_files(repo, base_ref)
    if changed is None:
        ctx.error(
            "behavior-drift",
            f"{label}: cannot compute git diff against {base_ref!r}; fetch full history "
            "or pass a valid --base-ref",
        )
        return
    behavior = [path for path in changed if path_matches(path, behavior_paths)]
    if not behavior:
        return
    touched_evidence = [path for path in changed if path in evidence_paths]
    if not touched_evidence:
        ctx.error(
            "behavior-drift",
            f"{label}: behaviour-affecting files changed ({', '.join(behavior[:6])}) "
            f"without updating the proof matrix or evidence "
            f"(expected one of: {', '.join(evidence_paths)})",
        )


def run_check(
    stack_dir: Path,
    component_dirs: Dict[str, Path],
    today: _dt.date,
    selectors: Optional[Sequence[str]],
    offline: bool,
    base_ref: Optional[str],
) -> int:
    ctx, pins, dirs = prepare_context(stack_dir, today, component_dirs, selectors, offline)
    summary_path = stack_dir / ctx.manifest["evidence_summary"]
    committed: Optional[Dict[str, Any]] = None
    if summary_path.is_file():
        try:
            committed = load_json(summary_path)
        except Exception as exc:
            ctx.error("evidence-summary", f"cannot parse {ctx.manifest['evidence_summary']}: {exc}")

    # Validate stack README pins unless in component mode.
    if selectors is None:
        validate_stack_readme_oracles(ctx)
        stack_readme = stack_dir / "README.md"
        if stack_readme.is_file():
            validate_readme_claims(ctx, "graphite-rs-stack", stack_readme.read_text(encoding="utf-8"))

    component_data: Dict[str, Dict[str, Any]] = {}
    for comp in ctx.manifest.get("components", []):
        if selectors is not None and comp["id"] not in selectors:
            continue
        comp_dir = dirs.get(comp["name"])
        if comp_dir is None:
            continue
        data = validate_component(ctx, comp, comp_dir)
        if data:
            component_data[comp["name"]] = data

    if selectors is None:
        if base_ref:
            evidence_paths = ["README.md", ctx.manifest["evidence_summary"]] + [
                r["path"] for r in ctx.manifest.get("reports", [])
            ]
            check_diff_rule(
                ctx,
                stack_dir,
                base_ref,
                ctx.manifest.get("behavior_paths", []),
                evidence_paths,
                "graphite-rs-stack",
            )
        if committed is None:
            ctx.error(
                "evidence-summary",
                f"missing {ctx.manifest['evidence_summary']}; run "
                "`python3 scripts/proof_freshness.py --refresh`",
            )
        else:
            verified_at = committed.get("verified_at", "")
            verified_date = parse_iso_date(verified_at)
            if verified_date is None:
                ctx.error("evidence-summary", "evidence summary has no verified_at date")
            else:
                max_age = int(ctx.manifest.get("max_age_days", 14))
                age = (ctx.today - verified_date).days
                if age > max_age:
                    ctx.error(
                        "stale-evidence",
                        f"evidence summary verified_at {verified_at} is {age} days old "
                        f"(limit {max_age}); run `python3 scripts/proof_freshness.py --refresh`",
                    )
                if age < 0:
                    ctx.error(
                        "evidence-summary",
                        f"evidence summary verified_at {verified_at} is in the future",
                    )
            computed = build_summary(
                ctx,
                component_data,
                pins,
                verified_at or ctx.today.isoformat(),
                committed.get("generated_at", ""),
            )
            diffs = compare_summaries(committed, computed)
            if diffs:
                ctx.error(
                    "evidence-drift",
                    "evidence summary is stale or disagrees with current evidence "
                    f"(sections: {', '.join(diffs)}); run "
                    "`python3 scripts/proof_freshness.py --refresh`",
                )
            expected_block = render_evidence_block(
                ctx,
                component_data,
                verified_at or ctx.today.isoformat(),
                passed=True,
            )
            markers = ctx.manifest["readme_markers"]
            expected_inner = expected_block.split(markers["start"], 1)[1].split(
                markers["end"], 1
            )[0]
            block = read_evidence_block(stack_dir, markers)
            if block is None:
                ctx.error(
                    "readme-drift",
                    "stack README is missing the proof-freshness markers; add the "
                    "Proof Wall index section",
                )
            elif block.strip() != expected_inner.strip():
                ctx.error(
                    "readme-drift",
                    "stack README proof index disagrees with the evidence summary; run "
                    "`python3 scripts/proof_freshness.py --refresh`",
                )
    else:
        # Component mode validates only the selected component's diff rule.
        for selector in selectors:
            comp = component_config(ctx.manifest, selector)
            comp_dir = dirs.get(comp["name"])
            if comp_dir is None:
                continue
            if base_ref:
                evidence_paths = ["README.md"]
                if comp.get("clause_table"):
                    evidence_paths.append(
                        comp["clause_table"].get("path", "docs/proof-status.md")
                    )
                check_diff_rule(
                    ctx,
                    comp_dir,
                    base_ref,
                    comp.get("behavior_paths", []),
                    evidence_paths,
                    comp["name"],
                )

    return report_result(ctx, component_data, "check")


def run_refresh(
    stack_dir: Path,
    component_dirs: Dict[str, Path],
    today: _dt.date,
    offline: bool,
    allow_evidence_unchanged: bool,
) -> int:
    ctx, pins, dirs = prepare_context(stack_dir, today, component_dirs, None, offline)
    validate_stack_readme_oracles(ctx)
    component_data: Dict[str, Dict[str, Any]] = {}
    for comp in ctx.manifest.get("components", []):
        comp_dir = dirs.get(comp["name"])
        if comp_dir is None:
            continue
        data = validate_component(ctx, comp, comp_dir)
        if data:
            component_data[comp["name"]] = data
    if ctx.errors:
        return report_result(ctx, component_data, "refresh")

    summary_path = stack_dir / ctx.manifest["evidence_summary"]
    old_summary = None
    if summary_path.is_file():
        try:
            old_summary = load_json(summary_path)
        except Exception:
            old_summary = None
    now = _dt.datetime.now(_timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    verified_at = today.isoformat()
    summary = build_summary(ctx, component_data, pins, verified_at, now)
    if old_summary is not None:
        old_fp = old_summary.get("fingerprints", {})
        new_fp = summary["fingerprints"]
        if (
            old_fp.get("behavior") != new_fp.get("behavior")
            and old_fp.get("reports") == new_fp.get("reports")
            and old_fp.get("lean") == new_fp.get("lean")
            and not allow_evidence_unchanged
        ):
            ctx.error(
                "stale-evidence",
                "behaviour inputs changed since the last evidence refresh but no "
                "conformance/parity report or Lean proof changed; regenerate the "
                "reports (or pass --allow-evidence-unchanged for a genuinely "
                "non-behavioural script edit)",
            )
            return report_result(ctx, component_data, "refresh")
    summary_path.parent.mkdir(parents=True, exist_ok=True)
    summary_path.write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    block = render_evidence_block(ctx, component_data, verified_at, passed=True)
    refresh_evidence_block(stack_dir, ctx.manifest["readme_markers"], block)
    print(
        f"proof-freshness: refreshed {ctx.manifest['evidence_summary']} and README index "
        f"({len(component_data)} components, {len(ctx.reports)} reports, "
        f"{sum(m['theorem_count'] for m in summary['lean']['manifests'])} Lean theorems)"
    )
    return 0


def run_lean_only(stack_dir: Path, today: _dt.date, require_lake: bool) -> int:
    manifest = load_manifest(stack_dir, [])
    ctx = Context(stack_dir, manifest, today)
    load_lean(ctx, {})
    if require_lake:
        proof_dir = stack_dir / manifest.get("lean", {}).get("stack", {}).get(
            "dir", "proofs/lean"
        )
        proc = subprocess.run(
            ["lake", "build"],
            cwd=str(proof_dir),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        if proc.returncode != 0:
            ctx.error(
                "lean-build",
                f"lake build failed in {proof_dir}: {(proc.stderr or proc.stdout).strip()[:400]}",
            )
    summary_path = stack_dir / manifest["evidence_summary"]
    if summary_path.is_file():
        try:
            summary = load_json(summary_path)
            manifests = summary.get("lean", {}).get("manifests", [])
            lean_fp = sha256_text(
                "\n".join(
                    f"{m['scope']}:{k}:{v}"
                    for m in manifests
                    for k, v in sorted(m.get("files", {}).items())
                )
            )
            if summary.get("fingerprints", {}).get("lean") != lean_fp:
                ctx.error(
                    "evidence-drift",
                    "evidence summary Lean manifest hash does not match its own manifest",
                )
            recorded = {m.get("scope"): m for m in manifests}
            for scope, scan in ctx.lean_scopes.items():
                rec = recorded.get(scope)
                if rec is None:
                    ctx.error(
                        "evidence-drift",
                        f"evidence summary has no Lean manifest for scope {scope}",
                    )
                    continue
                if (
                    rec.get("files") != scan["files"]
                    or rec.get("theorems") != scan["theorems"]
                    or rec.get("sorry_count") != scan["sorry_count"]
                ):
                    ctx.error(
                        "evidence-drift",
                        f"Lean proof manifest for {scope} is stale; run "
                        "`python3 scripts/proof_freshness.py --refresh`",
                    )
        except Exception as exc:
            ctx.error("evidence-summary", f"cannot parse evidence summary: {exc}")
    else:
        ctx.error("evidence-summary", "missing evidence summary")
    return report_result(ctx, {}, "lean-check")


def report_result(ctx: Context, component_data: Dict[str, Dict[str, Any]], mode: str) -> int:
    if ctx.errors:
        print(f"proof-freshness: FAIL ({len(ctx.errors)} issue(s))")
        for item in ctx.errors:
            print(f"  [{item['check']}] {item['message']}")
        return 1
    if mode == "lean-check":
        total = sum(scan["theorem_count"] for scan in ctx.lean_scopes.values())
        print(
            f"proof-freshness: PASS (lean manifest: {len(ctx.lean_scopes)} scope(s), "
            f"{total} theorems, 0 sorry)"
        )
        return 0
    components = ", ".join(
        f"{name}: {data.get('banner')} "
        f"({data.get('row_count', 0)} rows)"
        for name, data in sorted(component_data.items())
    )
    print(
        f"proof-freshness: PASS ({mode}; {components}; "
        f"{len(ctx.reports)} reports; {len(ctx.parity)} parity report(s); "
        f"{len(ctx.lean_scopes)} Lean manifest(s))"
    )
    return 0


def parse_component_dirs(values: Sequence[str]) -> Dict[str, Path]:
    result: Dict[str, Path] = {}
    for value in values:
        if "=" not in value:
            raise SystemExit(f"--component-dir expects NAME=PATH, got {value!r}")
        name, raw_path = value.split("=", 1)
        result[name] = Path(raw_path).resolve()
    return result


def main(argv: Optional[Sequence[str]] = None) -> int:
    default_stack = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description="Proof-freshness gate (BRO-11)")
    parser.add_argument("--stack-dir", type=Path, default=default_stack)
    parser.add_argument(
        "--component-dir",
        action="append",
        default=[],
        metavar="NAME=PATH",
        help="local checkout for a component (relay, cache, api, or repo name)",
    )
    parser.add_argument(
        "--component",
        action="append",
        default=[],
        help="check one component only (relay, cache, api, or repo name)",
    )
    parser.add_argument("--offline", action="store_true", help="never clone components")
    parser.add_argument("--refresh", action="store_true", help="regenerate evidence summary + README block")
    parser.add_argument("--lean-only", action="store_true", help="check only the Lean proof manifest")
    parser.add_argument("--require-lean-build", action="store_true", help="run `lake build` in proofs/lean")
    parser.add_argument("--allow-evidence-unchanged", action="store_true")
    parser.add_argument("--base-ref", help="git base ref for PR behaviour-drift check")
    parser.add_argument("--today", help="override today's date (YYYY-MM-DD) for tests")
    args = parser.parse_args(argv)

    stack_dir = args.stack_dir.resolve()
    today = (
        _dt.date.fromisoformat(args.today)
        if args.today
        else _dt.datetime.now(_timezone.utc).date()
    )
    overrides = parse_component_dirs(args.component_dir)
    selectors: Optional[List[str]] = None
    if args.component:
        selectors = []
        manifest = load_json(stack_dir / "docs" / "proof-wall.json")
        for raw in args.component:
            selectors.append(component_config(manifest, raw)["id"])

    if args.lean_only:
        return run_lean_only(stack_dir, today, args.require_lean_build)
    if args.refresh:
        if selectors is not None:
            raise SystemExit("--refresh runs against the whole stack; omit --component")
        return run_refresh(
            stack_dir,
            overrides,
            today,
            args.offline,
            args.allow_evidence_unchanged,
        )
    return run_check(
        stack_dir,
        overrides,
        today,
        selectors,
        args.offline,
        args.base_ref,
    )


if __name__ == "__main__":
    sys.exit(main())
