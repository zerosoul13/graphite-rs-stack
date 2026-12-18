"""Managed Compose lifecycle for target stacks."""

from __future__ import annotations

import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .errors import LifecycleError
from .target import Target

READY_POLL_SECONDS = 0.5


def _run_command(
    command: List[str],
    cwd: Path,
    timeout: float,
) -> subprocess.CompletedProcess:
    return subprocess.run(
        command,
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
    )


def _candidate_exists(candidate: List[str]) -> bool:
    executable = candidate[0]
    if "/" in executable:
        return Path(executable).is_file()
    return shutil.which(executable) is not None


def resolve_compose_command(target: Target) -> List[str]:
    if target.lifecycle is None:
        raise LifecycleError("target has no lifecycle configuration")
    configured = target.lifecycle.get("compose_command")
    if configured is not None:
        candidates = [list(configured)]
    else:
        candidates = [
            ["docker", "compose"],
            ["podman", "compose"],
            ["docker-compose"],
            ["podman-compose"],
        ]
    failures: List[str] = []
    for candidate in candidates:
        if not _candidate_exists(candidate):
            failures.append(f"{' '.join(candidate)}: executable not found")
            continue
        try:
            probe = _run_command(candidate + ["version"], target.root, 15.0)
        except (OSError, subprocess.TimeoutExpired) as exc:
            failures.append(f"{' '.join(candidate)}: {exc}")
            continue
        if probe.returncode == 0:
            return candidate
        detail = (probe.stderr or probe.stdout or "").strip()[:300]
        failures.append(f"{' '.join(candidate)}: {detail or 'version check failed'}")
    raise LifecycleError(
        "no usable Compose command found; set lifecycle.compose_command in the target config "
        f"({'; '.join(failures)})"
    )


def _supports_subcommand_flag(
    base_command: List[str],
    cwd: Path,
    subcommand: str,
    flag: str,
) -> bool:
    try:
        result = _run_command(base_command + [subcommand, "--help"], cwd, 15.0)
    except (OSError, subprocess.TimeoutExpired):
        return False
    output = (result.stdout or "") + "\n" + (result.stderr or "")
    return flag in output


def _probe_ready(probe: Dict[str, Any]) -> Tuple[bool, str]:
    if probe["type"] == "tcp":
        host = probe.get("host", "127.0.0.1")
        port = probe["port"]
        try:
            with socket.create_connection((host, port), timeout=2.0):
                return True, ""
        except OSError as exc:
            return False, f"tcp {host}:{port}: {exc}"
    url = probe["url"]
    request = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=3.0) as response:
            response.read(64)
            return True, ""
    except urllib.error.HTTPError as exc:
        if exc.code < 500:
            return True, ""
        return False, f"http {url}: HTTP {exc.code}"
    except (urllib.error.URLError, OSError) as exc:
        return False, f"http {url}: {exc}"


class LifecycleSession:
    """Start a Compose stack, wait for probes, and always tear it down."""

    def __init__(self, target: Target):
        self.target = target
        self.compose_command: Optional[List[str]] = None
        self.started = False

    def _base_command(self) -> List[str]:
        if self.target.lifecycle is None:
            raise LifecycleError("target has no lifecycle configuration")
        if self.compose_command is None:
            self.compose_command = resolve_compose_command(self.target)
        return list(self.compose_command) + ["-f", str(self.target.lifecycle["compose_path"])]

    def _compose_logs(self) -> str:
        if self.compose_command is None or self.target.lifecycle is None:
            return ""
        try:
            result = _run_command(
                self.compose_command + ["-f", str(self.target.lifecycle["compose_path"]), "logs", "--no-color", "--tail=200"],
                self.target.root,
                30.0,
            )
            output = (result.stdout or "") + "\n" + (result.stderr or "")
            return output.strip()[-8000:]
        except (OSError, subprocess.TimeoutExpired):
            return ""

    def start(self) -> None:
        if self.target.lifecycle is None:
            raise LifecycleError("target has no lifecycle configuration")
        lifecycle = self.target.lifecycle
        command = self._base_command() + ["up", "--build", "-d"]
        try:
            result = _run_command(command, self.target.root, lifecycle["build_timeout_seconds"])
        except subprocess.TimeoutExpired as exc:
            self.stop()
            raise LifecycleError(
                f"compose up timed out after {lifecycle['build_timeout_seconds']}s"
            ) from exc
        except OSError as exc:
            self.stop()
            raise LifecycleError(f"failed to run compose up: {exc}") from exc
        self.started = True
        if result.returncode != 0:
            logs = self._compose_logs()
            detail = ((result.stderr or "") + "\n" + (result.stdout or "")).strip()[-4000:]
            self.stop()
            raise LifecycleError(
                "compose up failed:\n" + (detail or "no command output") + ("\n--- compose logs ---\n" + logs if logs else "")
            )
        self._wait_ready()

    def _wait_ready(self) -> None:
        if self.target.lifecycle is None:
            return
        probes = self.target.lifecycle.get("ready", [])
        deadline = time.monotonic() + float(self.target.lifecycle["startup_timeout_seconds"])
        last_failures: List[str] = []
        while True:
            last_failures = []
            for probe in probes:
                ready, detail = _probe_ready(probe)
                if not ready:
                    last_failures.append(detail)
            if not last_failures:
                return
            if time.monotonic() >= deadline:
                logs = self._compose_logs()
                message = (
                    "managed stack did not become ready within "
                    f"{self.target.lifecycle['startup_timeout_seconds']}s: "
                    + "; ".join(last_failures)
                )
                if logs:
                    message += "\n--- compose logs ---\n" + logs
                raise LifecycleError(message)
            time.sleep(READY_POLL_SECONDS)

    def stop(self) -> Optional[str]:
        if self.target.lifecycle is None or self.compose_command is None:
            self.started = False
            return None
        base_command = self._base_command()
        command = base_command + ["down", "-v"]
        if _supports_subcommand_flag(base_command, self.target.root, "down", "--remove-orphans"):
            command.append("--remove-orphans")
        try:
            result = _run_command(command, self.target.root, self.target.lifecycle["down_timeout_seconds"])
        except (OSError, subprocess.TimeoutExpired) as exc:
            self.started = False
            return f"compose down failed: {exc}"
        self.started = False
        if result.returncode != 0:
            detail = ((result.stderr or "") + "\n" + (result.stdout or "")).strip()[-2000:]
            return f"compose down failed with exit code {result.returncode}: {detail}"
        return None

    def __enter__(self) -> "LifecycleSession":
        self.start()
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> bool:
        error = self.stop()
        if error is not None:
            if exc_type is None:
                raise LifecycleError(error)
            print(f"warning: {error}", file=sys.stderr)
        return False
