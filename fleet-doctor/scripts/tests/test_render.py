import unittest

from fleet_lib.alerts import Due
from fleet_lib.findings import Finding
from fleet_lib.render import escape, render_due, render_heartbeat, render_improvement


class RenderTest(unittest.TestCase):
    def test_escape_mentions_and_html(self):
        out = escape("a <b> & @channel @here `x` <!everyone>")
        self.assertNotIn("`", out)
        self.assertNotIn("@channel", out)
        self.assertNotIn("@here", out)
        self.assertNotIn("<", out)
        self.assertNotIn(">", out)
        self.assertIn("&amp;", out)
        self.assertIn("&lt;b&gt;", out)

    def test_escape_cuts_300(self):
        out = escape("x" * 1000)
        self.assertEqual(len(out), 300)
        self.assertTrue(out.endswith("…"))
        self.assertLessEqual(len(escape("<" * 1000)), 300)

    def test_render_trial_prefix(self):
        f = Finding("a:missed-run", "a", "Agent A", "missed-run", ["l1"], "do it", "https://claude.ai/code/session_1")
        text = render_due(Due("alert", f), True)
        self.assertTrue(text.startswith("[trial] 🔴 Needs you: Agent A"))
        self.assertIn("Run: https://claude.ai/code/session_1", text)
        self.assertIn("What to do: do it", text)
        self.assertTrue(render_due(Due("reminder", f), False).startswith("🔴 Reminder (2 days): Agent A"))
        self.assertTrue(render_improvement(
            {"agent_id": "a", "agent_name": "Agent A", "evidence": "e", "suggestion": "s"}, False
        ).startswith("💡 Improvement: Agent A"))

    def test_heartbeat_open_list(self):
        self.assertEqual(render_heartbeat(13, {"open": {}}, [], False),
                         "✅ Fleet check: 13 agents, 0 need you")
        st = {"open": {"a:x": {"agent_name": "B", "reminder_sent": "2026-11-25T15:00:00Z"},
                       "c:y": {"agent_name": "A"}}}
        text = render_heartbeat(13, st, ["Z"], False, n_sent=2)
        self.assertIn("2 need you (2 open: A, B, reminded Wed)", text)
        self.assertIn("cleared: Z", text)

    def test_run_link_must_be_safe(self):
        bad = Finding("a:x", "a", "A", "x", ["l"], "", "https://claude.ai/code/x <!channel>")
        self.assertNotIn("Run:", render_due(Due("alert", bad), False))
        ok = Finding("a:x", "a", "A", "x", ["l"], "", "https://claude.ai/code/session_abc-1")
        self.assertIn("Run: https://claude.ai/code/session_abc-1", render_due(Due("alert", ok), False))

    def test_heartbeat_dedupes_agent(self):  # 7
        st = {"open": {"a:run-error": {"agent_name": "Scraper A", "reminder_sent": None},
                       "a:no-outcome": {"agent_name": "Scraper A", "reminder_sent": "2026-12-02T14:30:00Z"},
                       "b:x": {"agent_name": "Browser worker"}}}
        text = render_heartbeat(13, st, [], False)
        self.assertIn("(2 open: Browser worker, Scraper A, reminded Wed)", text)
        self.assertEqual(text.count("Scraper A"), 1)

    def test_heartbeat_cleared_skips_still_open_agents(self):  # 7
        st = {"open": {"a:run-error": {"agent_name": "Scraper A"}}}
        text = render_heartbeat(13, st, ["Scraper A", "Gone", "Gone"], False)
        self.assertEqual(text.count("Scraper A"), 1)
        self.assertIn("cleared: Gone", text)
        self.assertEqual(text.count("Gone"), 1)
