#!/usr/bin/env python3
"""Write Graphite stack image digests into GitOps values files.

The opt-in Talos + ArgoCD deployment reads the image digests from
``deploy/k8s/overlays/local/images.env`` (and kustomize overlays may pin the
same images in a ``kustomization.yaml`` ``images:`` block).  CI calls ``set``
after every successful image build/push so merging a change to main produces a
new digest ArgoCD can sync.

Only the Python standard library is used so the script runs on any runner
without extra dependencies.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from typing import Mapping, Sequence

SERVICES: Mapping[str, tuple[str, str]] = {
    "ingest": ("INGEST_IMAGE", "ghcr.io/zerosoul13/go-carbon-rs"),
    "carbon-relay": ("CARBON_RELAY_IMAGE", "ghcr.io/zerosoul13/carbon-relay-rs"),
    "graphite-api": ("GRAPHITE_API_IMAGE", "ghcr.io/zerosoul13/graphite-api-rs"),
    "graphite-web": ("GRAPHITE_WEB_IMAGE", "ghcr.io/zerosoul13/graphite-web"),
    "graphite-web-exporter": (
        "GRAPHITE_WEB_EXPORTER_IMAGE",
        "ghcr.io/zerosoul13/graphite-web-exporter",
    ),
    "grafana": ("GRAFANA_IMAGE", "ghcr.io/zerosoul13/grafana"),
}

DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
ENV_HEADER = (
    "# Managed by CI (BRO-195): image digests consumed by the local ArgoCD overlay.\n"
    "# Format: SERVICE_IMAGE=ghcr.io/zerosoul13/<image>@sha256:<digest>\n"
)


def image_repo_for(service: str) -> str:
    try:
        return SERVICES[service][1]
    except KeyError as error:
        known = ", ".join(sorted(SERVICES))
        raise SystemExit(f"error: unknown service {service!r}; expected one of: {known}") from error


def env_key_for(service: str) -> str:
    try:
        return SERVICES[service][0]
    except KeyError as error:
        known = ", ".join(sorted(SERVICES))
        raise SystemExit(f"error: unknown service {service!r}; expected one of: {known}") from error


def digest_ref(repo: str, digest: str) -> str:
    if not DIGEST_RE.match(digest):
        raise SystemExit(f"error: digest must be sha256:<64 lowercase hex>, got {digest!r}")
    return f"{repo}@{digest}"


def update_env_text(text: str, key: str, ref: str) -> str:
    lines = text.splitlines()
    pattern = re.compile(rf"^{re.escape(key)}=")
    replaced = False
    for index, line in enumerate(lines):
        if pattern.match(line):
            lines[index] = f"{key}={ref}"
            replaced = True
            break
    if not replaced:
        lines.append(f"{key}={ref}")
    return "\n".join(lines) + "\n"


def _matching_image_entry(entry: str, repo: str) -> bool:
    for field in ("name", "newName"):
        match = re.search(rf"^\s*(?:-\s+)?{field}:\s*([^\s#]+)", entry, re.MULTILINE)
        if match and match.group(1).strip("\"'") == repo:
            return True
    return False


def update_kustomization_text(text: str, repo: str, digest: str) -> str:
    lines = text.splitlines()
    images_index = None
    for index, line in enumerate(lines):
        if re.match(r"^images:\s*$", line):
            images_index = index
            break

    if images_index is None:
        if lines and lines[-1].strip():
            lines.append("")
        lines.extend(
            [
                "images:",
                f"  - name: {repo}",
                f"    newName: {repo}",
                f"    digest: {digest}",
            ]
        )
        return "\n".join(lines) + "\n"

    block_end = len(lines)
    for index in range(images_index + 1, len(lines)):
        line = lines[index]
        if line and not line[0].isspace() and not line.startswith("#"):
            block_end = index
            break

    block = lines[images_index + 1 : block_end]
    entry_starts = [
        offset
        for offset, line in enumerate(block)
        if re.match(r"^\s*-\s+name:\s*", line)
    ]
    if not entry_starts:
        entry_starts = [0] if block else []

    entries: list[list[str]] = []
    if entry_starts:
        for position, start in enumerate(entry_starts):
            end = entry_starts[position + 1] if position + 1 < len(entry_starts) else len(block)
            entries.append(block[start:end])

    updated = False
    for entry in entries:
        if _matching_image_entry("\n".join(entry), repo):
            entry_text = "\n".join(entry)
            if re.search(r"^\s*digest:", entry_text, re.MULTILINE):
                entry[:] = [
                    re.sub(r"^(\s*)digest:.*$", rf"\1digest: {digest}", line)
                    for line in entry
                ]
            else:
                indent = " " * 4
                for line in entry:
                    match = re.match(r"^(\s*-\s+name:)", line)
                    if match:
                        indent = " " * (len(match.group(1)) - len(match.group(1).lstrip()) + 2)
                        break
                entry.append(f"{indent}digest: {digest}")
            entry[:] = [line for line in entry if not re.match(r"^\s*newTag:", line)]
            updated = True
            break

    if not updated:
        indent_match = None
        for line in block:
            match = re.match(r"^(\s*)-\s+name:", line)
            if match:
                indent_match = match.group(1)
                break
        indent = indent_match if indent_match is not None else "  "
        entries.append(
            [
                f"{indent}- name: {repo}",
                f"{indent}  newName: {repo}",
                f"{indent}  digest: {digest}",
            ]
        )

    new_block: list[str] = []
    for entry in entries:
        new_block.extend(entry)
    lines[images_index + 1 : block_end] = new_block
    return "\n".join(lines) + "\n"


def update_mapping_text(text: str, service: str, ref: str) -> str:
    lines = text.splitlines()
    pattern = re.compile(rf"^{re.escape(service)}:\s*.*$")
    for index, line in enumerate(lines):
        if pattern.match(line):
            lines[index] = f"{service}: {ref}"
            return "\n".join(lines) + "\n"
    lines.append(f"{service}: {ref}")
    return "\n".join(lines) + "\n"


def apply_update(path: Path, service: str, digest: str, repo: str | None = None) -> bool:
    repo = repo or image_repo_for(service)
    ref = digest_ref(repo, digest)
    if path.name.endswith(".env") or path.suffix == ".env":
        existing = path.read_text(encoding="utf-8") if path.exists() else ENV_HEADER
        updated = update_env_text(existing, env_key_for(service), ref)
    elif path.name in {"kustomization.yaml", "kustomization.yml"}:
        existing = path.read_text(encoding="utf-8")
        updated = update_kustomization_text(existing, repo, digest)
    elif path.suffix in {".yaml", ".yml"}:
        existing = path.read_text(encoding="utf-8")
        updated = update_mapping_text(existing, service, ref)
    else:
        raise SystemExit(f"error: unsupported GitOps values file format: {path}")
    changed = (not path.exists()) or path.read_text(encoding="utf-8") != updated
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(updated, encoding="utf-8")
    return changed


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    set_parser = subparsers.add_parser("set", help="set one service image digest")
    set_parser.add_argument("--file", required=True, type=Path, help="GitOps values file to update")
    set_parser.add_argument("--service", required=True, choices=sorted(SERVICES))
    set_parser.add_argument("--digest", required=True, help="sha256:<64 hex> image digest")
    set_parser.add_argument(
        "--repo",
        help="image repository (default: canonical GHCR repository for the service)",
    )
    get_parser = subparsers.add_parser("show", help="print the canonical image repository")
    get_parser.add_argument("--service", required=True, choices=sorted(SERVICES))
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "show":
        print(image_repo_for(args.service))
        return 0
    changed = apply_update(args.file, args.service, args.digest, args.repo)
    print(f"{'updated' if changed else 'unchanged'}: {args.file} ({args.service})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
