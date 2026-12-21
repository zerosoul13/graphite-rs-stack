from __future__ import annotations

import importlib.util
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load_module():
    path = ROOT / "scripts" / "gitops_images.py"
    spec = importlib.util.spec_from_file_location("gitops_images", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


DIGEST_A = "sha256:" + "a" * 64
DIGEST_B = "sha256:" + "b" * 64


class GitopsImagesTests(unittest.TestCase):
    def setUp(self) -> None:
        self.module = _load_module()

    def test_all_six_services_have_canonical_images(self) -> None:
        self.assertEqual(
            sorted(self.module.SERVICES),
            [
                "carbon-relay",
                "grafana",
                "graphite-api",
                "graphite-web",
                "graphite-web-exporter",
                "ingest",
            ],
        )
        self.assertEqual(
            self.module.image_repo_for("ingest"), "ghcr.io/zerosoul13/go-carbon-rs"
        )
        self.assertEqual(
            self.module.image_repo_for("carbon-relay"),
            "ghcr.io/zerosoul13/carbon-relay-rs",
        )
        self.assertEqual(
            self.module.image_repo_for("graphite-api"),
            "ghcr.io/zerosoul13/graphite-api-rs",
        )

    def test_env_file_is_created_then_updated_in_place(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "images.env"
            self.assertTrue(self.module.apply_update(path, "ingest", DIGEST_A))
            text = path.read_text(encoding="utf-8")
            self.assertIn(
                f"INGEST_IMAGE=ghcr.io/zerosoul13/go-carbon-rs@{DIGEST_A}", text
            )
            self.assertFalse(self.module.apply_update(path, "ingest", DIGEST_A))
            self.assertTrue(self.module.apply_update(path, "ingest", DIGEST_B))
            text = path.read_text(encoding="utf-8")
            self.assertIn(
                f"INGEST_IMAGE=ghcr.io/zerosoul13/go-carbon-rs@{DIGEST_B}", text
            )
            self.assertEqual(text.count("INGEST_IMAGE="), 1)

    def test_env_file_only_touches_requested_service(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "images.env"
            self.module.apply_update(path, "grafana", DIGEST_A)
            self.module.apply_update(path, "graphite-web", DIGEST_B)
            text = path.read_text(encoding="utf-8")
            self.assertIn(f"GRAFANA_IMAGE=ghcr.io/zerosoul13/grafana@{DIGEST_A}", text)
            self.assertIn(
                f"GRAPHITE_WEB_IMAGE=ghcr.io/zerosoul13/graphite-web@{DIGEST_B}", text
            )

    def test_kustomization_updates_digest_and_removes_new_tag(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "kustomization.yaml"
            path.write_text(
                "apiVersion: kustomize.config.k8s.io/v1beta1\n"
                "kind: Kustomization\n"
                "resources:\n"
                "  - ../../base\n"
                "images:\n"
                "  - name: ghcr.io/zerosoul13/graphite-web\n"
                "    newTag: main\n",
                encoding="utf-8",
            )
            self.assertTrue(
                self.module.apply_update(path, "graphite-web", DIGEST_A)
            )
            text = path.read_text(encoding="utf-8")
            self.assertIn(f"    digest: {DIGEST_A}", text)
            self.assertNotIn("newTag", text)
            self.assertTrue(
                self.module.apply_update(path, "grafana", DIGEST_B)
            )
            text = path.read_text(encoding="utf-8")
            self.assertIn("  - name: ghcr.io/zerosoul13/grafana", text)
            self.assertIn(f"    digest: {DIGEST_B}", text)

    def test_kustomization_maps_compose_name_to_ghcr_digest(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "kustomization.yaml"
            path.write_text(
                "apiVersion: kustomize.config.k8s.io/v1beta1\n"
                "kind: Kustomization\n"
                "resources:\n"
                "  - ../../base\n"
                "images:\n"
                "  - name: localhost/brownfield/go-carbon-rs\n"
                "    newName: ghcr.io/zerosoul13/go-carbon-rs\n"
                "    newTag: main\n"
                "  - name: localhost/brownfield/grafana\n"
                "    newName: ghcr.io/zerosoul13/grafana\n"
                "    newTag: main\n",
                encoding="utf-8",
            )
            self.assertTrue(self.module.apply_update(path, "ingest", DIGEST_A))
            text = path.read_text(encoding="utf-8")
            self.assertIn("  - name: localhost/brownfield/go-carbon-rs", text)
            self.assertIn("    newName: ghcr.io/zerosoul13/go-carbon-rs", text)
            self.assertIn(f"    digest: {DIGEST_A}", text)
            self.assertNotIn("newTag", text.split("  - name: localhost/brownfield/grafana")[0])
            self.assertIn("newTag: main", text)

    def test_checked_in_values_file_lists_every_service(self) -> None:
        path = ROOT / "deploy/k8s/overlays/local/images.env"
        text = path.read_text(encoding="utf-8")
        for service in self.module.SERVICES:
            self.assertIn(self.module.env_key_for(service) + "=", text)

    def test_rejects_non_sha256_digest(self) -> None:
        with self.assertRaises(SystemExit):
            self.module.digest_ref("ghcr.io/zerosoul13/grafana", "latest")

    def test_publish_workflow_covers_main_tags_and_gitops_values(self) -> None:
        workflow = (
            ROOT / ".github/workflows/publish-images.yml"
        ).read_text(encoding="utf-8")
        self.assertIn("branches: [main]", workflow)
        self.assertIn('tags: ["v*"]', workflow)
        self.assertIn("deploy/k8s/overlays/local/images.env", workflow)
        self.assertIn("deploy/k8s/overlays/local/kustomization.yaml", workflow)
        self.assertIn("grep -q '^images:'", workflow)
        self.assertIn("scripts/gitops_images.py", workflow)
        for service in ("graphite-web", "graphite-web-exporter", "grafana"):
            self.assertIn(service, workflow)

    def test_component_reusable_workflows_are_present(self) -> None:
        publish = (
            ROOT / ".github/workflows/publish-component-image.yml"
        ).read_text(encoding="utf-8")
        self.assertIn("workflow_call", publish)
        self.assertIn("GITOPS_DEPLOY_KEY", publish)
        self.assertIn("deploy/k8s/overlays/local/images.env", publish)
        self.assertIn("deploy/k8s/overlays/local/kustomization.yaml", publish)
        propagate = (
            ROOT / ".github/workflows/propagate-component-digest.yml"
        ).read_text(encoding="utf-8")
        self.assertIn("workflow_call", propagate)
        self.assertIn("workflow_run.conclusion", propagate)
        self.assertIn("deploy/k8s/overlays/local/images.env", propagate)
        self.assertIn("deploy/k8s/overlays/local/kustomization.yaml", propagate)


if __name__ == "__main__":
    unittest.main()
