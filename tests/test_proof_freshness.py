"""Tests for the BRO-11 proof-freshness gate."""

from __future__ import annotations

import contextlib
import datetime as _dt
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import proof_freshness as gate  # noqa: E402

TODAY = _dt.datetime.now(_dt.timezone.utc).date().isoformat()
GO_CARBON_COMMIT = "9a857e8fb988b2ca75d15669d789f617ab014328"
RELAY_COMMIT = "e1c18bebf9f7c59ee2d092e34e6d8d3252fc4478"
GRAPHITE_WEB_COMMIT = "6d5d845303eba9d1a2feeec58176420543374991"
GRAPHITE_API_COMMIT = "00a0e5bae2c03b9b824b6e22341525ef7ee0a91c"
WHISPER_COMMIT = "51f798fa5645cfff1f11c47d7a8adcead9177009"
DEMO_CODE_PIN = "1111111111111111111111111111111111111111"


class Fixture:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.stack = root / "stack"
        self.relay = root / "relay"
        self._build()

    def run(self, *extra: str) -> tuple[int, str]:
        argv = [
            "--stack-dir",
            str(self.stack),
            "--component-dir",
            f"relay={self.relay}",
            "--offline",
            "--today",
            TODAY,
            *extra,
        ]
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = gate.main(argv)
        return code, buffer.getvalue()

    def refresh(self) -> tuple[int, str]:
        return self.run("--refresh")

    def check(self) -> tuple[int, str]:
        return self.run()

    def _write(self, path: Path, text: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def _build(self) -> None:
        s = self.stack
        c = self.relay
        manifest = {
            "schema_version": 1,
            "standard": "README Proof Wall v1 (fixture)",
            "evidence_summary": "reports/evidence-summary.json",
            "max_age_days": 14,
            "component_pin_timestamps": {
                "demo-relay": {DEMO_CODE_PIN: "2026-12-17T06:00:00Z"},
            },
            "oracles": {
                "carbon-relay-ng": {"version": "v1.5.22", "commit": RELAY_COMMIT},
                "go-carbon": {"version": "v0.19.1", "commit": GO_CARBON_COMMIT},
                "Graphite-web": {"version": "1.1.10", "commit": GRAPHITE_WEB_COMMIT},
                "Whisper": {"version": "1.1.10", "commit": WHISPER_COMMIT},
                "graphite-api": {"version": "1.1.3", "commit": GRAPHITE_API_COMMIT},
            },
            "target_oracles": [
                {
                    "path": "targets/reference-graphite.json",
                    "oracles": {
                        "go-carbon": "go-carbon",
                        "graphite-web": "Graphite-web",
                        "whisper": "Whisper",
                    },
                }
            ],
            "reports": [
                {
                    "id": "sample",
                    "path": "reports/local/sample.json",
                    "kind": "conformance",
                    "components": ["demo-relay"],
                    "max_age_days": 14,
                }
            ],
            "parity_reports": [
                {
                    "component": "demo-relay",
                    "path": "reports/parity-report.json",
                    "oracle": "go-carbon",
                }
            ],
            "lean": {
                "stack": {
                    "scope": "fixture-stack",
                    "dir": "proofs/lean",
                    "proof_level": "model",
                    "implementation_refinement": False,
                },
                "components": {},
            },
            "components": [
                {
                    "id": "relay",
                    "name": "demo-relay",
                    "repo": "zerosoul13/carbon-relay-rs",
                    "readme_ref": "main",
                    "code_pin": {
                        "dockerfile": "docker/demo.Dockerfile",
                        "arg": "DEMO_REF",
                        "value": DEMO_CODE_PIN,
                    },
                    "oracle": "carbon-relay-ng",
                    "behavior_paths": ["crates/"],
                    "evidence_kind": "parity_tests",
                    "test_roots": ["crates/parity/tests", "crates/relay/src"],
                    "signal_reports": ["sample"],
                    "parity_component": "demo-relay",
                    "lean_proof_level": "none",
                    "implementation_refinement": False,
                    "matrix_link": "https://example.invalid/demo-relay",
                    "north_star": "0.0% (baseline)",
                    "clause_table": {
                        "path": "docs/proof-status.md",
                        "source": "docs/contract/drop-in.md",
                        "clauses": ["C1", "C2"],
                    },
                    "refinement_manifest": "proofs/lean/refinement-manifest.json",
                }
            ],
            "behavior_paths": ["scripts/", "proofs/"],
            "readme_markers": {
                "start": "<!-- proof-freshness:start -->",
                "end": "<!-- proof-freshness:end -->",
            },
        }
        self._write(s / "docs" / "proof-wall.json", json.dumps(manifest, indent=2))
        self._write(
            s / "docs" / "contract" / "drop-in.md",
            "# Contract\n\n"
            "| Component | Version | Commit |\n"
            "| --- | --- | --- |\n"
            f"| go-carbon | `v0.19.1` | `{GO_CARBON_COMMIT}` |\n"
            f"| Graphite-web | `1.1.10` | `{GRAPHITE_WEB_COMMIT}` |\n"
            f"| Whisper | `1.1.10` | `{WHISPER_COMMIT}` |\n"
            f"| `brutasse/graphite-api` | `1.1.3` | `{GRAPHITE_API_COMMIT}` |\n",
        )
        self._write(
            s / "oracles" / "pins.json",
            json.dumps(
                {
                    "schema": 1,
                    "pins": {
                        "carbon-relay-ng": {
                            "version": "v1.5.22",
                            "commit": RELAY_COMMIT,
                        },
                        "go-carbon": {
                            "version": "v0.19.1",
                            "commit": GO_CARBON_COMMIT,
                        },
                        "graphite-web": {
                            "version": "1.1.10",
                            "commit": GRAPHITE_WEB_COMMIT,
                        },
                        "graphite-api": {
                            "version": "1.1.3",
                            "commit": GRAPHITE_API_COMMIT,
                        },
                        "whisper": {
                            "version": "1.1.10",
                            "commit": WHISPER_COMMIT,
                        },
                    },
                }
            ),
        )
        self._write(
            s / "targets" / "reference-graphite.json",
            json.dumps(
                {
                    "schema": 1,
                    "name": "reference-graphite",
                    "oracles": {
                        "go-carbon": f"v0.19.1 ({GO_CARBON_COMMIT})",
                        "graphite-web": f"1.1.10 ({GRAPHITE_WEB_COMMIT})",
                        "whisper": f"1.1.10 ({WHISPER_COMMIT})",
                    },
                }
            ),
        )
        self._write(
            s / "docker" / "demo.Dockerfile",
            f"FROM rust\nARG DEMO_REF={DEMO_CODE_PIN}\n",
        )
        self._write(
            s / "reports" / "local" / "sample.json",
            json.dumps(
                {
                    "schema": 1,
                    "generated_at": f"{TODAY}T12:00:00Z",
                    "target": {
                        "name": "fixture",
                        "profile": "graphite-web",
                        "oracles": {
                            "go-carbon": f"v0.19.1 ({GO_CARBON_COMMIT})",
                        },
                    },
                    "summary": {
                        "total": 2,
                        "passed": 2,
                        "failed": 0,
                        "skipped": 0,
                        "errored": 0,
                    },
                    "signals": [
                        {"id": "plain-text", "status": "passed"},
                        {"id": "tags-demo", "status": "passed"},
                    ],
                }
            ),
        )
        self._write(s / "signals" / "plain-text" / ".keep", "")
        self._write(s / "signals" / "tags-demo" / ".keep", "")
        self._write(
            s / "proofs" / "lean" / "Model.lean",
            "theorem fixture_thm : True := trivial\n",
        )
        self._write(s / "scripts" / "run.py", "print('v1')\n")
        self._write(
            s / "README.md",
            "# Fixture stack\n\n"
            f"Pinned oracles: `carbon-relay-ng` v1.5.22 (`e1c18be`), `go-carbon` v0.19.1 (`9a857e8`), "
            f"`Graphite-web` 1.1.10 (`6d5d845`), `graphite-api` 1.1.3 (`00a0e5b`), "
            f"`Whisper` 1.1.10 (`51f798f`).\n\n"
            "## Proof Wall\n\n"
            "<!-- proof-freshness:start -->\n"
            "<!-- proof-freshness:end -->\n",
        )
        self._write(
            c / "README.md",
            "# demo-relay\n\n"
            "> **Status: `Partial slice`** — Oracle: `carbon-relay-ng` v`1.5.22` (`e1c18be`). "
            f"Proof last verified `{TODAY}`. Fixture component.\n\n"
            "## Compatibility matrix\n\n"
            "| Capability | Oracle (pinned version) | Rust | Evidence | Status |\n"
            "| --- | --- | --- | --- | --- |\n"
            "| Plaintext | Yes | Yes | parity (`routing`, `scenario_one`, `plain-text`, `fixture_thm`) | "
            "**Tested (proof pending)** — parity evidence |\n"
            "| Bad retention | Yes | No | [contract §5](docs/contract/drop-in.md) | "
            "**Gap** — not implemented |\n"
            "| Admin UI | Yes | No | ADR 0001 (`docs/adr/0001-example.md`) | "
            "**Out of scope** — not provided |\n",
        )
        self._write(
            c / "crates" / "parity" / "tests" / "routing.rs",
            "#[test]\nfn routing() {}\n",
        )
        self._write(c / "crates" / "relay" / "src" / "lib.rs", "pub fn value() -> u8 { 1 }\n")
        self._write(c / "docs" / "adr" / "0001-example.md", "# ADR 0001\n")
        self._write(
            c / "docs" / "contract" / "drop-in.md",
            "# Component contract\n\n## 4. Clauses\n\nC1 Inputs. C2 Validation.\n\n## 5. Gaps\n",
        )
        self._write(
            c / "docs" / "proof-status.md",
            "# Proof status by contract clause\n\n"
            "| Clause | Requirement | Proof obligation | Lean model | Refinement | Evidence | Status |\n"
            "| --- | --- | --- | --- | --- | --- | --- |\n"
            "| `C1` | Plaintext framing | refinement (pure) | model scope only: `fixture_thm` | "
            "none (model-to-code link not started; [#40](https://example.invalid/40)) | "
            "Parity tests `routing`, `scenario_one`, `plain-text` | **Tested (proof pending)** |\n"
            "| `C2` | Validation rules | refinement (stateful) | none | none | "
            "[contract §5](contract/drop-in.md) | **Partial** |\n",
        )
        self._write(
            c / "reports" / "parity-report.json",
            json.dumps(
                {
                    "schema_version": 1,
                    "oracle": "v0.19.1",
                    "oracle_commit": GO_CARBON_COMMIT,
                    "scenarios": [
                        {
                            "name": "scenario_one",
                            "scope": "in_contract",
                            "status": "pass",
                        }
                    ],
                    "deliberate_differences": [],
                    "unexpected_differences": [],
                    "summary": {
                        "in_contract_scenarios": 1,
                        "in_contract_passed": 1,
                        "in_contract_failed": 0,
                        "documented_differences": 0,
                        "unexpected_differences": 0,
                    },
                }
            ),
        )


class ProofFreshnessTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = Path(tempfile.mkdtemp(prefix="proof-freshness-"))
        self.fx = Fixture(self.temp)
        code, output = self.fx.refresh()
        self.assertEqual(code, 0, output)

    def tearDown(self) -> None:
        shutil.rmtree(self.temp, ignore_errors=True)

    def _edit(self, path: Path, old: str, new: str) -> None:
        text = path.read_text(encoding="utf-8")
        self.assertIn(old, text)
        path.write_text(text.replace(old, new, 1), encoding="utf-8")

    def test_refresh_then_check_passes(self) -> None:
        code, output = self.fx.check()
        self.assertEqual(code, 0, output)
        self.assertIn("proof-freshness: PASS", output)
        summary = json.loads(
            (self.fx.stack / "reports" / "evidence-summary.json").read_text()
        )
        self.assertEqual(summary["verified_at"], TODAY)
        self.assertEqual(summary["components"]["demo-relay"]["banner"], "Partial slice")
        self.assertEqual(summary["lean"]["implementation_refinement"], False)
        readme = (self.fx.stack / "README.md").read_text()
        self.assertIn("Proof-freshness check: PASS", readme)
        self.assertIn("| demo-relay | Partial slice |", readme)

    def test_vocabulary_rejects_unknown_status(self) -> None:
        self._edit(
            self.fx.relay / "README.md",
            "**Tested (proof pending)** — parity evidence",
            "**Ready to ship** — parity evidence",
        )
        code, output = self.fx.check()
        self.assertEqual(code, 1)
        self.assertIn("[vocabulary]", output)

    def test_false_proven_without_refinement_fails(self) -> None:
        self._edit(
            self.fx.relay / "README.md",
            "**Tested (proof pending)** — parity evidence",
            "**Proven drop-in** — parity evidence",
        )
        code, output = self.fx.check()
        self.assertEqual(code, 1)
        self.assertIn("[false-proven]", output)
        self.assertIn("implementation-refinement", output)

    def test_banner_released_overclaim_fails(self) -> None:
        self._edit(
            self.fx.relay / "README.md",
            "**Status: `Partial slice`**",
            "**Status: `Released`**",
        )
        code, output = self.fx.check()
        self.assertEqual(code, 1)
        self.assertIn("[banner]", output)
        self.assertIn("banner claims 'Released'", output)

    def test_missing_evidence_reference_fails(self) -> None:
        self._edit(
            self.fx.relay / "README.md",
            "parity (`routing`, `scenario_one`, `plain-text`, `fixture_thm`)",
            "parity (`routing`, `scenario_one`, `plain-text`, `missing_theorem`)",
        )
        code, output = self.fx.check()
        self.assertEqual(code, 1)
        self.assertIn("[evidence]", output)
        self.assertIn("missing_theorem", output)

    def test_missing_parity_scenario_fails(self) -> None:
        self._edit(
            self.fx.relay / "README.md",
            "`scenario_one`",
            "`scenario_missing`",
        )
        code, output = self.fx.check()
        self.assertEqual(code, 1)
        self.assertIn("scenario_missing", output)

    def test_gap_without_tracking_link_fails(self) -> None:
        self._edit(
            self.fx.relay / "README.md",
            "[contract §5](docs/contract/drop-in.md) | **Gap** — not implemented",
            "none | **Gap** — not implemented",
        )
        code, output = self.fx.check()
        self.assertEqual(code, 1)
        self.assertIn("[links]", output)

    def test_partial_without_tracking_link_fails(self) -> None:
        self._edit(
            self.fx.relay / "README.md",
            "| Bad retention | Yes | No | [contract §5](docs/contract/drop-in.md) | "
            "**Gap** — not implemented |",
            "| Bad retention | Yes | No | not separately parity-gated | "
            "**Partial** — not separately parity-gated |",
        )
        code, output = self.fx.check()
        self.assertEqual(code, 1)
        self.assertIn("[links]", output)
        self.assertIn("is Partial without", output)

    def test_oracle_pin_mismatch_in_component_readme_fails(self) -> None:
        self._edit(self.fx.relay / "README.md", "`e1c18be`", "`deadbee`")
        code, output = self.fx.check()
        self.assertEqual(code, 1)
        self.assertIn("[oracle-pin]", output)

    def test_oracles_pins_manifest_mismatch_fails(self) -> None:
        self._edit(
            self.fx.stack / "oracles" / "pins.json",
            GO_CARBON_COMMIT,
            "f" * 40,
        )
        code, output = self.fx.check()
        self.assertEqual(code, 1)
        self.assertIn("[oracle-pin]", output)
        self.assertIn("oracles/pins.json", output)

    def test_target_oracle_pin_mismatch_fails(self) -> None:
        self._edit(
            self.fx.stack / "targets" / "reference-graphite.json",
            GO_CARBON_COMMIT,
            "f" * 40,
        )
        code, output = self.fx.check()
        self.assertEqual(code, 1)
        self.assertIn("[oracle-pin]", output)

    def test_contract_oracle_pin_mismatch_fails(self) -> None:
        self._edit(
            self.fx.stack / "docs" / "contract" / "drop-in.md",
            GO_CARBON_COMMIT,
            "f" * 40,
        )
        code, output = self.fx.check()
        self.assertEqual(code, 1)
        self.assertIn("[oracle-pin]", output)

    def test_dockerfile_pin_mismatch_fails(self) -> None:
        self._edit(
            self.fx.stack / "docker" / "demo.Dockerfile",
            DEMO_CODE_PIN,
            "2" * 40,
        )
        code, output = self.fx.check()
        self.assertEqual(code, 1)
        self.assertIn("[oracle-pin]", output)

    def test_report_failure_fails(self) -> None:
        path = self.fx.stack / "reports" / "local" / "sample.json"
        data = json.loads(path.read_text())
        data["summary"].update({"passed": 1, "failed": 1})
        data["signals"][0]["status"] = "failed"
        path.write_text(json.dumps(data))
        code, output = self.fx.check()
        self.assertEqual(code, 1)
        self.assertIn("[report]", output)
        self.assertIn("is failing", output)

    def test_report_staleness_fails(self) -> None:
        path = self.fx.stack / "reports" / "local" / "sample.json"
        data = json.loads(path.read_text())
        data["generated_at"] = "2026-11-01T00:00:00Z"
        path.write_text(json.dumps(data))
        code, output = self.fx.check()
        self.assertEqual(code, 1)
        self.assertIn("[stale-evidence]", output)

    def test_banner_evidence_date_mismatch_fails(self) -> None:
        older = (_dt.date.fromisoformat(TODAY) - _dt.timedelta(days=1)).isoformat()
        self._edit(self.fx.relay / "README.md", TODAY, older)
        code, output = self.fx.check()
        self.assertEqual(code, 1)
        self.assertIn("does not match newest evidence date", output)

    def test_parity_unexpected_difference_fails(self) -> None:
        path = self.fx.relay / "reports" / "parity-report.json"
        data = json.loads(path.read_text())
        data["unexpected_differences"] = [{"scenario": "scenario_one"}]
        data["summary"]["unexpected_differences"] = 1
        path.write_text(json.dumps(data))
        code, output = self.fx.check()
        self.assertEqual(code, 1)
        self.assertIn("[parity]", output)
        self.assertIn("unexpected differences", output)

    def test_parity_scenario_failure_fails(self) -> None:
        path = self.fx.relay / "reports" / "parity-report.json"
        data = json.loads(path.read_text())
        data["scenarios"][0]["status"] = "failed"
        data["summary"]["in_contract_passed"] = 0
        data["summary"]["in_contract_failed"] = 1
        path.write_text(json.dumps(data))
        code, output = self.fx.check()
        self.assertEqual(code, 1)
        self.assertIn("[parity]", output)

    def test_lean_sorry_fails(self) -> None:
        self._edit(
            self.fx.stack / "proofs" / "lean" / "Model.lean",
            "theorem fixture_thm : True := trivial",
            "theorem fixture_thm : True := trivial\ntheorem unproved : True := by sorry",
        )
        code, output = self.fx.check()
        self.assertEqual(code, 1)
        self.assertIn("[lean]", output)
        self.assertIn("sorry", output)

    def test_missing_report_fails(self) -> None:
        (self.fx.stack / "reports" / "local" / "sample.json").unlink()
        code, output = self.fx.check()
        self.assertEqual(code, 1)
        self.assertIn("[report]", output)
        self.assertIn("missing", output)

    def test_behavior_change_without_evidence_refresh_fails(self) -> None:
        (self.fx.stack / "scripts" / "run.py").write_text("print('v2')\n")
        code, output = self.fx.check()
        self.assertEqual(code, 1)
        self.assertIn("[evidence-drift]", output)
        code, output = self.fx.refresh()
        self.assertEqual(code, 1)
        self.assertIn("[stale-evidence]", output)
        self.assertIn("regenerate the reports", output)
        code, output = self.fx.run("--refresh", "--allow-evidence-unchanged")
        self.assertEqual(code, 0, output)
        code, output = self.fx.check()
        self.assertEqual(code, 0, output)

    def test_stale_evidence_summary_fails(self) -> None:
        path = self.fx.stack / "reports" / "evidence-summary.json"
        data = json.loads(path.read_text())
        data["verified_at"] = "2026-11-01"
        path.write_text(json.dumps(data))
        code, output = self.fx.check()
        self.assertEqual(code, 1)
        self.assertIn("[stale-evidence]", output)

    def test_readme_evidence_block_drift_fails(self) -> None:
        self._edit(
            self.fx.stack / "README.md",
            "**Proof-freshness check: PASS**",
            "**Proof-freshness check: PASS (edited)**",
        )
        code, output = self.fx.check()
        self.assertEqual(code, 1)
        self.assertIn("[readme-drift]", output)

    def test_numeric_claim_mismatch_fails(self) -> None:
        path = self.fx.relay / "README.md"
        path.write_text(
            path.read_text()
            + "\nRecorded: 9 passed, 0 failed, 0 errored, 0 skipped.\n"
        )
        code, output = self.fx.check()
        self.assertEqual(code, 1)
        self.assertIn("[claim]", output)

    def test_lean_only_detects_stale_manifest(self) -> None:
        code, output = self.fx.run("--lean-only")
        self.assertEqual(code, 0, output)
        self._edit(
            self.fx.stack / "proofs" / "lean" / "Model.lean",
            ":= trivial",
            ":= trivial\ntheorem second_thm : True := trivial",
        )
        code, output = self.fx.run("--lean-only")
        self.assertEqual(code, 1)
        self.assertIn("[evidence-drift]", output)
        # The full check catches the same drift.
        code, output = self.fx.check()
        self.assertEqual(code, 1)
        self.assertIn("[evidence-drift]", output)

    def test_component_mode_detects_behavior_change_without_readme(self) -> None:
        relay = self.fx.relay
        env = {
            **os.environ,
            "GIT_AUTHOR_NAME": "Test",
            "GIT_AUTHOR_EMAIL": "test@example.invalid",
            "GIT_COMMITTER_NAME": "Test",
            "GIT_COMMITTER_EMAIL": "test@example.invalid",
            "GIT_AUTHOR_DATE": f"{TODAY}T12:00:00Z",
            "GIT_COMMITTER_DATE": f"{TODAY}T12:00:00Z",
        }

        def git(*args: str) -> None:
            subprocess.run(
                ["git", *args],
                cwd=str(relay),
                env=env,
                check=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )

        git("init", "-q")
        git("add", ".")
        git("commit", "-q", "-m", "base")
        (relay / "crates" / "relay" / "src" / "lib.rs").write_text(
            "pub fn value() -> u8 { 2 }\n"
        )
        git("add", ".")
        git("commit", "-q", "-m", "behavior change")
        evidence_date = subprocess.run(
            [
                "git",
                "log",
                "-1",
                "--format=%cs",
                "--",
                "crates/relay/src",
                "docs/contract",
                "docs/adr",
            ],
            cwd=str(relay),
            env=env,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        code, output = self.fx.run(
            "--component",
            "relay",
            "--base-ref",
            "HEAD~1",
            "--today",
            evidence_date,
        )
        self.assertEqual(code, 1)
        self.assertIn("[behavior-drift]", output)
        # Updating the matrix/evidence in the same PR clears the drift gate.
        readme = relay / "README.md"
        readme.write_text(
            readme.read_text().replace(
                "Proof last verified `2026-12-17`",
                f"Proof last verified `{evidence_date}`",
            )
            + "\nEvidence refreshed.\n"
        )
        git("add", ".")
        git("commit", "-q", "-m", "update matrix")
        code, output = self.fx.run(
            "--component",
            "relay",
            "--base-ref",
            "HEAD~2",
            "--today",
            evidence_date,
        )
        self.assertEqual(code, 0, output)

    def test_clause_table_refresh_then_check_passes(self) -> None:
        code, output = self.fx.check()
        self.assertEqual(code, 0, output)
        summary = json.loads(
            (self.fx.stack / "reports" / "evidence-summary.json").read_text()
        )
        clause_table = summary["components"]["demo-relay"]["clause_table"]
        self.assertEqual(clause_table["row_count"], 2)
        self.assertEqual(clause_table["clause_count"], 2)
        self.assertEqual(
            clause_table["status_counts"]["Tested (proof pending)"], 1
        )
        self.assertEqual(clause_table["status_counts"]["Partial"], 1)

    def test_clause_table_missing_file_fails(self) -> None:
        (self.fx.relay / "docs" / "proof-status.md").unlink()
        code, output = self.fx.check()
        self.assertEqual(code, 1)
        self.assertIn("[clause-table]", output)
        self.assertIn("missing clause proof-status table", output)

    def test_clause_table_missing_clause_row_fails(self) -> None:
        self._edit(
            self.fx.relay / "docs" / "proof-status.md",
            "| `C2` | Validation rules | refinement (stateful) | none | none | "
            "[contract §5](contract/drop-in.md) | **Partial** |\n",
            "",
        )
        code, output = self.fx.check()
        self.assertEqual(code, 1)
        self.assertIn("[clause-table]", output)
        self.assertIn("missing clause row(s): ['C2']", output)

    def test_clause_table_unknown_status_fails(self) -> None:
        self._edit(
            self.fx.relay / "docs" / "proof-status.md",
            "**Tested (proof pending)**",
            "**Ready to ship**",
        )
        code, output = self.fx.check()
        self.assertEqual(code, 1)
        self.assertIn("[clause-table]", output)
        self.assertIn("outside the five canonical statuses", output)

    def test_clause_table_invalid_obligation_fails(self) -> None:
        self._edit(
            self.fx.relay / "docs" / "proof-status.md",
            "refinement (pure)",
            "model only",
        )
        code, output = self.fx.check()
        self.assertEqual(code, 1)
        self.assertIn("[clause-table]", output)
        self.assertIn("proof obligation", output)

    def test_clause_table_false_proven_without_refinement_fails(self) -> None:
        self._edit(
            self.fx.relay / "docs" / "proof-status.md",
            "| `C1` | Plaintext framing | refinement (pure) | model scope only: `fixture_thm` | "
            "none (model-to-code link not started; [#40](https://example.invalid/40)) | "
            "Parity tests `routing`, `scenario_one`, `plain-text` | **Tested (proof pending)** |",
            "| `C1` | Plaintext framing | refinement (pure) | model scope only: `fixture_thm` | "
            "none (model-to-code link not started; [#40](https://example.invalid/40)) | "
            "Parity tests `routing`, `scenario_one`, `plain-text` | **Proven drop-in** |",
        )
        code, output = self.fx.check()
        self.assertEqual(code, 1)
        self.assertIn("[false-proven]", output)
        self.assertIn("implementation-refinement", output)

    def test_clause_table_proven_with_refinement_manifest_passes(self) -> None:
        manifest_path = self.fx.stack / "docs" / "proof-wall.json"
        manifest = json.loads(manifest_path.read_text())
        manifest["lean"]["stack"]["proof_level"] = "implementation"
        manifest["lean"]["stack"]["implementation_refinement"] = True
        manifest["lean"]["components"] = {
            "demo-relay": {
                "scope": "fixture-stack",
                "stack_scope": "fixture-stack",
                "dir": "",
                "proof_level": "implementation",
                "implementation_refinement": True,
            }
        }
        for comp in manifest["components"]:
            if comp["name"] == "demo-relay":
                comp["lean_proof_level"] = "implementation"
                comp["implementation_refinement"] = True
        manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        self._edit(
            self.fx.stack / "proofs" / "lean" / "Model.lean",
            "theorem fixture_thm : True := trivial",
            "theorem fixture_thm : True := trivial\ntheorem refines_input : True := trivial",
        )
        source_hash = gate.sha256_file(
            self.fx.relay / "crates" / "relay" / "src" / "lib.rs"
        )
        self.fx._write(
            self.fx.stack / "proofs" / "lean" / "refinement-manifest.json",
            json.dumps(
                {
                    "schema_version": 1,
                    "components": {
                        "demo-relay": {
                            "clauses": {
                                "C1": {
                                    "refinement_theorem": "refines_input",
                                    "model_theorems": ["fixture_thm"],
                                    "source_files": {
                                        "crates/relay/src/lib.rs": source_hash
                                    },
                                    "tcb_assumptions": ["fixture TCB assumption"],
                                }
                            }
                        }
                    },
                }
            ),
        )
        self._edit(
            self.fx.relay / "docs" / "proof-status.md",
            "| `C1` | Plaintext framing | refinement (pure) | model scope only: `fixture_thm` | "
            "none (model-to-code link not started; [#40](https://example.invalid/40)) | "
            "Parity tests `routing`, `scenario_one`, `plain-text` | **Tested (proof pending)** |",
            "| `C1` | Plaintext framing | refinement (pure) | model scope only: `fixture_thm` | "
            "`refines_input` | Parity tests `routing`, `scenario_one`, `plain-text` | "
            "**Proven drop-in** |",
        )
        code, output = self.fx.refresh()
        self.assertEqual(code, 0, output)
        code, output = self.fx.check()
        self.assertEqual(code, 0, output)
        readme = (self.fx.stack / "README.md").read_text(encoding="utf-8")
        self.assertIn("implementation refinement proved for `C1` only", readme)
        self.assertIn("model-level specification checks", readme)

    def test_clause_table_proven_stale_source_hash_fails(self) -> None:
        self.test_clause_table_proven_with_refinement_manifest_passes()
        (self.fx.relay / "crates" / "relay" / "src" / "lib.rs").write_text(
            "pub fn value() -> u8 { 2 }\n"
        )
        code, output = self.fx.check()
        self.assertEqual(code, 1)
        self.assertIn("[refinement-manifest]", output)
        self.assertIn("hash drifted", output)

    def test_clause_table_proven_missing_refinement_theorem_fails(self) -> None:
        self.test_clause_table_proven_with_refinement_manifest_passes()
        manifest_path = self.fx.stack / "proofs" / "lean" / "refinement-manifest.json"
        manifest = json.loads(manifest_path.read_text())
        manifest["components"]["demo-relay"]["clauses"]["C1"]["refinement_theorem"] = "refines_missing"
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        self._edit(
            self.fx.relay / "docs" / "proof-status.md",
            "| `refines_input` |",
            "| `refines_missing` |",
        )
        code, output = self.fx.check()
        self.assertEqual(code, 1)
        self.assertIn("[refinement-manifest]", output)
        self.assertIn("does not match a cited resolvable", output)

    def test_clause_table_proven_unresolved_model_theorem_fails(self) -> None:
        self.test_clause_table_proven_with_refinement_manifest_passes()
        manifest_path = self.fx.stack / "proofs" / "lean" / "refinement-manifest.json"
        manifest = json.loads(manifest_path.read_text())
        manifest["components"]["demo-relay"]["clauses"]["C1"]["model_theorems"] = ["missing_model_thm"]
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        code, output = self.fx.check()
        self.assertEqual(code, 1)
        self.assertIn("[refinement-manifest]", output)
        self.assertIn("model theorem", output)

    def _sample_report_path(self) -> Path:
        return self.fx.stack / "reports" / "local" / "sample.json"

    def _claim_demo_pin(self, **extra: object) -> None:
        path = self._sample_report_path()
        data = json.loads(path.read_text())
        data.setdefault("target", {}).setdefault("oracles", {})["graphite-api"] = DEMO_CODE_PIN
        data.update(extra)
        path.write_text(json.dumps(data), encoding="utf-8")

    def test_report_generated_before_claimed_pin_commit_fails(self) -> None:
        path = self._sample_report_path()
        data = json.loads(path.read_text())
        data["generated_at"] = "2026-12-17T05:00:00Z"
        path.write_text(json.dumps(data), encoding="utf-8")
        self._claim_demo_pin()
        code, output = self.fx.refresh()
        self.assertEqual(code, 1)
        self.assertIn("[provenance]", output)
        self.assertIn("predates it", output)

    def test_report_generated_after_claimed_pin_commit_passes(self) -> None:
        self._claim_demo_pin()
        code, output = self.fx.refresh()
        self.assertEqual(code, 0, output)
        code, output = self.fx.check()
        self.assertEqual(code, 0, output)

    def test_not_rerun_report_claiming_current_pin_fails(self) -> None:
        self._claim_demo_pin(
            pin_refresh={"current_pin": DEMO_CODE_PIN, "status": "not-rerun"}
        )
        code, output = self.fx.refresh()
        self.assertEqual(code, 1)
        self.assertIn("[provenance]", output)
        self.assertIn("not-rerun", output)

    def test_rerun_report_must_cite_current_pin(self) -> None:
        path = self._sample_report_path()
        data = json.loads(path.read_text())
        data["pin_refresh"] = {"current_pin": DEMO_CODE_PIN, "status": "rerun"}
        path.write_text(json.dumps(data), encoding="utf-8")
        code, output = self.fx.refresh()
        self.assertEqual(code, 1)
        self.assertIn("[provenance]", output)
        self.assertIn("does not cite that commit", output)

    def test_rerun_report_not_rerun_check_cannot_claim_pass(self) -> None:
        self._claim_demo_pin(
            pin_refresh={
                "current_pin": DEMO_CODE_PIN,
                "status": "rerun",
                "rerun_checks": ["clickhouse"],
                "not_rerun_checks": ["graphite_web"],
            },
            results={
                "check_clickhouse": "80/80 golden rows match",
                "check_graphite_web": "12/12 golden targets match",
            },
        )
        code, output = self.fx.refresh()
        self.assertEqual(code, 1)
        self.assertIn("[provenance]", output)
        self.assertIn("graphite_web", output)

    def test_rerun_report_with_unverified_marker_passes(self) -> None:
        self._claim_demo_pin(
            pin_refresh={
                "current_pin": DEMO_CODE_PIN,
                "status": "rerun",
                "rerun_checks": ["clickhouse"],
                "not_rerun_checks": ["graphite_web"],
            },
            results={
                "check_clickhouse": "80/80 golden rows match",
                "check_graphite_web": "Unverified for this pin (not re-run)",
            },
        )
        code, output = self.fx.refresh()
        self.assertEqual(code, 0, output)
        code, output = self.fx.check()
        self.assertEqual(code, 0, output)

    def test_repository_stack_metadata_is_consistent(self) -> None:
        manifest = gate.load_json(ROOT / "docs" / "proof-wall.json")
        verified_at = TODAY
        summary_path = ROOT / manifest["evidence_summary"]
        if summary_path.is_file():
            verified_at = gate.load_json(summary_path)["verified_at"]
        today = _dt.date.fromisoformat(verified_at)
        ctx = gate.Context(ROOT, manifest, today)
        gate.validate_contract_pins(ctx)
        gate.validate_oracle_manifest(ctx)
        gate.validate_target_pins(ctx)
        gate.validate_dockerfile_pins(ctx)
        gate.load_reports(ctx)
        gate.validate_report_provenance(ctx, {})
        gate.load_lean(ctx, {})
        self.assertEqual(ctx.errors, [])


if __name__ == "__main__":
    unittest.main()
