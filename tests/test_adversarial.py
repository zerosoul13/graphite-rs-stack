"""Unit checks for the BRO-48 adversarial corpus, runner helpers, and evidence."""

from __future__ import annotations

import importlib.util
import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ADVERSARIAL = ROOT / "adversarial"


def load_module():
    spec = importlib.util.spec_from_file_location("adversarial_run", ADVERSARIAL / "run.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


class AdversarialCorpusTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.run_mod = load_module()
        cls.api = json.loads((ADVERSARIAL / "corpus" / "api.json").read_text(encoding="utf-8"))
        cls.cache = json.loads((ADVERSARIAL / "corpus" / "cache.json").read_text(encoding="utf-8"))
        cls.relay = json.loads((ADVERSARIAL / "corpus" / "relay.json").read_text(encoding="utf-8"))
        cls.stack = json.loads((ADVERSARIAL / "corpus" / "stack.json").read_text(encoding="utf-8"))
        cls.evidence = json.loads((ROOT / "reports" / "adversarial.json").read_text(encoding="utf-8"))
        cls.dispositions = json.loads(
            (ADVERSARIAL / "dispositions.json").read_text(encoding="utf-8")
        )

    def test_corpus_ids_are_unique_and_profiles_valid(self):
        ids = [case["id"] for case in self.api["cases"]]
        self.assertEqual(len(ids), len(set(ids)))
        for case in self.api["cases"]:
            profiles = case.get("profiles", ["graphite-web", "graphite-api"])
            self.assertTrue(set(profiles) <= {"graphite-web", "graphite-api"})
            self.assertTrue(case["params"])
        cache_ids = [case["id"] for case in self.cache["cases"]]
        self.assertEqual(len(cache_ids), len(set(cache_ids)))
        for case in self.cache["cases"]:
            self.assertTrue(case["prefix"])
            self.assertTrue(case["lines"])
        relay_ids = [
            "config:" + case["id"] for case in self.relay["config_cases"]
        ] + ["wire:" + case["id"] for case in self.relay["wire_cases"]]
        self.assertEqual(len(relay_ids), len(set(relay_ids)))
        stack_ids = [query["id"] for query in self.stack["queries"]]
        self.assertEqual(len(stack_ids), len(set(stack_ids)))

    def test_placeholders_substitute_completely(self):
        base, now = 1_700_000_040, 1_700_003_640
        for case in self.api["cases"]:
            for key, value in case["params"].items():
                for item in value if isinstance(value, list) else [value]:
                    if isinstance(item, str):
                        rendered = item
                        for token, number in (("@BASE", base), ("@NOW", now)):
                            rendered = re.sub(
                                re.escape(token) + r"([+-]\d+)?",
                                lambda m, n=number: str(
                                    n + (int(m.group(1)) if m.group(1) else 0)
                                ),
                                rendered,
                            )
                        self.assertNotIn("@", rendered, f"{case['id']}.{key}")
        for case in self.cache["cases"]:
            for line in case["lines"]:
                rendered = self.run_mod.substitute(line, base, now, now)
                self.assertNotIn("{BASE}", rendered)
                self.assertNotIn("{NOW", rendered)
                self.assertNotIn("{X", rendered)

    def test_render_normalization_and_comparison(self):
        oracle = {
            "status": 200,
            "json": [
                {
                    "target": "m",
                    "datapoints": [[1.0, 100], [float("inf"), 160], [None, 220]],
                    "tags": {"name": "m"},
                }
            ],
        }
        subject = {
            "status": 200,
            "json": [
                {
                    "target": "m",
                    "datapoints": [[1.0, 100], [None, 160], [None, 220]],
                    "tags": {"name": "m"},
                }
            ],
        }
        result = self.run_mod.compare_render_case(
            oracle, subject, "graphite-web", check_tags=True, out_of_scope=False
        )
        self.assertEqual(result["verdict"], "pass")
        self.assertTrue(result["tags_match"])

        # Tag differences are reported separately on the primary profile.
        subject["json"][0]["tags"] = {}
        result = self.run_mod.compare_render_case(
            oracle, subject, "graphite-web", check_tags=True, out_of_scope=False
        )
        self.assertEqual(result["verdict"], "divergence")
        self.assertFalse(result["tags_match"])

        # Error statuses must match.
        result = self.run_mod.compare_render_case(
            {"status": 400, "json": None},
            {"status": 200, "json": []},
            "graphite-web",
            check_tags=True,
            out_of_scope=False,
        )
        self.assertEqual(result["verdict"], "divergence")

    def test_evidence_covers_every_corpus_case(self):
        components = self.evidence["components"]
        api_keys = {
            f"api:{case['profile']}:{case['id']}"
            for case in components["api"]["cases"]
        }
        expected_api = {
            f"api:{profile}:{case['id']}"
            for case in self.api["cases"]
            for profile in case.get("profiles", ["graphite-web", "graphite-api"])
        }
        self.assertEqual(api_keys, expected_api)
        self.assertEqual(
            {case["id"] for case in components["cache"]["cases"]},
            {case["id"] for case in self.cache["cases"]},
        )
        expected_relay = {"config:" + c["id"] for c in self.relay["config_cases"]} | {
            "wire:" + c["id"] for c in self.relay["wire_cases"]
        }
        self.assertEqual({case["id"] for case in components["relay"]["cases"]}, expected_relay)
        self.assertEqual(
            {case["id"] for case in components["stack"]["cases"]},
            {query["id"] for query in self.stack["queries"]},
        )
        for component, data in components.items():
            summary = self.evidence["summary"][component]
            self.assertEqual(summary["total"], len(data["cases"]))
            self.assertEqual(
                summary["passed"],
                sum(1 for case in data["cases"] if case["verdict"] == "pass"),
            )
            self.assertEqual(
                summary["divergences"],
                sum(1 for case in data["cases"] if case["verdict"] == "divergence"),
            )

    def test_every_divergence_has_a_honest_disposition(self):
        for component, data in self.evidence["components"].items():
            for case in data["cases"]:
                if case["verdict"] == "divergence":
                    self.assertNotEqual(
                        case["disposition"],
                        "divergence",
                        f"{component}:{case['id']} lacks a triage disposition",
                    )
                    self.assertIn(
                        case["disposition"],
                        {"fixed", "tracked", "out-of-scope", "deliberate-out-of-scope"},
                    )
        # Every disposition key must refer to a recorded case.
        recorded = set()
        for component, data in self.evidence["components"].items():
            for case in data["cases"]:
                profile = case.get("profile")
                if profile:
                    recorded.add(f"{component}:{profile}:{case['id']}")
                recorded.add(f"{component}:{case['id']}")
        unknown = sorted(set(self.dispositions) - recorded)
        self.assertEqual(unknown, [], "dispositions reference unknown cases")

    def test_checked_in_evidence_passes_disposition_gate(self):
        gate = self.run_mod.evaluate_gate(self.evidence, self.dispositions)
        self.assertEqual(gate["status"], "passed", gate["unexpected"])
        self.assertEqual(gate["unexpected_count"], 0)
        self.assertEqual(gate["accepted"]["tracked"], 24)
        self.assertEqual(gate["accepted"]["out-of-scope"], 6)
        self.assertEqual(gate["accepted"]["deliberate-out-of-scope"], 1)

    def test_gate_accepts_tracked_and_deliberate_dispositions(self):
        fixtures = ROOT / "tests" / "fixtures" / "adversarial"
        evidence = json.loads(
            (fixtures / "clean_with_dispositions.json").read_text(encoding="utf-8")
        )
        dispositions = json.loads(
            (fixtures / "expected_dispositions.json").read_text(encoding="utf-8")
        )
        self.run_mod.annotate_dispositions(evidence, dispositions)
        gate = self.run_mod.evaluate_gate(evidence, dispositions)
        self.assertEqual(gate["status"], "passed", gate["unexpected"])
        self.assertEqual(gate["accepted"]["tracked"], 1)
        self.assertEqual(gate["accepted"]["deliberate-out-of-scope"], 1)
        cache_case = evidence["components"]["cache"]["cases"][1]
        self.assertEqual(cache_case["disposition"], "tracked")
        self.assertEqual(cache_case["follow_up"], "BRO-999")

    def test_gate_fails_unexpected_divergence_and_regressed_fixed_case(self):
        fixtures = ROOT / "tests" / "fixtures" / "adversarial"
        evidence = json.loads(
            (fixtures / "unexpected_divergence.json").read_text(encoding="utf-8")
        )
        dispositions = json.loads(
            (fixtures / "expected_dispositions.json").read_text(encoding="utf-8")
        )
        self.run_mod.annotate_dispositions(evidence, dispositions)
        gate = self.run_mod.evaluate_gate(evidence, dispositions)
        self.assertEqual(gate["status"], "failed")
        self.assertEqual(gate["unexpected_count"], 2)
        keys = {item["key"]: item for item in gate["unexpected"]}
        self.assertIn("cache:unexpected-divergence", keys)
        self.assertIn("lacks an explicit tracked/deliberate disposition", keys["cache:unexpected-divergence"]["reason"])
        self.assertIn("api:graphite-web:regressed-fixed-case", keys)
        self.assertIn("does not accept a current divergence", keys["api:graphite-web:regressed-fixed-case"]["reason"])

    def test_gate_requires_tracked_issue_and_notes(self):
        output = {
            "components": {
                "cache": {
                    "cases": [
                        {
                            "id": "tracked-without-issue",
                            "verdict": "divergence",
                            "disposition": "divergence",
                        },
                        {
                            "id": "deliberate-without-note",
                            "verdict": "deliberate_difference",
                            "disposition": "deliberate-out-of-scope",
                        },
                    ]
                }
            }
        }
        dispositions = {
            "cache:tracked-without-issue": {"status": "tracked", "note": "known"},
            "cache:deliberate-without-note": {"status": "deliberate-out-of-scope"},
        }
        gate = self.run_mod.evaluate_gate(output, dispositions)
        self.assertEqual(gate["status"], "failed")
        reasons = {item["id"]: item["reason"] for item in gate["unexpected"]}
        self.assertIn("requires a follow-up issue", reasons["tracked-without-issue"])
        self.assertIn("requires a note", reasons["deliberate-without-note"])

    def test_gate_only_cli_exits_nonzero_on_fixture_and_zero_on_clean(self):
        fixtures = ROOT / "tests" / "fixtures" / "adversarial"
        import io
        import subprocess
        from contextlib import redirect_stderr, redirect_stdout
        import sys

        def run_cli(report: str, dispositions: str):
            stdout = io.StringIO()
            stderr = io.StringIO()
            old_argv = sys.argv
            try:
                sys.argv = [
                    "adversarial/run.py",
                    "--gate-only",
                    str(fixtures / report),
                    "--dispositions",
                    str(fixtures / dispositions),
                ]
                with redirect_stdout(stdout), redirect_stderr(stderr):
                    code = self.run_mod.main()
            finally:
                sys.argv = old_argv
            return code, stdout.getvalue(), stderr.getvalue()

        code, stdout, stderr = run_cli(
            "unexpected_divergence.json", "expected_dispositions.json"
        )
        self.assertEqual(code, 1)
        self.assertIn("adversarial gate failed", stdout)
        self.assertIn("UNEXPECTED cache:unexpected-divergence", stderr)

        code, stdout, stderr = run_cli(
            "clean_with_dispositions.json", "expected_dispositions.json"
        )
        self.assertEqual(code, 0, stderr)
        self.assertIn("adversarial gate passed", stdout)


class AdversarialOraclePinMetadataTests(unittest.TestCase):
    """DEF-013: runner metadata and README pin table must derive from pins.json."""

    @classmethod
    def setUpClass(cls):
        cls.pins = json.loads(
            (ROOT / "oracles" / "pins.json").read_text(encoding="utf-8")
        )
        cls.expected_oracle_pins = {
            name: f"{pin['version']} ({pin['commit'][:7]})"
            for name, pin in cls.pins["pins"].items()
        }

    def test_runner_oracle_pins_match_manifest(self):
        import subprocess
        import sys
        import tempfile

        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "adversarial.json"
            proc = subprocess.run(
                [
                    sys.executable,
                    str(ADVERSARIAL / "run.py"),
                    "--components",
                    "",
                    "--output",
                    str(output),
                ],
                cwd=ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            report = json.loads(output.read_text(encoding="utf-8"))
        self.assertEqual(report["oracle_pins"], self.expected_oracle_pins)

    def test_readme_pin_table_matches_manifest(self):
        text = (ADVERSARIAL / "README.md").read_text(encoding="utf-8")
        lines = text.splitlines()
        header_index = next(
            (
                index
                for index, line in enumerate(lines)
                if line.strip() == "| Component | Oracle pin | Rust subject |"
            ),
            None,
        )
        self.assertIsNotNone(header_index, "adversarial/README.md pin table missing")
        self.assertTrue(lines[header_index + 1].strip().startswith("| ---"))
        rows = []
        for line in lines[header_index + 2:]:
            if not line.startswith("|"):
                break
            rows.append(line)
        self.assertGreaterEqual(len(rows), 4, "pin table must cover every component")

        token_re = re.compile(
            r"(?P<name>[A-Za-z][A-Za-z0-9-]*)\s+"
            r"(?P<version>v?\d+(?:\.\d+)*)\s+"
            r"\(`(?P<commit>[0-9a-f]{7})`\)"
        )
        found = set()
        for line in rows:
            cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
            self.assertEqual(len(cells), 3, f"unexpected pin table row: {line}")
            matches = list(token_re.finditer(cells[1]))
            self.assertTrue(matches, f"no pinned oracle token in row: {line}")
            for match in matches:
                name = match.group("name").lower()
                self.assertIn(name, self.pins["pins"], f"unknown pin {name!r}")
                pin = self.pins["pins"][name]
                self.assertEqual(
                    match.group("version"),
                    pin["version"],
                    f"README version drift for {name}",
                )
                self.assertEqual(
                    match.group("commit"),
                    pin["commit"][:7],
                    f"README commit drift for {name}",
                )
                found.add(name)
        self.assertEqual(found, set(self.pins["pins"]))

    def test_readme_graphite_api_checkout_matches_manifest(self):
        text = (ADVERSARIAL / "README.md").read_text(encoding="utf-8")
        match = re.search(
            r"Check out `brutasse/graphite-api`\s+at `([0-9a-f]{40})`", text
        )
        self.assertIsNotNone(match, "graphite-api checkout instruction missing")
        self.assertEqual(
            match.group(1), self.pins["pins"]["graphite-api"]["commit"]
        )


if __name__ == "__main__":
    unittest.main()
