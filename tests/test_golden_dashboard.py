from __future__ import annotations

import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DASHBOARD = ROOT / "deploy/grafana/dashboards/graphite-golden.json"
SEEDED_SERIES = {
    "golden.counter.requests",
    "golden.gauge.cpu",
    "golden.gauge.memory",
}


class GoldenDashboardTests(unittest.TestCase):
    def setUp(self) -> None:
        self.dashboard = json.loads(DASHBOARD.read_text(encoding="utf-8"))
        self.panels = self.dashboard["panels"]

    def test_panels_query_only_the_fixed_seeded_golden_series(self) -> None:
        self.assertEqual(self.dashboard["uid"], "graphite-golden")
        self.assertEqual(self.dashboard["time"], {"from": "now-2h", "to": "now"})
        queryable = [panel for panel in self.panels if panel.get("type") != "text"]
        self.assertEqual(len(queryable), 12)
        seen: set[str] = set()
        for panel in queryable:
            self.assertEqual(panel["type"], "timeseries", panel.get("title"))
            self.assertEqual(
                panel["datasource"], {"type": "graphite", "uid": "graphite"}
            )
            for target in panel["targets"]:
                expression = target["target"]
                self.assertIn("golden.", expression)
                tokens = re.findall(
                    r"[A-Za-z0-9_]+(?:\.[A-Za-z0-9_*?\[\]{}]+)+", expression
                )
                self.assertTrue(tokens, expression)
                for token in tokens:
                    if "*" in token:
                        # Wildcards stay under the seeded golden.gauge.* prefix.
                        self.assertTrue(token.startswith("golden.gauge."), token)
                    else:
                        seen.add(token)
        self.assertEqual(seen, SEEDED_SERIES)

    def test_explains_seeded_scope_and_links_live_dashboards(self) -> None:
        text_panels = [panel for panel in self.panels if panel.get("type") == "text"]
        self.assertTrue(text_panels)
        content = "\n".join(
            panel["options"]["content"] for panel in text_panels
        )
        for needle in (
            "not live",
            "scripts/seed.py",
            "golden.counter.requests",
            "golden.gauge.cpu",
            "golden.gauge.memory",
            "now-2h",
            "/d/clickhouse-incoming/clickhouse-incoming-data",
            "/d/stack-health/brownfield-stack-health",
        ):
            self.assertIn(needle, content)
        # The explanatory banner sits above the 12 timeseries panels.
        banner = text_panels[0]
        self.assertEqual(banner["gridPos"]["y"], 0)
        self.assertEqual(banner["gridPos"]["w"], 24)
        bottom = banner["gridPos"]["h"]
        for panel in self.panels:
            if panel is banner:
                continue
            self.assertGreaterEqual(panel["gridPos"]["y"], bottom)


if __name__ == "__main__":
    unittest.main()
