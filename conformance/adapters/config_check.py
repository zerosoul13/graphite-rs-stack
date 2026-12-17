"""Config compatibility check adapter."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any, Dict, List

from ..errors import ObservationError
from ..fixtures import Signal
from ..target import Target

MAX_OUTPUT_CHARS = 4000


def _replace_placeholders(
    text: str,
    target: Target,
    signal: Signal,
    step: Dict[str, Any],
) -> str:
    resolved_file = (signal.directory / step["file"]).resolve()
    replacements = {
        "{file}": str(resolved_file),
        "{signal_dir}": str(signal.directory.resolve()),
        "{signal}": signal.id,
        "{filename}": step["file"],
        "{file_name}": step["file"],
    }
    result = text
    for placeholder, value in replacements.items():
        result = result.replace(placeholder, value)
    return result


def run_config_check(target: Target, signal: Signal, step: Dict[str, Any]) -> Dict[str, Any]:
    if target.config_check is None:
        raise ObservationError("target has no config_check configuration")
    command: List[str] = [
        _replace_placeholders(part, target, signal, step)
        for part in target.config_check["command"]
    ]
    cwd_value = target.config_check.get("cwd")
    if cwd_value:
        rendered_cwd = _replace_placeholders(cwd_value, target, signal, step)
        cwd_path = Path(rendered_cwd)
        if not cwd_path.is_absolute():
            cwd_path = target.root / cwd_path
        cwd = cwd_path.resolve()
    else:
        cwd = target.root
    try:
        completed = subprocess.run(
            command,
            cwd=str(cwd),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=float(target.config_check["timeout_seconds"]),
            check=False,
        )
    except FileNotFoundError as exc:
        raise ObservationError(f"config check command not found: {command[0]}") from exc
    except subprocess.TimeoutExpired as exc:
        raise ObservationError(
            f"config check timed out after {target.config_check['timeout_seconds']}s"
        ) from exc
    except OSError as exc:
        raise ObservationError(f"failed to run config check command: {exc}") from exc

    stdout = completed.stdout or ""
    stderr = completed.stderr or ""
    return {
        "accepted": completed.returncode == 0,
        "returncode": completed.returncode,
        "stdout": stdout[:MAX_OUTPUT_CHARS],
        "stderr": stderr[:MAX_OUTPUT_CHARS],
    }
