#!/usr/bin/env python3
"""Prove the built stack relay image carries the BRO-48 destination config parity.

Regression for DEF-003 (BRO-56): the stack's carbon-relay image was pinned to a
pre-BRO-48 commit, where startup accepted empty destination matcher values
(``prefix=``, ``notPrefix=``, ``sub=``, ``notSub=``, ``regex=``, ``notRegex=``)
and rejected zero numeric options that the pinned carbon-relay-ng v1.5.22
oracle accepts. This script inspects the built
``localhost/brownfield/carbon-relay:local`` image, checks its
``org.opencontainers.image.revision`` label matches the Dockerfile pin, and
launches a container per config case to verify startup accept/reject:

* empty matcher values fail startup like the pinned oracle's tokenizer,
* zero values are accepted for numeric destination options where the oracle
  accepts them (flush, iobuf, connbuf, spoolbuf, spoolmaxbytesperfile,
  spoolsyncevery, spoolsyncperiod, spoolsleep, unspoolsleep),
* ``reconn=0`` fails fast at startup (the deliberate fail-fast replacement for
  the oracle's startup ticker panic).

The same cases are exercised at source level by ``adversarial/corpus/relay.json``
against the oracle binary; this gate proves the *built stack image* matches.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_IMAGE = "localhost/brownfield/carbon-relay:local"
DEFAULT_DOCKERFILE = ROOT / "docker" / "carbon-relay.Dockerfile"
DEFAULT_STARTUP_TIMEOUT = 5.0
PIN_RE = re.compile(r"ARG\s+CARBON_RELAY_REF=([0-9a-f]{40})")

CONFIG_TEMPLATE = """instance = "relay-config-regression"
log_level = "info"
listen_addr = "0.0.0.0:2003"
pickle_addr = ""
spool_dir = "/var/spool/carbon-relay-ng"
validate_order = false

