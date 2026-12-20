#!/usr/bin/env python3
"""Run and verify the opt-in Talos + ArgoCD GitOps demo loop.

The default Compose deployment (`make demo`) is unchanged. This helper only
drives the opt-in Kubernetes path described in ``docs/deploy/talos-gitops.md``:

* capture the ArgoCD application, workload, pod image-digest, Prometheus, and
  Grafana state before a change;
* wait for a pushed image change to sync through ArgoCD and roll out;
* verify the loop from before/after evidence;
* plan or execute rollback by reverting the digest commit (preferred GitOps
  rollback, so ArgoCD self-heal converges on the reverted state).

The script uses only the Python standard library and shells out to ``kubectl``
and ``git``. Tests inject a fake command runner and local HTTP servers; no live
cluster is required for the unit tests.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple


DEFAULT_NAMESPACE = "graphite"
DEFAULT_ARGOCD_NAMESPACE = "argocd"
DEFAULT_GRAFANA_DASHBOARDS = (
    "graphite-golden",
    "stack-health",
    "clickhouse-incoming",
    "system-health",
)
DEFAULT_PROMETHEUS_QUERIES = ("up",)
DEFAULT_GRAFANA_USER = "admin"
DEFAULT_GRAFANA_PASSWORD = "admin"
DEFAULT_DIGEST_FILE = "deploy/k8s/overlays/local/images.env"
DEFAULT_OVERLAY_DIR = "deploy/k8s/overlays/local"
EVIDENCE_SCHEMA = 1
POD_DIGEST_PATTERN = re.compile(r"sha256:[0-9a-f]{64}")
SHA_PATTERN = re.compile(r"^[0-9a-f]{7,40}$")


class GitOpsError(RuntimeError):
    """A demo step failed with an actionable message."""


class ToolRunner:
    """Small subprocess wrapper so tests can inject command results."""

    def run(
        self,
        argv: Sequence[str],
        *,
        cwd: Optional[str] = None,
        check: bool = True,
        input_text: Optional[str] = None,
    ) -> subprocess.CompletedProcess:
        completed = subprocess.run(
            list(argv),
            cwd=cwd,
            input=input_text,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
        if check and completed.returncode != 0:
            rendered = " ".join(shlex.quote(part) for part in argv)
            raise GitOpsError(
                "command failed ({}): {}\nstdout:\n{}\nstderr:\n{}".format(
                    completed.returncode,
                    rendered,
                    completed.stdout.strip(),
                    completed.stderr.strip(),
                )
            )
        return completed


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_digest(image_or_image_id: str) -> Optional[str]:
    """Extract an immutable sha256 digest from an image reference or imageID."""

    if not image_or_image_id:
        return None
    match = POD_DIGEST_PATTERN.search(image_or_image_id)
    return match.group(0) if match else None


def image_repository(image_ref: str) -> str:
    """Return the repository part of an image reference without tag/digest."""

    value = (image_ref or "").strip()
    if "@" in value:
        value = value.split("@", 1)[0]
    last_slash = value.rfind("/")
    last_colon = value.rfind(":")
    if last_colon > last_slash:
        value = value[:last_colon]
    return value


def parse_json(stdout: str, *, label: str) -> Any:
    try:
        return json.loads(stdout)
    except json.JSONDecodeError as exc:
        raise GitOpsError(f"{label}: invalid JSON from command: {exc}") from exc


def run_json(
    runner: ToolRunner,
    argv: Sequence[str],
    *,
    label: str,
    cwd: Optional[str] = None,
) -> Any:
    completed = runner.run(argv, cwd=cwd)
    return parse_json(completed.stdout, label=label)


def kubectl_get_json(
    runner: ToolRunner,
    kubectl: Sequence[str],
    *,
    resource: str,
    namespace: Optional[str],
    selector: Optional[str] = None,
) -> Any:
    argv = list(kubectl) + ["get", resource]
    if namespace:
        argv += ["-n", namespace]
    if selector:
        argv += ["-l", selector]
    argv += ["-o", "json"]
    return run_json(runner, argv, label=f"kubectl get {resource}")


def summarize_argocd(payload: Any) -> List[Dict[str, Any]]:
    items = payload.get("items", []) if isinstance(payload, dict) else []
    apps: List[Dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        metadata = item.get("metadata") or {}
        spec = item.get("spec") or {}
        source = spec.get("source") or {}
        destination = spec.get("destination") or {}
        status = item.get("status") or {}
        sync = status.get("sync") or {}
        health = status.get("health") or {}
        operation = status.get("operationState") or {}
        history = status.get("history") or []
        latest_history = history[-1] if history else {}
        apps.append(
            {
                "name": metadata.get("name", ""),
                "namespace": metadata.get("namespace", ""),
                "project": spec.get("project", ""),
                "sync_status": sync.get("status", ""),
                "sync_revision": sync.get("revision", ""),
                "target_revision": source.get("targetRevision", ""),
                "path": source.get("path", ""),
                "health_status": health.get("status", ""),
                "operation_phase": operation.get("phase", ""),
                "destination_namespace": destination.get("namespace", ""),
                "destination_server": destination.get("server", ""),
                "history_id": latest_history.get("id"),
                "history_revision": latest_history.get("revision", ""),
            }
        )
    apps.sort(key=lambda app: app["name"])
    return apps


def app_matches_namespace(app: Dict[str, Any], namespace: str) -> bool:
    destination = app.get("destination_namespace") or ""
    return destination == namespace


def discover_namespace(
    runner: ToolRunner,
    kubectl: Sequence[str],
    argocd_namespace: str,
    *,
    app_name: str = "graphite-stack",
) -> str:
    """Read the stack Application's destination namespace, fallback to default."""

    try:
        payload = kubectl_get_json(
            runner,
            kubectl,
            resource="applications.argoproj.io",
            namespace=argocd_namespace,
        )
    except GitOpsError:
        return DEFAULT_NAMESPACE
    apps = summarize_argocd(payload)
    for app in apps:
        if app.get("name") == app_name and app.get("destination_namespace"):
            return str(app["destination_namespace"])
    for app in apps:
        if (
            app.get("project") == "graphite"
            and app.get("destination_namespace")
        ):
            return str(app["destination_namespace"])
    return DEFAULT_NAMESPACE


