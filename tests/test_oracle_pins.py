from __future__ import annotations

import importlib.util
import json
import shutil
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load_module():
    path = ROOT / "scripts" / "check_oracle_pins.py"
    spec = importlib.util.spec_from_file_location("check_oracle_pins", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class OraclePinTests(unittest.TestCase):
    def test_repository_pins_are_consistent(self) -> None:
        module = _load_module()
        report = module.run_checks(root=ROOT)
        self.assertEqual(report["status"], "ok", report["errors"])
        names = {check["name"] for check in report["checks"]}
        self.assertIn("contract section 2.1", names)
        self.assertIn("contract section 2.2", names)
        self.assertIn("matrix", names)
        self.assertIn("target targets/reference-graphite.json", names)
        self.assertIn("target targets/legacy-graphite-api.json", names)
        self.assertIn("dockerfile legacy-graphite-api", names)

    def test_target_drift_is_rejected(self) -> None:
        module = _load_module()
        with tempfile.TemporaryDirectory() as directory:
            temp_root = Path(directory)
            for relative in ("oracles", "targets", "docs/adr", "docs/contract"):
                shutil.copytree(ROOT / relative, temp_root / relative)
            shutil.copy2(ROOT / "docs/oracle-matrix.md", temp_root / "docs/oracle-matrix.md")
            shutil.copytree(
                ROOT / "docker/reference", temp_root / "docker/reference"
            )
            target_path = temp_root / "targets/reference-graphite.json"
            target = json.loads(target_path.read_text(encoding="utf-8"))
            target["oracles"]["graphite-web"] = "1.1.10 (stale-commit)"
            target_path.write_text(json.dumps(target), encoding="utf-8")
            report = module.run_checks(root=temp_root)
            self.assertEqual(report["status"], "failed")
            self.assertTrue(
                any("target targets/reference-graphite.json" in error for error in report["errors"]),
                report["errors"],
            )

    def test_component_script_pin_check(self) -> None:
        module = _load_module()
        manifest, _ = module.load_manifest(ROOT)
        with tempfile.TemporaryDirectory() as directory:
            component = Path(directory)
            (component / "scripts").mkdir()
            script = component / "scripts/build-oracle.sh"
            script.write_text(
                "#!/usr/bin/env bash\ncommit=e1c18be\n", encoding="utf-8"
            )
            result = module.CheckResult()
            module.check_component_scripts(
                manifest, {"carbon-relay-rs": component}, result
            )
            self.assertEqual(result.errors, [])
            script.write_text(
                "#!/usr/bin/env bash\ncommit=deadbeef\n", encoding="utf-8"
            )
            result = module.CheckResult()
            module.check_component_scripts(
                manifest, {"carbon-relay-rs": component}, result
            )
            self.assertTrue(any("deadbeef" in error for error in result.errors))

    def test_upstream_detects_newer_stable_tag_only(self) -> None:
        module = _load_module()
        manifest, _ = module.load_manifest(ROOT)
        tags = {
            "grafana/carbon-relay-ng": ["v1.5.22", "v1.5.21"],
            "go-graphite/go-carbon": ["v0.20.0", "v0.19.1"],
            "graphite-project/graphite-web": ["1.2.1-pre2", "1.1.10"],
            "brutasse/graphite-api": ["1.1.3", "1.1.2"],
            "graphite-project/whisper": ["1.1.10", "1.1.9"],
        }
        results = module.check_upstream(manifest, lambda repo: tags[repo])
        by_pin = {entry["pin"]: entry for entry in results}
        self.assertEqual(by_pin["go-carbon"]["status"], "newer")
        self.assertEqual(by_pin["go-carbon"]["latest"], "v0.20.0")
        self.assertEqual(by_pin["graphite-web"]["status"], "pinned")
        self.assertEqual(by_pin["graphite-web"]["latest"], "1.1.10")
        self.assertEqual(by_pin["carbon-relay-ng"]["status"], "pinned")
        self.assertEqual(by_pin["graphite-api"]["status"], "pinned")
        self.assertEqual(by_pin["whisper"]["status"], "pinned")

    def test_upstream_missing_tag_and_fetch_failure(self) -> None:
        module = _load_module()
        manifest, _ = module.load_manifest(ROOT)

        def fetch(repo: str):
            if repo == "go-graphite/go-carbon":
                raise OSError("network unavailable")
            if repo == "graphite-project/whisper":
                return ["1.1.11"]
            return {
                "grafana/carbon-relay-ng": ["v1.5.22"],
                "graphite-project/graphite-web": ["1.1.10"],
                "brutasse/graphite-api": ["1.1.3"],
            }[repo]

        results = module.check_upstream(manifest, fetch)
        by_pin = {entry["pin"]: entry for entry in results}
        self.assertEqual(by_pin["go-carbon"]["status"], "unknown")
        self.assertIn("network unavailable", by_pin["go-carbon"]["detail"])
        self.assertEqual(by_pin["whisper"]["status"], "missing_tag")

    def test_upstream_drift_is_recorded_without_failing_pin_check(self) -> None:
        module = _load_module()
        tags = {
            "grafana/carbon-relay-ng": ["v1.5.22"],
            "go-graphite/go-carbon": ["v0.20.0", "v0.19.1"],
            "graphite-project/graphite-web": ["1.1.10"],
            "brutasse/graphite-api": ["1.1.3"],
            "graphite-project/whisper": ["1.1.10"],
        }
        report = module.run_checks(
            root=ROOT, upstream_tags=lambda repo: tags[repo]
        )
        self.assertEqual(report["status"], "ok")
        self.assertEqual(len(report["upstream_drift"]), 1)
        self.assertEqual(report["upstream_drift"][0]["pin"], "go-carbon")

    def test_prerelease_versions_are_ignored(self) -> None:
        module = _load_module()
        self.assertIsNone(module.parse_version("1.2.1-pre2"))
        self.assertEqual(module.parse_version("v0.19.1"), (0, 19, 1))
        self.assertEqual(module.normalize_version("v1.5.22"), "1.5.22")


if __name__ == "__main__":
    unittest.main()
