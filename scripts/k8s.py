#!/usr/bin/env python3
"""Opt-in Kubernetes packaging driver for graphite-rs-stack."""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import secrets
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Mapping, Sequence

ROOT = Path(__file__).resolve().parents[1]
DEPLOY_DIR = ROOT / "deploy"
TALOS_OVERLAY = DEPLOY_DIR / "k8s" / "overlays" / "local"
NAMESPACE = "graphite"
SECRET_NAME = "graphite-secrets"
MONITORING_NAMESPACE = "monitoring"
OBSERVABILITY_SECRET_NAME = "clickhouse-grafana"
DEFAULT_SECRETS_FILE = DEPLOY_DIR / "k8s" / ".local-secrets.env"
ROLLOUT_TIMEOUT = "300s"
LOCAL_REGISTRY_CONTAINER = "graphite-rs-stack-registry"
LOCAL_REGISTRY_IMAGE = "docker.io/library/registry:2"
LOCAL_REGISTRY_PORT = 5000
LOCAL_REGISTRY_READY_TIMEOUT = 30.0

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
    missing_hint: str | None = None,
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
        hint = missing_hint or "install kubectl or set KUBECTL to its path"
        raise K8sError(f"could not run {args[0]!r}; {hint}") from error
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


def get_nodes_payload() -> dict[str, Any]:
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
        return {"items": []}
    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError:
        return {"items": []}
    return payload if isinstance(payload, dict) else {"items": []}


def nodes_not_ready(payload: Mapping[str, Any] | None = None) -> list[str]:
    if payload is None:
        payload = get_nodes_payload()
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


def preflight_cluster() -> dict[str, Any]:
    payload = get_nodes_payload()
    if os.environ.get("K8S_SKIP_PREFLIGHT", "").strip().lower() in ("1", "true", "yes"):
        return payload
    not_ready = nodes_not_ready(payload)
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
    return payload


def command_argv(raw: str, label: str) -> list[str]:
    command = shlex.split(raw)
    if not command:
        raise K8sError(f"{label} must name a command")
    return command


def selected_image_engine() -> str:
    configured = os.environ.get("K8S_IMAGE_ENGINE", "").strip()
    if configured:
        return configured
    configured = os.environ.get("CONTAINER_ENGINE", "").strip()
    if configured:
        return configured
    for candidate in ("docker", "podman"):
        if shutil.which(candidate):
            return candidate
    return "docker"


def selected_registry_engine() -> str:
    configured = os.environ.get("K8S_REGISTRY_ENGINE", "").strip()
    if configured:
        return configured
    configured = os.environ.get("DOCKER", "").strip()
    if configured:
        return configured
    if shutil.which("docker"):
        return "docker"
    return selected_image_engine()


def talosctl_cmd() -> list[str]:
    raw = os.environ.get("TALOSCTL", "talosctl").strip() or "talosctl"
    return command_argv(raw, "TALOSCTL")


def talos_global_args() -> list[str]:
    args: list[str] = []
    context = os.environ.get("TALOS_CONTEXT", "").strip()
    if context:
        args.extend(["--context", context])
    endpoints = os.environ.get("TALOS_ENDPOINTS", "").strip()
    if endpoints:
        for raw_endpoint in endpoints.split(","):
            endpoint = raw_endpoint.strip()
            if endpoint:
                args.extend(["--endpoints", endpoint])
    return args


def local_image_specs() -> Sequence[Any]:
    module_path = ROOT / "scripts" / "build_local_images.py"
    spec = importlib.util.spec_from_file_location("stack_build_local_images", module_path)
    if spec is None or spec.loader is None:
        raise K8sError(f"could not load local image definitions from {module_path}")
    module = importlib.util.module_from_spec(spec)
    previous = sys.modules.get(spec.name)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        if previous is None:
            sys.modules.pop(spec.name, None)
        else:
            sys.modules[spec.name] = previous
    return module.LOCAL_IMAGES


def node_entries(payload: Mapping[str, Any]) -> list[dict[str, str]]:
    entries: list[dict[str, str]] = []
    for item in payload.get("items", []):
        if not isinstance(item, Mapping):
            continue
        metadata = item.get("metadata") or {}
        status = item.get("status") or {}
        internal_ip = ""
        for address in status.get("addresses") or []:
            if isinstance(address, Mapping) and address.get("type") == "InternalIP":
                internal_ip = str(address.get("address") or "")
                break
        node_info = status.get("nodeInfo") or {}
        entries.append(
            {
                "name": str(metadata.get("name") or ""),
                "internal_ip": internal_ip,
                "os_image": str(node_info.get("osImage") or ""),
            }
        )
    return entries


