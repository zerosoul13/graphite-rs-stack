#!/usr/bin/env python3
"""Release gate for every Brownfield Graphite component tag.

This is the single source of truth for release consistency:

- the tag (`vX.Y.Z`) must match the component's crate/workspace version;
- `CHANGELOG.md` must follow Keep a Changelog and carry the released entry;
- the stack Dockerfile pin must equal the tagged commit;
- the component release workflow must call the shared reusable workflow;
- generated release notes must state the proven surface and known gaps and link
  the README compatibility matrix;
- `sbom` emits a reproducible CycloneDX 1.5 JSON SBOM from `Cargo.lock`.

Only the Python standard library is used, so the script runs on Python 3.9+ and
in any checkout without network access.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

TAG_RE = re.compile(r"^v(?P<version>\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?)$")
SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?$")
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
ALLOWED_CHANGELOG_TYPES = ("Added", "Changed", "Deprecated", "Removed", "Fixed", "Security")

# The enforced proof bar, mirrored in docs/release-gate.md and
# .github/workflows/component-release.yml. Tests assert the three stay aligned.
REQUIRED_GATES = (
    "version-tag-changelog-stack-pin",
    "format",
    "clippy",
    "unit-integration-tests",
    "oracle-parity",
    "golden-signal-conformance",
    "lean-proofs",
    "metric-smoke",
    "container-compose-smoke",
    "artifacts-sbom",
)

NOTES_HEADINGS = (
    "## Proven surface",
    "## Known gaps",
    "## Compatibility matrix",
    "## Artifacts and SBOM",
    "## Rollback",
)

GATE_DOC_URL = (
    "https://github.com/zerosoul13/graphite-rs-stack/blob/main/docs/release-gate.md"
)

# Component release workflows must pin the shared reusable workflow and pass
# stack-ref as a fixed 40-hex commit, never @main. The exact commit is chosen at
# release time (release-ready stack main) and recorded in the component
# release.yml; it is intentionally not hard-coded here, because a commit cannot
# contain its own SHA.
SHARED_COMPONENT_RELEASE_WORKFLOW = (
    "zerosoul13/graphite-rs-stack/.github/workflows/component-release.yml"
)

STACK_PINS: Tuple[Tuple[str, str, str], ...] = (
    (
        "carbon-relay-rs",
        "docker/carbon-relay.Dockerfile",
        "CARBON_RELAY_REF",
    ),
    ("go-carbon-rs", "docker/go-carbon-rs.Dockerfile", "GO_CARBON_RS_REF"),
    ("graphite-api-rs", "docker/graphite-api.Dockerfile", "GRAPHITE_API_REF"),
)

COMPONENTS: Dict[str, Dict[str, Any]] = {
    "carbon-relay-rs": {
        "kind": "component",
        "repo_slug": "zerosoul13/carbon-relay-rs",
        "version_file": "crates/relay/Cargo.toml",
        "version_table": "package",
        "binary": "carbon-relay",
        "artifact_name": "carbon-relay-rs",
        "dockerfile": "docker/carbon-relay.Dockerfile",
        "pin_arg": "CARBON_RELAY_REF",
        "changelog": "CHANGELOG.md",
        "readme": "README.md",
        "matrix_heading": r"^##\s+Compatibility matrix.*$",
        "gaps_keywords": (
            "Known gaps",
            "Known limitations",
            "Deliberate deviations",
            "Callouts",
            "Unproven",
        ),
        "release_workflow": ".github/workflows/release.yml",
        "container_image": True,
    },
    "go-carbon-rs": {
        "kind": "component",
        "repo_slug": "zerosoul13/go-carbon-rs",
        "version_file": "Cargo.toml",
        "version_table": "workspace.package",
        "binary": "go-carbon-rs",
        "artifact_name": "go-carbon-rs",
        "dockerfile": "docker/go-carbon-rs.Dockerfile",
        "pin_arg": "GO_CARBON_RS_REF",
        "changelog": "CHANGELOG.md",
        "readme": "README.md",
        "matrix_heading": r"^##\s+Compatibility matrix.*$",
        "gaps_keywords": (
            "Known gaps",
            "Known limitations",
            "Deliberate deviations",
            "Unproven",
        ),
        "release_workflow": ".github/workflows/release.yml",
        "container_image": True,
    },
    "graphite-api-rs": {
        "kind": "component",
        "repo_slug": "zerosoul13/graphite-api-rs",
        "version_file": "Cargo.toml",
        "version_table": "workspace.package",
        "binary": "graphite-api",
        "artifact_name": "graphite-api-rs",
        "dockerfile": "docker/graphite-api.Dockerfile",
        "pin_arg": "GRAPHITE_API_REF",
        "changelog": "CHANGELOG.md",
        "readme": "README.md",
        "matrix_heading": r"^##\s+Compatibility matrix.*$",
        "gaps_keywords": (
            "Known gaps",
            "Known limitations",
            "Deliberate deviations",
            "Unproven",
        ),
        "release_workflow": ".github/workflows/release.yml",
        "container_image": True,
    },
    "graphite-rs-stack": {
        "kind": "stack",
        "repo_slug": "zerosoul13/graphite-rs-stack",
        "version_file": "Cargo.toml",
        "version_table": "workspace.package",
        "binary": None,
        "artifact_name": "graphite-rs-stack",
        "contract_file": "docs/contract/drop-in.md",
        "suite_version_file": "conformance/__init__.py",
        "changelog": "CHANGELOG.md",
        "readme": "README.md",
        "gaps_keywords": (
            "Known limitations",
            "Known gaps",
            "Deliberate deviations",
            "Unproven",
        ),
        "release_workflow": ".github/workflows/release.yml",
        "reusable_workflow": ".github/workflows/component-release.yml",
        "container_image": False,
    },
}

STACK_WORKFLOW_TOKENS = (
    "workflow_call",
    "release_gate.py",
    "cargo fmt",
    "cargo clippy",
    "cargo test",
    "go-carbon-parity",
    "conformance run",
    "lake build",
    "metric_smoke.py",
    "scripts/verify.sh",
    "gh release create",
    "needs: gate",
)

GATE_DOC_TOKENS = (
    "version-tag-changelog-stack-pin",
    "format",
    "clippy",
    "unit-integration-tests",
    "oracle-parity",
    "golden-signal-conformance",
    "lean-proofs",
    "metric-smoke",
    "container-compose-smoke",
    "artifacts-sbom",
)


class ReleaseGateError(RuntimeError):
    """Raised when release metadata cannot be read or derived."""


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ReleaseGateError(f"cannot read {path}: {exc}") from exc


def parse_tag(tag: str) -> str:
    match = TAG_RE.match(tag)
    if not match:
        raise ReleaseGateError(
            f"tag {tag!r} must match vMAJOR.MINOR.PATCH (optional -prerelease)"
        )
    return match.group("version")


def read_toml_version(path: Path, table: str) -> str:
    section: Optional[str] = None
    for raw in _read(path).splitlines():
        line = raw.strip()
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1].strip()
            continue
        if section != table:
            continue
        match = re.match(r'^version\s*=\s*"([^"]+)"', line)
        if match:
            return match.group(1)
    raise ReleaseGateError(
        f"cannot find version in [{table}] of {path}"
    )


def parse_contract_versions(contract_text: str) -> Tuple[str, str]:
    contract = re.search(
        r"^\|\s*Contract version\s*\|\s*`([^`]+)`", contract_text, re.MULTILINE
    )
    suite = re.search(
        r"^\|\s*Suite version\s*\|\s*`([^`]+)`", contract_text, re.MULTILINE
    )
    if not contract or not suite:
        raise ReleaseGateError(
            "docs/contract/drop-in.md must declare `Contract version` and "
            "`Suite version` in its header table"
        )
    return contract.group(1), suite.group(1)


def read_suite_version(path: Path) -> str:
    match = re.search(r'__version__\s*=\s*"([^"]+)"', _read(path))
    if not match:
        raise ReleaseGateError(f"cannot find __version__ in {path}")
    return match.group(1)


def read_dockerfile_pin(path: Path, arg: str) -> str:
    for raw in _read(path).splitlines():
        match = re.match(rf"^\s*ARG\s+{re.escape(arg)}=(\S+)\s*$", raw)
        if match:
            return match.group(1).strip('"')
    raise ReleaseGateError(f"cannot find ARG {arg} in {path}")


def resolve_commit(repo_root: Path, commit: Optional[str]) -> Optional[str]:
    if commit:
        return commit.strip()
    try:
        result = subprocess.run(
            ["git", "-C", str(repo_root), "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
        )
    except (OSError, subprocess.CalledProcessError):
        return None
    value = result.stdout.strip()
    return value or None


def parse_changelog(text: str) -> Tuple[Dict[str, Dict[str, Any]], List[str], List[str]]:
    """Parse Keep a Changelog headings; return entries, released order, errors."""
    errors: List[str] = []
    entries: Dict[str, Dict[str, Any]] = {}
    released_order: List[str] = []
    lines = text.splitlines()

    first = next((line.strip() for line in lines if line.strip()), "")
    if not re.match(r"^#\s+Changelog\s*$", first, re.IGNORECASE):
        errors.append("CHANGELOG.md must start with '# Changelog'")

    headings = [(i, line) for i, line in enumerate(lines) if line.startswith("## ")]
    for index, (line_no, heading) in enumerate(headings):
        end = headings[index + 1][0] if index + 1 < len(headings) else len(lines)
        body_lines = lines[line_no + 1 : end]
        match = re.match(
            r"^## \[([^\]]+)\](?:\s*-\s*(\d{4}-\d{2}-\d{2}))?\s*$", heading
        )
        if not match:
            errors.append(
                f"line {line_no + 1}: malformed heading {heading!r}; expected "
                "'## [Unreleased]' or '## [X.Y.Z] - YYYY-MM-DD'"
            )
            continue
        name = match.group(1)
        date = match.group(2)
        if name == "Unreleased":
            if date is not None:
                errors.append("## [Unreleased] must not carry a release date")
        else:
            if not SEMVER_RE.match(name):
                errors.append(f"line {line_no + 1}: {name!r} is not a semantic version")
            if name in entries:
                errors.append(f"duplicate changelog entry [{name}]")
            if date is None:
                errors.append(f"entry [{name}] must carry a ' - YYYY-MM-DD' date")
            else:
                try:
                    dt.date.fromisoformat(date)
                except ValueError:
                    errors.append(f"entry [{name}] has invalid date {date!r}")
            released_order.append(name)
        body = "\n".join(body_lines).strip()
        if name == "Unreleased":
            pass
        elif not body:
            errors.append(f"entry [{name}] has no changelog content")
        else:
            section_heads = [
                line[4:].strip() for line in body_lines if line.startswith("### ")
            ]
            if not section_heads:
                errors.append(
                    f"entry [{name}] needs at least one '### Added|Changed|"
                    "Deprecated|Removed|Fixed|Security' section"
                )
            for section in section_heads:
                if section not in ALLOWED_CHANGELOG_TYPES:
                    errors.append(
                        f"entry [{name}] uses unsupported change type {section!r}"
                    )
            if not any(line.strip().startswith("- ") for line in body_lines):
                errors.append(f"entry [{name}] has no bullet items")
        entries[name] = {
            "date": date,
            "body": body,
            "line": line_no + 1,
        }

    if "Unreleased" not in entries:
        errors.append("CHANGELOG.md must contain a '## [Unreleased]' section")
    elif released_order:
        unreleased_line = entries["Unreleased"]["line"]
        first_released_line = entries[released_order[0]]["line"]
        if unreleased_line > first_released_line:
            errors.append("'## [Unreleased]' must appear above released entries")
    return entries, released_order, errors


def validate_changelog(text: str, version: str) -> List[str]:
    entries, released_order, errors = parse_changelog(text)
    entry = entries.get(version)
    if entry is None:
        errors.append(f"CHANGELOG.md has no '## [{version}] - YYYY-MM-DD' entry")
        return errors
    if entry.get("date") is None:
        errors.append(f"CHANGELOG entry [{version}] must carry a release date")
    if released_order and released_order[0] != version:
        errors.append(
            f"CHANGELOG entry [{version}] is not the newest released entry "
            f"(newest is [{released_order[0]}])"
        )
    return errors


def slugify_heading(heading: str) -> str:
    text = heading.lstrip("#").strip().lower()
    text = re.sub(r"[^\w\s-]", "", text)
    text = re.sub(r"\s+", "-", text.strip())
    return re.sub(r"-+", "-", text)


def find_matrix_heading(readme_text: str, pattern: str) -> Optional[str]:
    match = re.search(pattern, readme_text, re.MULTILINE)
    return match.group(0).strip() if match else None


def extract_section_until_any_heading(text: str, heading_line: str) -> str:
    lines = text.splitlines()
    try:
        start = lines.index(heading_line)
    except ValueError:
        return ""
    end = len(lines)
    for index in range(start + 1, len(lines)):
        if re.match(r"^#{2,6}\s+", lines[index]):
            end = index
            break
    return "\n".join(lines[start:end]).strip()


def extract_keyword_sections(
    text: str, keywords: Sequence[str]
) -> List[Tuple[str, str]]:
    lines = text.splitlines()
    lowered = [keyword.lower() for keyword in keywords]
    found: List[Tuple[int, int, str]] = []
    for index, line in enumerate(lines):
        match = re.match(r"^(#{2,6})\s+(.*)$", line)
        if match and any(keyword in match.group(2).lower() for keyword in lowered):
            found.append((index, len(match.group(1)), line.strip()))
    sections: List[Tuple[str, str]] = []
    last_end = -1
    for index, level, title in found:
        if index < last_end:
            continue
        end = len(lines)
        for cursor in range(index + 1, len(lines)):
            match = re.match(r"^(#{2,6})\s+", lines[cursor])
            if match and len(match.group(1)) <= level:
                end = cursor
                break
        sections.append((title, "\n".join(lines[index:end]).strip()))
        last_end = end
    return sections


def demote_headings(text: str) -> str:
    """Nest extracted README sections under a release-notes heading."""
    lines = []
    for line in text.splitlines():
        match = re.match(r"^(#{2,5})(\s+.*)$", line)
        if match:
            line = "#" + match.group(1) + match.group(2)
        lines.append(line)
    return "\n".join(lines)


def extract_status_banner(readme_text: str) -> str:
    for paragraph in re.split(r"\n\s*\n", readme_text):
        stripped = paragraph.strip()
        if re.search(r"\bStatus\s*:", stripped, re.IGNORECASE):
            return stripped
    for paragraph in re.split(r"\n\s*\n", readme_text):
        stripped = paragraph.strip()
        if stripped and not stripped.startswith("#") and not stripped.startswith("```"):
            return stripped
    return "See the README compatibility matrix for the current proof status."


def _platform_support() -> Dict[str, Any]:
    return {
        "schema": 1,
        "components": {
            name: {
                "kind": policy["kind"],
                "repo": policy["repo_slug"],
                "changelog": policy["changelog"],
                "readme": policy["readme"],
                "release_workflow": policy["release_workflow"],
            }
            for name, policy in COMPONENTS.items()
        },
        "gates": list(REQUIRED_GATES),
    }


def build_release_notes(
    component: str,
    tag: str,
    repo_root: Path,
    stack_root: Path,
    commit: Optional[str] = None,
    run_url: Optional[str] = None,
    date_str: Optional[str] = None,
) -> str:
    if component not in COMPONENTS:
        raise ReleaseGateError(f"unknown component {component!r}")
    policy = COMPONENTS[component]
    version = parse_tag(tag)
    repo_root = repo_root.resolve()
    stack_root = stack_root.resolve()
    readme_path = repo_root / policy["readme"]
    readme_text = _read(readme_path)
    changelog_text = _read(repo_root / policy["changelog"])
    entries, _, _ = parse_changelog(changelog_text)
    entry = entries.get(version)
    changes = entry["body"] if entry else "See CHANGELOG.md."
    release_date = date_str or dt.date.today().isoformat()
    repo_url = f"https://github.com/{policy['repo_slug']}/blob/{tag}"

    if component == "graphite-rs-stack":
        contract_text = _read(repo_root / policy["contract_file"])
        contract_version, suite_version = parse_contract_versions(contract_text)
        pins = []
        for name, dockerfile, arg in STACK_PINS:
            sha = read_dockerfile_pin(stack_root / dockerfile, arg)
            pins.append(f"- `{name}`: `{sha}` (`{dockerfile}` `{arg}`)")
        status = (
            f"Stack contract **v{contract_version}** with conformance suite "
            f"**v{suite_version}**. Component proof status is recorded in each "
            "component README; no capability is **Proven drop-in** unless that "
            "README records parity/conformance evidence and a Lean 4 "
            "implementation-refinement proof."
        )
        matrix_ref = f"{repo_url}/docs/contract/drop-in.md"
        matrix_body = (
            "Normative compatibility surface: [drop-in contract]"
            f"({matrix_ref}).\n\n"
            f"Stack overview and proof wall: [README]({repo_url}/README.md).\n\n"
            f"Pinned components in this stack release:\n\n" + "\n".join(pins)
        )
        gaps_sections = extract_keyword_sections(readme_text, policy["gaps_keywords"])
        gaps_text = "\n\n".join(demote_headings(section) for _, section in gaps_sections)
        if not gaps_text:
            gaps_text = (
                "- See the [README]({0}/README.md) and each component README for "
                "known gaps and limits.".format(repo_url)
            )
        artifacts_text = (
            "- Contract/suite bundle: `graphite-rs-stack-"
            f"{tag}-contract.tar.gz` (contract, signals, targets, conformance, "
            "Lean proofs, release-gate script and docs)\n"
            "- Gate reports attached to this release: pinned reference "
            "conformance, Rust stack conformance, metric smoke, ClickHouse "
            "adapter smoke and release-gate verification\n"
            "- CycloneDX 1.5 SBOM: `sbom.cdx.json`\n"
            "- Checksums: `SHA256SUMS`"
        )
    else:
        matrix_heading = find_matrix_heading(readme_text, policy["matrix_heading"])
        if matrix_heading is None:
            raise ReleaseGateError(
                f"{policy['readme']} has no '## Compatibility matrix' heading"
            )
        anchor = slugify_heading(matrix_heading)
        matrix_ref = f"{repo_url}/README.md#{anchor}"
        status = extract_status_banner(readme_text)
        matrix_section = extract_section_until_any_heading(readme_text, matrix_heading)
        matrix_body = "\n".join(matrix_section.splitlines()[1:]).strip()
        gaps_sections = extract_keyword_sections(readme_text, policy["gaps_keywords"])
        gaps_text = "\n\n".join(demote_headings(section) for _, section in gaps_sections)
        if not gaps_text:
            gaps_text = (
                f"- See the [README compatibility matrix]({matrix_ref}) for the "
                "named gaps and limits."
            )
        artifacts_text = (
            "- Linux x86_64 release archive with the "
            f"`{policy['binary']}` binary, README, CHANGELOG and LICENSE (when present)\n"
            "- CycloneDX 1.5 SBOM: `sbom.cdx.json`\n"
            "- Container image: `ghcr.io/"
            f"{policy['repo_slug']}:{tag}`\n"
            "- Checksums: `SHA256SUMS`"
        )

    if component == "graphite-rs-stack":
        matrix_links = (
            f"[Drop-in contract]({matrix_ref}) · "
            f"[Stack README]({repo_url}/README.md) · "
            f"[Component proof matrices]({repo_url}/README.md#verified-drop-in-coverage)"
        )
    else:
        matrix_links = f"[README compatibility matrix]({matrix_ref})"
    commit_line = (
        f"Released {release_date} from commit `{commit}`." if commit else f"Released {release_date}."
    )
    verification_line = (
        f"Workflow run: {run_url}" if run_url else "Verification: run the local release gate."
    )
    gate_list = ", ".join(f"`{gate}`" for gate in REQUIRED_GATES)
    notes = f"""# {component} {tag}

