from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from fleet_lib.funnel import OutputCheck
from fleet_lib.registry import load_registry

AGENTS = Path(__file__).resolve().parents[2] / "agents.json"


class RegistryTests(unittest.TestCase):
    def setUp(self):
        self.agents = load_registry(AGENTS)

    def test_example_registry_ids_unique_and_kinds_valid(self):
        ids = [a.id for a in self.agents]
        self.assertEqual(len(set(ids)), len(ids))
        for a in self.agents:
            if a.kind == "routine":
                self.assertTrue((a.trigger_id or "").startswith("trig_"), a.id)
            else:
                self.assertEqual(a.kind, "launchd")
                self.assertIsNone(a.trigger_id)

    def test_defaults(self):
        by = {a.id: a for a in self.agents}
        w = by["browser-worker"]
        self.assertEqual((w.grace_minutes, w.noop_normal, w.noop_streak), (45, False, 3))
        self.assertEqual(w.floors, [])
        self.assertIsNone(w.outcome_since)
        self.assertFalse(w.quotes_reports)
        self.assertIsNone(w.output_check)

    def test_flags_and_output_check(self):
        by = {a.id: a for a in self.agents}
        self.assertTrue(by["changelog-writer"].noop_normal)
        self.assertEqual(by["lead-scraper-east"].noop_streak, 2)
        self.assertTrue(by["scraper-doctor"].quotes_reports)
        cfg = OutputCheck.from_dict(by["weekly-signal-pipeline"].output_check)
        self.assertEqual(cfg.branch, "pipeline-data")
        self.assertEqual(cfg.stages[0], ("candidates", "candidates"))
        self.assertEqual(cfg.unit, "leads")

    def test_bad_kind_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "a.json"
            p.write_text(json.dumps({"agents": [{"id": "x", "name": "X", "kind": "cron"}]}))
            with self.assertRaises(ValueError):
                load_registry(p)


if __name__ == "__main__":
    unittest.main()