[[route]]
key = "regression"
type = "sendAllMatch"
destinations = ["127.0.0.1:9{option}"]
"""


class RelayConfigRegressionError(RuntimeError):
    pass


@dataclass(frozen=True)
class ConfigCase:
    case_id: str
    description: str
    option: str
    expected_accepted: bool


def _empty_matcher_cases() -> Tuple[ConfigCase, ...]:
    return tuple(
        ConfigCase(
            case_id="empty-matcher-" + option,
            description="Empty destination matcher {option} fails startup".format(
                option=option
            ),
            option=option + "=",
            expected_accepted=False,
        )
        for option in ("prefix", "notPrefix", "sub", "notSub", "regex", "notRegex")
    )


def _zero_option_cases() -> Tuple[ConfigCase, ...]:
    return tuple(
        ConfigCase(
            case_id="zero-" + option,
            description="Zero numeric option {option}=0 is accepted".format(
                option=option
            ),
            option=option + "=0",
            expected_accepted=True,
        )
        for option in (
            "flush",
            "iobuf",
            "connbuf",
            "spoolbuf",
            "spoolmaxbytesperfile",
            "spoolsyncevery",
            "spoolsyncperiod",
            "spoolsleep",
            "unspoolsleep",
        )
    )


CASES: Tuple[ConfigCase, ...] = (
    (
        ConfigCase(
            case_id="reference",
            description="Reference destination config starts and listens",
            option="",
            expected_accepted=True,
        ),
    )
    + _empty_matcher_cases()
    + _zero_option_cases()
    + (
        ConfigCase(
            case_id="reconn-zero",
            description="reconn=0 fails fast at startup",
            option="reconn=0",
            expected_accepted=False,
        ),
    )
)


def _check(
    check_id: str,
    description: str,
    passed: bool,
    expected: Any,
    actual: Any,
    detail: str,
) -> Dict[str, Any]:
    return {
        "id": check_id,
        "description": description,
        "status": "passed" if passed else "failed",
        "expected": expected,
        "actual": actual,
        "detail": detail,
    }


def render_config(case: ConfigCase) -> str:
    option = " " + case.option if case.option else ""
    return CONFIG_TEMPLATE.format(option=option)


def read_dockerfile_pin(path: Path = DEFAULT_DOCKERFILE) -> Optional[str]:
    match = PIN_RE.search(path.read_text(encoding="utf-8"))
    return match.group(1) if match else None


def resolve_engine(explicit: Optional[str]) -> List[str]:
    if explicit:
        return shlex.split(explicit)
    env_engine = os.environ.get("CONTAINER_ENGINE", "").strip()
    if env_engine:
        return shlex.split(env_engine)
    for candidate in ("docker", "podman"):
        if shutil.which(candidate):
            return [candidate]
    raise RelayConfigRegressionError(
        "no container engine found; pass --engine or set CONTAINER_ENGINE"
    )


def _run(command: Sequence[str], timeout: float = 30.0) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(
            list(command),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise RelayConfigRegressionError(
            "failed to run {command}: {error}".format(
                command=" ".join(command), error=error
            )
        ) from error


def free_local_port() -> int:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])
    finally:
        sock.close()


def image_revision(
    engine: Sequence[str], image: str
) -> Tuple[Optional[str], Optional[str]]:
    result = _run(
        list(engine) + ["image", "inspect", image],
        timeout=30.0,
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        return None, detail or "image inspect exited with {code}".format(
            code=result.returncode
        )
    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError as error:
        return None, "could not parse image inspect JSON: {error}".format(error=error)
    if isinstance(payload, list):
        payload = payload[0] if payload else {}
    if not isinstance(payload, dict):
        return None, "unexpected image inspect payload"
    labels: Any = {}
    config = payload.get("Config")
    if isinstance(config, dict) and isinstance(config.get("Labels"), dict):
        labels = config["Labels"]
    if not labels and isinstance(payload.get("Labels"), dict):
        labels = payload["Labels"]
    value = labels.get("org.opencontainers.image.revision") if isinstance(labels, dict) else None
    if not value:
        return None, None
    return str(value), None


def container_run_command(
    engine: Sequence[str],
    name: str,
    config_path: Path,
    image: str,
    host_port: int,
) -> List[str]:
    return list(engine) + [
        "run",
        "--detach",
        "--name",
        name,
        "--publish",
        "127.0.0.1:{host}:2003".format(host=host_port),
        "--volume",
        "{source}:/etc/carbon-relay-ng.ini:ro".format(source=config_path),
        image,
    ]


def container_state(
    engine: Sequence[str], name: str
) -> Tuple[Optional[bool], Optional[int], Optional[str]]:
    result = _run(
        list(engine)
        + ["inspect", "--format", "{{.State.Running}}|{{.State.ExitCode}}", name],
        timeout=15.0,
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        return None, None, detail or "inspect failed"
    text = result.stdout.strip().splitlines()[-1] if result.stdout.strip() else ""
    if "|" not in text:
        return None, None, "unexpected inspect output: {text!r}".format(text=text)
    running_text, code_text = text.split("|", 1)
    running = running_text.strip().lower() == "true"
    try:
        exit_code: Optional[int] = int(code_text.strip())
    except ValueError:
        exit_code = None
    return running, exit_code, None


def container_logs(engine: Sequence[str], name: str, tail: int = 8) -> List[str]:
    try:
        result = _run(
            list(engine) + ["logs", "--tail", str(tail), name], timeout=15.0
        )
    except RelayConfigRegressionError:
        return []
    output = (result.stderr or "") + (result.stdout or "")
    return [line for line in output.strip().splitlines()[-tail:] if line]


def remove_container(engine: Sequence[str], name: str) -> None:
    try:
        _run(list(engine) + ["rm", "--force", name], timeout=30.0)
    except RelayConfigRegressionError:
        return


def _container_name(case_id: str) -> str:
    safe = re.sub(r"[^a-zA-Z0-9_.-]", "-", case_id)
    return "relay-cfg-reg-{pid}-{safe}".format(pid=os.getpid(), safe=safe)[:63]


def _port_reachable(port: int, timeout: float = 0.25) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout):
            return True
    except OSError:
        return False


def run_config_case(
    engine: Sequence[str],
    image: str,
    case: ConfigCase,
    startup_timeout: float = DEFAULT_STARTUP_TIMEOUT,
) -> Dict[str, Any]:
    work = Path(tempfile.mkdtemp(prefix="relay-config-regression-")).resolve()
    try:
        os.chmod(str(work), 0o755)
        config_path = work / "relay.ini"
        config_path.write_text(render_config(case), encoding="utf-8")
        os.chmod(str(config_path), 0o644)
        name = _container_name(case.case_id)
        remove_container(engine, name)
        host_port = free_local_port()
        command = container_run_command(engine, name, config_path, image, host_port)
        start = _run(command, timeout=60.0)
        if start.returncode != 0:
            detail = (start.stderr or start.stdout).strip()
            remove_container(engine, name)
            return {
                "outcome": "start_error",
                "exit_code": None,
                "port_reachable": False,
                "log_tail": [],
                "error": detail or "container run exited with {code}".format(
                    code=start.returncode
                ),
            }
        outcome: Optional[str] = None
        exit_code: Optional[int] = None
        port_reachable = False
        last_error: Optional[str] = None
        deadline = time.monotonic() + startup_timeout
        try:
            while time.monotonic() < deadline:
                running, code, error = container_state(engine, name)
                if error:
                    last_error = error
                    time.sleep(0.05)
                    continue
                if running is False:
                    outcome = "exited"
                    exit_code = code
                    break
                if running is True:
                    if not port_reachable and _port_reachable(host_port):
                        port_reachable = True
                    if port_reachable:
                        # Give the process a moment to stay up after binding.
                        time.sleep(min(0.25, max(0.0, deadline - time.monotonic())))
                        still_running, code, error = container_state(engine, name)
                        if still_running is True:
                            outcome = "running"
                            break
                        if still_running is False:
                            outcome = "exited"
                            exit_code = code
                            break
                        last_error = error or last_error
                    time.sleep(0.05)
            if outcome is None:
                running, code, error = container_state(engine, name)
                if running is True:
                    outcome = "running"
                elif running is False:
                    outcome = "exited"
                    exit_code = code
                else:
                    outcome = "start_error"
                    last_error = error or last_error or "container state unavailable"
            log_tail = container_logs(engine, name)
            observation: Dict[str, Any] = {
                "outcome": outcome,
                "exit_code": exit_code,
                "port_reachable": port_reachable,
                "log_tail": log_tail,
            }
            if last_error:
                observation["error"] = last_error
            return observation
        finally:
            remove_container(engine, name)
    finally:
        shutil.rmtree(str(work), ignore_errors=True)


def evaluate_config_case(case: ConfigCase, observation: Dict[str, Any]) -> Dict[str, Any]:
    outcome = observation.get("outcome")
    exit_code = observation.get("exit_code")
    port_reachable = bool(observation.get("port_reachable"))
    actual_accepted = outcome == "running" and port_reachable
    if case.expected_accepted:
        passed = outcome == "running" and port_reachable
        if passed:
            detail = "container stayed running and accepted TCP connections on the listener"
        elif outcome == "exited":
            detail = "container exited with code {code} instead of starting".format(
                code=exit_code
            )
        elif outcome == "running":
            detail = "container stayed running but the TCP listener was not reachable"
        else:
            detail = observation.get("error") or "container failed to start"
    else:
        passed = (
            outcome == "exited"
            and isinstance(exit_code, int)
            and exit_code != 0
            and not port_reachable
        )
        if passed:
            detail = "container exited with code {code} before accepting connections".format(
                code=exit_code
            )
        elif outcome == "exited":
            detail = "container exited with code {code} instead of rejecting startup".format(
                code=exit_code
            )
        elif outcome == "running":
            detail = "container stayed running (and reachable={reachable}) instead of rejecting startup".format(
                reachable=port_reachable
            )
        else:
            detail = observation.get("error") or "container failed to start"
    actual: Dict[str, Any] = {
        "accepted": actual_accepted,
        "outcome": outcome,
        "exit_code": exit_code,
        "port_reachable": port_reachable,
    }
    if observation.get("log_tail"):
        actual["log_tail"] = observation["log_tail"]
    if observation.get("error"):
        actual["error"] = observation["error"]
    return _check(
        "config:" + case.case_id,
        case.description,
        passed,
        {"accepted": case.expected_accepted},
        actual,
        detail,
    )


def execute_regression(
    engine: Sequence[str],
    image: str,
    expected_revision: str,
    startup_timeout: float = DEFAULT_STARTUP_TIMEOUT,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    observed_revision, revision_error = image_revision(engine, image)
    revision_passed = observed_revision == expected_revision
    if revision_passed:
        revision_detail = "image label org.opencontainers.image.revision matches the Dockerfile pin"
    elif revision_error:
        revision_detail = "could not inspect image label: {error}".format(
            error=revision_error
        )
    else:
        revision_detail = "image label org.opencontainers.image.revision is {actual!r}, expected {expected!r}".format(
            actual=observed_revision, expected=expected_revision
        )
    checks = [
        _check(
            "image-revision",
            "Built relay image revision label matches the Dockerfile pin.",
            revision_passed,
            {"revision": expected_revision},
            {"revision": observed_revision, "error": revision_error},
            revision_detail,
        )
    ]
    for case in CASES:
        observation = run_config_case(engine, image, case, startup_timeout)
        checks.append(evaluate_config_case(case, observation))
    context = {
        "engine": " ".join(engine),
        "image": image,
        "expected_revision": expected_revision,
        "observed_revision": observed_revision,
    }
    return checks, context


def _finish(
    checks: List[Dict[str, Any]],
    context: Dict[str, Any],
    args: argparse.Namespace,
) -> int:
    passed = sum(1 for check in checks if check["status"] == "passed")
    failed = len(checks) - passed
    report = {
        "schema": 1,
        "generated_at": datetime.now(tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "image": context.get("image"),
        "engine": context.get("engine"),
        "expected_revision": context.get("expected_revision"),
        "observed_revision": context.get("observed_revision"),
        "summary": {"total": len(checks), "passed": passed, "failed": failed},
        "checks": checks,
    }
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(
            json.dumps(report, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        for check in checks:
            status = check["status"].upper()
            print("{status:6} {id}: {detail}".format(
                status=status, id=check["id"], detail=check["detail"]
            ))
        print(
            "Summary: {passed} passed, {failed} failed ({total} total)".format(
                passed=passed, failed=failed, total=len(checks)
            )
        )
        if args.report:
            print("Report: {path}".format(path=args.report))
        if failed:
            print(
                "FAIL relay-config-regression: built relay image does not match the "
                "BRO-48 destination config parity edges "
                "(empty matcher rejection, zero numeric options, reconn=0 fail-fast)",
                file=sys.stderr,
            )
    return 0 if failed == 0 else 1


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--engine",
        default=None,
        help="container engine command (default: CONTAINER_ENGINE, then docker, then podman)",
    )
    parser.add_argument("--image", default=DEFAULT_IMAGE)
    parser.add_argument(
        "--expected-revision",
        default=None,
        help="expected commit; defaults to the CARBON_RELAY_REF pin in the Dockerfile",
    )
    parser.add_argument("--dockerfile", type=Path, default=DEFAULT_DOCKERFILE)
    parser.add_argument(
        "--startup-timeout",
        type=float,
        default=DEFAULT_STARTUP_TIMEOUT,
    )
    parser.add_argument("--report", type=Path)
    parser.add_argument("--json", action="store_true")
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    args = _parser().parse_args(argv)
    try:
        expected_revision = args.expected_revision
        if not expected_revision:
            expected_revision = read_dockerfile_pin(args.dockerfile)
        if not expected_revision:
            raise RelayConfigRegressionError(
                "could not read CARBON_RELAY_REF from {path}".format(
                    path=args.dockerfile
                )
            )
        engine = resolve_engine(args.engine)
        checks, context = execute_regression(
            engine, args.image, expected_revision, args.startup_timeout
        )
        return _finish(checks, context, args)
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        print("error: {exc}".format(exc=exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
