#!/usr/bin/env python3
"""Verify component image pins in ``docker/*.Dockerfile`` are fresh.

The policy at ``component-pins.json`` names each component repository, the
Dockerfile/ARG carrying its commit pin, and the reviewed ref the pin must match
(``main`` by default, or a reviewed release tag). The gate fails when:

* a Dockerfile component pin is missing from the policy (uncovered pin),
* the policy pin is missing from its Dockerfile or points at another repo,
* the pinned commit is unknown, not an ancestor of the reviewed ref, or behind
  the reviewed ref with a clear commit count and remediation message.

Only the Python standard library is used. Component repositories are read from
local checkouts passed with ``--repo NAME=PATH`` or fetched into a cache
directory (``--cache-dir``; pass ``--offline`` to forbid network access).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_POLICY = Path("component-pins.json")
COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
ARG_REF_RE = re.compile(r"^\s*ARG\s+([A-Za-z0-9_]+_REF)=(\S+)\s*$", re.MULTILINE)
CLONE_RE = re.compile(
    r"https://github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?(?=[\s\"']|$)",
    re.MULTILINE,
)
REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
GIT_TIMEOUT_SECONDS = 180


class PinCheckError(RuntimeError):
    """Raised for malformed policy or fixture inputs."""


def _run_git(repo: Path, args: Sequence[str]) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=False,
        timeout=GIT_TIMEOUT_SECONDS,
    )


def discover_dockerfile_pins(root: Path) -> Tuple[List[Dict[str, object]], List[str]]:
    """Return component pin entries discovered in top-level docker/*.Dockerfile."""
    entries: List[Dict[str, object]] = []
    errors: List[str] = []
    docker_dir = root / "docker"
    if not docker_dir.is_dir():
        return entries, [f"docker directory not found under {root}"]
    for path in sorted(docker_dir.glob("*.Dockerfile")):
        text = path.read_text(encoding="utf-8")
        refs = ARG_REF_RE.findall(text)
        if not refs:
            continue
        repos = sorted(set(match.group(1) for match in CLONE_RE.finditer(text)))
        relative = path.relative_to(root).as_posix()
        if len(repos) > 1:
            errors.append(
                f"{relative}: multiple component clone repositories found "
                f"({', '.join(repos)}); split or declare the mapping explicitly"
            )
            continue
        repo = repos[0] if repos else None
        if repo is None:
            errors.append(
                f"{relative}: defines {', '.join(arg for arg, _ in refs)} but has no "
                "https://github.com/<owner>/<repo> clone source"
            )
        for arg, pin in refs:
            entries.append(
                {
                    "dockerfile": relative,
                    "arg": arg,
                    "pin": pin.strip('"'),
                    "repo": repo,
                }
            )
    return entries, errors


def load_policy(path: Path) -> Dict[str, object]:
    if not path.is_file():
        raise PinCheckError(f"component pin policy not found: {path}")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise PinCheckError(f"cannot parse component pin policy {path}: {exc}") from exc
    if not isinstance(payload, dict) or payload.get("schema") != 1:
        raise PinCheckError("component pin policy schema must be 1")
    components = payload.get("components")
    if not isinstance(components, dict) or not components:
        raise PinCheckError("component pin policy must define a non-empty components object")
    for name, entry in components.items():
        if not isinstance(entry, dict):
            raise PinCheckError(f"component-pins.json components.{name} must be an object")
        for field in ("repo", "dockerfile", "arg"):
            if not isinstance(entry.get(field), str) or not entry[field]:
                raise PinCheckError(
                    f"component-pins.json components.{name}.{field} must be a non-empty string"
                )
        if not REPO_RE.fullmatch(str(entry["repo"])):
            raise PinCheckError(
                f"component-pins.json components.{name}.repo must be '<owner>/<repo>'"
            )
        reviewed_ref = entry.get("reviewed_ref", "main")
        if not isinstance(reviewed_ref, str) or not reviewed_ref:
            raise PinCheckError(
                f"component-pins.json components.{name}.reviewed_ref must be a non-empty string"
            )
    return payload


def _resolve_ref(repo: Path, ref: str) -> Optional[str]:
    if COMMIT_RE.fullmatch(ref):
        candidates = [ref]
    elif ref.startswith("refs/"):
        candidates = [ref]
    else:
        candidates = [
            f"refs/remotes/origin/{ref}",
            f"refs/heads/{ref}",
            f"refs/tags/{ref}",
            ref,
        ]
    for candidate in candidates:
        proc = _run_git(repo, ["rev-parse", "--verify", "--quiet", f"{candidate}^{{commit}}"])
        if proc.returncode == 0:
            return proc.stdout.strip()
    return None


def ensure_component_repo(
    name: str,
    repo_slug: str,
    repo_paths: Dict[str, Path],
    cache_dir: Path,
    offline: bool,
) -> Path:
    if name in repo_paths:
        repo = repo_paths[name]
        if not (repo / ".git").exists():
            raise PinCheckError(f"--repo path is not a git checkout: {repo}")
        return repo
    dest = cache_dir / name
    if not (dest / ".git").exists():
        if offline:
            raise PinCheckError(
                f"no component checkout for {repo_slug} and --offline was set"
            )
        dest.parent.mkdir(parents=True, exist_ok=True)
        url = f"https://github.com/{repo_slug}.git"
        proc = subprocess.run(
            [
                "git",
                "clone",
                "--quiet",
                "--no-checkout",
                "--filter=blob:none",
                url,
                str(dest),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            check=False,
            timeout=GIT_TIMEOUT_SECONDS,
        )
        if proc.returncode != 0:
            raise PinCheckError(
                f"could not clone {url}: {proc.stderr.strip() or proc.stdout.strip()}"
            )
    elif not offline:
        proc = _run_git(
            dest,
            [
                "fetch",
                "--quiet",
                "--force",
                "--filter=blob:none",
                "origin",
                "+refs/heads/*:refs/remotes/origin/*",
                "+refs/tags/*:refs/tags/*",
            ],
        )
        if proc.returncode != 0:
            raise PinCheckError(
                f"could not fetch {repo_slug}: "
                f"{proc.stderr.strip() or proc.stdout.strip()}"
            )
    return dest


def _check_component(
    name: str,
    entry: Dict[str, object],
    discovered: Dict[Tuple[str, str], Dict[str, object]],
    repo_paths: Dict[str, Path],
    cache_dir: Path,
    offline: bool,
) -> Dict[str, object]:
    dockerfile = str(entry["dockerfile"])
    arg = str(entry["arg"])
    repo_slug = str(entry["repo"])
    reviewed_ref = str(entry.get("reviewed_ref", "main"))
    found = discovered.get((dockerfile, arg))
    check: Dict[str, object] = {
        "component": name,
        "repo": repo_slug,
        "dockerfile": dockerfile,
        "arg": arg,
        "reviewed_ref": reviewed_ref,
        "pin": None,
        "reviewed_commit": None,
        "commits_behind": None,
        "status": "error",
        "detail": "",
    }
    if found is None:
        check["detail"] = f"{dockerfile} has no component pin ARG {arg}=<40-hex commit>"
        return check
    pin = str(found["pin"])
    check["pin"] = pin
    if not COMMIT_RE.fullmatch(pin):
        check["detail"] = (
            f"{dockerfile}: ARG {arg}={pin!r} is not a 40-character lowercase commit SHA"
        )
        return check
    discovered_repo = found.get("repo")
    if discovered_repo != repo_slug:
        check["detail"] = (
            f"{dockerfile}: {arg} clones {discovered_repo!r} but policy expects {repo_slug!r}"
        )
        return check
    try:
        repo = ensure_component_repo(name, repo_slug, repo_paths, cache_dir, offline)
    except PinCheckError as exc:
        check["detail"] = str(exc)
        return check
    reviewed_commit = _resolve_ref(repo, reviewed_ref)
    if reviewed_commit is None:
        check["detail"] = f"reviewed ref {reviewed_ref!r} not found in {repo_slug}"
        return check
    check["reviewed_commit"] = reviewed_commit
    pin_check = _run_git(repo, ["rev-parse", "--verify", "--quiet", f"{pin}^{{commit}}"])
    if pin_check.returncode != 0:
        check["detail"] = (
            f"pin {dockerfile}:{arg}={pin} does not resolve to a commit in {repo_slug}"
        )
        return check
    if pin == reviewed_commit:
        check["status"] = "fresh"
        check["commits_behind"] = 0
        check["detail"] = (
            f"{dockerfile}: {arg}={pin} matches reviewed {reviewed_ref} ({reviewed_commit})"
        )
        return check
    ancestor = _run_git(repo, ["merge-base", "--is-ancestor", pin, reviewed_commit])
    if ancestor.returncode == 1:
        check["status"] = "not_ancestor"
        check["detail"] = (
            f"pin {dockerfile}:{arg}={pin} is not an ancestor of reviewed "
            f"{reviewed_ref} ({reviewed_commit}); pin must match a reviewed commit on "
            f"{reviewed_ref}"
        )
        return check
    if ancestor.returncode != 0:
        check["detail"] = (
            f"cannot check ancestry of {pin} against {reviewed_commit}: "
            f"{ancestor.stderr.strip() or ancestor.stdout.strip()}"
        )
        return check
    count = _run_git(repo, ["rev-list", "--count", f"{pin}..{reviewed_commit}"])
    behind = int(count.stdout.strip()) if count.returncode == 0 and count.stdout.strip() else 0
    check["commits_behind"] = behind
    check["status"] = "stale"
    check["detail"] = (
        f"stale pin: {dockerfile}:{arg}={pin} is {behind} commit(s) behind reviewed "
        f"{reviewed_ref} ({reviewed_commit}); update the pin to {reviewed_commit} "
        "and refresh the proof wall"
    )
    return check


def run_checks(
    root: Path = ROOT,
    policy_path: Optional[Path] = None,
    repo_paths: Optional[Dict[str, Path]] = None,
    cache_dir: Optional[Path] = None,
    offline: bool = False,
) -> Dict[str, object]:
    try:
        policy = load_policy(policy_path or (root / DEFAULT_POLICY))
    except PinCheckError as exc:
        return {
            "schema": 1,
            "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "policy": str(policy_path or (root / DEFAULT_POLICY)),
            "status": "failed",
            "errors": [str(exc)],
            "checks": [],
        }
    entries = policy["components"]
    discovered_list, errors = discover_dockerfile_pins(root)
    discovered = {
        (str(item["dockerfile"]), str(item["arg"])): item for item in discovered_list
    }
    policy_keys = set()
    for name, entry in entries.items():
        key = (str(entry["dockerfile"]), str(entry["arg"]))
        policy_keys.add(key)
        if key not in discovered:
            errors.append(
                f"{name}: policy expects {entry['dockerfile']} ARG {entry['arg']}, "
                "but no such component pin was found"
            )
    for item in discovered_list:
        key = (str(item["dockerfile"]), str(item["arg"]))
        if key not in policy_keys:
            errors.append(
                f"uncovered component pin: {item['dockerfile']} defines {item['arg']}="
                f"{item['pin']} (repo {item.get('repo')!r}); add it to "
                f"{DEFAULT_POLICY}"
            )
    resolved_cache = cache_dir or (root / "target" / "component-pin-cache")
    checks: List[Dict[str, object]] = []
    for name in sorted(entries):
        check = _check_component(
            name,
            entries[name],
            discovered,
            repo_paths or {},
            resolved_cache,
            offline,
        )
        checks.append(check)
        if check["status"] != "fresh":
            errors.append(f"{name}: {check['detail']}")
    return {
        "schema": 1,
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "policy": str(policy_path or (root / DEFAULT_POLICY)),
        "status": "ok" if not errors else "failed",
        "errors": errors,
        "checks": checks,
    }


def _write_report(path: Path, report: Dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    with temporary.open("w", encoding="utf-8") as handle:
        json.dump(report, handle, indent=2, ensure_ascii=False)
        handle.write("\n")
    os.replace(temporary, path)


def parse_repo_paths(values: Optional[Sequence[str]]) -> Dict[str, Path]:
    parsed: Dict[str, Path] = {}
    for value in values or []:
        if "=" not in value:
            raise SystemExit(f"--repo expects NAME=PATH, got {value!r}")
        name, path = value.split("=", 1)
        if not name or not path:
            raise SystemExit(f"--repo expects NAME=PATH, got {value!r}")
        parsed[name] = Path(path).resolve()
    return parsed


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT, help="repository root")
    parser.add_argument(
        "--policy",
        type=Path,
        default=None,
        help="component pin policy (default: <root>/component-pins.json)",
    )
    parser.add_argument(
        "--repo",
        action="append",
        metavar="NAME=PATH",
        help="local component git checkout to inspect (repeatable)",
    )
    parser.add_argument(
        "--cache-dir",
        type=Path,
        default=None,
        help="clone/fetch component repositories under this directory",
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help="never clone or fetch component repositories",
    )
    parser.add_argument("--json-report", type=Path, default=None)
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args(argv)

    root = args.root.resolve()
    policy = args.policy
    if policy is not None and not policy.is_absolute():
        policy = root / policy
    report = run_checks(
        root=root,
        policy_path=policy,
        repo_paths=parse_repo_paths(args.repo),
        cache_dir=args.cache_dir.resolve() if args.cache_dir else None,
        offline=args.offline,
    )
    for check in report["checks"]:
        if not args.quiet or check["status"] != "fresh":
            marker = "ok" if check["status"] == "fresh" else "FAIL"
            print(f"[{marker}] {check['component']}: {check['detail']}")
    check_errors = {
        f"{check['component']}: {check['detail']}"
        for check in report["checks"]
        if check["status"] != "fresh"
    }
    for error in report["errors"]:
        if error not in check_errors:
            print(f"[FAIL] {error}", file=sys.stderr)
    if report["status"] == "failed":
        print(
            f"component pin freshness check failed with {len(report['errors'])} error(s)",
            file=sys.stderr,
        )
    else:
        print(
            "component pin freshness check ok "
            f"({len(report['checks'])} component pins fresh)"
        )
    if args.json_report is not None:
        _write_report(args.json_report, report)
    return 0 if report["status"] == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())