def is_talos_cluster(payload: Mapping[str, Any]) -> bool:
    override = os.environ.get("K8S_LOCAL_IMAGE_FLOW", "").strip().lower()
    if override in ("1", "true", "yes", "talos", "always"):
        return True
    if override in ("0", "false", "no", "none", "never"):
        return False
    for node in node_entries(payload):
        if "talos" in node["name"].lower() or "talos" in node["os_image"].lower():
            return True
    return False


def port_is_available(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("0.0.0.0", port))
        except OSError:
            return False
    return True


def find_free_port() -> int:
    if port_is_available(LOCAL_REGISTRY_PORT):
        return LOCAL_REGISTRY_PORT
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("0.0.0.0", 0))
        return int(sock.getsockname()[1])


def inspect_container(
    engine: list[str], container: str, *, missing_hint: str
) -> dict[str, Any] | None:
    command = engine + ["inspect", container]
    result = run_command(command, capture=True, check=False, missing_hint=missing_hint)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        lowered = detail.lower()
        if "no such" in lowered or "not found" in lowered:
            return None
        raise K8sError(
            f"could not inspect container {container!r}: {shlex.join(command)}\n{detail}"
        )
    try:
        data = json.loads(result.stdout)
    except json.JSONDecodeError as error:
        raise K8sError(
            f"could not parse container inspect output for {container!r}: {error}"
        ) from error
    if isinstance(data, list):
        return data[0] if data and isinstance(data[0], dict) else None
    return data if isinstance(data, dict) else None


def parse_registry_port(output: str) -> int | None:
    for raw_line in output.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.isdigit():
            return int(line)
        host, separator, port = line.rpartition(":")
        if separator and port.isdigit() and host in ("0.0.0.0", "::", "[::]", ""):
            return int(port)
    return None


def ensure_local_registry(engine: list[str], container: str) -> int:
    missing_hint = "install Docker or set K8S_REGISTRY_ENGINE/DOCKER to its path"
    existing = inspect_container(engine, container, missing_hint=missing_hint)
    if existing is not None:
        state = existing.get("State") or {}
        if not state.get("Running"):
            print(f"Starting existing local registry container {container}...", flush=True)
            run_command(
                engine + ["start", container],
                capture=True,
                missing_hint=missing_hint,
            )
        port_result = run_command(
            engine + ["port", container, "5000/tcp"],
            capture=True,
            check=False,
            missing_hint=missing_hint,
        )
        if port_result.returncode != 0:
            detail = (port_result.stderr or port_result.stdout or "").strip()
            raise K8sError(
                f"could not read published port for local registry container {container!r}: "
                f"{detail or f'exit {port_result.returncode}'}. Remove it with "
                f"`{shlex.join(engine)} rm -f {container}` and rerun."
            )
        port = parse_registry_port(port_result.stdout or "")
        if port is None:
            detail = (port_result.stdout or "").strip()
            raise K8sError(
                f"local registry container {container!r} is not published on all interfaces "
                f"(expected 0.0.0.0:<port>, got {detail!r}). Remove it with "
                f"`{shlex.join(engine)} rm -f {container}` and rerun."
            )
        print(f"Reusing local registry {container} on host port {port}.", flush=True)
        return port

    configured_port = os.environ.get("K8S_REGISTRY_PORT", "").strip()
    if configured_port:
        if not configured_port.isdigit() or not 1 <= int(configured_port) <= 65535:
            raise K8sError(
                f"K8S_REGISTRY_PORT must be a TCP port between 1 and 65535, got {configured_port!r}"
            )
        port = int(configured_port)
    else:
        port = find_free_port()
    image = os.environ.get("K8S_REGISTRY_IMAGE", "").strip() or LOCAL_REGISTRY_IMAGE
    print(
        f"Starting local registry container {container} on host port {port}...",
        flush=True,
    )
    run_command(
        engine
        + [
            "run",
            "-d",
            "--name",
            container,
            "--restart",
            "unless-stopped",
            "-p",
            f"0.0.0.0:{port}:5000",
            image,
        ],
        capture=True,
        missing_hint=missing_hint,
    )
    return port


