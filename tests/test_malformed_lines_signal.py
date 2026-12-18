"""Fixture-level regression checks for the malformed-lines DEF-004 signal."""

from __future__ import annotations

import json
import unittest
from pathlib import Path

from conformance.diff import compare_observation

ROOT = Path(__file__).resolve().parents[1]
SIGNAL = ROOT / "signals" / "malformed-lines"


class MalformedLinesSignalTests(unittest.TestCase):
    def test_fixture_carries_fractional_timestamp_and_expects_stored_point(self) -> None:
        fixture = json.loads((SIGNAL / "fixture.json").read_text(encoding="utf-8"))
        expected = json.loads((SIGNAL / "expected.json").read_text(encoding="utf-8"))
        raw_lines = [
            line
            for step in fixture["steps"]
            if step.get("action") == "ingest"
            for line in step.get("raw", [])
        ]
        self.assertIn("gold.malformed.floatts 5 {base-60}.9", raw_lines)
        observation = expected["observations"]["fractional-timestamp-series"]
        self.assertEqual(
            observation,
            {
                "series": [
                    {
                        "name": "gold.malformed.floatts",
                        "points": [[-60, 5], [0, None]],
                    }
                ]
            },
        )

    def test_reject_style_observation_fails_with_missing_series_diff(self) -> None:
        expected = json.loads((SIGNAL / "expected.json").read_text(encoding="utf-8"))
        observation = expected["observations"]["fractional-timestamp-series"]
        diffs = compare_observation(
            "fractional-timestamp-series", "render", observation, {"series": []}
        )
        self.assertEqual(len(diffs), 1)
        self.assertEqual(diffs[0].kind, "missing_series")
        self.assertEqual(diffs[0].path, "series[gold.malformed.floatts]")


if __name__ == "__main__":
    unittest.main()
