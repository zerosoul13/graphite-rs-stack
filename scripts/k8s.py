#!/usr/bin/env python3
"""Opt-in Kubernetes packaging driver for graphite-rs-stack."""

from __future__ import annotations

import argparse
import os
import re
import secrets
import shlex
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Mapping, Sequence

ROOT = Path(__file__).resolve().parents[1]
DEPLOY_DIR = ROOT / "deploy"
NAMESPACE = "graphite"
SECRET_NAME = "graphite-secrets"
MONITORING_NAMESPACE = "monitoring"
OBSERVABILITY_SECRET_NAME = "clickhouse-grafana"
DEFAULT_SECRETS_FILE = DEPLOY_DIR / "k8s" / ".local-secrets.env"
ROLLOUT_TIMEOUT = "300s"

OVERLAYS: dict[tuple[bool, bool], Path] = {
    (False, False): DEPLOY_DIR,
    (True, False): ROOT / "k8s" / "overlays" / "persist",
    (False, True): ROOT / "k8s" / "overlays" / "nodeport",
    (True, True): ROOT / "k8s" / "overlays" / "persist-nodeport",
}

SECRET_DEFAULTS: dict[str, str] = {
    "CLICKHOUSE_USER": "brownfield",
    "CLICKHOUSE_GRAFANA_USER": "grafana",
    "GRAFANA_ADMIN_USER": "admin",
}
GENERATED_SECRETS: tuple[str, ...] = (
    "CLICKHOUSE_PASSWORD",
    "CLICKHOUSE_GRAFANA_PASSWORD",
    "GRAFANA_ADMIN_PASSWORD",
    "GRAPHITE_SECRET_KEY",
)
SECRET_KEYS: tuple[str, ...] = (
    "CLICKHOUSE_USER",
    "CLICKHOUSE_PASSWORD",
    "CLICKHOUSE_GRAFANA_USER",
    "CLICKHOUSE_GRAFANA_PASSWORD",
    "GRAFANA_ADMIN_USER",
    "GRAFANA_ADMIN_PASSWORD",
    "GRAPHITE_SECRET_KEY",
)
SQL_IDENTIFIER_KEYS: tuple[str, ...] = (
    "CLICKHOUSE_USER",
    "CLICKHOUSE_GRAFANA_USER",
)
WORKLOADS: tuple[tuple[str, str], ...] = (
    ("statefulset", "clickhouse"),
    ("deployment", "ingest"),
    ("deployment", "carbon-relay"),
    ("deployment", "graphite-api"),
    ("deployment", "graphite-web"),
    ("deployment", "graphite-web-exporter"),
    ("deployment", "prometheus"),
    ("deployment", "grafana"),
)
PORT_FORWARDS: tuple[tuple[str, int, int], ...] = (
    ("grafana", 3000, 3000),
    ("graphite-api", 8080, 8080),
    ("graphite-web-exporter", 8000, 8000),
    ("carbon-relay", 2003, 2003),
    ("ingest", 2004, 2004),
    ("prometheus", 9090, 9090),
    ("clickhouse", 8123, 8123),
)
NODEPORT_ACCESS: tuple[tuple[str, int, int], ...] = (
    ("Grafana", 30300, 3000),
    ("Graphite API", 30080, 8080),
    ("Graphite web / exporter", 30000, 8000),
    ("Graphite plaintext ingress (carbon-relay)", 30203, 2003),
    ("Ingest plaintext TCP (direct)", 30213, 2003),
    ("Ingest pickle", 30204, 2004),
    ("Ingest UDP", 30215, 2003),
    ("Prometheus", 30090, 9090),
    ("ClickHouse HTTP", 30123, 8123),
)
IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class K8sError(RuntimeError):
    pass


def kubectl_cmd() -> list[str]:
    raw = os.environ.get("KUBECTL", "kubectl")
    command = shlex.split(raw)
    if not command:
        raise K8sError("KUBECTL must name a kubectl-compatible command")
    return command


def run_command(
    args: Sequence[str],
    *,
    input_text: str | None = None,
    capture: bool = False,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    try:
        result = subprocess.run(
            list(args),
            cwd=str(ROOT),
            input=input_text,
            capture_output=capture,
            text=True,
            check=False,
        )
    except FileNotFoundError as error:
        raise K8sError(
            f"could not run {args[0]!r}; install kubectl or set KUBECTL to its path"
        ) from error
    if check and result.returncode != 0:
        detail = ""
        if capture:
            detail = (result.stderr or result.stdout or "").strip()
        if detail:
            raise K8sError(f"command failed ({result.returncode}): {' '.join(args)}\n{detail}")
        raise K8sError(f"command failed ({result.returncode}): {' '.join(args)}")
    return result


def secrets_file() -> Path:
    configured = os.environ.get("K8S_SECRETS_FILE", "").strip()
    if configured:
        return Path(configured).expanduser().resolve()
    return DEFAULT_SECRETS_FILE


def read_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].lstrip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if key:
            values[key] = value.strip()
    return values