def detect_registry_host(payload: Mapping[str, Any], engine: list[str]) -> str:
    override = os.environ.get("K8S_REGISTRY_HOST", "").strip()
    if override:
        return override
    missing_hint = "install Docker or set K8S_REGISTRY_ENGINE/DOCKER to its path"
    fallback: str | None = None
    for node in node_entries(payload):
        name = node["name"]
        if not name:
            continue
        result = run_command(
            engine + ["inspect", name],
            capture=True,
            check=False,
            missing_hint=missing_hint,
        )
        if result.returncode != 0:
            continue
        try:
            data = json.loads(result.stdout)
        except json.JSONDecodeError:
            continue
        records = data if isinstance(data, list) else [data]
        for record in records:
            if not isinstance(record, Mapping):
                continue
            networks = (record.get("NetworkSettings") or {}).get("Networks") or {}
            if not isinstance(networks, Mapping):
                continue
            for network in networks.values():
                if not isinstance(network, Mapping):
                    continue
                gateway = str(network.get("Gateway") or "").strip()
                if not gateway:
                    continue
                address = str(network.get("IPAddress") or "").strip()
                if fallback is None:
                    fallback = gateway
                node_ip = node["internal_ip"]
                if (
                    node_ip
                    and address
                    and node_ip.split(".")[:2] == address.split(".")[:2]
                ):
                    return gateway
    if fallback:
        return fallback
    raise K8sError(
        "could not determine the host gateway reachable from the Talos nodes. "
        "Confirm the local Talos Docker containers are running and inspectable "
        "(`docker ps -a --filter name=talos-local`), or set K8S_REGISTRY_HOST to the "
        "host IP reachable from the nodes (for example the Talos Docker network gateway, "
        "usually 10.5.0.1)."
    )


def wait_for_registry(port: int, engine: list[str], container: str) -> None:
    url = f"http://127.0.0.1:{port}/v2/"
    deadline = time.monotonic() + LOCAL_REGISTRY_READY_TIMEOUT
    last_error = "no response"
    while time.monotonic() < deadline:
        try:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(url, timeout=2) as response:
                if response.status == 200:
                    return
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            last_error = str(error)
        time.sleep(0.25)
    logs = run_command(
        engine + ["logs", "--tail", "50", container],
        capture=True,
        check=False,
        missing_hint="install Docker or set K8S_REGISTRY_ENGINE/DOCKER to its path",
    )
    detail = (logs.stdout or logs.stderr or "").strip()
    message = (
        f"local registry container {container!r} did not become ready at {url} "
        f"within {LOCAL_REGISTRY_READY_TIMEOUT:.0f}s: {last_error}"
    )
    if detail:
        message += f"\n--- registry logs ---\n{detail}"
    raise K8sError(message)


def build_local_images(engine_raw: str) -> None:
    if os.environ.get("K8S_SKIP_IMAGE_BUILD", "").strip().lower() in (
        "1",
        "true",
        "yes",
    ):
        print("Skipping local image build (K8S_SKIP_IMAGE_BUILD).", flush=True)
        return
    print(f"Building local images with: {engine_raw}", flush=True)
    try:
        run_command(
            [
                sys.executable,
                str(ROOT / "scripts" / "build_local_images.py"),
                "--engine",
                engine_raw,
            ]
        )
    except K8sError as error:
        raise K8sError(
            f"local image build failed: {error}\n"
            "Hint: fix the build output above and rerun `make k8s-up`; set "
            "K8S_SKIP_IMAGE_BUILD=1 to reuse already-built local images."
        ) from error


def ensure_local_images_present(engine: list[str], engine_raw: str) -> None:
    missing_hint = (
        "install Docker/Podman or set K8S_IMAGE_ENGINE/CONTAINER_ENGINE to its path"
    )
    for image_spec in local_image_specs():
        result = run_command(
            engine + ["image", "inspect", image_spec.image],
            capture=True,
            check=False,
            missing_hint=missing_hint,
        )
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "").strip()
            raise K8sError(
                f"local image {image_spec.image} is missing from {engine_raw!r}: "
                f"{detail or f'exit {result.returncode}'}. Run `make build` or rerun "
                "`make k8s-up` without K8S_SKIP_IMAGE_BUILD=1."
            )


