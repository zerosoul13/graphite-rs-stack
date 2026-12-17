from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from conformance.errors import FixtureError
from conformance.fixtures import discover_signals, load_signal, substitute_base

ROOT = Path(__file__).resolve().parents[1]


class FixtureTests(unittest.TestCase):
    def test_repository_signals_validate(self) -> None:
        signals = discover_signals(ROOT / "signals")
        identifiers = [signal.id for signal in signals]
        self.assertGreaterEqual(len(signals), 16)
        self.assertEqual(identifiers, sorted(set(identifiers)))
        self.assertIn("clickhouse-stored-values", identifiers)
        self.assertIn("function-moving-average", identifiers)

    def test_substitute_base(self) -> None:
        self.assertEqual(
            substitute_base("m 1 {base} {base-60} {base+120} {base-0}", 1000),
            "m 1 1000 940 1120 1000",
        )
        self.assertEqual(substitute_base("no placeholder", 1000), "no placeholder")

    def test_profile_override_selection(self) -> None:
        signal = load_signal(ROOT / "signals" / "function-moving-average")
        web_points = signal.selected_expected("graphite-web")["moving"]["series"][0]["points"]
        legacy_points = signal.selected_expected("graphite-api")["moving"]["series"][0]["points"]
        self.assertEqual(web_points[0], [-240, 100])
        self.assertEqual(legacy_points[0], [-240, None])
        self.assertNotEqual(web_points, legacy_points)

    def _write_signal(self, directory: Path, fixture: dict, expected: dict) -> None:
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "fixture.json").write_text(json.dumps(fixture), encoding="utf-8")
        (directory / "expected.json").write_text(json.dumps(expected), encoding="utf-8")

    def test_duplicate_observation_ids_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            signal_dir = Path(temp_dir) / "duplicate-obs"
            fixture = {
                "schema": 1,
                "id": "duplicate-obs",
                "title": "Duplicate observations",
                "steps": [
                    {"action": "render", "id": "same", "targets": ["m"], "from": -60, "until": 0},
                    {"action": "render", "id": "same", "targets": ["m"], "from": -120, "until": 0},
                ],
            }
            expected = {
                "schema": 1,
                "signal": "duplicate-obs",
                "observations": {"same": {"series": []}},
            }
            self._write_signal(signal_dir, fixture, expected)
            with self.assertRaisesRegex(FixtureError, "duplicate observation id"):
                load_signal(signal_dir)

    def test_expected_output_must_cover_every_observation(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            signal_dir = Path(temp_dir) / "missing-expected"
            fixture = {
                "schema": 1,
                "id": "missing-expected",
                "title": "Missing expected",
                "steps": [
                    {"action": "render", "id": "one", "targets": ["m"], "from": -60, "until": 0}
                ],
            }
            expected = {"schema": 1, "signal": "missing-expected", "observations": {}}
            self._write_signal(signal_dir, fixture, expected)
            with self.assertRaisesRegex(FixtureError, "missing expected observations"):
                load_signal(signal_dir)

    def test_render_expected_points_must_be_in_query_window(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            signal_dir = Path(temp_dir) / "bad-window"
            fixture = {
                "schema": 1,
                "id": "bad-window",
                "title": "Bad window",
                "steps": [
                    {"action": "render", "id": "one", "targets": ["m"], "from": -60, "until": 0}
                ],
            }
            expected = {
                "schema": 1,
                "signal": "bad-window",
                "observations": {
                    "one": {"series": [{"name": "m", "points": [[-60, 1]]}]}
                },
            }
            self._write_signal(signal_dir, fixture, expected)
            with self.assertRaisesRegex(FixtureError, "must be in"):
                load_signal(signal_dir)

    def test_signal_without_observation_steps_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            signal_dir = Path(temp_dir) / "no-observation"
            fixture = {
                "schema": 1,
                "id": "no-observation",
                "title": "No observation",
                "steps": [
                    {
                        "action": "ingest",
                        "protocol": "plaintext",
                        "points": [{"metric": "m", "offset": -60, "value": 1}],
                    }
                ],
            }
            expected = {"schema": 1, "signal": "no-observation", "observations": {}}
            self._write_signal(signal_dir, fixture, expected)
            with self.assertRaisesRegex(FixtureError, "at least one observation"):
                load_signal(signal_dir)


if __name__ == "__main__":
    unittest.main()
