from __future__ import annotations

import importlib.util
import json
import re
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SHA = "a" * 40
OTHER_SHA = "b" * 40


def _load_release_gate():
    path = ROOT / "scripts" / "release_gate.py"
    spec = importlib.util.spec_from_file_location("release_gate", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


rg = _load_release_gate()


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def make_stack(
    root: Path,
    version: str = "0.1.0",
    pin: str = SHA,
    suite: str = None,
    contract: str = None,
    with_workflows: bool = True,
) -> None:
    suite = suite or version
    contract = contract or version
    write(
        root / "Cargo.toml",
        '[workspace]\nresolver = "2"\nmembers = []\n\n'
        f'[workspace.package]\nversion = "{version}"\n',
    )
    write(
        root / "docs" / "contract" / "drop-in.md",
        "# Drop-in Compatibility Contract\n\n"
        "| Field | Value |\n| --- | --- |\n"
        f"| Contract version | `{contract}` (approved 2026-12-17) |\n"
        f"| Suite version | `{suite}` |\n",
    )
    write(root / "conformance" / "__init__.py", f'__version__ = "{version}"\n')
    write(
        root / "docker" / "carbon-relay.Dockerfile",
        f"FROM rust\nARG CARBON_RELAY_REF={pin}\n",
    )
    write(
        root / "docker" / "go-carbon-rs.Dockerfile",
        f"FROM rust\nARG GO_CARBON_RS_REF={pin}\n",
    )
    write(
        root / "docker" / "graphite-api.Dockerfile",
        f"FROM rust\nARG GRAPHITE_API_REF={pin}\n",
    )
    write(
        root / "CHANGELOG.md",
        "# Changelog\n\n## [Unreleased]\n\n## [0.1.0] - 2026-12-17\n\n"
        "### Added\n\n- Initial stack release.\n",
    )
    write(
        root / "README.md",
        "# Stack\n\nSee [contract](docs/contract/drop-in.md).\n\n"
        "## Known limitations\n\n- Demo stack only.\n",
    )
    gate_doc = "# Release gate\n\n" + "\n".join(
        f"- `{gate}`" for gate in rg.REQUIRED_GATES
    )
    write(root / "docs" / "release-gate.md", gate_doc + "\n")
    if with_workflows:
        write(
            root / ".github" / "workflows" / "release.yml",
            "on:\n  push:\n    tags: [\"v*\"]\njobs:\n  release:\n"
            "    uses: ./.github/workflows/component-release.yml\n",
        )
        tokens = "\n".join(
            f"# {token}" for token in rg.STACK_WORKFLOW_TOKENS
        )
        write(
            root / ".github" / "workflows" / "component-release.yml",
            "on:\n  workflow_call:\n"
            + tokens
            + f"\ndefault: {SHA}\n",
        )


def make_component(
    root: Path,
    component: str = "carbon-relay-rs",
    version: str = "0.1.3",
    changelog: str = None,
    readme: str = None,
    workflow: str = None,
) -> None:
    if component == "carbon-relay-rs":
        write(
            root / "crates" / "relay" / "Cargo.toml",
            f'[package]\nname = "carbon-relay"\nversion = "{version}"\n',
        )
    else:
        write(
            root / "Cargo.toml",
            f'[workspace.package]\nversion = "{version}"\n',
        )
    if changelog is None:
        changelog = (
            "# Changelog\n\n## [Unreleased]\n\n## [0.1.3] - 2026-12-17\n\n"
            "### Fixed\n\n- Release gate enforcement.\n"
        )
    write(root / "CHANGELOG.md", changelog)
    if readme is None:
        readme = (
            "# Component\n\n**Status: Partial — Tested (proof pending); not a proven drop-in replacement.**\n\n"
            "## Compatibility matrix\n\n| Capability | Status |\n| --- | --- |\n"
            "| Ingest | Tested (proof pending) |\n\n"
            "### Callouts\n\n1. Known gap: no Lean implementation-refinement proof.\n"
        )
    write(root / "README.md", readme)
    if workflow is None:
        workflow = (
            "name: release\non:\n  push:\n    tags: [\"v*\"]\njobs:\n"
            "  release:\n    uses: zerosoul13/graphite-rs-stack/"
            ".github/workflows/component-release.yml@"
            f"{SHA}\n"
            "    with:\n"
            f"      stack-ref: {SHA}\n"
        )
    write(root / ".github" / "workflows" / "release.yml", workflow)


class ReleaseGateTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.component = self.root / "component"
        self.stack = self.root / "stack"
        make_stack(self.stack)
        make_component(self.component)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _check(self, checks, name):
        return next(item for item in checks if item[0] == name)

    def test_component_verify_passes(self) -> None:
        checks = rg.verify_release(
            "carbon-relay-rs",
            "v0.1.3",
            self.component,
            self.stack,
            commit=SHA,
        )
        failed = [item for item in checks if not item[1]]
        self.assertEqual(failed, [])
        self.assertTrue(self._check(checks, "stack-pin")[1])
        self.assertTrue(self._check(checks, "release-notes")[1])

    def test_version_mismatch_fails(self) -> None:
        make_component(self.component, version="0.1.2")
        checks = rg.verify_release(
            "carbon-relay-rs", "v0.1.3", self.component, self.stack, commit=SHA
        )
        self.assertFalse(self._check(checks, "version-tag-match")[1])

    def test_stack_pin_mismatch_fails(self) -> None:
        checks = rg.verify_release(
            "carbon-relay-rs",
            "v0.1.3",
            self.component,
            self.stack,
            commit=OTHER_SHA,
        )
        ok, detail = self._check(checks, "stack-pin")[1:]
        self.assertFalse(ok)
        self.assertIn("update the stack Dockerfile pin", detail)

    def test_changelog_requires_release_entry_and_keep_a_changelog(self) -> None:
        changelog = "# Changelog\n\n## [Unreleased]\n\n### Added\n\n- Pending.\n"
        make_component(self.component, changelog=changelog)
        checks = rg.verify_release(
            "carbon-relay-rs", "v0.1.3", self.component, self.stack, commit=SHA
        )
        ok, detail = self._check(checks, "changelog")[1:]
        self.assertFalse(ok)
        self.assertIn("no '## [0.1.3]", detail)

        bad = (
            "# Changelog\n\n## [Unreleased]\n\n## [0.1.3] - nope\n\n"
            "### Notes\n\n- Wrong type.\n"
        )
        make_component(self.component, changelog=bad)
        checks = rg.verify_release(
            "carbon-relay-rs", "v0.1.3", self.component, self.stack, commit=SHA
        )
        ok, detail = self._check(checks, "changelog")[1:]
        self.assertFalse(ok)
        self.assertIn("malformed heading", detail)

    def test_workflow_must_call_shared_reusable_workflow(self) -> None:
        workflow = (
            "name: release\non:\n  push:\n    tags: [\"v*\"]\njobs:\n"
            "  image:\n    steps:\n      - run: gh release create v0\n"
        )
        make_component(self.component, workflow=workflow)
        checks = rg.verify_release(
            "carbon-relay-rs", "v0.1.3", self.component, self.stack, commit=SHA
        )
        self.assertFalse(self._check(checks, "release-workflow")[1])

    def test_workflow_rejects_floating_main_ref(self) -> None:
        workflow = (
            "name: release\non:\n  push:\n    tags: [\"v*\"]\njobs:\n"
            "  release:\n    uses: zerosoul13/graphite-rs-stack/"
            ".github/workflows/component-release.yml@main\n"
            "    with:\n"
            f"      stack-ref: {SHA}\n"
        )
        make_component(self.component, workflow=workflow)
        checks = rg.verify_release(
            "carbon-relay-rs", "v0.1.3", self.component, self.stack, commit=SHA
        )
        ok, detail = self._check(checks, "release-workflow")[1:]
        self.assertFalse(ok)
        self.assertIn("@main", detail)

    def test_workflow_accepts_release_gate_tag(self) -> None:
        workflow = (
            "name: release\non:\n  push:\n    tags: [\"v*\"]\njobs:\n"
            "  release:\n    uses: zerosoul13/graphite-rs-stack/"
            ".github/workflows/component-release.yml@release-gate\n"
            "    with:\n"
            "      stack-ref: release-gate\n"
        )
        make_component(self.component, workflow=workflow)
        checks = rg.verify_release(
            "carbon-relay-rs", "v0.1.3", self.component, self.stack, commit=SHA
        )
        self.assertTrue(self._check(checks, "release-workflow")[1])

    def test_stack_workflow_rejects_main_stack_ref_default(self) -> None:
        path = self.stack / ".github" / "workflows" / "component-release.yml"
        text = path.read_text(encoding="utf-8")
        path.write_text(
            text.replace(f"default: {SHA}", "default: main"),
            encoding="utf-8",
        )
        checks = rg.verify_release(
            "graphite-rs-stack", "v0.1.0", self.stack, self.stack
        )
        ok, detail = self._check(checks, "release-workflow")[1:]
        self.assertFalse(ok)
        self.assertIn("stack-ref", detail)

    def test_release_notes_state_proven_surface_and_gaps(self) -> None:
        notes = rg.build_release_notes(
            "carbon-relay-rs",
            "v0.1.3",
            self.component,
            self.stack,
            commit=SHA,
            run_url="https://example.test/run/1",
            date_str="2026-12-17",
        )
        self.assertIn("## Proven surface", notes)
        self.assertIn("Tested (proof pending)", notes)
        self.assertIn("## Known gaps", notes)
        self.assertIn("Known gap: no Lean implementation-refinement proof", notes)
        self.assertIn("README.md#compatibility-matrix", notes)
        self.assertIn("## Artifacts and SBOM", notes)
        self.assertIn("## Rollback", notes)
        self.assertEqual(rg.validate_notes(notes, "carbon-relay-rs"), [])

    def test_notes_anchor_matches_parenthetical_matrix_heading(self) -> None:
        readme = (
            "# go-carbon-rs\n\n**Status: Partial — Tested (proof pending).**\n\n"
            "## Compatibility matrix (contract v0.1.0)\n\n| Clause | Status |\n"
            "| --- | --- |\n| ING | Tested (proof pending) |\n\n"
            "## Deliberate deviations and gaps\n\n- No refinement proof.\n"
        )
        make_component(self.component, component="go-carbon-rs", readme=readme)
        notes = rg.build_release_notes(
            "go-carbon-rs", "v0.1.3", self.component, self.stack, commit=SHA
        )
        self.assertIn("#compatibility-matrix-contract-v010", notes)
        self.assertIn("No refinement proof", notes)
        self.assertEqual(rg.validate_notes(notes, "go-carbon-rs"), [])

    def test_stack_verify_passes_and_checks_versions(self) -> None:
        checks = rg.verify_release(
            "graphite-rs-stack", "v0.1.0", self.stack, self.stack
        )
        failed = [item for item in checks if not item[1]]
        self.assertEqual(failed, [])
        notes = rg.build_release_notes(
            "graphite-rs-stack",
            "v0.1.0",
            self.stack,
            self.stack,
            commit=SHA,
        )
        self.assertIn("## Proven surface", notes)
        self.assertIn("docs/contract/drop-in.md", notes)
        self.assertIn("## Known gaps", notes)
        self.assertEqual(rg.validate_notes(notes, "graphite-rs-stack"), [])

        make_stack(self.stack, suite="0.2.0")
        checks = rg.verify_release(
            "graphite-rs-stack", "v0.1.0", self.stack, self.stack
        )
        self.assertFalse(self._check(checks, "stack-contract-suite-version")[1])

    def test_sbom_is_cyclonedx_with_cargo_and_stack_pins(self) -> None:
        write(
            self.stack / "Cargo.lock",
            'version = 4\n\n[[package]]\nname = "serde"\nversion = "1.0.0"\n'
            'source = "registry+https://github.com/rust-lang/crates.io-index"\n'
            f'checksum = "{"c" * 64}"\n',
        )
        write(
            self.stack / "compose.yaml",
            "services:\n  clickhouse:\n    image: clickhouse/clickhouse-server:26.3.78.119\n"
            "  local:\n    image: localhost/brownfield/go-carbon-rs:local\n",
        )
        sbom = rg.build_sbom(
            "graphite-rs-stack",
            self.stack,
            self.stack,
            timestamp="2026-12-17T00:00:00Z",
        )
        self.assertEqual(sbom["bomFormat"], "CycloneDX")
        self.assertEqual(sbom["specVersion"], "1.5")
        self.assertEqual(sbom["metadata"]["timestamp"], "2026-12-17T00:00:00Z")
        names = {item["name"] for item in sbom["components"]}
        self.assertIn("serde", names)
        self.assertIn("clickhouse/clickhouse-server", names)
        self.assertIn("carbon-relay-rs", names)
        self.assertNotIn("localhost/brownfield/go-carbon-rs", names)
        serde = next(item for item in sbom["components"] if item["name"] == "serde")
        self.assertEqual(serde["purl"], "pkg:cargo/serde@1.0.0")
        self.assertEqual(serde["hashes"][0]["alg"], "SHA-256")

    def test_policy_and_docs_stay_aligned(self) -> None:
        gate_doc = (ROOT / "docs" / "release-gate.md").read_text(encoding="utf-8")
        for gate in rg.REQUIRED_GATES:
            self.assertIn(gate, gate_doc)
        workflow = (
            ROOT / ".github" / "workflows" / "component-release.yml"
        ).read_text(encoding="utf-8")
        for token in rg.STACK_WORKFLOW_TOKENS:
            self.assertIn(token, workflow)
        for component in ("carbon-relay-rs", "go-carbon-rs", "graphite-api-rs"):
            self.assertIn(component, workflow)
        self.assertIn("graphite-rs-stack", workflow)
        self.assertRegex(
            workflow,
            re.compile(r"^\s*default:\s*(release-gate|[0-9a-f]{40})\s*$", re.MULTILINE),
        )
        self.assertNotIn("default: main", workflow)
        self.assertIn("release-gate", gate_doc)
        cargo = (ROOT / "Cargo.toml").read_text(encoding="utf-8")
        self.assertIn("members = []", cargo)
        self.assertIn('exclude = ["crates/ingest", "crates/graphite-api"]', cargo)
        self.assertIn("retired", (ROOT / "crates" / "README.md").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