def sync_local_images(engine: list[str], registry_port: int) -> None:
    if os.environ.get("K8S_SKIP_IMAGE_PUSH", "").strip().lower() in ("1", "true", "yes"):
        print("Skipping local registry image push (K8S_SKIP_IMAGE_PUSH).", flush=True)
        return
    missing_hint = (
        "install Docker/Podman or set K8S_IMAGE_ENGINE/CONTAINER_ENGINE to its path"
    )
    for image_spec in local_image_specs():
        image = image_spec.image
        prefix = "localhost/"
        if not image.startswith(prefix):
            raise K8sError(
                f"cannot mirror image {image!r}: expected a localhost/ reference"
            )
        target = f"localhost:{registry_port}/{image[len(prefix):]}"
        print(f"Pushing {image} to {target}...", flush=True)
        run_command(
            engine + ["tag", image, target],
            capture=True,
            missing_hint=missing_hint,
        )
        run_command(
            engine + ["push", target],
            capture=True,
            missing_hint=missing_hint,
        )


def configure_talos_registry_mirror(
    payload: Mapping[str, Any], registry_host: str, registry_port: int
) -> None:
    endpoint = f"http://{registry_host}:{registry_port}"
    talos = talosctl_cmd()
    global_args = talos_global_args()
    missing_hint = (
        "install talosctl (https://talos.dev/install) or set TALOSCTL to its path"
    )
    nodes = [node for node in node_entries(payload) if node["internal_ip"]]
    if not nodes:
        raise K8sError(
            "no Talos node InternalIP addresses were found in `kubectl get nodes -o json`; "
            "cannot configure the local registry mirror."
        )
    for node in nodes:
        node_ip = node["internal_ip"]
        node_name = node["name"] or node_ip
        get_command = talos + global_args + [
            "--nodes",
            node_ip,
            "get",
            "machineconfig",
            "-o",
            "json",
        ]
        result = run_command(
            get_command,
            capture=True,
            check=False,
            missing_hint=missing_hint,
        )
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "").strip()
            raise K8sError(
                f"could not read Talos machine config for node {node_name} ({node_ip}): "
                f"`{shlex.join(get_command)}` failed: {detail or f'exit {result.returncode}'}. "
                "Check the active talosctl context (`talosctl config info`), set "
                "TALOS_CONTEXT/TALOS_ENDPOINTS if needed, and confirm the node is healthy."
            )
        try:
            response = json.loads(result.stdout)
        except json.JSONDecodeError as error:
            raise K8sError(
                f"could not parse Talos machine config JSON for node {node_name} ({node_ip}): {error}"
            ) from error
        if not isinstance(response, Mapping):
            raise K8sError(
                f"unexpected Talos machine config response for node {node_name} ({node_ip})"
            )
        spec = response.get("spec")
        if isinstance(spec, str):
            if endpoint in spec:
                print(
                    f"Talos node {node_name} ({node_ip}) already mirrors "
                    f"localhost to {endpoint}.",
                    flush=True,
                )
                continue
            patch_payload: Any = {
                "machine": {
                    "registries": {
                        "mirrors": {"localhost": {"endpoints": [endpoint]}}
                    }
                }
            }
        else:
            if not isinstance(spec, Mapping):
                if "machine" in response:
                    spec = response
                else:
                    raise K8sError(
                        f"Talos machine config response for node {node_name} ({node_ip}) "
                        "has no spec.machine section"
                    )
            machine = spec.get("machine")
            if not isinstance(machine, Mapping):
                machine = {}
            registries = machine.get("registries")
            if not isinstance(registries, Mapping):
                operations = [
                    {
                        "op": "add",
                        "path": "/machine/registries",
                        "value": {"mirrors": {"localhost": {"endpoints": [endpoint]}}},
                    }
                ]
            else:
                mirrors = registries.get("mirrors")
                if not isinstance(mirrors, Mapping):
                    operations = [
                        {
                            "op": "add",
                            "path": "/machine/registries/mirrors",
                            "value": {"localhost": {"endpoints": [endpoint]}},
                        }
                    ]
                else:
                    mirror = mirrors.get("localhost")
                    if not isinstance(mirror, Mapping):
                        operations = [
                            {
                                "op": "add",
                                "path": "/machine/registries/mirrors/localhost",
                                "value": {"endpoints": [endpoint]},
                            }
                        ]
                    else:
                        existing_endpoints = mirror.get("endpoints")
                        endpoint_list = (
                            [str(item) for item in existing_endpoints]
                            if isinstance(existing_endpoints, list)
                            else []
                        )
                        if endpoint in endpoint_list:
                            print(
                                f"Talos node {node_name} ({node_ip}) already mirrors "
                                f"localhost to {endpoint}.",
                                flush=True,
                            )
                            continue
                        updated_mirror = dict(mirror)
                        updated_mirror["endpoints"] = [
                            endpoint,
                            *[item for item in endpoint_list if item != endpoint],
                        ]
                        operations = [
                            {
                                "op": "add",
                                "path": "/machine/registries/mirrors/localhost",
                                "value": updated_mirror,
                            }
                        ]
            patch_payload = operations
        patch_command = talos + global_args + [
            "--nodes",
            node_ip,
            "patch",
            "machineconfig",
            "--mode=no-reboot",
            "-p",
            json.dumps(patch_payload, separators=(",", ":")),
        ]
        print(
            f"Configuring Talos node {node_name} ({node_ip}) localhost registry mirror "
            f"-> {endpoint}...",
            flush=True,
        )
        try:
            run_command(
                patch_command,
                capture=True,
                missing_hint=missing_hint,
            )
        except K8sError as error:
            raise K8sError(
                f"failed to configure the Talos registry mirror on node {node_name} "
                f"({node_ip}): {error}"
            ) from error


