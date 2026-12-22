"""Structure checks for the reusable PR-time component gate (BRO-233).

Stdlib-only text assertions: the gate must stay a reusable workflow that proves
the component at the PR head SHA, runs authoritative golden-signal conformance
and proof-freshness, and never publishes.
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "component-conformance.yml"


class ComponentConformanceWorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.text = WORKFLOW.read_text(encoding="utf-8")

    def test_is_reusable_with_required_inputs(self) -> None:
        self.assertIn("workflow_call:", self.text)
        for name in ("component:", "ref:", "stack-ref:", "base-ref:"):
            self.assertIn(f"      {name}", self.text)

    def test_exposes_the_required_check_names(self) -> None:
        # Branch protection requires these exact job names.
        self.assertRegex(self.text, r"(?m)^  stack-conformance:\n    name: stack-conformance$")
        self.assertRegex(self.text, r"(?m)^  proof-freshness:\n    name: proof-freshness$")

    def test_overrides_the_component_build_arg_to_the_pr_head(self) -> None:
        self.assertIn("GO_CARBON_RS_REF", self.text)
        self.assertIn("GRAPHITE_API_REF", self.text)
        self.assertIn("compose.pr-override.yaml", self.text)
        self.assertRegex(self.text, r"\^\[0-9a-f\]\{40\}\$")

    def test_runs_golden_signal_conformance_and_proof_freshness(self) -> None:
        self.assertIn("python3 -m conformance run", self.text)
        self.assertIn("targets/graphite-rs-stack.json", self.text)
        self.assertIn("--no-lifecycle", self.text)
        self.assertIn("proof_freshness.py", self.text)
        self.assertIn("--lean-only --require-lean-build", self.text)

    def test_never_publishes(self) -> None:
        for forbidden in ("gh release", "docker push", "docker login", "packages: write", "contents: write"):
            self.assertNotIn(forbidden, self.text)

    def test_compose_override_service_names_exist(self) -> None:
        compose = (ROOT / "compose.yaml").read_text(encoding="utf-8")
        for service, dockerfile, arg in (
            ("ingest", "go-carbon-rs.Dockerfile", "GO_CARBON_RS_REF"),
            ("graphite-api", "graphite-api.Dockerfile", "GRAPHITE_API_REF"),
        ):
            self.assertRegex(compose, rf"(?m)^  {re.escape(service)}:\n")
            self.assertIn(f"service={service};", self.text)
            docker = (ROOT / "docker" / dockerfile).read_text(encoding="utf-8")
            self.assertRegex(docker, rf"(?m)^ARG {arg}=")
            self.assertIn(arg, self.text)


if __name__ == "__main__":
    unittest.main()
