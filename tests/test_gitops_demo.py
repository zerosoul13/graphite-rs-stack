from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

from tests.helpers import serve_http

ROOT = Path(__file__).resolve().parents[1]
DIGEST_A = "sha256:" + "a" * 64
DIGEST_B = "sha256:" + "b" * 64
DIGEST_C = "sha256:" + "c" * 64


def _load_module(name: str):
    scripts_dir = str(ROOT / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    if name in sys.modules:
        return sys.modules[name]
    path = ROOT / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _completed(
    argv: Sequence[str],
    *,
    stdout: str = "",
    stderr: str = "",
    returncode: int = 0,
) -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(
        list(argv), returncode, stdout=stdout, stderr=stderr
    )


class FakeRunner:
    """Route kubectl calls to fixtures and everything else to a real runner."""

    def __init__(
        self,
        *,
        kubectl_handler: Callable[[List[str]], Any],
        real_runner: Any = None,
    ) -> None:
        self.kubectl_handler = kubectl_handler
        self.real_runner = real_runner
        self.calls: List[List[str]] = []

    def run(
        self,
        argv: Sequence[str],
        *,
        cwd: Optional[str] = None,
        check: bool = True,
        input_text: Optional[str] = None,
    ) -> subprocess.CompletedProcess:
        argv_list = list(argv)
        self.calls.append(argv_list)
        if argv_list and argv_list[0] == "kubectl":
            result = self.kubectl_handler(argv_list)
            if isinstance(result, subprocess.CompletedProcess):
                if check and result.returncode != 0:
                    raise RuntimeError(result.stderr)
                return result
            payload = result
            if isinstance(payload, Exception):
                completed = _completed(
                    argv_list, stderr=str(payload), returncode=1
                )
                if check:
                    raise RuntimeError(str(payload))
                return completed
            return _completed(argv_list, stdout=json.dumps(payload))
        if self.real_runner is not None:
            return self.real_runner.run(
                argv_list, cwd=cwd, check=check, input_text=input_text
            )
        return _completed(argv_list)


def _apps_payload(
    *,
    revision: str,
    sync: str = "Synced",
    health: str = "Healthy",
    namespace: str = "graphite",
) -> Dict[str, Any]:
    return {
        "apiVersion": "argoproj.io/v1alpha1",
        "kind": "ApplicationList",
        "items": [
            {
                "metadata": {"name": "root", "namespace": "argocd"},
                "spec": {
                    "project": "default",
                    "source": {"targetRevision": "main", "path": "infrastructure/gitops"},
                    "destination": {"namespace": "argocd", "server": "https://kubernetes.default.svc"},
                },
                "status": {
                    "sync": {"status": sync, "revision": revision},
                    "health": {"status": health},
                    "operationState": {"phase": "Succeeded"},
                },
            },
            {
                "metadata": {"name": "graphite-stack", "namespace": "argocd"},
                "spec": {
                    "project": "graphite",
                    "source": {
                        "targetRevision": "main",
                        "path": "deploy/k8s",
                    },
                    "destination": {
                        "namespace": namespace,
                        "server": "https://kubernetes.default.svc",
                    },
                },
                "status": {
                    "sync": {"status": sync, "revision": revision},
                    "health": {"status": health},
                    "operationState": {"phase": "Succeeded"},
                    "history": [{"id": 7, "revision": revision}],
                },
            },
        ],
    }


def _pods_payload(
    *,
    digest: str,
    service: str = "graphite-api",
    pod: str = "graphite-api-0",
    phase: str = "Running",
    ready: bool = True,
    extra_old_pod: Optional[str] = None,
) -> Dict[str, Any]:
    items = [
        {
            "metadata": {
                "name": pod,
                "labels": {"app.kubernetes.io/name": service},
            },
            "spec": {
                "containers": [
                    {
                        "name": service,
                        "image": f"ghcr.io/zerosoul13/{service}:demo",
                    }
                ]
            },
            "status": {
                "phase": phase,
                "containerStatuses": [
                    {
                        "name": service,
                        "image": f"ghcr.io/zerosoul13/{service}:demo",
                        "imageID": f"docker-pullable://ghcr.io/zerosoul13/{service}@{digest}",
                        "ready": ready,
                        "restartCount": 0,
                        "state": {"running": {"startedAt": "2026-12-20T20:00:00Z"}},
                    }
                ],
            },
        }
    ]
    if extra_old_pod:
        items.append(
            {
                "metadata": {
                    "name": extra_old_pod,
                    "labels": {"app.kubernetes.io/name": service},
                },
                "spec": {
                    "containers": [
                        {
                            "name": service,
                            "image": f"ghcr.io/zerosoul13/{service}:old",
                        }
                    ]
                },
                "status": {
                    "phase": "Running",
                    "containerStatuses": [
                        {
                            "name": service,
                            "image": f"ghcr.io/zerosoul13/{service}:old",
                            "imageID": f"docker-pullable://ghcr.io/zerosoul13/{service}@{DIGEST_A}",
                            "ready": True,
                            "restartCount": 0,
                            "state": {"running": {"startedAt": "2026-12-20T19:00:00Z"}},
                        }
                    ],
                },
            }
        )
    return {"apiVersion": "v1", "kind": "PodList", "items": items}


def _workloads_payload(
    *,
    service: str = "graphite-api",
    complete: bool = True,
    desired: int = 1,
    ready: int = 1,
    updated: int = 1,
) -> Dict[str, Any]:
    return {
        "apiVersion": "v1",
        "kind": "List",
        "items": [
            {
                "kind": "Deployment",
                "metadata": {
                    "name": service,
                    "generation": 2,
                },
                "spec": {"replicas": desired},
                "status": {
                    "observedGeneration": 2,
                    "replicas": desired if complete else desired,
                    "updatedReplicas": updated,
                    "readyReplicas": ready,
                    "availableReplicas": ready,
                },
            }
        ],
    }


def _observability_server():
    def callback(
        method: str,
        path: str,
        headers: Dict[str, str],
        body: bytes,
    ):
        if path.startswith("/api/v1/query"):
            return 200, {
                "status": "success",
                "data": {
                    "resultType": "vector",
                    "result": [
                        {
                            "metric": {"job": "graphite-api-rs", "namespace": "graphite"},
                            "value": [1797699360, "1"],
                        }
                    ],
                },
            }
        if path.startswith("/api/search"):
            assert headers.get("authorization", "").startswith("Basic ")
            return 200, [
                {
                    "uid": "graphite-golden",
                    "title": "Graphite Golden Signals",
                    "url": "/d/graphite-golden/graphite-golden",
                    "folderTitle": "Brownfield",
                },
                {
                    "uid": "stack-health",
                    "title": "Brownfield Stack Health",
                    "url": "/d/stack-health/stack-health",
                    "folderTitle": "Brownfield",
                },
                {
                    "uid": "clickhouse-incoming",
                    "title": "ClickHouse Incoming Data",
                    "url": "/d/clickhouse-incoming/clickhouse-incoming",
                    "folderTitle": "Brownfield",
                },
                {
                    "uid": "system-health",
                    "title": "Brownfield System Health Overview",
                    "url": "/d/system-health/system-health",
                    "folderTitle": "Brownfield",
                },
            ]
        return 404, {"message": "not found"}

    return serve_http(callback)


def _snapshot(
    *,
    digest: str,
    revision: str,
    sync: str = "Synced",
    health: str = "Healthy",
    ready: bool = True,
    complete: bool = True,
    with_observability: bool = True,
    extra_old_pod: Optional[str] = None,
) -> Dict[str, Any]:
    module = _load_module("gitops_demo")
    snapshot: Dict[str, Any] = {
        "schema": 1,
        "kind": "gitops-snapshot",
        "captured_at": "2026-12-20T20:10:00Z",
        "namespace": "graphite",
        "argocd_namespace": "argocd",
        "argocd": module.summarize_argocd(
            _apps_payload(revision=revision, sync=sync, health=health)
        ),
        "workloads": module.summarize_workloads(
            _workloads_payload(
                complete=complete,
                ready=1 if ready else 0,
                updated=1 if ready else 0,
            )
        ),
        "containers": module.summarize_pods(
            _pods_payload(
                digest=digest,
                phase="Running" if ready else "Pending",
                ready=ready,
                extra_old_pod=extra_old_pod,
            )
        ),
    }
    if with_observability:
        snapshot["prometheus"] = {
            "url": "http://127.0.0.1:9090",
            "queries": {
                "up": {
                    "status": "success",
                    "series_count": 1,
                    "series": [{"metric": {"job": "graphite-api-rs"}, "value": "1"}],
                }
            },
            "errors": [],
        }
        snapshot["grafana"] = {
            "url": "http://127.0.0.1:3000",
            "dashboards": {
                "graphite-golden": {"title": "Graphite Golden Signals"},
                "stack-health": {"title": "Brownfield Stack Health"},
                "clickhouse-incoming": {"title": "ClickHouse Incoming Data"},
                "system-health": {"title": "Brownfield System Health Overview"},
            },
            "errors": [],
        }
    return snapshot


class GitOpsDemoTests(unittest.TestCase):
    def test_parse_digest_and_image_repository(self) -> None:
        module = _load_module("gitops_demo")
        self.assertEqual(
            module.parse_digest(
                "docker-pullable://ghcr.io/zerosoul13/graphite-api@" + DIGEST_B
            ),
            DIGEST_B,
        )
        self.assertEqual(
            module.parse_digest("ghcr.io/zerosoul13/graphite-api@" + DIGEST_B),
            DIGEST_B,
        )
        self.assertIsNone(module.parse_digest("ghcr.io/zerosoul13/graphite-api:demo"))
        self.assertEqual(
            module.image_repository("ghcr.io/zerosoul13/graphite-api:demo"),
            "ghcr.io/zerosoul13/graphite-api",
        )
        self.assertEqual(
            module.image_repository("ghcr.io/zerosoul13/graphite-api@" + DIGEST_B),
            "ghcr.io/zerosoul13/graphite-api",
        )

    def test_evaluate_loop_passes_after_digest_sync_and_rollout(self) -> None:
        module = _load_module("gitops_demo")
        before = _snapshot(digest=DIGEST_A, revision="1" * 40)
        after = _snapshot(digest=DIGEST_B, revision="2" * 40)
        report = module.evaluate_loop(before, after, service="graphite-api")
        self.assertEqual(report["status"], "passed", report)
        checks = {check["id"]: check for check in report["checks"]}
        self.assertEqual(checks["image-digest-changed"]["status"], "passed")
        self.assertEqual(checks["rollout-complete"]["status"], "passed")
        self.assertEqual(checks["argocd-synced-healthy"]["status"], "passed")
        self.assertEqual(checks["argocd-revision-updated"]["status"], "passed")
        self.assertEqual(checks["prometheus-evidence"]["status"], "passed")
        self.assertEqual(checks["grafana-dashboards"]["status"], "passed")

    def test_evaluate_loop_fails_without_digest_change(self) -> None:
        module = _load_module("gitops_demo")
        before = _snapshot(digest=DIGEST_A, revision="1" * 40)
        after = _snapshot(digest=DIGEST_A, revision="2" * 40)
        report = module.evaluate_loop(before, after, service="graphite-api")
        self.assertEqual(report["status"], "failed")
        checks = {check["id"]: check for check in report["checks"]}
        self.assertEqual(checks["image-digest-changed"]["status"], "failed")
        self.assertEqual(checks["argocd-revision-updated"]["status"], "passed")

    def test_evaluate_loop_fails_when_argocd_not_synced_healthy(self) -> None:
        module = _load_module("gitops_demo")
        before = _snapshot(digest=DIGEST_A, revision="1" * 40)
        after = _snapshot(
            digest=DIGEST_B,
            revision="2" * 40,
            sync="OutOfSync",
            health="Progressing",
        )
        report = module.evaluate_loop(before, after, service="graphite-api")
        self.assertEqual(report["status"], "failed")
        checks = {check["id"]: check for check in report["checks"]}
        self.assertEqual(checks["argocd-synced-healthy"]["status"], "failed")

    def test_evaluate_loop_fails_during_rollout_with_old_pod_remaining(self) -> None:
        module = _load_module("gitops_demo")
        before = _snapshot(digest=DIGEST_A, revision="1" * 40)
        not_ready = _snapshot(
            digest=DIGEST_B,
            revision="2" * 40,
            ready=False,
            complete=False,
        )
        report = module.evaluate_loop(before, not_ready, service="graphite-api")
        self.assertEqual(report["status"], "failed")
        checks = {check["id"]: check for check in report["checks"]}
        self.assertEqual(checks["rollout-complete"]["status"], "failed")

        mixed = _snapshot(
            digest=DIGEST_B,
            revision="2" * 40,
            ready=True,
            complete=True,
            extra_old_pod="graphite-api-old",
        )
        mixed_report = module.evaluate_loop(before, mixed, service="graphite-api")
        self.assertEqual(mixed_report["status"], "failed")
        mixed_checks = {
            check["id"]: check for check in mixed_report["checks"]
        }
        self.assertEqual(mixed_checks["image-digest-changed"]["status"], "failed")

    def test_evaluate_loop_fails_without_observability_evidence(self) -> None:
        module = _load_module("gitops_demo")
        before = _snapshot(digest=DIGEST_A, revision="1" * 40)
        after = _snapshot(
            digest=DIGEST_B, revision="2" * 40, with_observability=False
        )
        report = module.evaluate_loop(before, after, service="graphite-api")
        self.assertEqual(report["status"], "failed")
        checks = {check["id"]: check for check in report["checks"]}
        self.assertEqual(checks["prometheus-evidence"]["status"], "failed")
        self.assertEqual(checks["grafana-dashboards"]["status"], "failed")

    def test_evaluate_loop_accepts_expected_revision(self) -> None:
        module = _load_module("gitops_demo")
        before = _snapshot(digest=DIGEST_A, revision="1" * 40)
        after = _snapshot(digest=DIGEST_B, revision="abcdef1234567890")
        report = module.evaluate_loop(
            before,
            after,
            service="graphite-api",
            expect_revision="abcdef1",
        )
        self.assertEqual(report["status"], "passed", report)

    def test_evaluate_rollback_passes_when_digest_restored(self) -> None:
        module = _load_module("gitops_demo")
        before = _snapshot(digest=DIGEST_A, revision="1" * 40)
        changed = _snapshot(digest=DIGEST_B, revision="2" * 40)
        rolled_back = _snapshot(digest=DIGEST_A, revision="3" * 40)
        report = module.evaluate_rollback(
            before, changed, rolled_back, service="graphite-api"
        )
        self.assertEqual(report["status"], "passed", report)
        checks = {check["id"]: check for check in report["checks"]}
        self.assertEqual(checks["rollback-target-was-rolled-out"]["status"], "passed")
        self.assertEqual(checks["digest-restored"]["status"], "passed")
        self.assertEqual(checks["rollback-rollout-complete"]["status"], "passed")

    def test_evaluate_rollback_fails_when_still_on_changed_digest(self) -> None:
        module = _load_module("gitops_demo")
        before = _snapshot(digest=DIGEST_A, revision="1" * 40)
        changed = _snapshot(digest=DIGEST_B, revision="2" * 40)
        rolled_back = _snapshot(digest=DIGEST_B, revision="3" * 40)
        report = module.evaluate_rollback(
            before, changed, rolled_back, service="graphite-api"
        )
        self.assertEqual(report["status"], "failed")
        checks = {check["id"]: check for check in report["checks"]}
        self.assertEqual(checks["digest-restored"]["status"], "failed")

    def test_evaluate_rollback_requires_argocd_revision_update(self) -> None:
        module = _load_module("gitops_demo")
        before = _snapshot(digest=DIGEST_A, revision="1" * 40)
        changed = _snapshot(digest=DIGEST_B, revision="2" * 40)
        rolled_back = _snapshot(digest=DIGEST_A, revision="2" * 40)
        report = module.evaluate_rollback(
            before, changed, rolled_back, service="graphite-api"
        )
        self.assertEqual(report["status"], "failed")
        checks = {check["id"]: check for check in report["checks"]}
        self.assertEqual(checks["argocd-revision-updated"]["status"], "failed")

    def test_capture_snapshot_with_fake_kubectl_and_http(self) -> None:
        module = _load_module("gitops_demo")
        seen: List[List[str]] = []

        def handler(argv: List[str]):
            seen.append(argv)
            if "applications.argoproj.io" in argv:
                return _apps_payload(revision="abc1234")
            if "pods" in argv:
                return _pods_payload(digest=DIGEST_B)
            if any("deployments,statefulsets" in arg for arg in argv):
                return _workloads_payload()
            raise AssertionError(f"unexpected kubectl command: {argv}")

        runner = FakeRunner(kubectl_handler=handler)
        with _observability_server() as url:
            snapshot = module.capture_snapshot(
                runner=runner,
                kubectl=["kubectl"],
                namespace="graphite",
                argocd_namespace="argocd",
                prometheus_url=url,
                grafana_url=url,
            )
        self.assertEqual(len(seen), 3)
        self.assertIn("applications.argoproj.io", seen[0])
        self.assertIn("argocd", seen[0])
        self.assertIn("pods", seen[1])
        self.assertIn("graphite", seen[1])
        self.assertEqual(
            module.service_digests(snapshot["containers"], "graphite-api"),
            [DIGEST_B],
        )
        self.assertEqual(snapshot["prometheus"]["queries"]["up"]["series_count"], 1)
        self.assertIn("graphite-golden", snapshot["grafana"]["dashboards"])
        self.assertIn("stack-health", snapshot["grafana"]["dashboards"])
        self.assertIn("clickhouse-incoming", snapshot["grafana"]["dashboards"])
        self.assertIn("system-health", snapshot["grafana"]["dashboards"])
        self.assertFalse(snapshot["grafana"]["dashboards"]["stack-health"].get("missing"))
        self.assertFalse(
            snapshot["grafana"]["dashboards"]["clickhouse-incoming"].get("missing")
        )

    def test_capture_snapshot_records_missing_grafana_dashboard(self) -> None:
        module = _load_module("gitops_demo")

        def callback(method: str, path: str, headers: Dict[str, str], body: bytes):
            if path.startswith("/api/v1/query"):
                return 200, {"status": "success", "data": {"result": []}}
            return 200, [
                {
                    "uid": "stack-health",
                    "title": "Brownfield Stack Health",
                    "url": "/d/stack-health/stack-health",
                }
            ]

        with serve_http(callback) as url:
            grafana = module.capture_grafana(
                url, ("stack-health", "system-health")
            )
        self.assertNotIn("missing", grafana["dashboards"]["stack-health"])
        self.assertTrue(grafana["dashboards"]["system-health"].get("missing"))

    def test_preflight_passes_with_fixtures(self) -> None:
        module = _load_module("gitops_demo")

        def handler(argv: List[str]):
            if "namespace" in argv and "applications.argoproj.io" not in argv:
                return {"metadata": {"name": argv[3] if len(argv) > 3 else "graphite"}}
            if "applications.argoproj.io" in argv:
                return _apps_payload(revision="abc1234")
            raise AssertionError(f"unexpected kubectl command: {argv}")

        runner = FakeRunner(kubectl_handler=handler)
        report = module.preflight_checks(
            runner=runner,
            kubectl=["kubectl"],
            namespace="graphite",
            argocd_namespace="argocd",
            gitops_repo=None,
            which=lambda name: f"/usr/bin/{name}",
        )
        self.assertEqual(report["status"], "passed", report)

    def test_preflight_reports_missing_argocd_apps(self) -> None:
        module = _load_module("gitops_demo")

        def handler(argv: List[str]):
            if "applications.argoproj.io" in argv:
                return {"items": []}
            return {"metadata": {"name": argv[3] if len(argv) > 3 else "graphite"}}

        runner = FakeRunner(kubectl_handler=handler)
        report = module.preflight_checks(
            runner=runner,
            kubectl=["kubectl"],
            namespace="graphite",
            argocd_namespace="argocd",
            gitops_repo=None,
            which=lambda name: f"/usr/bin/{name}",
        )
        self.assertEqual(report["status"], "failed")
        checks = {check["id"]: check for check in report["checks"]}
        self.assertEqual(checks["argocd-apps"]["status"], "failed")

    def test_preflight_checks_gitops_repo_overlay_and_digest_contract(self) -> None:
        module = _load_module("gitops_demo")
        with tempfile.TemporaryDirectory() as temp_dir:
            repo = Path(temp_dir)
            subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
            subprocess.run(
                ["git", "config", "user.email", "demo@example.com"],
                cwd=repo,
                check=True,
            )
            subprocess.run(
                ["git", "config", "user.name", "Demo"], cwd=repo, check=True
            )
            overlay = repo / "deploy" / "k8s" / "overlays" / "local"
            overlay.mkdir(parents=True)
            (overlay / "kustomization.yaml").write_text(
                "namespace: graphite\nresources: []\n", encoding="utf-8"
            )
            digest_file = overlay / "images.env"
            digest_file.write_text(
                "GRAPHITE_API_IMAGE=ghcr.io/zerosoul13/graphite-api-rs@"
                + DIGEST_A
                + "\n",
                encoding="utf-8",
            )
            subprocess.run(["git", "add", "."], cwd=repo, check=True)
            subprocess.run(
                ["git", "commit", "-q", "-m", "chore: initial digests"],
                cwd=repo,
                check=True,
            )

            def handler(argv: List[str]):
                if "applications.argoproj.io" in argv:
                    return _apps_payload(revision="abc1234")
                return {
                    "metadata": {"name": argv[3] if len(argv) > 3 else "graphite"}
                }

            runner = FakeRunner(
                kubectl_handler=handler, real_runner=module.ToolRunner()
            )
            report = module.preflight_checks(
                runner=runner,
                kubectl=["kubectl"],
                namespace="graphite",
                argocd_namespace="argocd",
                gitops_repo=str(repo),
                digest_file=module.DEFAULT_DIGEST_FILE,
                which=lambda name: f"/usr/bin/{name}",
            )
            self.assertEqual(report["status"], "passed", report)
            checks = {check["id"]: check for check in report["checks"]}
            self.assertEqual(checks["gitops-contract"]["status"], "passed")

            digest_file.unlink()
            missing_report = module.preflight_checks(
                runner=runner,
                kubectl=["kubectl"],
                namespace="graphite",
                argocd_namespace="argocd",
                gitops_repo=str(repo),
                digest_file=module.DEFAULT_DIGEST_FILE,
                which=lambda name: f"/usr/bin/{name}",
            )
            self.assertEqual(missing_report["status"], "failed")
            missing_checks = {
                check["id"]: check for check in missing_report["checks"]
            }
            self.assertEqual(
                missing_checks["gitops-contract"]["status"], "failed"
            )

    def test_rollback_plan_uses_latest_digest_commit_and_detects_dirty_tree(self) -> None:
        module = _load_module("gitops_demo")
        with tempfile.TemporaryDirectory() as temp_dir:
            repo = Path(temp_dir)
            subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
            subprocess.run(
                ["git", "config", "user.email", "demo@example.com"],
                cwd=repo,
                check=True,
            )
            subprocess.run(
                ["git", "config", "user.name", "Demo"], cwd=repo, check=True
            )
            digest_file = repo / "deploy" / "k8s" / "images.env"
            digest_file.parent.mkdir(parents=True)
            digest_file.write_text("graphite-api=" + DIGEST_A + "\n", encoding="utf-8")
            subprocess.run(["git", "add", "."], cwd=repo, check=True)
            subprocess.run(
                ["git", "commit", "-q", "-m", "chore: initial digests"],
                cwd=repo,
                check=True,
            )
            digest_file.write_text("graphite-api=" + DIGEST_B + "\n", encoding="utf-8")
            subprocess.run(["git", "add", "."], cwd=repo, check=True)
            subprocess.run(
                ["git", "commit", "-q", "-m", "chore: sync graphite-api digest"],
                cwd=repo,
                check=True,
            )
            runner = module.ToolRunner()
            plan = module.digest_commit_for_rollback(
                runner, str(repo), "deploy/k8s/images.env"
            )
            self.assertFalse(plan["working_tree_dirty"])
            self.assertEqual(
                plan["command"][-2:], ["--no-edit", plan["commit"]]
            )
            self.assertIn("sync graphite-api digest", plan["subject"])
            self.assertEqual(plan["push_command"][-1], "HEAD:main")

            digest_file.write_text("graphite-api=" + DIGEST_C + "\n", encoding="utf-8")
            dirty_plan = module.digest_commit_for_rollback(
                runner, str(repo), "deploy/k8s/images.env"
            )
            self.assertTrue(dirty_plan["working_tree_dirty"])

    def test_cli_verify_loop_writes_json_and_markdown(self) -> None:
        module = _load_module("gitops_demo")
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            before = _snapshot(digest=DIGEST_A, revision="1" * 40)
            after = _snapshot(digest=DIGEST_B, revision="2" * 40)
            before_path = root / "before.json"
            after_path = root / "after.json"
            output = root / "report.json"
            before_path.write_text(json.dumps(before), encoding="utf-8")
            after_path.write_text(json.dumps(after), encoding="utf-8")
            code = module.main(
                [
                    "verify-loop",
                    "--service",
                    "graphite-api",
                    "--before",
                    str(before_path),
                    "--after",
                    str(after_path),
                    "--output",
                    str(output),
                ],
                runner=FakeRunner(kubectl_handler=lambda argv: {}),
            )
            self.assertEqual(code, 0)
            report = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(report["status"], "passed")
            markdown = output.with_suffix(".md").read_text(encoding="utf-8")
            self.assertIn("gitops-loop-verification", markdown)
            self.assertIn("`image-digest-changed`", markdown)

    def test_cli_wait_loop_and_wait_rollback_against_fixture_cluster(self) -> None:
        module = _load_module("gitops_demo")
        with _observability_server() as url, tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)

            def after_handler(argv: List[str]):
                if "applications.argoproj.io" in argv:
                    return _apps_payload(revision="2" * 40)
                if "pods" in argv:
                    return _pods_payload(digest=DIGEST_B)
                if any("deployments,statefulsets" in arg for arg in argv):
                    return _workloads_payload()
                raise AssertionError(f"unexpected kubectl command: {argv}")

            before = _snapshot(digest=DIGEST_A, revision="1" * 40)
            before_path = root / "before.json"
            before_path.write_text(json.dumps(before), encoding="utf-8")
            loop_output = root / "loop.json"
            runner = FakeRunner(kubectl_handler=after_handler)
            code = module.main(
                [
                    "wait-loop",
                    "--service",
                    "graphite-api",
                    "--baseline",
                    str(before_path),
                    "--prometheus-url",
                    url,
                    "--grafana-url",
                    url,
                    "--timeout",
                    "0.1",
                    "--interval",
                    "0.01",
                    "--output",
                    str(loop_output),
                ],
                runner=runner,
            )
            self.assertEqual(code, 0)
            loop_report = json.loads(loop_output.read_text(encoding="utf-8"))
            self.assertEqual(loop_report["status"], "passed", loop_report)
            after_path = root / "loop.after.json"
            self.assertTrue(after_path.is_file())

            def rollback_handler(argv: List[str]):
                if "applications.argoproj.io" in argv:
                    return _apps_payload(revision="3" * 40)
                if "pods" in argv:
                    return _pods_payload(digest=DIGEST_A)
                if any("deployments,statefulsets" in arg for arg in argv):
                    return _workloads_payload()
                raise AssertionError(f"unexpected kubectl command: {argv}")

            rollback_output = root / "rollback.json"
            rollback_code = module.main(
                [
                    "wait-rollback",
                    "--service",
                    "graphite-api",
                    "--baseline",
                    str(before_path),
                    "--after-change",
                    str(after_path),
                    "--prometheus-url",
                    url,
                    "--grafana-url",
                    url,
                    "--timeout",
                    "0.1",
                    "--interval",
                    "0.01",
                    "--output",
                    str(rollback_output),
                ],
                runner=FakeRunner(kubectl_handler=rollback_handler),
            )
            self.assertEqual(rollback_code, 0)
            rollback_report = json.loads(
                rollback_output.read_text(encoding="utf-8")
            )
            self.assertEqual(rollback_report["status"], "passed", rollback_report)

    def test_docs_and_default_compose_contract(self) -> None:
        module = _load_module("gitops_demo")
        self.assertTrue((ROOT / "docs" / "deploy" / "talos-gitops.md").is_file())
        docs = (ROOT / "docs" / "deploy" / "talos-gitops.md").read_text(
            encoding="utf-8"
        )
        for needle in (
            "make demo",
            "opt-in",
            "Compose",
            "ArgoCD",
            "rollback",
            "git revert",
            "Prometheus",
            "no Mimir",
            "gitops_demo.py",
            "images.env",
            "gitops-images",
            "graphite-secrets",
            "k8s.md",
            "graphite",
        ):
            self.assertIn(needle, docs)
        digest_path = ROOT / module.DEFAULT_DIGEST_FILE
        self.assertTrue(digest_path.is_file(), digest_path)
        entries: Dict[str, str] = {}
        for line in digest_path.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            key, _, value = stripped.partition("=")
            entries[key] = value
        for key in (
            "INGEST_IMAGE",
            "CARBON_RELAY_IMAGE",
            "GRAPHITE_API_IMAGE",
            "GRAPHITE_WEB_IMAGE",
            "GRAPHITE_WEB_EXPORTER_IMAGE",
            "GRAFANA_IMAGE",
        ):
            self.assertIn(key, entries)
            self.assertRegex(
                entries[key],
                r"^ghcr\.io/zerosoul13/[a-z0-9-]+@sha256:[0-9a-f]{64}$",
            )
        overlay_path = ROOT / module.DEFAULT_OVERLAY_DIR / "kustomization.yaml"
        self.assertTrue(overlay_path.is_file(), overlay_path)
        overlay = overlay_path.read_text(encoding="utf-8")
        self.assertIn("namespace: graphite", overlay)
        self.assertIn("name: gitops-images", overlay)
        self.assertIn("images.env", overlay)
        namespace = (
            ROOT / "deploy" / "k8s" / "base" / "namespace.yaml"
        ).read_text(encoding="utf-8")
        self.assertIn("name: graphite", namespace)
        self.assertEqual(module.DEFAULT_NAMESPACE, "graphite")
        makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
        self.assertIn("\ndemo: up verify\n", "\n" + makefile)
        self.assertIn("COMPOSE_FILES ?= -f compose.yaml", makefile)
        self.assertEqual(module.parse_digest(DIGEST_C), DIGEST_C)


if __name__ == "__main__":
    unittest.main()