def write_env_file(path: Path, values: Mapping[str, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        dir=str(path.parent),
        prefix=path.name + ".",
        delete=False,
    )
    temporary = Path(handle.name)
    try:
        with handle:
            for key in SECRET_KEYS:
                handle.write(f"{key}={values[key]}\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, 0o600)
        temporary.replace(path)
        os.chmod(path, 0o600)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def validate_secrets(values: Mapping[str, str]) -> None:
    for key in SQL_IDENTIFIER_KEYS:
        value = values.get(key, "")
        if not IDENTIFIER_RE.fullmatch(value):
            raise K8sError(
                f"{key} must be a simple SQL identifier, got {value!r}"
            )
    if not values.get("GRAFANA_ADMIN_USER", ""):
        raise K8sError("GRAFANA_ADMIN_USER must not be empty")
    for key in (
        "CLICKHOUSE_PASSWORD",
        "CLICKHOUSE_GRAFANA_PASSWORD",
        "GRAFANA_ADMIN_PASSWORD",
        "GRAPHITE_SECRET_KEY",
    ):
        value = values.get(key, "")
        if not value:
            raise K8sError(f"{key} must not be empty")
    for key in SECRET_KEYS:
        value = values.get(key, "")
        if any(character in value for character in ("\n", "\r", "\x00")):
            raise K8sError(f"{key} must be a single line")


def ensure_local_secrets() -> tuple[Path, dict[str, str]]:
    path = secrets_file()
    existing = read_env_file(path)
    values: dict[str, str] = {}
    for key in SECRET_KEYS:
        override = os.environ.get(key, "").strip()
        if override:
            values[key] = override
        elif existing.get(key, "").strip():
            values[key] = existing[key].strip()
        elif key in SECRET_DEFAULTS:
            values[key] = SECRET_DEFAULTS[key]
        else:
            values[key] = secrets.token_hex(24)
    validate_secrets(values)
    if not path.is_file() or existing != values:
        write_env_file(path, values)
    else:
        os.chmod(path, 0o600)
    return path, values


def overlay_for(persist: bool, nodeport: bool) -> Path:
    return OVERLAYS[(persist, nodeport)]


def ensure_namespace() -> None:
    run_command(
        kubectl_cmd() + ["apply", "-f", str(DEPLOY_DIR / "k8s" / "base" / "namespace.yaml")]
    )


def apply_secret() -> None:
    path, _values = ensure_local_secrets()
    create = run_command(
        kubectl_cmd()
        + [
            "-n",
            NAMESPACE,
            "create",
            "secret",
            "generic",
            SECRET_NAME,
            f"--from-env-file={path}",
            "--dry-run=client",
            "-o",
            "yaml",
        ],
        capture=True,
    )
    run_command(
        kubectl_cmd() + ["apply", "-f", "-"],
        input_text=create.stdout,
    )


def monitoring_namespace() -> str:
    configured = os.environ.get("MONITORING_NAMESPACE", MONITORING_NAMESPACE).strip()
    return configured or MONITORING_NAMESPACE


def apply_observability_secret() -> None:
    _path, values = ensure_local_secrets()
    descriptor, temporary_name = tempfile.mkstemp(
        prefix="clickhouse-grafana-", suffix=".env"
    )
    os.close(descriptor)
    temporary = Path(temporary_name)
    try:
        os.chmod(temporary, 0o600)
        temporary.write_text(
            f"password={values['CLICKHOUSE_GRAFANA_PASSWORD']}\n",
            encoding="utf-8",
        )
        create = run_command(
            kubectl_cmd()
            + [
                "-n",
                monitoring_namespace(),
                "create",
                "secret",
                "generic",
                OBSERVABILITY_SECRET_NAME,
                f"--from-env-file={temporary}",
                "--dry-run=client",
                "-o",
                "yaml",
            ],
            capture=True,
        )
    finally:
        temporary.unlink(missing_ok=True)
    run_command(
        kubectl_cmd() + ["apply", "-f", "-"],
        input_text=create.stdout,
    )


def render_manifests(persist: bool, nodeport: bool, *, capture: bool = False) -> str:
    overlay = overlay_for(persist, nodeport)
    result = run_command(
        kubectl_cmd() + ["kustomize", str(overlay)],
        capture=True,
    )
    if not capture:
        sys.stdout.write(result.stdout)
    return result.stdout


def selected_args(args: argparse.Namespace) -> str:
    flags: list[str] = []
    if args.persist:
        flags.append("--persist")
    if args.nodeport:
        flags.append("--nodeport")
    return " ".join(flags)


def command_render(args: argparse.Namespace) -> int:
    render_manifests(args.persist, args.nodeport)
    return 0


def command_secrets(_args: argparse.Namespace) -> int:
    path, _values = ensure_local_secrets()
    try:
        shown = path.relative_to(ROOT)
    except ValueError:
        shown = path
    print(f"local secret values ready: {shown} (mode 0600; values not printed)")
    return 0


def command_observability_secret(_args: argparse.Namespace) -> int:
    apply_observability_secret()
    print(
        f"applied secret {OBSERVABILITY_SECRET_NAME} in namespace "
        f"{monitoring_namespace()} (value not printed)"
    )
    return 0


def command_up(args: argparse.Namespace) -> int:
    print(f"Applying namespace {NAMESPACE}...", flush=True)
    ensure_namespace()
    print(f"Applying secret {SECRET_NAME} from local values...", flush=True)
    apply_secret()
    overlay = overlay_for(args.persist, args.nodeport)
    print(f"Applying manifests from {overlay.relative_to(ROOT)}...", flush=True)
    run_command(kubectl_cmd() + ["apply", "-k", str(overlay)])
    if not args.no_wait:
        print("Waiting for workloads to roll out...", flush=True)
        for kind, name in WORKLOADS:
            run_command(
                kubectl_cmd()
                + [
                    "-n",
                    NAMESPACE,
                    "rollout",
                    "status",
                    f"{kind}/{name}",
                    f"--timeout={args.timeout}",
                ]
            )
    print("Kubernetes stack applied.")
    if args.nodeport:
        print("NodePort access (use any node IP):")
        for label, port, service_port in NODEPORT_ACCESS:
            print(f"  {label}: <node-ip>:{port} -> service port {service_port}")
    else:
        print(
            "Access with `make k8s-port-forward` (or use "
            "`make k8s-up K8S_ARGS=\"--nodeport\"` for NodePort services)."
        )
    return 0


def command_down(args: argparse.Namespace) -> int:
    overlay = overlay_for(args.persist, args.nodeport)
    run_command(
        kubectl_cmd() + ["delete", "-k", str(overlay), "--ignore-not-found", "--wait=false"]
    )
    print(f"Deleted Kubernetes resources from {overlay.relative_to(ROOT)}.")
    return 0


def command_status(_args: argparse.Namespace) -> int:
    run_command(
        kubectl_cmd()
        + [
            "-n",
            NAMESPACE,
            "get",
            "pods,services,persistentvolumeclaims",
            "-o",
            "wide",
        ]
    )
    return 0


def command_port_forward(_args: argparse.Namespace) -> int:
    processes: list[tuple[str, subprocess.Popen[bytes]]] = []
    base = kubectl_cmd()
    try:
        for service, local_port, remote_port in PORT_FORWARDS:
            command = base + [
                "-n",
                NAMESPACE,
                "port-forward",
                f"svc/{service}",
                f"{local_port}:{remote_port}",
            ]
            print(f"+ {shlex.join(command)}", flush=True)
            processes.append(
                (
                    service,
                    subprocess.Popen(command, cwd=str(ROOT)),
                )
            )
        while processes:
            for service, process in list(processes):
                returncode = process.poll()
                if returncode is not None:
                    print(
                        f"error: port-forward for {service} exited with status {returncode}",
                        file=sys.stderr,
                    )
                    return returncode or 1
            time.sleep(0.5)
        return 0
    except FileNotFoundError as error:
        raise K8sError(
            f"could not run {base[0]!r}; install kubectl or set KUBECTL to its path"
        ) from error
    except KeyboardInterrupt:
        return 0
    finally:
        for _service, process in processes:
            if process.poll() is None:
                process.terminate()
        for _service, process in processes:
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="k8s.sh",
        description="Opt-in Kubernetes packaging driver for graphite-rs-stack.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    for name in ("render", "up", "down"):
        sub = subparsers.add_parser(name)
        sub.add_argument("--persist", action="store_true")
        sub.add_argument("--nodeport", action="store_true")
        if name == "up":
            sub.add_argument("--no-wait", action="store_true")
            sub.add_argument("--timeout", default=ROLLOUT_TIMEOUT)
        if name == "render":
            sub.set_defaults(func=command_render)
        elif name == "up":
            sub.set_defaults(func=command_up)
        else:
            sub.set_defaults(func=command_down)

    subparsers.add_parser("secrets").set_defaults(func=command_secrets)
    subparsers.add_parser("observability-secret").set_defaults(
        func=command_observability_secret
    )
    subparsers.add_parser("status").set_defaults(func=command_status)
    subparsers.add_parser("port-forward").set_defaults(func=command_port_forward)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
        return int(args.func(args))
    except K8sError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