def ensure_talos_local_images(payload: Mapping[str, Any]) -> None:
    print("Preparing local images for Talos nodes via a local registry...", flush=True)
    image_engine_raw = selected_image_engine()
    image_engine = command_argv(image_engine_raw, "K8S_IMAGE_ENGINE")
    registry_engine = command_argv(selected_registry_engine(), "K8S_REGISTRY_ENGINE")
    build_local_images(image_engine_raw)
    ensure_local_images_present(image_engine, image_engine_raw)
    container = (
        os.environ.get("K8S_REGISTRY_CONTAINER", "").strip() or LOCAL_REGISTRY_CONTAINER
    )
    port = ensure_local_registry(registry_engine, container)
    registry_host = detect_registry_host(payload, registry_engine)
    print(
        f"Local registry endpoint for Talos nodes: http://{registry_host}:{port}",
        flush=True,
    )
    wait_for_registry(port, registry_engine, container)
    sync_local_images(image_engine, port)
    configure_talos_registry_mirror(payload, registry_host, port)


def restart_image_pull_backoff_deployments() -> None:
    result = run_command(
        kubectl_cmd() + ["-n", NAMESPACE, "get", "pods", "-o", "json"],
        capture=True,
        check=False,
    )
    if result.returncode != 0 or not result.stdout.strip():
        return
    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError:
        return
    deployments = {
        name for kind, name in WORKLOADS if kind == "deployment"
    }
    affected: dict[str, list[str]] = {}
    for item in payload.get("items", []):
        if not isinstance(item, Mapping):
            continue
        metadata = item.get("metadata") or {}
        pod_name = str(metadata.get("name") or "<unknown>")
        labels = metadata.get("labels") or {}
        deployment = str(labels.get("app.kubernetes.io/name") or "")
        if deployment not in deployments:
            continue
        statuses = []
        status = item.get("status") or {}
        for key in ("initContainerStatuses", "containerStatuses"):
            statuses.extend(status.get(key) or [])
        waiting = False
        for container_status in statuses:
            if not isinstance(container_status, Mapping):
                continue
            state = container_status.get("state") or {}
            waiting_state = state.get("waiting") or {}
            if waiting_state.get("reason") in ("ImagePullBackOff", "ErrImagePull"):
                waiting = True
                break
        if waiting:
            affected.setdefault(deployment, []).append(pod_name)
    for deployment in sorted(affected):
        pods = ", ".join(sorted(affected[deployment]))
        print(
            f"Restarting deployment/{deployment} to recover image pull errors on {pods}...",
            flush=True,
        )
        run_command(
            kubectl_cmd()
            + [
                "-n",
                NAMESPACE,
                "rollout",
                "restart",
                f"deployment/{deployment}",
            ]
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
    nodes_payload = preflight_cluster()
    local_images_prepared = False
    if not args.talos and is_talos_cluster(nodes_payload):
        ensure_talos_local_images(nodes_payload)
        local_images_prepared = True
    print(f"Applying namespace {NAMESPACE}...", flush=True)
    ensure_namespace()
    print(f"Applying secret {SECRET_NAME} from local values...", flush=True)
    apply_secret()
    print(f"Applying manifests from {overlay.relative_to(ROOT)}...", flush=True)
    run_command(kubectl_cmd() + ["apply", "-k", str(overlay)])
    if local_images_prepared and not args.no_wait:
        restart_image_pull_backoff_deployments()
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
