from __future__ import annotations

import unittest

from conformance.diff import compare_observation, numbers_equal


class DiffTests(unittest.TestCase):
    def test_numbers_equal_handles_null_and_tolerance(self) -> None:
        self.assertTrue(numbers_equal(None, None))
        self.assertFalse(numbers_equal(None, 0))
        self.assertTrue(numbers_equal(1.0, 1.0000005))
        self.assertFalse(numbers_equal(1.0, 1.001))

    def test_render_series_match_with_exact_order(self) -> None:
        expected = {
            "order": "exact",
            "series": [
                {"name": "a", "points": [[-60, 1], [0, None]]},
                {"name": "b", "points": [[-60, 2]]},
            ],
        }
        actual = {
            "status": 200,
            "series": [
                {"name": "a", "points": [[-60, 1.0000001], [0, None]]},
                {"name": "b", "points": [[-60, 2]]},
            ],
        }
        self.assertEqual(compare_observation("obs", "render", expected, actual), [])

    def test_render_series_reports_value_timestamp_and_extra(self) -> None:
        expected = {"series": [{"name": "a", "points": [[-60, 1], [0, 2]]}]}
        actual = {
            "status": 200,
            "series": [
                {"name": "a", "points": [[-60, 9], [60, 2]]},
                {"name": "extra", "points": [[-60, 3]]},
            ],
        }
        kinds = {diff.kind for diff in compare_observation("obs", "render", expected, actual)}
        self.assertTrue({"value_mismatch", "timestamp_mismatch", "unexpected_series"}.issubset(kinds))

    def test_render_series_reports_missing_series_and_tags(self) -> None:
        expected = {
            "series": [
                {"name": "a", "tags": {"host": "web1"}, "points": [[-60, 1]]}
            ]
        }
        actual = {
            "status": 200,
            "series": [{"name": "a", "tags": {"host": "web2"}, "points": [[-60, 1]]}],
        }
        kinds = [diff.kind for diff in compare_observation("obs", "render", expected, actual)]
        self.assertIn("tags_mismatch", kinds)
        self.assertEqual(
            compare_observation("obs", "render", expected, {"status": 200, "series": []})[0].kind,
            "missing_series",
        )

    def test_render_error_observation(self) -> None:
        expected = {"error_contains": ["unknown function"]}
        actual = {"status": 400, "body": "Unknown function foo", "error": "HTTP 400"}
        self.assertEqual(compare_observation("obs", "render", expected, actual), [])
        kinds = [
            diff.kind
            for diff in compare_observation(
                "obs", "render", expected, {"status": 200, "series": []}
            )
        ]
        self.assertIn("expected_http_error", kinds)

    def test_config_check_comparison(self) -> None:
        expected = {"accepted": False, "message_contains": ["write-strategy"]}
        actual = {"accepted": True, "returncode": 0, "stdout": "", "stderr": ""}
        kinds = [
            diff.kind
            for diff in compare_observation("cfg", "config_check", expected, actual)
        ]
        self.assertIn("config_acceptance_mismatch", kinds)
        self.assertIn("config_message_mismatch", kinds)

    def test_storage_rows_are_compared_as_points(self) -> None:
        expected = {"rows": [[-120, 1], [-60, 2]]}
        actual = {"rows": [[-120, 1], [-60, 3]]}
        diffs = compare_observation("stored", "storage", expected, actual)
        self.assertEqual([diff.kind for diff in diffs], ["row_value_mismatch"])
        self.assertEqual(diffs[0].path, "rows.-60")


if __name__ == "__main__":
    unittest.main()