{commit_line}
{verification_line}

## Proven surface

{status}

Authoritative per-capability status and evidence: [README compatibility matrix]({matrix_ref}).

{matrix_body}

## Known gaps

{gaps_text}

## Changes

{changes}

## Compatibility matrix

{matrix_links}

## Verification

The tag release job runs the shared release gate and refuses to publish unless
every gate is green: {gate_list}.
See [docs/release-gate.md]({GATE_DOC_URL}).

## Artifacts and SBOM

{artifacts_text}
See [docs/release-gate.md]({GATE_DOC_URL}#artifacts-and-sbom).

## Rollback

Tags are immutable: never move or delete a release tag. To roll back, deploy the
previous release archive/image tag, revert the matching pin in
`graphite-rs-stack/docker/` through a stack PR, and redeploy the stack. Data
rollback notes and the full procedure are in
[docs/release-gate.md]({GATE_DOC_URL}#rollback).
"""
    return notes


def _notes_section_body(lines: Sequence[str], heading: str) -> str:
    level = len(heading) - len(heading.lstrip("#"))
    index = lines.index(heading)
    end = len(lines)
    for cursor in range(index + 1, len(lines)):
        match = re.match(r"^(#{2,6})\s+", lines[cursor])
        if match and len(match.group(1)) <= level:
            end = cursor
            break
    return "\n".join(lines[index + 1 : end]).strip()


def validate_notes(notes: str, component: str) -> List[str]:
    errors: List[str] = []
    lines = notes.splitlines()
    for heading in NOTES_HEADINGS:
        if heading not in lines:
            errors.append(f"release notes are missing '{heading}'")
            continue
        if not _notes_section_body(lines, heading):
            errors.append(f"release notes section '{heading}' is empty")
    compatibility = (
        _notes_section_body(lines, "## Compatibility matrix")
        if "## Compatibility matrix" in lines
        else ""
    )
    if "README.md" not in compatibility:
        errors.append("release notes 'Compatibility matrix' must link README.md")
    if (
        component == "graphite-rs-stack"
        and "docs/contract/drop-in.md" not in compatibility
    ):
        errors.append(
            "stack release notes 'Compatibility matrix' must link docs/contract/drop-in.md"
        )
    return errors


def check_release_workflow(
    component: str, repo_root: Path
) -> Tuple[bool, str]:
    policy = COMPONENTS[component]
    if component == "graphite-rs-stack":
        release = repo_root / policy["release_workflow"]
        reusable = repo_root / policy["reusable_workflow"]
        if not release.exists() or not reusable.exists():
            return False, "release.yml and component-release.yml must both exist"
        release_text = _read(release)
        reusable_text = _read(reusable)
        if "./.github/workflows/component-release.yml" not in release_text:
            return (
                False,
                "stack release.yml must call ./.github/workflows/component-release.yml",
            )
        missing = [token for token in STACK_WORKFLOW_TOKENS if token not in reusable_text]
        if missing:
            return False, "component-release.yml is missing: " + ", ".join(missing)
        if re.search(r"^\s*default:\s*main\s*$", reusable_text, re.M):
            return False, "component-release.yml must not default stack-ref to main"
        if not re.search(
            r"^\s*default:\s*(release-gate|[0-9a-f]{40})\s*$", reusable_text, re.M
        ):
            return (
                False,
                "component-release.yml must default stack-ref to the release-gate "
                "tag or a fixed 40-hex stack commit",
            )
        return True, "stack release.yml calls the shared reusable release workflow"
    workflow = repo_root / policy["release_workflow"]
    if not workflow.exists():
        return False, f"{policy['release_workflow']} is missing"
    text = _read(workflow)
    if not re.search(r"tags:\s*\[[^\]]*\"?v\*\"?", text):
        return False, "release workflow must trigger on v* tags"
    if "component-release.yml@main" in text:
        return False, "release workflow must not call component-release.yml@main"
    if not re.search(r"component-release\.yml@(release-gate|[0-9a-f]{40})\b", text):
        return (
            False,
            "release workflow must call the shared reusable workflow pinned to "
            "the release-gate tag or a fixed 40-hex stack commit",
        )
    if not re.search(r"stack-ref:\s*(release-gate|[0-9a-f]{40})\b", text):
        return (
            False,
            "release workflow must pass stack-ref as the release-gate tag or a "
            "fixed 40-hex stack commit",
        )
    if "gh release create" in text:
        return (
            False,
            "component release workflow must not publish directly; publishing "
            "lives in the shared reusable workflow",
        )
    return True, "tag release workflow calls the shared reusable gate and publish job"


def check_gate_docs(stack_root: Path) -> Tuple[bool, str]:
    path = stack_root / "docs" / "release-gate.md"
    if not path.exists():
        return False, "docs/release-gate.md is missing"
    text = _read(path)
    missing = [gate for gate in GATE_DOC_TOKENS if gate not in text]
    if missing:
        return False, "docs/release-gate.md is missing gate tokens: " + ", ".join(missing)
    return True, "docs/release-gate.md documents every enforced gate"


def verify_release(
    component: str,
    tag: str,
    repo_root: Path,
    stack_root: Path,
    commit: Optional[str] = None,
) -> List[Tuple[str, bool, str]]:
    checks: List[Tuple[str, bool, str]] = []

    def record(name: str, ok: bool, detail: str) -> None:
        checks.append((name, ok, detail))

    if component not in COMPONENTS:
        record("component", False, f"unknown component {component!r}")
        return checks
    policy = COMPONENTS[component]
    repo_root = repo_root.resolve()
    stack_root = stack_root.resolve()

    try:
        version = parse_tag(tag)
        record("tag-format", True, f"{tag} is a valid release tag")
    except ReleaseGateError as exc:
        record("tag-format", False, str(exc))
        return checks

    try:
        actual_version = read_toml_version(
            repo_root / policy["version_file"], policy["version_table"]
        )
        ok = actual_version == version
        record(
            "version-tag-match",
            ok,
            f"{policy['version_file']} version {actual_version} vs tag {tag}"
            + ("" if ok else f" (expected {version})"),
        )
    except ReleaseGateError as exc:
        record("version-tag-match", False, str(exc))

    try:
        changelog_errors = validate_changelog(
            _read(repo_root / policy["changelog"]), version
        )
        record(
            "changelog",
            not changelog_errors,
            "Keep a Changelog entry present and valid"
            if not changelog_errors
            else "; ".join(changelog_errors),
        )
    except ReleaseGateError as exc:
        record("changelog", False, str(exc))

    try:
        notes = build_release_notes(
            component, tag, repo_root, stack_root, commit=commit
        )
        notes_errors = validate_notes(notes, component)
        record(
            "release-notes",
            not notes_errors,
            "release notes state proven surface, known gaps and link README matrix"
            if not notes_errors
            else "; ".join(notes_errors),
        )
    except ReleaseGateError as exc:
        record("release-notes", False, str(exc))

    if policy["kind"] == "component":
        try:
            readme_text = _read(repo_root / policy["readme"])
            heading = find_matrix_heading(readme_text, policy["matrix_heading"])
            record(
                "readme-compatibility-matrix",
                heading is not None,
                heading
                if heading
                else f"{policy['readme']} is missing a '## Compatibility matrix' heading",
            )
        except ReleaseGateError as exc:
            record("readme-compatibility-matrix", False, str(exc))

        try:
            dockerfile = stack_root / policy["dockerfile"]
            pin = read_dockerfile_pin(dockerfile, policy["pin_arg"])
            resolved = resolve_commit(repo_root, commit)
            if resolved is None:
                record(
                    "stack-pin",
                    False,
                    "cannot resolve release commit (pass --commit or run inside git)",
                )
            else:
                ok = pin == resolved
                record(
                    "stack-pin",
                    ok,
                    f"{policy['dockerfile']} {policy['pin_arg']}={pin} vs commit {resolved}"
                    + (
                        ""
                        if ok
                        else " (update the stack Dockerfile pin to the release commit)"
                    ),
                )
        except ReleaseGateError as exc:
            record("stack-pin", False, str(exc))

        try:
            ok, detail = check_release_workflow(component, repo_root)
            record("release-workflow", ok, detail)
        except ReleaseGateError as exc:
            record("release-workflow", False, str(exc))
    else:
        try:
            contract_text = _read(repo_root / policy["contract_file"])
            contract_version, suite_version = parse_contract_versions(contract_text)
            suite_py = read_suite_version(repo_root / policy["suite_version_file"])
            problems = []
            if contract_version != version:
                problems.append(
                    f"contract version {contract_version} != {version}"
                )
            if suite_version != version:
                problems.append(f"suite version {suite_version} != {version}")
            if suite_py != version:
                problems.append(
                    f"{policy['suite_version_file']} __version__ {suite_py} != {version}"
                )
            record(
                "stack-contract-suite-version",
                not problems,
                f"contract/suite/workspace all at {version}"
                if not problems
                else "; ".join(problems),
            )
        except ReleaseGateError as exc:
            record("stack-contract-suite-version", False, str(exc))

        try:
            pins = []
            problems = []
            for name, dockerfile, arg in STACK_PINS:
                sha = read_dockerfile_pin(stack_root / dockerfile, arg)
                pins.append(f"{name}={sha[:12]}")
                if not SHA_RE.match(sha):
                    problems.append(f"{name} pin {sha!r} is not a 40-hex commit")
            record(
                "stack-pins",
                not problems,
                "pins: " + ", ".join(pins) if not problems else "; ".join(problems),
            )
        except ReleaseGateError as exc:
            record("stack-pins", False, str(exc))

        try:
            ok, detail = check_release_workflow(component, repo_root)
            record("release-workflow", ok, detail)
        except ReleaseGateError as exc:
            record("release-workflow", False, str(exc))

    try:
        ok, detail = check_gate_docs(stack_root)
        record("release-gate-docs", ok, detail)
    except ReleaseGateError as exc:
        record("release-gate-docs", False, str(exc))

    return checks


def parse_cargo_lock(path: Path) -> List[Dict[str, str]]:
    packages: List[Dict[str, str]] = []
    current: Optional[Dict[str, str]] = None
    for raw in _read(path).splitlines():
        line = raw.strip()
        if line == "[[package]]":
            if current:
                packages.append(current)
            current = {}
            continue
        if current is None:
            continue
        if line.startswith("[") and line.endswith("]"):
            if current:
                packages.append(current)
            current = None
            continue
        match = re.match(r'^([A-Za-z0-9_-]+)\s*=\s*"([^"]*)"', line)
        if match:
            current[match.group(1)] = match.group(2)
    if current:
        packages.append(current)
    return [pkg for pkg in packages if "name" in pkg and "version" in pkg]


def parse_compose_images(path: Path) -> List[Tuple[str, str]]:
    images: List[Tuple[str, str]] = []
    if not path.exists():
        return images
    for raw in _read(path).splitlines():
        match = re.match(r"^\s*image:\s*([^\s#]+)", raw)
        if not match:
            continue
        image = match.group(1).strip('"\'')
        if "${" in image or image.startswith(("brownfield/", "localhost/")):
            continue
        if "@sha256:" in image:
            name, digest = image.split("@", 1)
            images.append((name, digest))
        elif ":" in image.rsplit("/", 1)[-1]:
            name, version = image.rsplit(":", 1)
            images.append((name, version))
    return images


def build_sbom(
    component: str,
    repo_root: Path,
    stack_root: Path,
    timestamp: Optional[str] = None,
) -> Dict[str, Any]:
    if component not in COMPONENTS:
        raise ReleaseGateError(f"unknown component {component!r}")
    policy = COMPONENTS[component]
    repo_root = repo_root.resolve()
    stack_root = stack_root.resolve()
    version = read_toml_version(
        repo_root / policy["version_file"], policy["version_table"]
    )
    lock_path = repo_root / "Cargo.lock"
    packages = parse_cargo_lock(lock_path) if lock_path.exists() else []

    components: List[Dict[str, Any]] = []
    for pkg in sorted(packages, key=lambda item: (item["name"], item["version"])):
        ref = f"pkg:cargo/{pkg['name']}@{pkg['version']}"
        item: Dict[str, Any] = {
            "type": "library",
            "bom-ref": ref,
            "name": pkg["name"],
            "version": pkg["version"],
            "purl": ref,
        }
        checksum = pkg.get("checksum")
        if checksum:
            item["hashes"] = [{"alg": "SHA-256", "content": checksum}]
        if pkg.get("source"):
            item["properties"] = [
                {"name": "cargo:source", "value": pkg["source"]}
            ]
        components.append(item)

    if component == "graphite-rs-stack":
        for image, image_version in parse_compose_images(stack_root / "compose.yaml"):
            ref = f"pkg:docker/{image}@{image_version}"
            components.append(
                {
                    "type": "container",
                    "bom-ref": ref,
                    "name": image,
                    "version": image_version,
                    "purl": ref,
                }
            )
        for name, dockerfile, arg in STACK_PINS:
            sha = read_dockerfile_pin(stack_root / dockerfile, arg)
            ref = f"pkg:github/zerosoul13/{name}@{sha}"
            components.append(
                {
                    "type": "application",
                    "bom-ref": ref,
                    "name": name,
                    "version": sha,
                    "purl": ref,
                    "properties": [
                        {"name": "stack:pin", "value": f"{dockerfile}:{arg}"}
                    ],
                }
            )

    if timestamp is None:
        epoch = os.environ.get("SOURCE_DATE_EPOCH")
        if epoch and epoch.strip().isdigit():
            stamp = dt.datetime.fromtimestamp(
                int(epoch), tz=dt.timezone.utc
            ).strftime("%Y-%m-%dT%H:%M:%SZ")
        else:
            stamp = dt.datetime.now(tz=dt.timezone.utc).strftime(
                "%Y-%m-%dT%H:%M:%SZ"
            )
    else:
        stamp = timestamp

    return {
        "bomFormat": "CycloneDX",
        "specVersion": "1.5",
        "version": 1,
        "metadata": {
            "timestamp": stamp,
            "tools": [
                {
                    "vendor": "Brownfield",
                    "name": "release_gate.py",
                    "version": "1",
                }
            ],
            "component": {
                "type": "application",
                "name": component,
                "version": version,
            },
        },
        "components": components,
    }


def format_checks(checks: Sequence[Tuple[str, bool, str]]) -> str:
    lines = [
        f"[{'PASS' if ok else 'FAIL'}] {name}: {detail}" for name, ok, detail in checks
    ]
    failed = [name for name, ok, _ in checks if not ok]
    lines.append(
        f"release gate: {len(checks) - len(failed)}/{len(checks)} checks passed"
        + ("" if not failed else "; failed: " + ", ".join(failed))
    )
    return "\n".join(lines)


def cmd_verify(args: argparse.Namespace) -> int:
    checks = verify_release(
        args.component,
        args.tag,
        Path(args.repo),
        Path(args.stack),
        commit=args.commit,
    )
    if args.json:
        print(
            json.dumps(
                [
                    {"name": name, "ok": ok, "detail": detail}
                    for name, ok, detail in checks
                ],
                indent=2,
            )
        )
    else:
        print(format_checks(checks))
    return 0 if all(ok for _, ok, _ in checks) else 1


def cmd_notes(args: argparse.Namespace) -> int:
    notes = build_release_notes(
        args.component,
        args.tag,
        Path(args.repo),
        Path(args.stack),
        commit=args.commit,
        run_url=args.run_url,
        date_str=args.date,
    )
    errors = validate_notes(notes, args.component)
    if errors:
        for error in errors:
            print(f"release notes error: {error}", file=sys.stderr)
        return 1
    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(notes, encoding="utf-8")
        print(out)
    else:
        print(notes, end="")
    return 0


def cmd_sbom(args: argparse.Namespace) -> int:
    sbom = build_sbom(
        args.component,
        Path(args.repo),
        Path(args.stack),
        timestamp=args.timestamp,
    )
    text = json.dumps(sbom, indent=2, sort_keys=True) + "\n"
    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8")
        print(out)
    else:
        print(text, end="")
    return 0


def cmd_policy(_args: argparse.Namespace) -> int:
    print(json.dumps(_platform_support(), indent=2, sort_keys=True))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="release_gate.py",
        description="Enforce and reproduce the Brownfield Graphite release gate.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    verify = subparsers.add_parser(
        "verify", help="verify tag, version, changelog, pin, notes and workflow"
    )
    verify.add_argument("--component", required=True, choices=sorted(COMPONENTS))
    verify.add_argument("--tag", required=True)
    verify.add_argument("--repo", required=True, help="component checkout at the tag")
    verify.add_argument(
        "--stack", required=True, help="graphite-rs-stack checkout (gate source)"
    )
    verify.add_argument(
        "--commit",
        help="release commit SHA (default: git rev-parse HEAD in --repo)",
    )
    verify.add_argument("--json", action="store_true")
    verify.set_defaults(func=cmd_verify)

    notes = subparsers.add_parser(
        "notes", help="render release notes from README, CHANGELOG and contract"
    )
    notes.add_argument("--component", required=True, choices=sorted(COMPONENTS))
    notes.add_argument("--tag", required=True)
    notes.add_argument("--repo", required=True)
    notes.add_argument("--stack", required=True)
    notes.add_argument("--commit")
    notes.add_argument("--run-url")
    notes.add_argument("--date", help="release date (default: today UTC)")
    notes.add_argument("--out")
    notes.set_defaults(func=cmd_notes)

    sbom = subparsers.add_parser(
        "sbom", help="emit a CycloneDX 1.5 JSON SBOM from Cargo.lock and stack pins"
    )
    sbom.add_argument("--component", required=True, choices=sorted(COMPONENTS))
    sbom.add_argument("--repo", required=True)
    sbom.add_argument("--stack", required=True)
    sbom.add_argument("--timestamp")
    sbom.add_argument("--out")
    sbom.set_defaults(func=cmd_sbom)

    policy = subparsers.add_parser(
        "policy", help="print the component/gate policy as JSON"
    )
    policy.set_defaults(func=cmd_policy)
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except ReleaseGateError as exc:
        print(f"release gate error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
