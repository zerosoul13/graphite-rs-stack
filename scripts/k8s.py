#!/usr/bin/env python3
"""Opt-in Kubernetes packaging driver for graphite-rs-stack."""

from __future__ import annotations

import argparse
import json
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
TALOS_OVERLAY = DEPLOY_DIR / "k8s" / "overlays" / "local"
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
STACK_WORKLOADS: tuple[tuple[str, str], ...] = (
    ("statefulset", "clickhouse"),
    ("deployment", "ingest"),
    ("deployment", "carbon-relay"),
    ("deployment", "graphite-api"),
    ("deployment", "graphite-web"),
    ("deployment", "graphite-web-exporter"),
)
WORKLOADS: tuple[tuple[str, str], ...] = STACK_WORKLOADS + (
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


def overlay_for(persist: bool, nodeport: bool, *, talos: bool = False) -> Path:
    if talos:
        if persist or nodeport:
            raise K8sError(
                "--talos applies deploy/k8s/overlays/local (GHCR images, six stack "
                "workloads) and cannot be combined with --persist or --nodeport"
            )
        return TALOS_OVERLAY
    return OVERLAYS[(persist, nodeport)]


def workloads_for(talos: bool) -> tuple[tuple[str, str], ...]:
    return STACK_WORKLOADS if talos else WORKLOADS


def nodes_not_ready() -> list[str]:
    result = run_command(
        kubectl_cmd() + ["get", "nodes", "-o", "json"],
        capture=True,
        check=False,
    )
    if result.returncode != 0:
        detail_lines = (result.stderr or result.stdout or "").strip().splitlines()
        reason = detail_lines[-1] if detail_lines else f"kubectl exited {result.returncode}"
        raise K8sError(
            f"Kubernetes API is not reachable: `kubectl get nodes` failed ({reason}). "
            "Check the active context and API server with `kubectl config current-context` "
            "and `kubectl config view --minify -o jsonpath='{.clusters[0].cluster.server}'`. "
            "For the local Talos cluster, confirm its containers are running "
            "(`docker ps -a --filter name=talos-local`) and that `make deploy-infra` "
            "finished. On WSL2/Docker Desktop the control-plane bridge IP "
            "(10.5.0.2:6443) may not be routable; the Docker-published localhost port "
            "(`docker port talos-local-controlplane-1 6443/tcp`) is the working endpoint. "
            "Run `make kubeconfig` in talos-observability-stack to re-export and validate "
            "the endpoint (it falls back to the published port), then retry. "
            "Set K8S_SKIP_PREFLIGHT=1 to bypass."
        )
    if not result.stdout.strip():
        return []
    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError:
        return []
    not_ready: list[str] = []
    for item in payload.get("items", []):
        metadata = item.get("metadata") or {}
        name = str(metadata.get("name", "<unknown>"))
        conditions = (item.get("status") or {}).get("conditions") or []
        ready = next(
            (
                condition.get("status")
                for condition in conditions
                if condition.get("type") == "Ready"
            ),
            None,
        )
        if ready != "True":
            not_ready.append(name)
    return not_ready


def terminating_pods() -> list[str]:
    result = run_command(
        kubectl_cmd() + ["-n", NAMESPACE, "get", "pods", "-o", "json"],
        capture=True,
        check=False,
    )
    if result.returncode != 0 or not result.stdout.strip():
        return []
    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError:
        return []
    terminating: list[str] = []
    for item in payload.get("items", []):
        metadata = item.get("metadata") or {}
        if metadata.get("deletionTimestamp"):
            node = (item.get("spec") or {}).get("nodeName", "?")
            terminating.append(f"{metadata.get('name', '<unknown>')} (node {node})")
    return terminating


def preflight_cluster() -> None:
    if os.environ.get("K8S_SKIP_PREFLIGHT", "").strip().lower() in ("1", "true", "yes"):
        return
    not_ready = nodes_not_ready()
    if not_ready:
        raise K8sError(
            "cluster node(s) are not Ready: "
            + ", ".join(not_ready)
            + ". New pods will stay Pending and existing pods can stay Terminating, "
            "so rollouts will hang. Check `kubectl get nodes -o wide`, "
            "`kubectl describe node <name>`, and `kubectl get pods -A -o wide`. "
            "For the local Talos cluster, restart/recreate it with "
            "talos-observability-stack (`make deploy-infra` or `make bootstrap`) "
            "and re-export kubeconfig. Set K8S_SKIP_PREFLIGHT=1 to bypass."
        )
    stuck = terminating_pods()
    if stuck:
        print(
            "warning: pod(s) still Terminating in namespace "
            f"{NAMESPACE}: {', '.join(stuck)}. A StatefulSet will not recreate its "
            "pod while the old one is Terminating; if the node is Ready and the pod "
            "stays stuck, inspect it with `kubectl -n graphite describe pod <name>`.",
            file=sys.stderr,
        )


def collect_rollout_diagnostics() -> None:
    print("Rollout did not complete; collecting diagnostics...", file=sys.stderr)
    for label, extra in (
        ("pods", ["-n", NAMESPACE, "get", "pods", "-o", "wide"]),
        ("events", ["-n", NAMESPACE, "get", "events", "--sort-by=.lastTimestamp"]),
    ):
        command = kubectl_cmd() + extra
        result = run_command(command, capture=True, check=False)
        output = (result.stdout or result.stderr or "").strip()
        if not output:
            continue
        if label == "events":
            output = "\n".join(output.splitlines()[-20:])
        print(f"--- {label}: {shlex.join(command)} ---", file=sys.stderr)
        print(output, file=sys.stderr)
    print(
        "Hint: inspect `kubectl -n graphite describe pod <pending-or-terminating-pod>` "
        "and `kubectl get nodes -o wide`.",
        file=sys.stderr,
    )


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


def render_manifests(overlay: Path, *, capture: bool = False) -> str:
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
    if getattr(args, "talos", False):
        flags.append("--talos")
    return " ".join(flags)


def command_render(args: argparse.Namespace) -> int:
    overlay = overlay_for(args.persist, args.nodeport, talos=args.talos)
    render_manifests(overlay)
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
    overlay = overlay_for(args.persist, args.nodeport, talos=args.talos)
    preflight_cluster()
    print(f"Applying namespace {NAMESPACE}...", flush=True)
    ensure_namespace()
    print(f"Applying secret {SECRET_NAME} from local values...", flush=True)
    apply_secret()
    print(f"Applying manifests from {overlay.relative_to(ROOT)}...", flush=True)
    run_command(kubectl_cmd() + ["apply", "-k", str(overlay)])
    if not args.no_wait:
        print("Waiting for workloads to roll out...", flush=True)
        try:
            for kind, name in workloads_for(args.talos):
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
        except K8sError:
            collect_rollout_diagnostics()
            raise
    print("Kubernetes stack applied.")
    if args.talos:
        print(
            "Talos mode applied deploy/k8s/overlays/local (GHCR image digests; six "
            "stack workloads)."
        )
        print(
            "Platform Prometheus/Grafana are owned by talos-observability-stack in "
            "namespace monitoring; run `make k8s-observability-secret` after "
            "monitoring exists to enable the ClickHouse Grafana dashboard."
        )
    elif args.nodeport:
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
    overlay = overlay_for(args.persist, args.nodeport, talos=args.talos)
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
        sub.add_argument(
            "--talos",
            action="store_true",
            help=(
                "apply deploy/k8s/overlays/local (GHCR image digests, six stack "
                "workloads) for a Talos cluster; not combinable with --persist/--nodeport"
            ),
        )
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