def summarize_workloads(payload: Any) -> List[Dict[str, Any]]:
    items = payload.get("items", []) if isinstance(payload, dict) else []
    workloads: List[Dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        metadata = item.get("metadata") or {}
        spec = item.get("spec") or {}
        status = item.get("status") or {}
        desired = int(spec.get("replicas", 0) or 0)
        replicas = int(status.get("replicas", 0) or 0)
        updated = int(status.get("updatedReplicas", 0) or 0)
        ready = int(status.get("readyReplicas", 0) or 0)
        available = int(status.get("availableReplicas", ready) or 0)
        generation = int(metadata.get("generation", 0) or 0)
        observed = int(status.get("observedGeneration", 0) or 0)
        workloads.append(
            {
                "kind": item.get("kind", ""),
                "name": metadata.get("name", ""),
                "desired": desired,
                "replicas": replicas,
                "updated": updated,
                "ready": ready,
                "available": available,
                "generation": generation,
                "observed_generation": observed,
                "complete": (
                    desired > 0
                    and replicas == desired
                    and updated == desired
                    and ready == desired
                    and available == desired
                    and observed >= generation
                ),
            }
        )
    workloads.sort(key=lambda workload: (workload["kind"], workload["name"]))
    return workloads


def summarize_pods(payload: Any) -> List[Dict[str, Any]]:
    items = payload.get("items", []) if isinstance(payload, dict) else []
    containers: List[Dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        metadata = item.get("metadata") or {}
        labels = metadata.get("labels") or {}
        spec = item.get("spec") or {}
        status = item.get("status") or {}
        pod_name = metadata.get("name", "")
        phase = status.get("phase", "")
        spec_containers = {
            str(container.get("name")): container
            for container in (spec.get("containers") or [])
            if isinstance(container, dict)
        }
        statuses = status.get("containerStatuses") or []
        for container_status in statuses:
            if not isinstance(container_status, dict):
                continue
            name = str(container_status.get("name", ""))
            spec_container = spec_containers.get(name, {})
            image = (
                container_status.get("image")
                or spec_container.get("image")
                or ""
            )
            image_id = container_status.get("imageID") or ""
            state = container_status.get("state") or {}
            ready = bool(container_status.get("ready", False))
            app_label = (
                labels.get("app.kubernetes.io/name")
                or labels.get("app")
                or labels.get("k8s-app")
                or ""
            )
            containers.append(
                {
                    "pod": pod_name,
                    "phase": phase,
                    "container": name,
                    "app_label": app_label,
                    "image": image,
                    "image_repository": image_repository(image),
                    "image_id": image_id,
                    "digest": parse_digest(image_id) or parse_digest(image),
                    "ready": ready,
                    "running": "running" in state,
                    "restart_count": int(container_status.get("restartCount", 0) or 0),
                    "started_at": state.get("running", {}).get("startedAt", ""),
                }
            )
    containers.sort(key=lambda entry: (entry["pod"], entry["container"]))
    return containers


def service_containers(
    containers: Iterable[Dict[str, Any]], service: str
) -> List[Dict[str, Any]]:
    matches = [
        container
        for container in containers
        if container.get("container") == service
        or container.get("app_label") == service
    ]
    return sorted(matches, key=lambda entry: entry["pod"])


def service_digests(
    containers: Iterable[Dict[str, Any]], service: str
) -> List[str]:
    digests = {
        str(container.get("digest"))
        for container in service_containers(containers, service)
        if container.get("digest")
    }
    return sorted(digests)


def service_rollout_complete(
    containers: Iterable[Dict[str, Any]],
    workloads: Iterable[Dict[str, Any]],
    service: str,
) -> bool:
    matched = service_containers(containers, service)
    if not matched:
        return False
    if not all(
        container.get("phase") == "Running"
        and container.get("ready") is True
        and container.get("running") is True
        for container in matched
    ):
        return False
    relevant_workloads = [
        workload
        for workload in workloads
        if workload.get("name") == service
        or workload.get("name", "").startswith(service + "-")
    ]
    if relevant_workloads and not all(
        workload.get("complete") for workload in relevant_workloads
    ):
        return False
    return True


def argocd_apps_for_namespace(
    apps: Iterable[Dict[str, Any]], namespace: str
) -> List[Dict[str, Any]]:
    return [app for app in apps if app_matches_namespace(app, namespace)]


def argocd_synced_healthy(apps: Iterable[Dict[str, Any]], namespace: str) -> bool:
    relevant = argocd_apps_for_namespace(apps, namespace)
    if not relevant:
        return False
    return all(
        app.get("sync_status") == "Synced"
        and app.get("health_status") == "Healthy"
        for app in relevant
    )


def argocd_revisions(apps: Iterable[Dict[str, Any]], namespace: str) -> List[str]:
    return sorted(
        {
            str(app.get("sync_revision"))
            for app in argocd_apps_for_namespace(apps, namespace)
            if app.get("sync_revision")
        }
    )


def http_get_json(
    url: str,
    *,
    timeout: float = 10.0,
    auth: Optional[Tuple[str, str]] = None,
) -> Tuple[Optional[Any], Optional[str]]:
    headers = {"Accept": "application/json"}
    if auth is not None:
        token = base64.b64encode(
            "{}:{}".format(auth[0], auth[1]).encode("utf-8")
        ).decode("ascii")
        headers["Authorization"] = "Basic " + token
    request = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read().decode("utf-8")
        try:
            return json.loads(body), None
        except json.JSONDecodeError as exc:
            return None, f"invalid JSON from {url}: {exc}"
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return None, f"{url}: {exc}"


def capture_prometheus(
    base_url: str,
    queries: Sequence[str],
    *,
    timeout: float = 10.0,
) -> Dict[str, Any]:
    result: Dict[str, Any] = {"url": base_url, "queries": {}, "errors": []}
    for query in queries:
        params = urllib.parse.urlencode({"query": query})
        url = base_url.rstrip("/") + "/api/v1/query?" + params
        payload, error = http_get_json(url, timeout=timeout)
        if error:
            result["errors"].append(error)
            result["queries"][query] = {"status": "error", "error": error}
            continue
        status = payload.get("status") if isinstance(payload, dict) else None
        data = payload.get("data") if isinstance(payload, dict) else None
        series = data.get("result", []) if isinstance(data, dict) else []
        result["queries"][query] = {
            "status": status,
            "series_count": len(series),
            "series": [
                {
                    "metric": item.get("metric", {}),
                    "value": item.get("value", [None, None])[1],
                }
                for item in series[:50]
                if isinstance(item, dict)
            ],
        }
    return result


def capture_grafana(
    base_url: str,
    dashboards: Sequence[str],
    *,
    auth: Tuple[str, str] = (DEFAULT_GRAFANA_USER, DEFAULT_GRAFANA_PASSWORD),
    timeout: float = 10.0,
) -> Dict[str, Any]:
    url = base_url.rstrip("/") + "/api/search?type=dash-db"
    payload, error = http_get_json(url, timeout=timeout, auth=auth)
    result: Dict[str, Any] = {
        "url": base_url,
        "dashboards": {},
        "errors": [],
    }
    if error:
        result["errors"].append(error)
        return result
    found: Dict[str, Dict[str, Any]] = {}
    for item in payload if isinstance(payload, list) else []:
        if not isinstance(item, dict):
            continue
        uid = str(item.get("uid", ""))
        if uid:
            found[uid] = {
                "title": item.get("title", ""),
                "url": item.get("url", ""),
                "folderTitle": item.get("folderTitle", ""),
            }
    for uid in dashboards:
        result["dashboards"][uid] = found.get(uid, {"missing": True})
    return result


def capture_git_state(
    runner: ToolRunner,
    gitops_repo: Optional[str],
    digest_file: Optional[str],
) -> Dict[str, Any]:
    state: Dict[str, Any] = {
        "repo": gitops_repo,
        "digest_file": digest_file,
        "head": None,
        "digest_commit": None,
        "digest_commit_subject": None,
        "errors": [],
    }
    if not gitops_repo:
        return state
    repo_path = Path(gitops_repo)
    if not (repo_path / ".git").exists() and not (repo_path / ".git").is_file():
        state["errors"].append(f"not a git repository: {gitops_repo}")
        return state
    head = runner.run(["git", "-C", gitops_repo, "rev-parse", "HEAD"], check=False)
    if head.returncode == 0:
        state["head"] = head.stdout.strip()
    else:
        state["errors"].append(head.stderr.strip() or "git rev-parse failed")
    if digest_file:
        log = runner.run(
            [
                "git",
                "-C",
                gitops_repo,
                "log",
                "-1",
                "--format=%H%x00%s",
                "--",
                digest_file,
            ],
            check=False,
        )
        if log.returncode == 0 and log.stdout.strip():
            parts = log.stdout.strip().split("\x00", 1)
            state["digest_commit"] = parts[0]
            state["digest_commit_subject"] = parts[1] if len(parts) > 1 else ""
        elif log.returncode != 0:
            state["errors"].append(log.stderr.strip() or "git log failed")
    return state


def capture_snapshot(
    *,
    runner: ToolRunner,
    kubectl: Sequence[str],
    namespace: str,
    argocd_namespace: str,
    prometheus_url: Optional[str] = None,
    prometheus_queries: Sequence[str] = DEFAULT_PROMETHEUS_QUERIES,
    grafana_url: Optional[str] = None,
    grafana_dashboards: Sequence[str] = DEFAULT_GRAFANA_DASHBOARDS,
    grafana_auth: Tuple[str, str] = (
        DEFAULT_GRAFANA_USER,
        DEFAULT_GRAFANA_PASSWORD,
    ),
    gitops_repo: Optional[str] = None,
    digest_file: Optional[str] = None,
    http_timeout: float = 10.0,
) -> Dict[str, Any]:
    apps_payload = kubectl_get_json(
        runner,
        kubectl,
        resource="applications.argoproj.io",
        namespace=argocd_namespace,
    )
    pods_payload = kubectl_get_json(
        runner, kubectl, resource="pods", namespace=namespace
    )
    workloads_payload = kubectl_get_json(
        runner, kubectl, resource="deployments,statefulsets", namespace=namespace
    )
    snapshot: Dict[str, Any] = {
        "schema": EVIDENCE_SCHEMA,
        "kind": "gitops-snapshot",
        "captured_at": utc_now(),
        "namespace": namespace,
        "argocd_namespace": argocd_namespace,
        "argocd": summarize_argocd(apps_payload),
        "workloads": summarize_workloads(workloads_payload),
        "containers": summarize_pods(pods_payload),
        "git": capture_git_state(runner, gitops_repo, digest_file),
    }
    if prometheus_url:
        snapshot["prometheus"] = capture_prometheus(
            prometheus_url, prometheus_queries, timeout=http_timeout
        )
    if grafana_url:
        snapshot["grafana"] = capture_grafana(
            grafana_url,
            grafana_dashboards,
            auth=grafana_auth,
            timeout=http_timeout,
        )
    return snapshot


def observability_checks(snapshot: Dict[str, Any]) -> List[Dict[str, Any]]:
    checks: List[Dict[str, Any]] = []
    prometheus = snapshot.get("prometheus")
    if not isinstance(prometheus, dict) or not prometheus.get("queries"):
        checks.append(
            {
                "id": "prometheus-evidence",
                "status": "failed",
                "detail": "Prometheus evidence was not captured",
            }
        )
    else:
        errors = prometheus.get("errors") or []
        up = prometheus.get("queries", {}).get("up", {})
        ok = not errors and up.get("status") == "success" and up.get("series_count", 0) > 0
        checks.append(
            {
                "id": "prometheus-evidence",
                "status": "passed" if ok else "failed",
                "detail": (
                    f"up series={up.get('series_count', 0)}, "
                    f"errors={len(errors)}"
                ),
            }
        )
    grafana = snapshot.get("grafana")
    if not isinstance(grafana, dict) or not grafana.get("dashboards"):
        checks.append(
            {
                "id": "grafana-dashboards",
                "status": "failed",
                "detail": "Grafana dashboard evidence was not captured",
            }
        )
    else:
        dashboards = grafana.get("dashboards") or {}
        missing = sorted(
            uid
            for uid, info in dashboards.items()
            if not isinstance(info, dict) or info.get("missing")
        )
        errors = grafana.get("errors") or []
        ok = not errors and not missing
        checks.append(
            {
                "id": "grafana-dashboards",
                "status": "passed" if ok else "failed",
                "detail": (
                    "dashboards present" if ok else
                    f"missing={missing}, errors={errors}"
                ),
            }
        )
    return checks


def evaluate_loop(
    before: Dict[str, Any],
    after: Dict[str, Any],
    *,
    service: str,
    expect_revision: Optional[str] = None,
) -> Dict[str, Any]:
    checks: List[Dict[str, Any]] = []
    before_containers = before.get("containers") or []
    after_containers = after.get("containers") or []
    before_digests = service_digests(before_containers, service)
    after_digests = service_digests(after_containers, service)
    changed = (
        bool(after_digests)
        and bool(set(after_digests) - set(before_digests))
        and not bool(set(after_digests) & set(before_digests))
    )
    checks.append(
        {
            "id": "image-digest-changed",
            "status": "passed" if changed else "failed",
            "detail": f"before={before_digests} after={after_digests}",
        }
    )

    rollout_ok = service_rollout_complete(
        after_containers, after.get("workloads") or [], service
    )
    checks.append(
        {
            "id": "rollout-complete",
            "status": "passed" if rollout_ok else "failed",
            "detail": (
                f"{len(service_containers(after_containers, service))} ready "
                f"pod container(s) for {service}"
            ),
        }
    )

    apps = after.get("argocd") or []
    synced = argocd_synced_healthy(apps, after.get("namespace", DEFAULT_NAMESPACE))
    checks.append(
        {
            "id": "argocd-synced-healthy",
            "status": "passed" if synced else "failed",
            "detail": "; ".join(
                "{}={}/{}".format(
                    app.get("name"),
                    app.get("sync_status"),
                    app.get("health_status"),
                )
                for app in argocd_apps_for_namespace(
                    apps, after.get("namespace", DEFAULT_NAMESPACE)
                )
            ) or "no ArgoCD applications target the namespace",
        }
    )

    before_revisions = argocd_revisions(
        before.get("argocd") or [],
        before.get("namespace", DEFAULT_NAMESPACE),
    )
    after_revisions = argocd_revisions(
        apps, after.get("namespace", DEFAULT_NAMESPACE)
    )
    if expect_revision:
        revision_changed = any(
            revision.startswith(expect_revision)
            or expect_revision.startswith(revision)
            for revision in after_revisions
        )
        revision_detail = f"expected={expect_revision} after={after_revisions}"
    else:
        revision_changed = bool(after_revisions) and bool(
            set(after_revisions) - set(before_revisions)
        )
        revision_detail = f"before={before_revisions} after={after_revisions}"
    checks.append(
        {
            "id": "argocd-revision-updated",
            "status": "passed" if revision_changed else "failed",
            "detail": revision_detail,
        }
    )
    checks.extend(observability_checks(after))
    passed = all(check["status"] == "passed" for check in checks)
    return {
        "schema": EVIDENCE_SCHEMA,
        "kind": "gitops-loop-verification",
        "service": service,
        "generated_at": utc_now(),
        "status": "passed" if passed else "failed",
        "checks": checks,
        "before": {
            "captured_at": before.get("captured_at"),
            "digests": before_digests,
            "revisions": before_revisions,
        },
        "after": {
            "captured_at": after.get("captured_at"),
            "digests": after_digests,
            "revisions": after_revisions,
        },
    }


def evaluate_rollback(
    before: Dict[str, Any],
    after_change: Dict[str, Any],
    after_rollback: Dict[str, Any],
    *,
    service: str,
) -> Dict[str, Any]:
    before_digests = service_digests(before.get("containers") or [], service)
    changed_digests = service_digests(
        after_change.get("containers") or [], service
    )
    rolled_back_digests = service_digests(
        after_rollback.get("containers") or [], service
    )
    checks: List[Dict[str, Any]] = []

    changed = bool(changed_digests) and bool(
        set(changed_digests) - set(before_digests)
    )
    checks.append(
        {
            "id": "rollback-target-was-rolled-out",
            "status": "passed" if changed else "failed",
            "detail": f"baseline={before_digests} changed={changed_digests}",
        }
    )

    restored = (
        bool(before_digests)
        and bool(rolled_back_digests)
        and bool(set(rolled_back_digests) & set(before_digests))
        and not bool(set(rolled_back_digests) - set(before_digests))
    )
    checks.append(
        {
            "id": "digest-restored",
            "status": "passed" if restored else "failed",
            "detail": (
                f"baseline={before_digests} rolled_back="
                f"{rolled_back_digests}"
            ),
        }
    )

    rollout_ok = service_rollout_complete(
        after_rollback.get("containers") or [],
        after_rollback.get("workloads") or [],
        service,
    )
    checks.append(
        {
            "id": "rollback-rollout-complete",
            "status": "passed" if rollout_ok else "failed",
            "detail": f"ready pods for {service} after rollback",
        }
    )

    synced = argocd_synced_healthy(
        after_rollback.get("argocd") or [],
        after_rollback.get("namespace", DEFAULT_NAMESPACE),
    )
    checks.append(
        {
            "id": "argocd-synced-healthy",
            "status": "passed" if synced else "failed",
            "detail": "ArgoCD apps targeting the namespace are Synced/Healthy",
        }
    )
    namespace = after_rollback.get("namespace", DEFAULT_NAMESPACE)
    changed_revisions = argocd_revisions(
        after_change.get("argocd") or [], namespace
    )
    rolled_revisions = argocd_revisions(
        after_rollback.get("argocd") or [], namespace
    )
    revision_updated = bool(rolled_revisions) and bool(
        set(rolled_revisions) - set(changed_revisions)
    )
    checks.append(
        {
            "id": "argocd-revision-updated",
            "status": "passed" if revision_updated else "failed",
            "detail": (
                f"changed={changed_revisions} rolled_back={rolled_revisions}"
            ),
        }
    )
    checks.extend(observability_checks(after_rollback))
    passed = all(check["status"] == "passed" for check in checks)
    return {
        "schema": EVIDENCE_SCHEMA,
        "kind": "gitops-rollback-verification",
        "service": service,
        "generated_at": utc_now(),
        "status": "passed" if passed else "failed",
        "checks": checks,
        "baseline_digests": before_digests,
        "changed_digests": changed_digests,
        "rolled_back_digests": rolled_back_digests,
    }


def loop_ready(
    baseline: Dict[str, Any],
    current: Dict[str, Any],
    *,
    service: str,
    expect_revision: Optional[str] = None,
) -> Tuple[bool, Dict[str, Any]]:
    verification = evaluate_loop(
        baseline,
        current,
        service=service,
        expect_revision=expect_revision,
    )
    cluster_check_ids = {
        "image-digest-changed",
        "rollout-complete",
        "argocd-synced-healthy",
        "argocd-revision-updated",
    }
    cluster_ok = all(
        check["status"] == "passed"
        for check in verification["checks"]
        if check["id"] in cluster_check_ids
    )
    return cluster_ok, verification


def preflight_checks(
    *,
    runner: ToolRunner,
    kubectl: Sequence[str],
    namespace: str,
    argocd_namespace: str,
    gitops_repo: Optional[str],
    digest_file: Optional[str] = None,
    which: Callable[[str], Optional[str]] = shutil.which,
) -> Dict[str, Any]:
    checks: List[Dict[str, Any]] = []
    for tool in ("kubectl", "git"):
        found_path = which(tool)
        checks.append(
            {
                "id": f"tool-{tool}",
                "status": "passed" if found_path else "failed",
                "detail": found_path or f"{tool} not found on PATH",
            }
        )
    try:
        ns_payload = run_json(
            runner,
            list(kubectl) + ["get", "namespace", namespace, "-o", "json"],
            label="kubectl get namespace",
        )
        ns_name = ((ns_payload or {}).get("metadata") or {}).get("name")
        checks.append(
            {
                "id": "namespace",
                "status": "passed" if ns_name == namespace else "failed",
                "detail": f"namespace={ns_name or 'missing'}",
            }
        )
    except GitOpsError as exc:
        checks.append(
            {"id": "namespace", "status": "failed", "detail": str(exc)}
        )
    try:
        apps_payload = kubectl_get_json(
            runner,
            kubectl,
            resource="applications.argoproj.io",
            namespace=argocd_namespace,
        )
        apps = summarize_argocd(apps_payload)
        relevant = argocd_apps_for_namespace(apps, namespace)
        checks.append(
            {
                "id": "argocd-apps",
                "status": "passed" if relevant else "failed",
                "detail": (
                    "apps targeting {}: {}".format(
                        namespace, [app["name"] for app in relevant]
                    )
                    if relevant else
                    f"no ArgoCD applications target namespace {namespace} "
                    f"(found {[app['name'] for app in apps]})"
                ),
            }
        )
    except GitOpsError as exc:
        checks.append(
            {"id": "argocd-apps", "status": "failed", "detail": str(exc)}
        )
    if gitops_repo:
        git_state = capture_git_state(runner, gitops_repo, None)
        ok = bool(git_state.get("head")) and not git_state.get("errors")
        checks.append(
            {
                "id": "gitops-repo",
                "status": "passed" if ok else "failed",
                "detail": (
                    f"HEAD={git_state.get('head')}"
                    if ok else
                    "; ".join(git_state.get("errors") or ["missing HEAD"])
                ),
            }
        )
        contract_ok = ok
        contract_errors: List[str] = []
        if not ok and not git_state.get("head"):
            contract_errors.extend(git_state.get("errors") or ["missing HEAD"])
        overlay_path = Path(gitops_repo) / DEFAULT_OVERLAY_DIR / "kustomization.yaml"
        if not overlay_path.is_file():
            contract_ok = False
            contract_errors.append(
                f"missing overlay {DEFAULT_OVERLAY_DIR}/kustomization.yaml"
            )
        if digest_file:
            digest_path = Path(gitops_repo) / digest_file
            if not digest_path.is_file():
                contract_ok = False
                contract_errors.append(f"missing digest file {digest_file}")
            elif not any(
                line.strip() and not line.lstrip().startswith("#")
                for line in digest_path.read_text(encoding="utf-8").splitlines()
            ):
                contract_ok = False
                contract_errors.append(f"empty digest file {digest_file}")
        checks.append(
            {
                "id": "gitops-contract",
                "status": "passed" if contract_ok else "failed",
                "detail": (
                    f"overlay={DEFAULT_OVERLAY_DIR} digest_file={digest_file or 'n/a'}"
                    if contract_ok else
                    "; ".join(contract_errors)
                ),
            }
        )
    passed = all(check["status"] == "passed" for check in checks)
    return {
        "schema": EVIDENCE_SCHEMA,
        "kind": "gitops-preflight",
        "generated_at": utc_now(),
        "status": "passed" if passed else "failed",
        "checks": checks,
    }


def refresh_gitops_repo(runner: ToolRunner, gitops_repo: str) -> List[str]:
    """Fetch origin/main and fast-forward the clean local clone if possible."""

    notes: List[str] = []
    fetch = runner.run(
        ["git", "-C", gitops_repo, "fetch", "origin", "main"], check=False
    )
    if fetch.returncode != 0:
        notes.append("git fetch failed: " + fetch.stderr.strip())
        return notes
    status = runner.run(
        ["git", "-C", gitops_repo, "status", "--porcelain"], check=False
    )
    if status.returncode != 0 or status.stdout.strip():
        notes.append("git working tree is dirty; skipped fast-forward")
        return notes
    merge = runner.run(
        ["git", "-C", gitops_repo, "merge", "--ff-only", "origin/main"],
        check=False,
    )
    if merge.returncode != 0:
        notes.append("git fast-forward failed: " + merge.stderr.strip())
    return notes


def digest_commit_for_rollback(
    runner: ToolRunner,
    gitops_repo: str,
    digest_file: str,
    *,
    commit: Optional[str] = None,
) -> Dict[str, Any]:
    if commit:
        resolved = commit
        subject = ""
        show = runner.run(
            [
                "git",
                "-C",
                gitops_repo,
                "show",
                "-s",
                "--format=%H%x00%s",
                commit,
            ],
            check=False,
        )
        if show.returncode == 0 and show.stdout.strip():
            parts = show.stdout.strip().split("\x00", 1)
            resolved = parts[0]
            subject = parts[1] if len(parts) > 1 else ""
    else:
        log = runner.run(
            [
                "git",
                "-C",
                gitops_repo,
                "log",
                "-1",
                "--format=%H%x00%s",
                "--",
                digest_file,
            ],
            check=False,
        )
        if log.returncode != 0 or not log.stdout.strip():
            raise GitOpsError(
                "could not find a commit touching {} in {}: {}".format(
                    digest_file, gitops_repo, log.stderr.strip()
                )
            )
        parts = log.stdout.strip().split("\x00", 1)
        resolved = parts[0]
        subject = parts[1] if len(parts) > 1 else ""
    if not SHA_PATTERN.match(resolved):
        raise GitOpsError(f"not a commit SHA: {resolved!r}")
    status = runner.run(
        ["git", "-C", gitops_repo, "status", "--porcelain"], check=False
    )
    dirty = bool(status.stdout.strip()) if status.returncode == 0 else True
    return {
        "repo": gitops_repo,
        "digest_file": digest_file,
        "commit": resolved,
        "subject": subject,
        "working_tree_dirty": dirty,
        "command": ["git", "-C", gitops_repo, "revert", "--no-edit", resolved],
        "push_command": ["git", "-C", gitops_repo, "push", "origin", "HEAD:main"],
    }


def render_markdown_report(report: Dict[str, Any]) -> str:
    lines = [
        f"# GitOps demo evidence — {report.get('kind', 'report')}",
        "",
        f"- Status: **{str(report.get('status', 'unknown')).upper()}**",
        f"- Generated: `{report.get('generated_at', '')}`",
        f"- Service: `{report.get('service', '')}`",
        "",
        "| Check | Status | Detail |",
        "| --- | --- | --- |",
    ]
    for check in report.get("checks", []):
        detail = str(check.get("detail", "")).replace("|", "\\|")
        lines.append(
            f"| `{check.get('id')}` | `{check.get('status')}` | {detail} |"
        )
    lines.append("")
    return "\n".join(lines)


def write_report(report: Dict[str, Any], output: Path) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    markdown = output.with_suffix(".md")
    markdown.write_text(render_markdown_report(report), encoding="utf-8")


def load_json_file(path: str) -> Dict[str, Any]:
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise GitOpsError(f"{path}: expected a JSON object")
    return payload


def parse_service_digests(values: Sequence[str]) -> Dict[str, str]:
    parsed: Dict[str, str] = {}
    for value in values:
        if "=" not in value:
            raise GitOpsError(f"expected service=sha256:..., got {value!r}")
        service, digest = value.split("=", 1)
        parsed[service.strip()] = digest.strip()
    return parsed


def parse_kubectl(value: str) -> List[str]:
    return shlex.split(value) if value else ["kubectl"]


def wait_for_loop(
    *,
    runner: ToolRunner,
    kubectl: Sequence[str],
    namespace: str,
    argocd_namespace: str,
    service: str,
    baseline: Dict[str, Any],
    prometheus_url: Optional[str],
    prometheus_queries: Sequence[str],
    grafana_url: Optional[str],
    grafana_dashboards: Sequence[str],
    grafana_auth: Tuple[str, str],
    gitops_repo: Optional[str],
    digest_file: Optional[str],
    expect_revision: Optional[str],
    timeout: float,
    interval: float,
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    deadline = time.monotonic() + timeout
    last_snapshot: Optional[Dict[str, Any]] = None
    last_verification: Optional[Dict[str, Any]] = None
    while True:
        snapshot = capture_snapshot(
            runner=runner,
            kubectl=kubectl,
            namespace=namespace,
            argocd_namespace=argocd_namespace,
            prometheus_url=prometheus_url,
            prometheus_queries=prometheus_queries,
            grafana_url=grafana_url,
            grafana_dashboards=grafana_dashboards,
            grafana_auth=grafana_auth,
            gitops_repo=gitops_repo,
            digest_file=digest_file,
        )
        ready, verification = loop_ready(
            baseline,
            snapshot,
            service=service,
            expect_revision=expect_revision,
        )
        last_snapshot = snapshot
        last_verification = verification
        if ready:
            # Observability evidence is verified after the rollout is stable.
            final = evaluate_loop(
                baseline,
                snapshot,
                service=service,
                expect_revision=expect_revision,
            )
            if final["status"] == "passed":
                return snapshot, final
            last_verification = final
        if time.monotonic() >= deadline:
            assert last_snapshot is not None and last_verification is not None
            return last_snapshot, last_verification
        time.sleep(interval)


def wait_for_rollback(
    *,
    runner: ToolRunner,
    kubectl: Sequence[str],
    namespace: str,
    argocd_namespace: str,
    service: str,
    baseline: Dict[str, Any],
    after_change: Dict[str, Any],
    prometheus_url: Optional[str],
    prometheus_queries: Sequence[str],
    grafana_url: Optional[str],
    grafana_dashboards: Sequence[str],
    grafana_auth: Tuple[str, str],
    gitops_repo: Optional[str],
    digest_file: Optional[str],
    timeout: float,
    interval: float,
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    deadline = time.monotonic() + timeout
    last_snapshot: Optional[Dict[str, Any]] = None
    last_verification: Optional[Dict[str, Any]] = None
    while True:
        snapshot = capture_snapshot(
            runner=runner,
            kubectl=kubectl,
            namespace=namespace,
            argocd_namespace=argocd_namespace,
            prometheus_url=prometheus_url,
            prometheus_queries=prometheus_queries,
            grafana_url=grafana_url,
            grafana_dashboards=grafana_dashboards,
            grafana_auth=grafana_auth,
            gitops_repo=gitops_repo,
            digest_file=digest_file,
        )
        verification = evaluate_rollback(
            baseline, after_change, snapshot, service=service
        )
        last_snapshot = snapshot
        last_verification = verification
        if verification["status"] == "passed":
            return snapshot, verification
        if time.monotonic() >= deadline:
            assert last_snapshot is not None and last_verification is not None
            return last_snapshot, last_verification
        time.sleep(interval)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run and verify the opt-in Talos + ArgoCD GitOps demo loop."
    )
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--kubectl", default="kubectl", help="kubectl command")
    common.add_argument(
        "--namespace",
        default=None,
        help="target namespace (default: discover from the graphite-stack ArgoCD Application)",
    )
    common.add_argument("--argocd-namespace", default=DEFAULT_ARGOCD_NAMESPACE)
    common.add_argument("--service", required=True, help="container/service name")
    common.add_argument("--prometheus-url", default="http://127.0.0.1:9090")
    common.add_argument("--prometheus-query", action="append", default=[])
    common.add_argument("--grafana-url", default="http://127.0.0.1:3000")
    common.add_argument(
        "--grafana-dashboard", action="append", default=[]
    )
    common.add_argument("--grafana-user", default=DEFAULT_GRAFANA_USER)
    common.add_argument("--grafana-password", default=DEFAULT_GRAFANA_PASSWORD)
    common.add_argument("--gitops-repo")
    common.add_argument("--digest-file", default=DEFAULT_DIGEST_FILE)

    sub = parser.add_subparsers(dest="command", required=True)

    preflight = sub.add_parser("preflight", parents=[common])
    preflight.add_argument("--output")

    capture = sub.add_parser("capture", parents=[common])
    capture.add_argument("--output", required=True)

    verify = sub.add_parser("verify-loop", parents=[common])
    verify.add_argument("--before", required=True)
    verify.add_argument("--after", required=True)
    verify.add_argument("--expect-revision")
    verify.add_argument("--output")

    wait = sub.add_parser("wait-loop", parents=[common])
    wait.add_argument("--baseline", required=True)
    wait.add_argument("--output", required=True)
    wait.add_argument("--expect-revision")
    wait.add_argument("--timeout", type=float, default=900.0)
    wait.add_argument("--interval", type=float, default=10.0)

    rollback = sub.add_parser("rollback", parents=[common])
    rollback.add_argument("--commit")
    rollback.add_argument("--execute", action="store_true")
    rollback.add_argument("--push", action="store_true")
    rollback.add_argument("--plan-only", action="store_true")
    rollback.add_argument("--output")

    wait_rollback = sub.add_parser("wait-rollback", parents=[common])
    wait_rollback.add_argument("--baseline", required=True)
    wait_rollback.add_argument("--after-change", required=True)
    wait_rollback.add_argument("--output", required=True)
    wait_rollback.add_argument("--timeout", type=float, default=900.0)
    wait_rollback.add_argument("--interval", type=float, default=10.0)

    run = sub.add_parser("run", parents=[common])
    run.add_argument(
        "--change-command",
        help="shell command that pushes the demo change and returns",
    )
    run.add_argument("--change-cwd")
    run.add_argument("--expect-revision")
    run.add_argument("--timeout", type=float, default=900.0)
    run.add_argument("--interval", type=float, default=10.0)
    run.add_argument("--evidence-dir", default="reports/gitops")
    run.add_argument("--skip-preflight", action="store_true")
    run.add_argument("--no-rollback", action="store_true")
    run.add_argument("--push-rollback", action="store_true")
    run.add_argument("--skip-git-pull", action="store_true")

    return parser


def build_config(args: argparse.Namespace) -> Dict[str, Any]:
    return {
        "kubectl": parse_kubectl(getattr(args, "kubectl", "kubectl")),
        "namespace": getattr(args, "namespace", None),
        "argocd_namespace": args.argocd_namespace,
        "service": args.service,
        "prometheus_url": args.prometheus_url,
        "prometheus_queries": tuple(args.prometheus_query or DEFAULT_PROMETHEUS_QUERIES),
        "grafana_url": args.grafana_url,
        "grafana_dashboards": tuple(
            args.grafana_dashboard or DEFAULT_GRAFANA_DASHBOARDS
        ),
        "grafana_auth": (args.grafana_user, args.grafana_password),
        "gitops_repo": args.gitops_repo,
        "digest_file": args.digest_file,
    }


def main(
    argv: Optional[Sequence[str]] = None,
    *,
    runner: Optional[ToolRunner] = None,
) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    runner = runner or ToolRunner()
    config = build_config(args)
    if not config["namespace"]:
        config["namespace"] = discover_namespace(
            runner,
            config["kubectl"],
            config["argocd_namespace"],
        )

    if args.command == "preflight":
        report = preflight_checks(
            runner=runner,
            kubectl=config["kubectl"],
            namespace=config["namespace"],
            argocd_namespace=config["argocd_namespace"],
            gitops_repo=config["gitops_repo"],
            digest_file=config["digest_file"],
        )
        if args.output:
            write_report(report, Path(args.output))
        print(json.dumps(report, indent=2, sort_keys=True))
        return 0 if report["status"] == "passed" else 1

    if args.command == "capture":
        snapshot = capture_snapshot(
            runner=runner,
            kubectl=config["kubectl"],
            namespace=config["namespace"],
            argocd_namespace=config["argocd_namespace"],
            prometheus_url=config["prometheus_url"],
            prometheus_queries=config["prometheus_queries"],
            grafana_url=config["grafana_url"],
            grafana_dashboards=config["grafana_dashboards"],
            grafana_auth=config["grafana_auth"],
            gitops_repo=config["gitops_repo"],
            digest_file=config["digest_file"],
        )
        write_report(snapshot, Path(args.output))
        print(json.dumps(snapshot, indent=2, sort_keys=True))
        return 0

    if args.command == "verify-loop":
        before = load_json_file(args.before)
        after = load_json_file(args.after)
        report = evaluate_loop(
            before,
            after,
            service=config["service"],
            expect_revision=args.expect_revision,
        )
        if args.output:
            write_report(report, Path(args.output))
        print(json.dumps(report, indent=2, sort_keys=True))
        return 0 if report["status"] == "passed" else 1

    if args.command == "wait-loop":
        baseline = load_json_file(args.baseline)
        after, report = wait_for_loop(
            runner=runner,
            kubectl=config["kubectl"],
            namespace=config["namespace"],
            argocd_namespace=config["argocd_namespace"],
            service=config["service"],
            baseline=baseline,
            prometheus_url=config["prometheus_url"],
            prometheus_queries=config["prometheus_queries"],
            grafana_url=config["grafana_url"],
            grafana_dashboards=config["grafana_dashboards"],
            grafana_auth=config["grafana_auth"],
            gitops_repo=config["gitops_repo"],
            digest_file=config["digest_file"],
            expect_revision=args.expect_revision,
            timeout=args.timeout,
            interval=args.interval,
        )
        write_report(report, Path(args.output))
        after_path = Path(args.output).with_name(
            Path(args.output).stem + ".after.json"
        )
        after_path.write_text(
            json.dumps(after, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        print(json.dumps(report, indent=2, sort_keys=True))
        return 0 if report["status"] == "passed" else 1

    if args.command == "rollback":
        if not args.gitops_repo:
            raise GitOpsError("rollback requires --gitops-repo")
        plan = digest_commit_for_rollback(
            runner,
            args.gitops_repo,
            config["digest_file"],
            commit=args.commit,
        )
        plan_report = {
            "schema": EVIDENCE_SCHEMA,
            "kind": "gitops-rollback-plan",
            "generated_at": utc_now(),
            "status": "planned",
            "checks": [
                {
                    "id": "rollback-commit",
                    "status": "passed",
                    "detail": "{} {}".format(plan["commit"], plan["subject"]),
                }
            ],
            "plan": plan,
        }
        if not args.plan_only and args.execute:
            if plan["working_tree_dirty"]:
                raise GitOpsError(
                    "gitops repo has uncommitted changes; commit or stash before rollback"
                )
            runner.run(plan["command"])
            plan_report["status"] = "executed"
            plan_report["checks"].append(
                {
                    "id": "git-revert",
                    "status": "passed",
                    "detail": " ".join(plan["command"]),
                }
            )
            if args.push:
                runner.run(plan["push_command"])
                plan_report["checks"].append(
                    {
                        "id": "git-push",
                        "status": "passed",
                        "detail": " ".join(plan["push_command"]),
                    }
                )
        if args.output:
            write_report(plan_report, Path(args.output))
        print(json.dumps(plan_report, indent=2, sort_keys=True))
        return 0

    if args.command == "wait-rollback":
        baseline = load_json_file(args.baseline)
        after_change = load_json_file(args.after_change)
        rolled_back, report = wait_for_rollback(
            runner=runner,
            kubectl=config["kubectl"],
            namespace=config["namespace"],
            argocd_namespace=config["argocd_namespace"],
            service=config["service"],
            baseline=baseline,
            after_change=after_change,
            prometheus_url=config["prometheus_url"],
            prometheus_queries=config["prometheus_queries"],
            grafana_url=config["grafana_url"],
            grafana_dashboards=config["grafana_dashboards"],
            grafana_auth=config["grafana_auth"],
            gitops_repo=config["gitops_repo"],
            digest_file=config["digest_file"],
            timeout=args.timeout,
            interval=args.interval,
        )
        write_report(report, Path(args.output))
        rolled_path = Path(args.output).with_name(
            Path(args.output).stem + ".after.json"
        )
        rolled_path.write_text(
            json.dumps(rolled_back, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        print(json.dumps(report, indent=2, sort_keys=True))
        return 0 if report["status"] == "passed" else 1

    if args.command == "run":
        if not args.change_command:
            raise GitOpsError(
                "run requires --change-command (the command that pushes the "
                "demo change); use capture/wait-loop manually to observe an "
                "externally triggered change"
            )
        if not config["gitops_repo"]:
            raise GitOpsError("run requires --gitops-repo")
        evidence_dir = Path(args.evidence_dir)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        if not args.skip_preflight:
            preflight = preflight_checks(
                runner=runner,
                kubectl=config["kubectl"],
                namespace=config["namespace"],
                argocd_namespace=config["argocd_namespace"],
                gitops_repo=config["gitops_repo"],
                digest_file=config["digest_file"],
            )
            write_report(
                preflight, evidence_dir / f"preflight-{stamp}.json"
            )
            if preflight["status"] != "passed":
                print(json.dumps(preflight, indent=2, sort_keys=True))
                return 1
        before = capture_snapshot(
            runner=runner,
            kubectl=config["kubectl"],
            namespace=config["namespace"],
            argocd_namespace=config["argocd_namespace"],
            prometheus_url=config["prometheus_url"],
            prometheus_queries=config["prometheus_queries"],
            grafana_url=config["grafana_url"],
            grafana_dashboards=config["grafana_dashboards"],
            grafana_auth=config["grafana_auth"],
            gitops_repo=config["gitops_repo"],
            digest_file=config["digest_file"],
        )
        before_path = evidence_dir / f"before-{stamp}.json"
        write_report(before, before_path)

        runner.run(
            ["bash", "-lc", args.change_command],
            cwd=args.change_cwd,
        )
        after, loop_report = wait_for_loop(
            runner=runner,
            kubectl=config["kubectl"],
            namespace=config["namespace"],
            argocd_namespace=config["argocd_namespace"],
            service=config["service"],
            baseline=before,
            prometheus_url=config["prometheus_url"],
            prometheus_queries=config["prometheus_queries"],
            grafana_url=config["grafana_url"],
            grafana_dashboards=config["grafana_dashboards"],
            grafana_auth=config["grafana_auth"],
            gitops_repo=config["gitops_repo"],
            digest_file=config["digest_file"],
            expect_revision=args.expect_revision,
            timeout=args.timeout,
            interval=args.interval,
        )
        after_path = evidence_dir / f"after-{stamp}.json"
        write_report(loop_report, evidence_dir / f"loop-{stamp}.json")
        after_path.write_text(
            json.dumps(after, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        if loop_report["status"] != "passed":
            print(json.dumps(loop_report, indent=2, sort_keys=True))
            return 1
        if args.no_rollback:
            print(json.dumps(loop_report, indent=2, sort_keys=True))
            return 0

        if not args.skip_git_pull:
            refresh_notes = refresh_gitops_repo(
                runner, config["gitops_repo"]
            )
            if refresh_notes:
                after.setdefault("git", {}).setdefault("refresh_notes", []).extend(
                    refresh_notes
                )
        after["git"] = capture_git_state(
            runner, config["gitops_repo"], config["digest_file"]
        )
        after_path.write_text(
            json.dumps(after, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        plan = digest_commit_for_rollback(
            runner,
            config["gitops_repo"],
            config["digest_file"],
            commit=(after.get("git") or {}).get("digest_commit"),
        )
        before_digest_commit = (before.get("git") or {}).get("digest_commit")
        if before_digest_commit and plan["commit"] == before_digest_commit:
            raise GitOpsError(
                "the GitOps images file did not change in this demo; "
                "cannot roll back by reverting {}".format(plan["commit"])
            )
        if plan["working_tree_dirty"]:
            raise GitOpsError(
                "gitops repo has uncommitted changes; cannot run git revert rollback"
            )
        runner.run(plan["command"])
        if args.push_rollback:
            runner.run(plan["push_command"])
        rolled_back, rollback_report = wait_for_rollback(
            runner=runner,
            kubectl=config["kubectl"],
            namespace=config["namespace"],
            argocd_namespace=config["argocd_namespace"],
            service=config["service"],
            baseline=before,
            after_change=after,
            prometheus_url=config["prometheus_url"],
            prometheus_queries=config["prometheus_queries"],
            grafana_url=config["grafana_url"],
            grafana_dashboards=config["grafana_dashboards"],
            grafana_auth=config["grafana_auth"],
            gitops_repo=config["gitops_repo"],
            digest_file=config["digest_file"],
            timeout=args.timeout,
            interval=args.interval,
        )
        rollback_report["plan"] = plan
        write_report(
            rollback_report, evidence_dir / f"rollback-{stamp}.json"
        )
        rolled_path = evidence_dir / f"rolled-back-{stamp}.json"
        rolled_path.write_text(
            json.dumps(rolled_back, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        print(json.dumps(rollback_report, indent=2, sort_keys=True))
        return 0 if rollback_report["status"] == "passed" else 1

    raise GitOpsError(f"unknown command: {args.command}")


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except GitOpsError as exc:
        print(f"error: {exc}", file=sys.stderr)
        raise SystemExit(2)
