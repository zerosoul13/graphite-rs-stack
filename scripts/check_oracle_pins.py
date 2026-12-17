#!/usr/bin/env python3
"""Verify pinned-oracle consistency and optional upstream release drift.

The manifest at ``oracles/pins.json`` is the source of truth. This script checks
that the contract pin tables, oracle matrix, target configs, reference
Dockerfiles, and component oracle build scripts agree with it, and optionally
queries upstream tags to report newer stable releases. Upstream drift is
reported for explicit review; this script never edits pins.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_MANIFEST = Path("oracles/pins.json")
MATRIX_PATH = Path("docs/oracle-matrix.md")
CONTRACT_PATH = Path("docs/contract/drop-in.md")
TARGET_PINS = {
    "targets/reference-graphite.json": ["go-carbon", "graphite-web", "whisper"],
    "targets/legacy-graphite-api.json": ["go-carbon", "graphite-api", "whisper"],
    "targets/legacy-graphite-api.example.json": ["go-carbon", "graphite-api", "whisper"],
}
COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
STABLE_TAG_RE = re.compile(r"^v?(\d+(?:\.\d+)*)$")


class CheckResult:
    def __init__(self) -> None:
        self.checks: List[Dict[str, Any]] = []
        self.errors: List[str] = []

    def add(self, name: str, ok: bool, detail: str) -> bool:
        self.checks.append({"name": name, "ok": ok, "detail": detail})
        if not ok:
            self.errors.append(f"{name}: {detail}")
        return ok

    def fail(self, name: str, detail: str) -> None:
        self.add(name, False, detail)


def normalize_version(version: str) -> str:
    return version[1:] if version.startswith("v") else version


def parse_version(value: str) -> Optional[Tuple[int, ...]]:
    match = STABLE_TAG_RE.fullmatch(value.strip())
    if not match:
        return None
    return tuple(int(part) for part in match.group(1).split("."))


def _read_json(path: Path) -> Any:
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def _section(text: str, start_marker: str, end_marker: str) -> Optional[str]:
    start = text.find(start_marker)
    if start < 0:
        return None
    end = text.find(end_marker, start + len(start_marker))
    if end < 0:
        return None
    return text[start:end]


def load_manifest(root: Path, manifest_path: Optional[Path] = None) -> Tuple[Dict[str, Any], Path]:
    path = manifest_path or (root / DEFAULT_MANIFEST)
    if not path.is_absolute():
        path = root / path
    return _read_json(path), path


def check_manifest_shape(manifest: Dict[str, Any], root: Path, result: CheckResult) -> None:
    name = "manifest"
    problems: List[str] = []
    if manifest.get("schema") != 1:
        problems.append("schema must be 1")
    pins = manifest.get("pins")
    if not isinstance(pins, dict) or not pins:
        problems.append("pins must be a non-empty object")
        pins = {}
    for pin_name, pin in pins.items():
        prefix = f"pins.{pin_name}"
        if not isinstance(pin, dict):
            problems.append(f"{prefix} must be an object")
            continue
        for field in ("upstream", "version", "commit"):
            if not isinstance(pin.get(field), str) or not pin.get(field):
                problems.append(f"{prefix}.{field} must be a non-empty string")
        commit = pin.get("commit")
        if isinstance(commit, str) and not COMMIT_RE.fullmatch(commit):
            problems.append(f"{prefix}.commit must be a 40-character lowercase hex SHA")
        version = pin.get("version")
        if isinstance(version, str) and parse_version(version) is None:
            problems.append(f"{prefix}.version must be a stable version tag")
        upstream = pin.get("upstream")
        if isinstance(upstream, str) and not re.fullmatch(r"[^/\s]+/[^/\s]+", upstream):
            problems.append(f"{prefix}.upstream must be '<owner>/<repo>'")
        artifact_hashes = pin.get("artifact_sha256") or {}
        if not isinstance(artifact_hashes, dict):
            problems.append(f"{prefix}.artifact_sha256 must be an object")
        else:
            for artifact, digest in artifact_hashes.items():
                if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
                    problems.append(f"{prefix}.artifact_sha256.{artifact} must be a SHA-256")
    profiles = manifest.get("profiles")
    if not isinstance(profiles, dict) or not profiles:
        problems.append("profiles must be a non-empty object")
    else:
        for profile, members in profiles.items():
            if not isinstance(members, list) or not members:
                problems.append(f"profiles.{profile} must be a non-empty list")
                continue
            for member in members:
                if member not in pins:
                    problems.append(f"profiles.{profile} references unknown pin {member!r}")
    adr = manifest.get("adr")
    if not isinstance(adr, str) or not (root / adr).is_file():
        problems.append("adr must point to an existing ADR file under docs/adr/")
    scripts = manifest.get("component_pin_scripts") or {}
    if not isinstance(scripts, dict):
        problems.append("component_pin_scripts must be an object")
    else:
        for component, entry in scripts.items():
            if not isinstance(entry, dict):
                problems.append(f"component_pin_scripts.{component} must be an object")
                continue
            if entry.get("pin") not in pins:
                problems.append(
                    f"component_pin_scripts.{component}.pin references unknown pin"
                )
            if not isinstance(entry.get("path"), str) or not entry.get("path"):
                problems.append(f"component_pin_scripts.{component}.path must be set")
    if problems:
        result.fail(name, "; ".join(problems))
    else:
        result.add(name, True, f"{len(pins)} pins, {len(profiles)} profiles, ADR present")


def _check_text_contains(
    result: CheckResult,
    name: str,
    text: str,
    required: List[Tuple[str, str]],
) -> bool:
    missing = [label for label, needle in required if needle not in text]
    if missing:
        result.fail(name, "missing pinned values: " + ", ".join(missing))
        return False
    result.add(name, True, "matches manifest")
    return True


def check_contract(manifest: Dict[str, Any], root: Path, result: CheckResult) -> None:
    path = root / CONTRACT_PATH
    if not path.is_file():
        result.fail("contract", f"file not found: {CONTRACT_PATH}")
        return
    text = path.read_text(encoding="utf-8")
    pins = manifest["pins"]
    sections = [
        ("2.1", "### 2.1 Primary profile: `graphite-web`", "### 2.2", manifest["profiles"].get("graphite-web", [])),
        ("2.2", "### 2.2 Legacy profile: `graphite-api`", "### 2.3", manifest["profiles"].get("graphite-api", [])),
    ]
    for profile_key, start, end, members in sections:
        section = _section(text, start, end)
        if section is None:
            result.fail("contract", f"could not find contract section {profile_key}")
            continue
        required: List[Tuple[str, str]] = []
        for pin_name in members:
            pin = pins.get(pin_name, {})
            required.append((f"{pin_name} version", str(pin.get("version", ""))))
            required.append((f"{pin_name} commit", str(pin.get("commit", ""))))
            if profile_key == "2.1":
                for artifact, digest in (pin.get("artifact_sha256") or {}).items():
                    required.append((f"{pin_name} digest {artifact}", digest))
        _check_text_contains(
            result, f"contract section {profile_key}", section, required
        )


def check_matrix(manifest: Dict[str, Any], root: Path, result: CheckResult) -> None:
    path = root / MATRIX_PATH
    if not path.is_file():
        result.fail("matrix", f"file not found: {MATRIX_PATH}")
        return
    text = path.read_text(encoding="utf-8")
    required: List[Tuple[str, str]] = []
    for pin_name, pin in manifest["pins"].items():
        required.append((f"{pin_name} name", pin_name))
        required.append((f"{pin_name} upstream", pin["upstream"]))
        required.append((f"{pin_name} version", pin["version"]))
        required.append((f"{pin_name} commit", pin["commit"]))
        for artifact, digest in (pin.get("artifact_sha256") or {}).items():
            required.append((f"{pin_name} digest {artifact}", digest))
    adr = manifest.get("adr")
    if isinstance(adr, str):
        required.append(("ADR link", Path(adr).name))
    _check_text_contains(result, "matrix", text, required)


def check_targets(manifest: Dict[str, Any], root: Path, result: CheckResult) -> None:
    pins = manifest["pins"]
    for relative, pin_names in TARGET_PINS.items():
        path = root / relative
        if not path.is_file():
            result.fail(f"target {relative}", "file not found")
            continue
        try:
            target = _read_json(path)
        except (OSError, ValueError) as exc:
            result.fail(f"target {relative}", f"invalid JSON: {exc}")
            continue
        oracles = target.get("oracles") or {}
        problems: List[str] = []
        for pin_name in pin_names:
            pin = pins.get(pin_name, {})
            value = oracles.get(pin_name)
            if not isinstance(value, str):
                problems.append(f"oracles.{pin_name} missing")
                continue
            version = str(pin.get("version", ""))
            commit = str(pin.get("commit", ""))
            if version not in value and normalize_version(version) not in value:
                problems.append(f"oracles.{pin_name} does not contain version {version}")
            if commit not in value:
                problems.append(f"oracles.{pin_name} does not contain commit {commit}")
        if problems:
            result.fail(f"target {relative}", "; ".join(problems))
        else:
            result.add(f"target {relative}", True, "oracle metadata matches manifest")


def _arg_value(text: str, name: str) -> Optional[str]:
    match = re.search(rf"^ARG\s+{re.escape(name)}=(\S+)\s*$", text, re.MULTILINE)
    return match.group(1) if match else None


def check_dockerfiles(manifest: Dict[str, Any], root: Path, result: CheckResult) -> None:
    pins = manifest["pins"]

    go_carbon_df = root / "docker/reference/go-carbon/Dockerfile"
    if not go_carbon_df.is_file():
        result.fail("dockerfile go-carbon", "file not found")
    else:
        text = go_carbon_df.read_text(encoding="utf-8")
        pin = pins["go-carbon"]
        version = _arg_value(text, "GO_CARBON_VERSION")
        digest = _arg_value(text, "GO_CARBON_DEB_SHA256")
        expected_digest = next(iter((pin.get("artifact_sha256") or {}).values()), None)
        problems = []
        if version is None or version != normalize_version(pin["version"]):
            problems.append(
                f"GO_CARBON_VERSION={version!r} != {normalize_version(pin['version'])!r}"
            )
        if expected_digest and digest != expected_digest:
            problems.append("GO_CARBON_DEB_SHA256 does not match manifest digest")
        if problems:
            result.fail("dockerfile go-carbon", "; ".join(problems))
        else:
            result.add("dockerfile go-carbon", True, "version and digest match")

    graphite_web_df = root / "docker/reference/graphite-web/Dockerfile"
    if not graphite_web_df.is_file():
        result.fail("dockerfile graphite-web", "file not found")
    else:
        text = graphite_web_df.read_text(encoding="utf-8")
        problems = []
        for pin_name, version_arg, digest_arg in (
            ("graphite-web", "GRAPHITE_WEB_VERSION", "GRAPHITE_WEB_SHA256"),
            ("whisper", "WHISPER_VERSION", "WHISPER_SHA256"),
        ):
            pin = pins[pin_name]
            version = _arg_value(text, version_arg)
            digest = _arg_value(text, digest_arg)
            expected_digest = next(iter((pin.get("artifact_sha256") or {}).values()), None)
            if version is None or version != normalize_version(pin["version"]):
                problems.append(
                    f"{version_arg}={version!r} != {normalize_version(pin['version'])!r}"
                )
            if expected_digest and digest != expected_digest:
                problems.append(f"{digest_arg} does not match manifest digest")
        if problems:
            result.fail("dockerfile graphite-web", "; ".join(problems))
        else:
            result.add("dockerfile graphite-web", True, "versions and digests match")

    legacy_df = root / "docker/reference/legacy-graphite-api/Dockerfile"
    if not legacy_df.is_file():
        result.fail("dockerfile legacy-graphite-api", "file not found")
    else:
        text = legacy_df.read_text(encoding="utf-8")
        pin = pins["graphite-api"]
        ref = _arg_value(text, "GRAPHITE_API_REF")
        if ref != pin["commit"]:
            result.fail(
                "dockerfile legacy-graphite-api",
                f"GRAPHITE_API_REF={ref!r} != {pin['commit']!r}",
            )
        else:
            result.add("dockerfile legacy-graphite-api", True, "source commit matches")


def check_component_scripts(
    manifest: Dict[str, Any],
    component_dirs: Dict[str, Path],
    result: CheckResult,
) -> None:
    scripts = manifest.get("component_pin_scripts") or {}
    pins = manifest["pins"]
    for component, directory in sorted(component_dirs.items()):
        name = f"component {component}"
        entry = scripts.get(component)
        if not entry:
            result.fail(name, "no component_pin_scripts entry in manifest")
            continue
        script = directory / entry["path"]
        if not script.is_file():
            result.fail(name, f"oracle build script not found: {entry['path']}")
            continue
        text = script.read_text(encoding="utf-8", errors="replace")
        match = re.search(r"^\s*commit=([0-9a-f]{7,40})\s*$", text, re.MULTILINE)
        if not match:
            result.fail(name, f"could not find commit=... in {entry['path']}")
            continue
        declared = match.group(1)
        expected = str(pins[entry["pin"]]["commit"])
        if len(declared) < 7 or not expected.startswith(declared):
            result.fail(
                name,
                f"{entry['path']} pins commit {declared} but manifest pins {expected}",
            )
        else:
            result.add(name, True, f"{entry['path']} pins {declared} (matches {entry['pin']})")


def default_fetch_tags(repository: str) -> List[str]:
    url = f"https://api.github.com/repos/{repository}/tags?per_page=100"
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "brownfield-oracle-pin-check",
    }
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(request, timeout=20) as response:
        payload = json.loads(response.read().decode("utf-8"))
    if not isinstance(payload, list):
        raise ValueError("unexpected GitHub tags response")
    return [entry["name"] for entry in payload if isinstance(entry, dict) and "name" in entry]


def check_upstream(
    manifest: Dict[str, Any],
    fetch_tags: Callable[[str], List[str]],
) -> List[Dict[str, Any]]:
    results: List[Dict[str, Any]] = []
    for pin_name, pin in manifest["pins"].items():
        pinned = str(pin["version"])
        pinned_tuple = parse_version(pinned) or ()
        entry: Dict[str, Any] = {
            "pin": pin_name,
            "upstream": pin["upstream"],
            "pinned": pinned,
            "latest": None,
            "pinned_tag_present": None,
            "status": "unknown",
            "detail": "",
        }
        try:
            tags = fetch_tags(pin["upstream"])
        except Exception as exc:  # noqa: BLE001 - report network/API failures per pin
            entry["detail"] = f"upstream query failed: {exc}"
            results.append(entry)
            continue
        stable = [tag for tag in tags if parse_version(tag) is not None]
        if not stable:
            entry["detail"] = "no stable version tags found"
            results.append(entry)
            continue
        latest = max(stable, key=lambda tag: parse_version(tag) or ())
        latest_tuple = parse_version(latest) or ()
        entry["latest"] = latest
        entry["pinned_tag_present"] = any(
            tag == pinned or normalize_version(tag) == normalize_version(pinned)
            for tag in tags
        )
        if not entry["pinned_tag_present"]:
            entry["status"] = "missing_tag"
            entry["detail"] = f"pinned tag {pinned} is not present in upstream tags"
        elif latest_tuple > pinned_tuple:
            entry["status"] = "newer"
            entry["detail"] = f"upstream has newer stable tag {latest} (pinned {pinned})"
        elif latest_tuple == pinned_tuple:
            entry["status"] = "pinned"
            entry["detail"] = f"latest stable tag is {latest}"
        else:
            entry["status"] = "pinned_ahead"
            entry["detail"] = f"pinned {pinned} is ahead of latest upstream tag {latest}"
        results.append(entry)
    return results


def parse_component_dirs(values: Optional[List[str]]) -> Dict[str, Path]:
    parsed: Dict[str, Path] = {}
    for value in values or []:
        if "=" not in value:
            raise SystemExit(f"--component-dir expects NAME=PATH, got {value!r}")
        name, path = value.split("=", 1)
        if not name or not path:
            raise SystemExit(f"--component-dir expects NAME=PATH, got {value!r}")
        parsed[name] = Path(path).resolve()
    return parsed


def run_checks(
    root: Path = ROOT,
    manifest_path: Optional[Path] = None,
    component_dirs: Optional[Dict[str, Path]] = None,
    upstream_tags: Optional[Callable[[str], List[str]]] = None,
) -> Dict[str, Any]:
    manifest, resolved_path = load_manifest(root, manifest_path)
    result = CheckResult()
    check_manifest_shape(manifest, root, result)
    if not result.errors:
        check_contract(manifest, root, result)
        check_matrix(manifest, root, result)
        check_targets(manifest, root, result)
        check_dockerfiles(manifest, root, result)
        check_component_scripts(manifest, component_dirs or {}, result)
    upstream: List[Dict[str, Any]] = []
    upstream_drift: List[Dict[str, Any]] = []
    if upstream_tags is not None and not result.errors:
        upstream = check_upstream(manifest, upstream_tags)
        upstream_drift = [
            entry for entry in upstream if entry["status"] in ("newer", "missing_tag")
        ]
    report: Dict[str, Any] = {
        "schema": 1,
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "manifest": str(resolved_path),
        "status": "ok" if not result.errors else "failed",
        "errors": list(result.errors),
        "checks": result.checks,
        "upstream": upstream,
        "upstream_drift": upstream_drift,
    }
    return report


def _write_report(path: Path, report: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    with temporary.open("w", encoding="utf-8") as handle:
        json.dump(report, handle, indent=2, ensure_ascii=False)
        handle.write("\n")
    os.replace(temporary, path)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT, help="repository root")
    parser.add_argument(
        "--manifest",
        type=Path,
        default=None,
        help="path to oracle pin manifest (default: <root>/oracles/pins.json)",
    )
    parser.add_argument(
        "--component-dir",
        action="append",
        metavar="NAME=PATH",
        help="component checkout to validate against its oracle build script (repeatable)",
    )
    parser.add_argument(
        "--check-upstream",
        action="store_true",
        help="query upstream stable tags and record drift (never modifies pins)",
    )
    parser.add_argument("--json-report", type=Path, default=None)
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args(argv)

    component_dirs = parse_component_dirs(args.component_dir)
    report = run_checks(
        root=args.root.resolve(),
        manifest_path=args.manifest,
        component_dirs=component_dirs,
        upstream_tags=default_fetch_tags if args.check_upstream else None,
    )
    for check in report["checks"]:
        if not args.quiet or not check["ok"]:
            marker = "ok" if check["ok"] else "FAIL"
            print(f"[{marker}] {check['name']}: {check['detail']}")
    for entry in report["upstream"]:
        print(
            "[upstream] {pin}: {status} - {detail}".format(
                pin=entry["pin"], status=entry["status"], detail=entry["detail"]
            )
        )
    if report["errors"]:
        print(f"oracle pin check failed with {len(report['errors'])} error(s)", file=sys.stderr)
    elif report["status"] == "ok":
        print(
            "oracle pin check ok"
            + (
                f"; {len(report['upstream_drift'])} upstream drift item(s)"
                if args.check_upstream
                else ""
            )
        )
    if args.json_report is not None:
        _write_report(args.json_report, report)
    return 0 if report["status"] == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())
