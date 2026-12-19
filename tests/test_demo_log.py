"""Tests for the `make demo` output gate used by the rust-compose CI job."""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CHECK_DEMO_LOG = ROOT / "scripts" / "check_demo_log.py"

GOOD_LOG = """\
make: Entering directory '/work/graphite-rs-stack'
Starting the Brownfield Graphite stack with: docker compose
PASS ClickHouse: 80/80 rows in the seeded window
PASS Rust Graphite API: 12/12 function targets matched
PASS graphite-web: 12/12 function targets matched
PASS Prometheus: 7/7 scrape targets up and reporting
PASS Grafana: 12 graphite-golden and 23 stack-health panels returned series
PASS Live ingestion: fresh metric reached ClickHouse and rendered by graphite-api
Verification passed.
make: Leaving directory '/work/graphite-rs-stack'
"""


class CheckDemoLogTests(unittest.TestCase):
    def _run(self, text: str, *extra_args: str):
        with tempfile.TemporaryDirectory(prefix="demo-log-") as tmp:
            log = Path(tmp) / "demo.log"
            log.write_text(text, encoding="utf-8")
            return subprocess.run(
                [sys.executable, str(CHECK_DEMO_LOG), str(log), *extra_args],
                capture_output=True,
                text=True,
                check=False,
            )

    def test_accepts_complete_demo_output(self) -> None:
        result = self._run(GOOD_LOG)
        self.assertEqual(0, result.returncode, result.stderr)

    def test_rejects_missing_verification_line(self) -> None:
        result = self._run(GOOD_LOG.replace("Verification passed.\n", ""))
        self.assertNotEqual(0, result.returncode)
        self.assertIn("Verification passed.", result.stderr)

    def test_rejects_missing_pass_section(self) -> None:
        text = "\n".join(
            line for line in GOOD_LOG.splitlines() if not line.startswith("PASS Grafana:")
        )
        result = self._run(text)
        self.assertNotEqual(0, result.returncode)
        self.assertIn("PASS Grafana:", result.stderr)
        self.assertIn("expected 6 PASS lines, found 5", result.stderr)

    def test_rejects_failure_line(self) -> None:
        result = self._run(GOOD_LOG + "FAIL Prometheus: target down\n")
        self.assertNotEqual(0, result.returncode)
        self.assertIn("found failure output", result.stderr)

    def test_rejects_unexpected_compose_provider(self) -> None:
        result = self._run(GOOD_LOG, "--provider", "podman compose")
        self.assertNotEqual(0, result.returncode)
        self.assertIn("podman compose", result.stderr)


if __name__ == "__main__":
    unittest.main()
