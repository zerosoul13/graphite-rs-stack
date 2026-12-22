"""Tests for the opt-in Kubernetes packaging and deployment driver (BRO-196)."""

from __future__ import annotations

import http.server
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import textwrap
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
K8S_SH = ROOT / "scripts" / "k8s.sh"
K8S_PY = ROOT / "scripts" / "k8s.py"
BASE_DIR = ROOT / "deploy" / "k8s" / "base"
OVERLAY_DIR = ROOT / "k8s" / "overlays"

SERVICES = (
    "clickhouse",
    "ingest",
    "carbon-relay",
    "graphite-api",
    "graphite-web",
    "graphite-web-exporter",
    "prometheus",
    "grafana",
)

WORKLOAD_FILES = {
    "clickhouse": "clickhouse.yaml",
    "ingest": "ingest.yaml",
    "carbon-relay": "carbon-relay.yaml",
    "graphite-api": "graphite-api.yaml",
    "graphite-web": "graphite-web.yaml",
    "graphite-web-exporter": "graphite-web-exporter.yaml",
    "prometheus": "prometheus.yaml",
    "grafana": "grafana.yaml",
}


def _load_k8s_module():
    import importlib.util

    spec = importlib.util.spec_from_file_location("stack_k8s", K8S_PY)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


class KubernetesManifestTests(unittest.TestCase):
    def test_base_contains_all_eight_services_and_generated_configmaps(self) -> None:
        root_kustomization = _text(ROOT / "deploy" / "kustomization.yaml")
        self.assertIn("namespace: graphite", root_kustomization)
        self.assertIn("- k8s/base", root_kustomization)
        self.assertIn("disableNameSuffixHash: true", root_kustomization)
        kustomization = _text(BASE_DIR / "kustomization.yaml")
        self.assertIn("disableNameSuffixHash: true", kustomization)
        for name in WORKLOAD_FILES.values():
            self.assertIn(f"- {name}", kustomization)
        for name in SERVICES:
            self.assertTrue((BASE_DIR / WORKLOAD_FILES[name]).is_file(), name)
        for configmap in (
            "clickhouse-init",
            "clickhouse-config",
            "go-carbon-config",
            "carbon-relay-config",
            "graphite-config",
        ):
            self.assertIn(f"name: {configmap}", kustomization)
        for configmap in (
            "prometheus-config",
            "grafana-provisioning",
            "grafana-dashboards",
        ):
            self.assertIn(f"name: {configmap}", root_kustomization)
        for source in (
            "clickhouse/init/001-schema.sql",
            "clickhouse/init/002-grafana-user.sh",
            "clickhouse/config.d/listen.xml",
            "clickhouse/config.d/prometheus.xml",
            "go-carbon/go-carbon.conf",
            "go-carbon/storage-schemas.conf",
            "go-carbon/storage-aggregation.conf",
            "carbon-relay/relay.ini",
            "graphite/local_settings.py",
            "graphite/graphTemplates.conf",
            "graphite/dashboard.conf",
        ):
            self.assertIn(f"- config/{source}", kustomization)
        for source in (
            "prometheus/prometheus.yml",
            "prometheus/alerts.yml",
            "grafana/provisioning/datasources/datasources.yml",
            "grafana/provisioning/dashboards/dashboards.yml",
            "grafana/dashboards/graphite-golden.json",
            "grafana/dashboards/clickhouse-incoming.json",
            "grafana/dashboards/stack-health.json",
            "grafana/dashboards/system-health.json",
        ):
            self.assertIn(f"- {source}", root_kustomization)

    def test_k8s_config_copies_match_canonical_deploy_configs(self) -> None:
        canonical_root = ROOT / "deploy"
        copies = (
            "clickhouse/init/001-schema.sql",
            "clickhouse/config.d/listen.xml",
            "clickhouse/config.d/prometheus.xml",
            "go-carbon/go-carbon.conf",
            "go-carbon/storage-schemas.conf",
            "go-carbon/storage-aggregation.conf",
            "carbon-relay/relay.ini",
            "graphite/local_settings.py",
            "graphite/graphTemplates.conf",
            "graphite/dashboard.conf",
        )
        for rel in copies:
            self.assertEqual(
                (canonical_root / rel).read_bytes(),
                (BASE_DIR / "config" / rel).read_bytes(),
                f"stale Kustomize config copy: {rel}",
            )
        k8s_init_script = _text(BASE_DIR / "config" / "clickhouse" / "init" / "002-grafana-user.sh")
        self.assertIn("CLICKHOUSE_GRAFANA_PASSWORD:?", k8s_init_script)
        self.assertIn("CLICKHOUSE_PASSWORD:?", k8s_init_script)
        self.assertNotIn("grafana-demo", k8s_init_script)
        self.assertNotIn("brownfield-demo", k8s_init_script)

    def test_g5_service_discovery_names_and_exact_metrics_ports(self) -> None:
        expected_ports = {
            "ingest": "9100",
            "carbon-relay": "9110",
            "graphite-api": "9112",
            "graphite-web-exporter": "9113",
            "clickhouse": "9363",
        }
        for service, port in expected_ports.items():
            text = _text(BASE_DIR / WORKLOAD_FILES[service])
            self.assertIn("kind: Service", text, service)
            self.assertIn("port: " + port, text, service)

    def test_gitops_local_overlay_is_g3_g5_contract(self) -> None:
        local = ROOT / "deploy" / "k8s" / "overlays" / "local" / "kustomization.yaml"
        text = _text(local)
        self.assertIn("namespace: graphite", text)
        self.assertIn("- ../../base", text)
        self.assertIn("- images.env", text)
        for key in (
            "INGEST_IMAGE",
            "CARBON_RELAY_IMAGE",
            "GRAPHITE_API_IMAGE",
            "GRAPHITE_WEB_IMAGE",
            "GRAPHITE_WEB_EXPORTER_IMAGE",
        ):
            self.assertIn(f"fieldPath: data.{key}", text)
        self.assertNotIn("newTag:", text)
        for name in ("prometheus", "grafana"):
            self.assertIn(f"name: {name}", text)
        self.assertIn("$patch: delete", text)

    def test_services_workloads_probes_and_resources(self) -> None:
        expected_probes = {
            "clickhouse": ("/ping", "clickhouse-client"),
            "ingest": ("/readyz", "/metrics"),
            "carbon-relay": ("/readyz", "/health"),
            "graphite-api": ("/readyz", "/metrics"),
            "graphite-web": ("/metrics/find?format=json&query=*", "/version"),
            "graphite-web-exporter": ("/version", "/healthz"),
            "prometheus": ("/-/ready", "/-/healthy"),
            "grafana": ("/api/health",),
        }
        for service in SERVICES:
            text = _text(BASE_DIR / WORKLOAD_FILES[service])
            self.assertIn("kind: Service", text, service)
            if service == "clickhouse":
                self.assertIn("kind: StatefulSet", text)
                self.assertIn("serviceName: clickhouse", text)
            else:
                self.assertIn("kind: Deployment", text, service)
            self.assertIn(f"name: {service}", text)
            self.assertIn("readinessProbe:", text, service)
            self.assertIn("livenessProbe:", text, service)
            self.assertIn("startupProbe:", text, service)
            self.assertIn("resources:", text, service)
            self.assertIn("requests:", text, service)
            for probe in expected_probes[service]:
                self.assertIn(probe, text, f"{service} missing probe {probe}")
            if service in ("clickhouse", "ingest", "graphite-api", "graphite-web", "grafana"):
                self.assertIn("graphite-secrets", text, service)

    def test_workloads_are_podsecurity_restricted_compliant(self) -> None:
        expected_users = {
            "clickhouse": "101",
            "ingest": "10001",
            "carbon-relay": "10001",
            "graphite-api": "10001",
            "graphite-web": "10001",
            "graphite-web-exporter": "65534",
            "prometheus": "65534",
            "grafana": "472",
        }
        for service, uid in expected_users.items():
            text = _text(BASE_DIR / WORKLOAD_FILES[service])
            self.assertIn("runAsNonRoot: true", text, service)
            self.assertIn(f"runAsUser: {uid}", text, service)
            self.assertIn(f"runAsGroup: {uid}", text, service)
            self.assertIn(f"fsGroup: {uid}", text, service)
            self.assertIn("seccompProfile:", text, service)
            self.assertIn("type: RuntimeDefault", text, service)
            self.assertIn("allowPrivilegeEscalation: false", text, service)
            self.assertIn("capabilities:", text, service)
            self.assertIn("drop:", text, service)
            self.assertIn("- ALL", text, service)

    def test_graphite_web_mounts_writable_log_directory(self) -> None:
        text = _text(BASE_DIR / WORKLOAD_FILES["graphite-web"])
        data_mount = text.index("mountPath: /var/lib/graphite\n")
        log_mount = text.index("mountPath: /var/lib/graphite/log/webapp")
        self.assertLess(data_mount, log_mount, "parent data mount must precede the log mount")
        self.assertIn("- name: log\n              mountPath: /var/lib/graphite/log/webapp", text)
        self.assertIn("- name: log\n          emptyDir: {}", text)
        persist = _text(OVERLAY_DIR / "persist" / "patch-graphite-web.yaml")
        self.assertIn("claimName: graphite-web-data", persist)
        self.assertIn("- name: log\n          emptyDir: {}", persist)

    def test_secret_is_not_committed_and_local_values_are_ignored(self) -> None:
        self.assertIn("deploy/k8s/.local-secrets.env", _text(ROOT / ".gitignore"))
        for directory in (ROOT / "deploy" / "k8s", OVERLAY_DIR):
            for path in directory.rglob("*"):
                if path.is_file() and path.suffix in {".yaml", ".yml"}:
                    self.assertNotIn("kind: Secret", _text(path), str(path))
                    self.assertNotIn("brownfield-demo", _text(path), str(path))
        self.assertFalse((ROOT / "deploy" / "k8s" / ".local-secrets.env").exists())

    def test_persist_overlay_adds_six_pvcs_and_patches_workloads(self) -> None:
        persist = OVERLAY_DIR / "persist"
        kustomization = _text(persist / "kustomization.yaml")
        self.assertIn("- ../../../deploy", kustomization)
        self.assertIn("- pvcs.yaml", kustomization)
        pvcs = _text(persist / "pvcs.yaml")
        for claim in (
            "clickhouse-data",
            "clickhouse-logs",
            "carbon-relay-spool",
            "graphite-web-data",
            "prometheus-data",
            "grafana-data",
        ):
            self.assertIn(f"name: {claim}", pvcs)
            self.assertIn(f"kind: PersistentVolumeClaim", pvcs)
        patches = "\n".join(
            _text(path) for path in persist.glob("patch-*.yaml")
        )
        for claim in (
            "clickhouse-data",
            "clickhouse-logs",
            "carbon-relay-spool",
            "graphite-web-data",
            "prometheus-data",
            "grafana-data",
        ):
            self.assertIn(f"claimName: {claim}", patches)

    def test_nodeport_overlay_exposes_required_ports(self) -> None:
        nodeport = _text(OVERLAY_DIR / "nodeport" / "kustomization.yaml")
        self.assertIn("- ../../../deploy", nodeport)
        for port in (
            "30300",
            "30080",
            "30000",
            "30203",
            "30213",
            "30215",
            "30204",
            "30090",
            "30123",
        ):
            self.assertIn(f"value: {port}", nodeport)
        combined = _text(OVERLAY_DIR / "persist-nodeport" / "kustomization.yaml")
        self.assertIn("- ../persist", combined)
        self.assertIn("value: 30300", combined)
        self.assertIn("value: 30204", combined)

    def test_make_targets_are_opt_in_and_keep_demo_compose_default(self) -> None:
        makefile = _text(ROOT / "Makefile")
        self.assertIn("demo: up verify", makefile)
        for target in (
            "k8s-render",
            "k8s-up",
            "k8s-down",
            "k8s-secrets",
            "k8s-observability-secret",
            "k8s-status",
            "k8s-port-forward",
        ):
            self.assertIn(f"{target}:", makefile)
        self.assertIn('./scripts/k8s.sh up $(K8S_ARGS)', makefile)
        self.assertIn('./scripts/k8s.sh observability-secret', makefile)

    def test_kustomize_renders_all_variants_when_available(self) -> None:
        command: list[str] | None = None
        custom = os.environ.get("KUSTOMIZE_BIN")
        if custom:
            command = [custom, "build"]
        elif shutil.which("kustomize"):
            command = ["kustomize", "build"]
        elif shutil.which("kubectl"):
            command = ["kubectl", "kustomize"]
        if command is None:
            self.skipTest("kustomize/kubectl not available")
        local_overlay = ROOT / "deploy" / "k8s" / "overlays" / "local"
        local_services = (
            "clickhouse",
            "ingest",
            "carbon-relay",
            "graphite-api",
            "graphite-web",
            "graphite-web-exporter",
        )
        variants = {
            "base": (ROOT / "deploy", 25, SERVICES),
            "persist": (OVERLAY_DIR / "persist", 31, SERVICES),
            "nodeport": (OVERLAY_DIR / "nodeport", 25, SERVICES),
            "persist-nodeport": (OVERLAY_DIR / "persist-nodeport", 31, SERVICES),
            "local": (local_overlay, 19, local_services),
        }
        for label, (overlay, expected_resources, expected_services) in variants.items():
            result = subprocess.run(
                command + [str(overlay)],
                cwd=ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(0, result.returncode, f"{label}: {result.stderr}")
            output = result.stdout
            self.assertEqual(
                expected_resources,
                sum(1 for line in output.splitlines() if line.startswith("kind: ")),
                f"{label} resource count",
            )
            self.assertNotIn("kind: Secret", output)
            for service in expected_services:
                self.assertIn(f"name: {service}\n", output, f"{label}: {service}")
            if label == "local":
                self.assertNotIn("name: prometheus\n", output)
                self.assertNotIn("name: grafana\n", output)
                self.assertNotIn("localhost/brownfield/", output)
                self.assertIn("name: gitops-images\n", output)
                env_values = dict(
                    line.split("=", 1)
                    for line in _text(local_overlay / "images.env").splitlines()
                    if line.strip() and not line.startswith("#") and "=" in line
                )
                for key in (
                    "INGEST_IMAGE",
                    "CARBON_RELAY_IMAGE",
                    "GRAPHITE_API_IMAGE",
                    "GRAPHITE_WEB_IMAGE",
                    "GRAPHITE_WEB_EXPORTER_IMAGE",
                ):
                    value = env_values[key]
                    self.assertNotIn("sha256:" + "0" * 64, value, key)
                    self.assertIn(value, output, key)
            if label in ("persist", "persist-nodeport"):
                self.assertEqual(6, output.count("kind: PersistentVolumeClaim"))
                self.assertIn("claimName: clickhouse-data", output)
                self.assertIn("claimName: prometheus-data", output)
            if label in ("nodeport", "persist-nodeport"):
                self.assertIn("type: NodePort", output)
                self.assertIn("nodePort: 30204", output)
                self.assertIn("nodePort: 30300", output)
            else:
                self.assertNotIn("type: NodePort", output)


class _FakeKubectl:
    def __init__(self, test_case: unittest.TestCase) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="k8s-driver-"))
        test_case.addCleanup(shutil.rmtree, self.tmp, True)
        self.log = self.tmp / "kubectl.jsonl"
        self.stdin_log = self.tmp / "stdin.txt"
        self.tool = self.tmp / "kubectl"
        self.tool.write_text(
            f"#!{sys.executable}\n"
            "import json, os, sys\n"
            "from pathlib import Path\n"
            "args = sys.argv[1:]\n"
            "entry = {'args': args, 'stdin': ''}\n"
            "if '-f' in args and 'apply' in args and args[args.index('-f') + 1] == '-':\n"
            "    entry['stdin'] = sys.stdin.read()\n"
            "for arg in args:\n"
            "    if arg.startswith('--from-env-file='):\n"
            "        entry['env_file'] = Path(arg.split('=', 1)[1]).read_text()\n"
            "with Path(os.environ['FAKE_KUBECTL_LOG']).open('a', encoding='utf-8') as handle:\n"
            "    handle.write(json.dumps(entry) + '\\n')\n"
            "fail_match = os.environ.get('FAKE_KUBECTL_FAIL_MATCH', '')\n"
            "if fail_match and fail_match in ' '.join(args):\n"
            "    sys.stderr.write('simulated kubectl failure for: ' + ' '.join(args) + '\\n')\n"
            "    sys.exit(1)\n"
            "output_kind = args[args.index('-o') + 1] if '-o' in args and args.index('-o') + 1 < len(args) else ''\n"
            "if 'kustomize' in args:\n"
            "    sys.stdout.write('apiVersion: v1\\nkind: List\\nitems: []\\n')\n"
            "elif 'create' in args and 'secret' in args:\n"
            "    sys.stdout.write("
            "'apiVersion: v1\\nkind: Secret\\nmetadata:\\n  name: graphite-secrets\\n')\n"
            "elif 'get' in args and 'nodes' in args and output_kind == 'json':\n"
            "    sys.stdout.write(os.environ.get('FAKE_KUBECTL_NODES_JSON', "
            "'{\"items\":[{\"metadata\":{\"name\":\"node-1\"},\"status\":{\"conditions\":[{\"type\":\"Ready\",\"status\":\"True\"}]}}]}'))\n"
            "elif 'get' in args and 'pods' in args and output_kind == 'json':\n"
            "    sys.stdout.write(os.environ.get('FAKE_KUBECTL_PODS_JSON', '{\"items\":[]}'))\n"
            "elif 'get' in args and 'pods' in args and output_kind == 'wide':\n"
            "    sys.stdout.write('NAME READY STATUS RESTARTS AGE\\nclickhouse-0 0/1 Pending 0 5m\\n')\n"
            "elif 'get' in args and 'events' in args:\n"
            "    sys.stdout.write('LAST SEEN TYPE REASON OBJECT MESSAGE\\n5m Warning FailedScheduling pod/clickhouse-0 0/1 nodes are available\\n')\n",
            encoding="utf-8",
        )
        self.tool.chmod(0o755)

    def entries(self) -> list[dict[str, object]]:
        if not self.log.is_file():
            return []
        return [
            json.loads(line)
            for line in self.log.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]


class KubernetesDriverTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fake = _FakeKubectl(self)
        self.secrets_file = self.fake.tmp / "secrets.env"

    def _env(self, **extra: str) -> dict[str, str]:
        env = {
            "HOME": str(self.fake.tmp),
            "PATH": os.environ.get("PATH", ""),
            "KUBECTL": str(self.fake.tool),
            "K8S_SECRETS_FILE": str(self.secrets_file),
            "FAKE_KUBECTL_LOG": str(self.fake.log),
        }
        for key in (
            "CLICKHOUSE_USER",
            "CLICKHOUSE_PASSWORD",
            "CLICKHOUSE_GRAFANA_USER",
            "CLICKHOUSE_GRAFANA_PASSWORD",
            "GRAFANA_ADMIN_USER",
            "GRAFANA_ADMIN_PASSWORD",
            "GRAPHITE_SECRET_KEY",
        ):
            env[key] = ""
        env.update(extra)
        return env

    def _run(self, *args: str, **env: str) -> subprocess.CompletedProcess[str]:
        merged = self._env(**env)
        for key in list(merged):
            if merged[key] == "":
                merged.pop(key)
        return subprocess.run(
            [str(K8S_SH), *args],
            cwd=ROOT,
            env=merged,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_secrets_generate_random_private_values_without_printing(self) -> None:
        result = self._run("secrets")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertTrue(self.secrets_file.is_file())
        mode = stat.S_IMODE(self.secrets_file.stat().st_mode)
        self.assertEqual(0o600, mode)
        text = self.secrets_file.read_text(encoding="utf-8")
        module = _load_k8s_module()
        expected_keys = set(module.SECRET_KEYS)
        values = dict(
            line.split("=", 1)
            for line in text.splitlines()
            if line.strip() and not line.startswith("#")
        )
        self.assertEqual(expected_keys, set(values))
        self.assertEqual("brownfield", values["CLICKHOUSE_USER"])
        self.assertEqual("grafana", values["CLICKHOUSE_GRAFANA_USER"])
        self.assertEqual("admin", values["GRAFANA_ADMIN_USER"])
        for key in (
            "CLICKHOUSE_PASSWORD",
            "CLICKHOUSE_GRAFANA_PASSWORD",
            "GRAFANA_ADMIN_PASSWORD",
            "GRAPHITE_SECRET_KEY",
        ):
            self.assertGreaterEqual(len(values[key]), 32)
            self.assertNotIn("demo", values[key])
            self.assertNotIn(values[key], result.stdout)
        self.assertEqual([], self.fake.entries())

    def test_secrets_honor_local_environment_overrides_and_reject_bad_user(self) -> None:
        result = self._run(
            "secrets",
            GRAFANA_ADMIN_PASSWORD="local-password-value",
            CLICKHOUSE_PASSWORD="local-clickhouse-password",
        )
        self.assertEqual(0, result.returncode, result.stderr)
        values = _load_k8s_module().read_env_file(self.secrets_file)
        self.assertEqual("local-password-value", values["GRAFANA_ADMIN_PASSWORD"])
        self.assertEqual("local-clickhouse-password", values["CLICKHOUSE_PASSWORD"])
        self.assertNotIn("local-password-value", result.stdout)
        self.assertNotIn("local-clickhouse-password", result.stdout)

        bad_user = self._run("secrets", CLICKHOUSE_USER="bad user")
        self.assertEqual(1, bad_user.returncode)
        self.assertIn("CLICKHOUSE_USER", bad_user.stderr)

    def test_render_selects_overlay_without_mutating_cluster(self) -> None:
        for flags, expected in (
            ((), ROOT / "deploy"),
            (("--persist",), OVERLAY_DIR / "persist"),
            (("--nodeport",), OVERLAY_DIR / "nodeport"),
            (("--persist", "--nodeport"), OVERLAY_DIR / "persist-nodeport"),
            (("--talos",), ROOT / "deploy" / "k8s" / "overlays" / "local"),
        ):
            if self.fake.log.exists():
                self.fake.log.unlink()
            result = self._run("render", *flags)
            self.assertEqual(0, result.returncode, result.stderr)
            self.assertIn("kind: List", result.stdout)
            entries = self.fake.entries()
            self.assertEqual(1, len(entries))
            args = entries[0]["args"]
            self.assertEqual("kustomize", args[0])
            self.assertEqual(str(expected), args[1])

    def test_up_creates_namespace_secret_and_applies_then_waits(self) -> None:
        result = self._run("up", "--persist", "--timeout", "7s")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("Applying namespace", result.stdout)
        self.assertIn("Kubernetes stack applied.", result.stdout)
        self.assertNotIn("token_hex", result.stdout)
        entries = self.fake.entries()
        commands = [entry["args"] for entry in entries]
        self.assertEqual(["get", "nodes", "-o", "json"], commands[0])
        self.assertEqual(["-n", "graphite", "get", "pods", "-o", "json"], commands[1])
        self.assertEqual(
            ["apply", "-f", str(ROOT / "deploy/k8s/base/namespace.yaml")],
            commands[2],
        )
        self.assertEqual(
            [
                "-n",
                "graphite",
                "create",
                "secret",
                "generic",
                "graphite-secrets",
                f"--from-env-file={self.secrets_file}",
                "--dry-run=client",
                "-o",
                "yaml",
            ],
            commands[3],
        )
        self.assertEqual(["apply", "-f", "-"], commands[4])
        self.assertIn("kind: Secret", entries[4]["stdin"])
        self.assertEqual(
            ["apply", "-k", str(OVERLAY_DIR / "persist")],
            commands[5],
        )
        rollouts = commands[6:]
        self.assertEqual(8, len(rollouts))
        self.assertEqual(
            "statefulset/clickhouse",
            rollouts[0][rollouts[0].index("status") + 1],
        )
        self.assertIn("deployment/grafana", [row[row.index("status") + 1] for row in rollouts])
        self.assertTrue(all("--timeout=7s" in row for row in rollouts))
        self.assertEqual(0o600, stat.S_IMODE(self.secrets_file.stat().st_mode))

    def test_up_no_wait_skips_rollout_status(self) -> None:
        result = self._run("up", "--nodeport", "--no-wait")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("<node-ip>:30300", result.stdout)
        self.assertIn("<node-ip>:30204", result.stdout)
        entries = self.fake.entries()
        self.assertEqual(
            ["apply", "-k", str(OVERLAY_DIR / "nodeport")],
            entries[5]["args"],
        )
        self.assertEqual(6, len(entries))

    def test_talos_up_uses_ghcr_gitops_overlay_and_six_workloads(self) -> None:
        result = self._run("up", "--talos", "--timeout", "9s")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("Talos mode applied deploy/k8s/overlays/local", result.stdout)
        self.assertIn("GHCR image digests", result.stdout)
        commands = [entry["args"] for entry in self.fake.entries()]
        self.assertEqual(
            ["apply", "-k", str(ROOT / "deploy" / "k8s" / "overlays" / "local")],
            commands[5],
        )
        rollouts = commands[6:]
        self.assertEqual(6, len(rollouts))
        rollout_names = [row[row.index("status") + 1] for row in rollouts]
        self.assertEqual("statefulset/clickhouse", rollout_names[0])
        self.assertIn("deployment/graphite-web-exporter", rollout_names)
        self.assertNotIn("deployment/prometheus", rollout_names)
        self.assertNotIn("deployment/grafana", rollout_names)
        self.assertTrue(all("--timeout=9s" in row for row in rollouts))

    def test_talos_mode_rejects_persist_and_nodeport_flags(self) -> None:
        for args in (
            ("render", "--talos", "--persist"),
            ("up", "--talos", "--nodeport"),
            ("down", "--talos", "--persist"),
        ):
            result = self._run(*args)
            self.assertEqual(1, result.returncode, args)
            self.assertIn("cannot be combined", result.stderr)
        self.assertEqual([], self.fake.entries())

    def test_down_deletes_selected_kustomize_overlay(self) -> None:
        result = self._run("down", "--persist", "--nodeport")
        self.assertEqual(0, result.returncode, result.stderr)
        entries = self.fake.entries()
        self.assertEqual(
            [
                "delete",
                "-k",
                str(OVERLAY_DIR / "persist-nodeport"),
                "--ignore-not-found",
                "--wait=false",
            ],
            entries[0]["args"],
        )

        if self.fake.log.exists():
            self.fake.log.unlink()
        talos_down = self._run("down", "--talos")
        self.assertEqual(0, talos_down.returncode, talos_down.stderr)
        self.assertEqual(
            [
                "delete",
                "-k",
                str(ROOT / "deploy" / "k8s" / "overlays" / "local"),
                "--ignore-not-found",
                "--wait=false",
            ],
            self.fake.entries()[0]["args"],
        )

    def test_preflight_rejects_not_ready_nodes(self) -> None:
        nodes = json.dumps(
            {
                "items": [
                    {
                        "metadata": {"name": "talos-local-worker-1"},
                        "status": {"conditions": [{"type": "Ready", "status": "False"}]},
                    }
                ]
            }
        )
        result = self._run("up", FAKE_KUBECTL_NODES_JSON=nodes)
        self.assertEqual(1, result.returncode)
        self.assertIn("not Ready", result.stderr)
        self.assertIn("talos-local-worker-1", result.stderr)
        self.assertIn("K8S_SKIP_PREFLIGHT=1", result.stderr)
        entries = self.fake.entries()
        self.assertEqual(1, len(entries))
        self.assertEqual(["get", "nodes", "-o", "json"], entries[0]["args"])

    def test_preflight_rejects_unreachable_api(self) -> None:
        result = self._run("up", FAKE_KUBECTL_FAIL_MATCH="get nodes")
        self.assertEqual(1, result.returncode)
        self.assertIn("Kubernetes API is not reachable", result.stderr)
        self.assertIn("simulated kubectl failure", result.stderr)
        self.assertIn("make kubeconfig", result.stderr)
        self.assertIn("K8S_SKIP_PREFLIGHT=1", result.stderr)
        entries = self.fake.entries()
        self.assertEqual(1, len(entries))
        self.assertEqual(["get", "nodes", "-o", "json"], entries[0]["args"])

    def test_preflight_warns_about_terminating_pods(self) -> None:
        pods = json.dumps(
            {
                "items": [
                    {
                        "metadata": {
                            "name": "clickhouse-0",
                            "deletionTimestamp": "2026-12-22T04:00:00Z",
                        },
                        "spec": {"nodeName": "talos-local-worker-1"},
                    }
                ]
            }
        )
        result = self._run("up", "--no-wait", FAKE_KUBECTL_PODS_JSON=pods)
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("still Terminating", result.stderr)
        self.assertIn("clickhouse-0 (node talos-local-worker-1)", result.stderr)
        self.assertIn("Kubernetes stack applied.", result.stdout)

    def test_rollout_failure_collects_diagnostics(self) -> None:
        result = self._run("up", "--timeout", "5s", FAKE_KUBECTL_FAIL_MATCH="rollout")
        self.assertEqual(1, result.returncode)
        self.assertIn("Rollout did not complete; collecting diagnostics", result.stderr)
        self.assertIn("--- pods:", result.stderr)
        self.assertIn("clickhouse-0 0/1 Pending", result.stderr)
        self.assertIn("--- events:", result.stderr)
        self.assertIn("FailedScheduling", result.stderr)
        self.assertIn("Hint: inspect", result.stderr)

    def test_observability_secret_mirrors_grafana_password_without_printing(self) -> None:
        result = self._run(
            "observability-secret",
            CLICKHOUSE_GRAFANA_PASSWORD="local-grafana-password",
            MONITORING_NAMESPACE="monitoring",
        )
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("clickhouse-grafana", result.stdout)
        self.assertNotIn("local-grafana-password", result.stdout)
        entries = self.fake.entries()
        commands = [entry["args"] for entry in entries]
        self.assertEqual(
            [
                "-n",
                "monitoring",
                "create",
                "secret",
                "generic",
                "clickhouse-grafana",
                commands[0][6],
                "--dry-run=client",
                "-o",
                "yaml",
            ],
            commands[0],
        )
        self.assertTrue(str(commands[0][6]).startswith("--from-env-file="))
        self.assertEqual(
            "password=local-grafana-password\n",
            entries[0]["env_file"],
        )
        self.assertEqual(["apply", "-f", "-"], commands[1])
        self.assertIn("kind: Secret", entries[1]["stdin"])
        self.assertFalse(Path(str(commands[0][6]).split("=", 1)[1]).exists())

    def _write_fake_engine(self) -> Path:
        tool = self.fake.tmp / "fake-engine"
        tool.write_text(
            f"#!{sys.executable}\n"
            "import json, os, sys\n"
            "from pathlib import Path\n"
            "args = sys.argv[1:]\n"
            "with Path(os.environ['FAKE_ENGINE_LOG']).open('a', encoding='utf-8') as handle:\n"
            "    handle.write(json.dumps(args) + '\\n')\n"
            "fail_match = os.environ.get('FAKE_ENGINE_FAIL_MATCH', '')\n"
            "if fail_match and fail_match in ' '.join(args):\n"
            "    sys.stderr.write('simulated engine failure: ' + ' '.join(args) + '\\n')\n"
            "    sys.exit(1)\n"
            "if 'build' in args or args[:1] in (['tag'], ['push'], ['start'], ['run'], ['logs']):\n"
            "    if args[:1] == ['run']:\n"
            "        sys.stdout.write('container-id\\n')\n"
            "    sys.exit(0)\n"
            "if args[:2] == ['image', 'inspect']:\n"
            "    if os.environ.get('FAKE_ENGINE_MISSING_IMAGE') == args[2]:\n"
            "        sys.stderr.write('Error response from daemon: No such image: ' + args[2] + '\\n')\n"
            "        sys.exit(1)\n"
            "    sys.exit(0)\n"
            "if args[:1] == ['inspect']:\n"
            "    name = args[1]\n"
            "    registry_name = os.environ.get('FAKE_ENGINE_REGISTRY_NAME', 'graphite-rs-stack-registry')\n"
            "    if name == registry_name:\n"
            "        if os.environ.get('FAKE_ENGINE_REGISTRY_MISSING', '') == '1':\n"
            "            sys.stderr.write('Error: No such object: ' + name + '\\n')\n"
            "            sys.exit(1)\n"
            "        running = os.environ.get('FAKE_ENGINE_REGISTRY_RUNNING', 'true') == 'true'\n"
            "        sys.stdout.write(json.dumps([{'State': {'Running': running}}]))\n"
            "    else:\n"
            "        gateway = os.environ.get('FAKE_ENGINE_GATEWAY', '10.5.0.1')\n"
            "        node_ip = os.environ.get('FAKE_ENGINE_NODE_IP', '10.5.0.3')\n"
            "        sys.stdout.write(json.dumps([{'NetworkSettings': {'Networks': {'talos-local': {'Gateway': gateway, 'IPAddress': node_ip}}}}]))\n"
            "    sys.exit(0)\n"
            "if args[:1] == ['port']:\n"
            "    port = os.environ.get('FAKE_ENGINE_PORT', '5000')\n"
            "    lines = os.environ.get('FAKE_ENGINE_PORT_LINES')\n"
            "    if lines is None:\n"
            "        lines = f'0.0.0.0:{port}\\n[::]:{port}\\n'\n"
            "    sys.stdout.write(lines)\n"
            "    sys.exit(0)\n"
            "sys.stderr.write('unexpected fake engine args: ' + ' '.join(args) + '\\n')\n"
            "sys.exit(2)\n",
            encoding="utf-8",
        )
        tool.chmod(0o755)
        return tool

    def _write_fake_talosctl(self) -> Path:
        tool = self.fake.tmp / "fake-talosctl"
        tool.write_text(
            f"#!{sys.executable}\n"
            "import json, os, sys\n"
            "from pathlib import Path\n"
            "args = sys.argv[1:]\n"
            "with Path(os.environ['FAKE_TALOS_LOG']).open('a', encoding='utf-8') as handle:\n"
            "    handle.write(json.dumps(args) + '\\n')\n"
            "fail_match = os.environ.get('FAKE_TALOS_FAIL_MATCH', '')\n"
            "if fail_match and fail_match in ' '.join(args):\n"
            "    sys.stderr.write('simulated talosctl failure: ' + ' '.join(args) + '\\n')\n"
            "    sys.exit(1)\n"
            "if 'get' in args and 'machineconfig' in args:\n"
            "    sys.stdout.write(os.environ.get('FAKE_TALOS_CONFIG_JSON', '{\"spec\": {\"version\": \"v1alpha1\", \"machine\": {}}}'))\n"
            "    sys.exit(0)\n"
            "if 'patch' in args and 'machineconfig' in args:\n"
            "    sys.stdout.write('patched mc\\n')\n"
            "    sys.exit(0)\n"
            "sys.stderr.write('unexpected fake talosctl args: ' + ' '.join(args) + '\\n')\n"
            "sys.exit(2)\n",
            encoding="utf-8",
        )
        tool.chmod(0o755)
        return tool

    def _start_registry_server(self) -> int:
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                self.send_response(200)
                self.end_headers()

            def log_message(self, format: str, *args: object) -> None:
                return

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.shutdown)
        self.addCleanup(server.server_close)
        return int(server.server_address[1])

    def _talos_nodes_json(self, *, os_image: str = "Talos (v1.9.6)") -> str:
        nodes = []
        for name, ip in (
            ("talos-local-controlplane-1", "10.5.0.2"),
            ("talos-local-worker-1", "10.5.0.3"),
        ):
            nodes.append(
                {
                    "metadata": {"name": name},
                    "status": {
                        "addresses": [{"type": "InternalIP", "address": ip}],
                        "conditions": [{"type": "Ready", "status": "True"}],
                        "nodeInfo": {"osImage": os_image},
                    },
                }
            )
        return json.dumps({"items": nodes})

    def _talos_env(
        self,
        engine: Path,
        talosctl: Path,
        port: int,
        *,
        nodes_json: str | None = None,
        **extra: str,
    ) -> dict[str, str]:
        env = {
            "K8S_IMAGE_ENGINE": str(engine),
            "K8S_REGISTRY_ENGINE": str(engine),
            "TALOSCTL": str(talosctl),
            "K8S_REGISTRY_PORT": str(port),
            "FAKE_ENGINE_LOG": str(self.fake.tmp / "engine.jsonl"),
            "FAKE_ENGINE_PORT": str(port),
            "FAKE_ENGINE_REGISTRY_NAME": "graphite-rs-stack-registry",
            "FAKE_ENGINE_REGISTRY_MISSING": "1",
            "FAKE_ENGINE_GATEWAY": "10.5.0.1",
            "FAKE_ENGINE_NODE_IP": "10.5.0.3",
            "FAKE_TALOS_LOG": str(self.fake.tmp / "talosctl.jsonl"),
            "FAKE_KUBECTL_NODES_JSON": nodes_json or self._talos_nodes_json(),
        }
        env.update(extra)
        return env

    def _engine_entries(self) -> list[list[str]]:
        log = self.fake.tmp / "engine.jsonl"
        if not log.is_file():
            return []
        return [
            json.loads(line)
            for line in log.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    def _talos_entries(self) -> list[list[str]]:
        log = self.fake.tmp / "talosctl.jsonl"
        if not log.is_file():
            return []
        return [
            json.loads(line)
            for line in log.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    def test_talos_up_builds_pushes_and_configures_local_registry_mirror(self) -> None:
        engine = self._write_fake_engine()
        talosctl = self._write_fake_talosctl()
        port = self._start_registry_server()
        result = self._run(
            "up",
            "--timeout",
            "5s",
            **self._talos_env(engine, talosctl, port),
        )
        self.assertEqual(0, result.returncode, result.stderr + result.stdout)
        self.assertIn("Preparing local images for Talos nodes", result.stdout)
        self.assertIn("Building local images with:", result.stdout)
        self.assertIn("Starting local registry container graphite-rs-stack-registry", result.stdout)
        self.assertIn("Local registry endpoint for Talos nodes: http://10.5.0.1:", result.stdout)
        self.assertIn("Kubernetes stack applied.", result.stdout)

        engine_commands = self._engine_entries()
        builds = [args for args in engine_commands if "build" in args]
        self.assertEqual(6, len(builds))
        built_images = {args[args.index("-t") + 1] for args in builds}
        self.assertIn("localhost/brownfield/carbon-relay:local", built_images)
        self.assertIn("localhost/brownfield/go-carbon-rs:local", built_images)
        run_commands = [args for args in engine_commands if args and args[0] == "run"]
        self.assertEqual(1, len(run_commands))
        self.assertIn(f"0.0.0.0:{port}:5000", run_commands[0])
        pushes = [args for args in engine_commands if args and args[0] == "push"]
        self.assertEqual(6, len(pushes))
        self.assertIn(
            f"localhost:{port}/brownfield/carbon-relay:local",
            [args[1] for args in pushes],
        )

        talos_commands = self._talos_entries()
        patches = [
            args
            for args in talos_commands
            if "patch" in args and "machineconfig" in args
        ]
        self.assertEqual(2, len(patches))
        for args in patches:
            self.assertIn("--mode=no-reboot", args)
            self.assertIn("10.5.0.1", args[args.index("-p") + 1])
            self.assertIn(f"http://10.5.0.1:{port}", args[args.index("-p") + 1])
            patch = json.loads(args[args.index("-p") + 1])
            self.assertEqual("add", patch[0]["op"])
            self.assertEqual(
                {"mirrors": {"localhost": {"endpoints": [f"http://10.5.0.1:{port}"]}}},
                patch[0]["value"],
            )
            self.assertIn("--nodes", args)
        nodes_patched = {args[args.index("--nodes") + 1] for args in patches}
        self.assertEqual({"10.5.0.2", "10.5.0.3"}, nodes_patched)

        kubectl_commands = [entry["args"] for entry in self.fake.entries()]
        self.assertEqual(["get", "nodes", "-o", "json"], kubectl_commands[0])
        self.assertEqual(
            ["apply", "-k", str(ROOT / "deploy")],
            [row for row in kubectl_commands if "apply" in row and "-k" in row][0],
        )

    def test_talos_up_reuses_registry_and_skips_matching_mirror(self) -> None:
        engine = self._write_fake_engine()
        talosctl = self._write_fake_talosctl()
        port = self._start_registry_server()
        endpoint = f"http://10.5.0.1:{port}"
        config = {
            "node": "10.5.0.3",
            "spec": (
                "version: v1alpha1\n"
                "machine:\n"
                "    type: worker\n"
                "    registries:\n"
                "        mirrors:\n"
                "            localhost:\n"
                "                endpoints:\n"
                f"                    - {endpoint}\n"
            ),
        }
        result = self._run(
            "up",
            "--no-wait",
            **self._talos_env(
                engine,
                talosctl,
                port,
                FAKE_ENGINE_REGISTRY_MISSING="0",
                FAKE_ENGINE_REGISTRY_RUNNING="true",
                FAKE_TALOS_CONFIG_JSON=json.dumps(config),
            ),
        )
        self.assertEqual(0, result.returncode, result.stderr + result.stdout)
        self.assertIn("Reusing local registry graphite-rs-stack-registry", result.stdout)
        self.assertIn("already mirrors localhost", result.stdout)
        engine_commands = self._engine_entries()
        self.assertEqual([], [args for args in engine_commands if args and args[0] == "run"])
        self.assertEqual([], [args for args in engine_commands if args and args[0] == "start"])
        talos_commands = self._talos_entries()
        self.assertEqual(
            [],
            [args for args in talos_commands if "patch" in args and "machineconfig" in args],
        )
        kubectl_commands = [entry["args"] for entry in self.fake.entries()]
        rollouts = [row for row in kubectl_commands if "rollout" in row]
        self.assertEqual([], rollouts)
        self.assertEqual(
            ["apply", "-k", str(ROOT / "deploy")],
            [row for row in kubectl_commands if "apply" in row and "-k" in row][0],
        )

    def test_talos_up_patches_yaml_string_spec_from_real_talos_output(self) -> None:
        engine = self._write_fake_engine()
        talosctl = self._write_fake_talosctl()
        port = self._start_registry_server()
        endpoint = f"http://10.5.0.1:{port}"
        config = {
            "node": "10.5.0.2",
            "metadata": {"namespace": "config", "id": "v1alpha1"},
            "spec": "version: v1alpha1\nmachine:\n    type: controlplane\n",
        }
        result = self._run(
            "up",
            "--no-wait",
            **self._talos_env(
                engine,
                talosctl,
                port,
                FAKE_TALOS_CONFIG_JSON=json.dumps(config),
            ),
        )
        self.assertEqual(0, result.returncode, result.stderr + result.stdout)
        patches = [
            args
            for args in self._talos_entries()
            if "patch" in args and "machineconfig" in args
        ]
        self.assertEqual(2, len(patches))
        for args in patches:
            payload = json.loads(args[args.index("-p") + 1])
            self.assertEqual(
                {
                    "machine": {
                        "registries": {
                            "mirrors": {
                                "localhost": {"endpoints": [endpoint]}
                            }
                        }
                    }
                },
                payload,
            )

    def test_talos_up_preserves_existing_localhost_mirror_fields(self) -> None:
        engine = self._write_fake_engine()
        talosctl = self._write_fake_talosctl()
        port = self._start_registry_server()
        endpoint = f"http://10.5.0.1:{port}"
        config = {
            "spec": {
                "version": "v1alpha1",
                "machine": {
                    "registries": {
                        "mirrors": {
                            "localhost": {
                                "endpoints": ["https://old.example:5000"],
                                "skipFallback": True,
                            }
                        }
                    }
                },
            }
        }
        single_node = json.dumps(
            {
                "items": [
                    {
                        "metadata": {"name": "talos-local-worker-1"},
                        "status": {
                            "addresses": [
                                {"type": "InternalIP", "address": "10.5.0.3"}
                            ],
                            "conditions": [{"type": "Ready", "status": "True"}],
                            "nodeInfo": {"osImage": "Talos (v1.9.6)"},
                        },
                    }
                ]
            }
        )
        result = self._run(
            "up",
            "--no-wait",
            **self._talos_env(
                engine,
                talosctl,
                port,
                nodes_json=single_node,
                FAKE_TALOS_CONFIG_JSON=json.dumps(config),
            ),
        )
        self.assertEqual(0, result.returncode, result.stderr + result.stdout)
        patches = [
            args
            for args in self._talos_entries()
            if "patch" in args and "machineconfig" in args
        ]
        self.assertEqual(1, len(patches))
        patch = json.loads(patches[0][patches[0].index("-p") + 1])
        self.assertEqual(
            {
                "endpoints": [endpoint, "https://old.example:5000"],
                "skipFallback": True,
            },
            patch[0]["value"],
        )

    def test_talos_up_restarts_deployments_stuck_in_image_pull_backoff(self) -> None:
        engine = self._write_fake_engine()
        talosctl = self._write_fake_talosctl()
        port = self._start_registry_server()
        pods = json.dumps(
            {
                "items": [
                    {
                        "metadata": {
                            "name": "ingest-abc123",
                            "labels": {"app.kubernetes.io/name": "ingest"},
                        },
                        "status": {
                            "containerStatuses": [
                                {
                                    "state": {
                                        "waiting": {"reason": "ImagePullBackOff"}
                                    }
                                }
                            ]
                        },
                    }
                ]
            }
        )
        result = self._run(
            "up",
            "--timeout",
            "5s",
            **self._talos_env(
                engine,
                talosctl,
                port,
                FAKE_KUBECTL_PODS_JSON=pods,
            ),
        )
        self.assertEqual(0, result.returncode, result.stderr + result.stdout)
        self.assertIn(
            "Restarting deployment/ingest to recover image pull errors on ingest-abc123",
            result.stdout,
        )
        kubectl_commands = [entry["args"] for entry in self.fake.entries()]
        self.assertIn(
            [
                "-n",
                "graphite",
                "rollout",
                "restart",
                "deployment/ingest",
            ],
            kubectl_commands,
        )

    def test_talos_up_missing_talosctl_has_actionable_error(self) -> None:
        engine = self._write_fake_engine()
        port = self._start_registry_server()
        result = self._run(
            "up",
            "--no-wait",
            **self._talos_env(
                engine,
                self.fake.tmp / "no-such-talosctl",
                port,
                FAKE_ENGINE_REGISTRY_MISSING="0",
                FAKE_ENGINE_REGISTRY_RUNNING="true",
            ),
        )
        self.assertEqual(1, result.returncode)
        self.assertIn("could not run", result.stderr)
        self.assertIn("talosctl", result.stderr)
        self.assertIn("TALOSCTL", result.stderr)
        self.assertNotIn("Kubernetes stack applied.", result.stdout)

    def test_talos_up_mirror_patch_failure_reports_node_and_command(self) -> None:
        engine = self._write_fake_engine()
        talosctl = self._write_fake_talosctl()
        port = self._start_registry_server()
        result = self._run(
            "up",
            "--no-wait",
            **self._talos_env(
                engine,
                talosctl,
                port,
                FAKE_TALOS_FAIL_MATCH="patch machineconfig",
            ),
        )
        self.assertEqual(1, result.returncode)
        self.assertIn("failed to configure the Talos registry mirror", result.stderr)
        self.assertIn("talos-local-controlplane-1", result.stderr)
        self.assertIn("10.5.0.2", result.stderr)
        self.assertIn("simulated talosctl failure", result.stderr)

    def test_status_and_missing_kubectl_errors(self) -> None:
        status = self._run("status")
        self.assertEqual(0, status.returncode, status.stderr)
        self.assertEqual(
            [
                "-n",
                "graphite",
                "get",
                "pods,services,persistentvolumeclaims",
                "-o",
                "wide",
            ],
            self.fake.entries()[0]["args"],
        )
        missing = self._run("render", KUBECTL=str(self.fake.tmp / "no-such-kubectl"))
        self.assertEqual(1, missing.returncode)
        self.assertIn("could not run", missing.stderr)
        self.assertIn("KUBECTL", missing.stderr)


if __name__ == "__main__":
    unittest.main()
