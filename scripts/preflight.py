#!/usr/bin/env python3
"""Check host prerequisites for the selected Compose command."""

from __future__ import annotations

import getpass
import json
import shutil
import subprocess
import sys

# The stack's images run as non-root users, including nobody (65534) in the
# Prometheus and graphite-web-exporter images.
REQUIRED_MAX_CONTAINER_ID = 65534


def _max_mapped_id(mappings: object) -> int:
    if not isinstance(mappings, list):
        return -1
    highest = -1
    for entry in mappings:
        if not isinstance(entry, dict):
            continue
        try:
            start = int(entry.get("container_id", 0))
            size = int(entry.get("size", 0))
        except (TypeError, ValueError):
            continue
        if size > 0:
            highest = max(highest, start + size - 1)
    return highest


def _mapping_list(mappings: dict, *keys: str) -> object:
    for key in keys:
        if key in mappings:
            return mappings[key]
    return None


def _compose_uses_podman(compose_cmd: str) -> bool:
    words = compose_cmd.split()
    if not words:
        return False
    return words[0] in {"podman", "podman-compose"}


def _podman_info() -> dict | None:
    if shutil.which("podman") is None:
        return None
    try:
        result = subprocess.run(
            ["podman", "info", "--format", "json"],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError:
        return None
    return payload if isinstance(payload, dict) else None


def _rootless_mapping_problem(info: dict) -> tuple[int, int] | None:
    host = info.get("host")
    if not isinstance(host, dict):
        return None
    security = host.get("security")
    if not isinstance(security, dict) or not security.get("rootless"):
        return None
    mappings = host.get("idMappings") or host.get("id_mappings")
    if not isinstance(mappings, dict):
        return None
    uid_map = _mapping_list(mappings, "uidmap", "uidMap", "uid_map")
    gid_map = _mapping_list(mappings, "gidmap", "gidMap", "gid_map")
    return _max_mapped_id(uid_map), _max_mapped_id(gid_map)


def main(argv: list[str]) -> int:
    if len(argv) < 2 or not _compose_uses_podman(" ".join(argv[1:])):
        return 0
    info = _podman_info()
    if info is None:
        return 0
    host = info.get("host")
    security = host.get("security") if isinstance(host, dict) else None
    if (
        isinstance(security, dict)
        and security.get("rootless")
        and isinstance(host, dict)
        and host.get("networkBackend") == "cni"
    ):
        print(
            "warning: rootless Podman is using the CNI network backend. Rootless "
            "CNI networks may not resolve Compose service names; if containers "
            'fail with "failed to lookup address information", install netavark '
            "and aardvark-dns (for example `sudo apt install netavark "
            "aardvark-dns`) and remove stale Podman networks and containers "
            "before re-running `make up`.",
            file=sys.stderr,
        )
    mapping = _rootless_mapping_problem(info)
    if mapping is None:
        return 0
    highest_uid, highest_gid = mapping
    if (
        highest_uid >= REQUIRED_MAX_CONTAINER_ID
        and highest_gid >= REQUIRED_MAX_CONTAINER_ID
    ):
        return 0

    user = getpass.getuser()
    print(
        "error: rootless Podman has no subordinate UID/GID range large enough "
        "to run this stack's non-root containers.\n"
        f"       Mapped container IDs stop at uid {highest_uid} and gid {highest_gid}; "
        f"the stack needs up to {REQUIRED_MAX_CONTAINER_ID} (nobody).\n"
        '       Container starts fail with "crun: setgroups: Invalid argument".\n'
        "\n"
        "Fix on the host, then re-run `make up`:\n"
        f'  sudo usermod --add-subuids 100000-165535 --add-subgids 100000-165535 "{user}"\n'
        "  podman system migrate\n"
        "\n"
        "If usermod does not support those flags, add this line to both "
        "/etc/subuid and /etc/subgid:\n"
        f"  {user}:100000:65536\n"
        "Then run `podman system migrate`.\n"
        "\n"
        "Inspect the mapping with:\n"
        "  podman info --format '{{json .Host.IDMappings}}'",
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
