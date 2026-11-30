from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone

from fleet_lib.registry import Agent
from fleet_lib.routine_rules import RoutineInfo, routine_findings
from fleet_lib.runs import RunSummary


def d(s):
    return datetime.fromisoformat(s).replace(tzinfo=timezone.utc)


NOW = d("2026-11-23 15:00")
START = d("2026-11-23 00:00")
INFO = RoutineInfo("trig_1", "0 12 * * *", True)  # fires 12:00 UTC


def agent(**kw):
    base = dict(id="a1", name="Agent One", kind="routine", trigger_id="trig_1")
    base.update(kw)
    return Agent(**base)


def run(created="2026-11-23 12:03", **kw):
    base = dict(trigger_id="trig_1", session_id="cse_abc", created_at=d(created), ok=True, outcome="did")
    base.update(kw)
    return RunSummary(**base)


def rules(findings):
    return sorted(f.rule for f in findings)


def go(a, runs, info=INFO, times=None):
    if times is None:
        times = [r.created_at for r in runs]
    return routine_findings(a, info, runs, times, NOW, START)


class RoutineRulesTests(unittest.TestCase):
    def test_missed_run(self):
        out = go(agent(), [], times=[])
        self.assertEqual(rules(out), ["missed-run"])
        self.assertEqual(out[0].key, "a1:missed-run")
        self.assertIn("2026-11-23T12:00:00+00:00", out[0].lines[0])

    def test_jitter_17min_not_missed(self):
        self.assertEqual(go(agent(), [run("2026-11-23 12:17")]), [])

    def test_disabled_not_missed(self):
        info = RoutineInfo("trig_1", "0 12 * * *", False)
        self.assertEqual(go(agent(), [], info=info, times=[]), [])

    def test_bad_cron(self):
        info = RoutineInfo("trig_1", "*/5 * * * *", True)
        self.assertEqual(rules(go(agent(), [], info=info, times=[])), ["bad-cron"])

    def test_run_error(self):
        out = go(agent(), [run(ok=False, error=True)])
        self.assertEqual(rules(out), ["run-error"])
        self.assertEqual(out[0].link, "https://claude.ai/code/session_abc")

    def test_run_unreadable(self):
        out = go(agent(), [run(ok=False, unreadable=True, outcome="none")])
        self.assertEqual(rules(out), ["run-unreadable"])

    def test_no_outcome_before_cutoff_ignored(self):
        r = run(outcome="none")
        self.assertEqual(go(agent(outcome_since="2026-11-24T00:00:00Z"), [r]), [])
        self.assertEqual(go(agent(), [r]), [])
        self.assertEqual(rules(go(agent(outcome_since="2026-11-01T00:00:00Z"), [r])), ["no-outcome"])

    def test_unknown_outcome_not_no_outcome(self):
        r = run(outcome="unknown")
        self.assertEqual(go(agent(outcome_since="2026-11-01T00:00:00Z"), [r]), [])

    def test_noop_streak_skips_unknown_runs(self):
        runs = [run("2026-11-23 12:03", outcome="noop"), run("2026-11-22 12:03", outcome="unknown"),
                run("2026-11-21 12:03", outcome="noop")]
        self.assertEqual(rules(go(agent(noop_streak=2), runs)), ["noop-streak"])
        runs = [run("2026-11-23 12:03", outcome="noop"), run("2026-11-22 12:03", outcome="unknown")]
        self.assertEqual(go(agent(noop_streak=2), runs), [])
        runs = [run("2026-11-23 12:03", outcome="noop"), run("2026-11-22 12:03", outcome="unknown"),
                run("2026-11-21 12:03", outcome="did")]
        self.assertEqual(go(agent(noop_streak=2), runs), [])

    def test_blocked_in_middle_run(self):
        runs = [run("2026-11-23 12:03"), run("2026-11-23 06:03", blocked=["BLOCKED: x"]), run("2026-11-22 12:03")]
        out = go(agent(), runs)
        self.assertEqual(rules(out), ["blocked"])
        self.assertIn("BLOCKED: x", out[0].lines)

    def test_blocked_before_window_ignored(self):
        old = run("2026-11-22 12:03", blocked=["BLOCKED: x"])
        self.assertEqual(go(agent(), [run("2026-11-23 12:03"), old]), [])

    def test_malformed_outcome_since_no_crash(self):
        self.assertEqual(go(agent(outcome_since="garbage"), [run(outcome="none")]), [])

    def test_blocked_denials(self):
        self.assertEqual(rules(go(agent(), [run(denials=2)])), ["blocked"])

    def test_noop_streak_scraper_2(self):
        runs = [run("2026-11-23 12:03", outcome="noop"), run("2026-11-22 12:03", outcome="noop")]
        self.assertEqual(rules(go(agent(noop_streak=2), runs)), ["noop-streak"])
        self.assertEqual(go(agent(noop_streak=3), runs), [])

    def test_noop_normal_watcher_quiet(self):
        runs = [run(outcome="noop") for _ in range(5)]
        self.assertEqual(go(agent(noop_normal=True), runs), [])

    def test_noop_normal_flags_a_noop_that_names_a_problem(self):
        quiet = run(outcome="noop", noop_reason="0 meetings in the 7-day window, posted nothing")
        self.assertEqual(go(agent(noop_normal=True), [quiet]), [])
        for reason in ("NotesAPI returned an error, posted nothing", "Slack rate limit hit",
                       "monthly quota reached", "Framer credits exhausted"):
            bad = run(outcome="noop", noop_reason=reason)
            self.assertEqual(rules(go(agent(noop_normal=True), [bad])), ["noop-problem"], reason)
        ok = run(outcome="noop", noop_reason="nothing new, no errors")  # a negated problem word
        self.assertEqual(go(agent(noop_normal=True), [ok]), [])

    def test_missing(self):
        out = go(agent(), [run(missing="CRM key")])
        self.assertEqual(rules(out), ["missing"])
        self.assertIn("CRM key", out[0].lines[0])


    # --- final review fixes ---
    def test_running_run_no_findings(self):  # 1
        a = agent(outcome_since="2026-11-01T00:00:00Z")
        running = run("2026-11-23 14:00", ok=False, error=True, no_result=True, outcome="none")
        self.assertEqual(go(a, [running, run("2026-11-23 12:03")]), [])
        # only run, still running: nothing
        self.assertEqual(go(a, [running], times=[d("2026-11-23 12:03"), running.created_at]), [])

    def test_running_run_skipped_by_noop_streak(self):  # 1
        running = run("2026-11-23 14:00", ok=False, error=True, no_result=True, outcome="none")
        runs = [running, run("2026-11-23 12:03", outcome="noop"), run("2026-11-22 12:03", outcome="noop")]
        out = go(agent(noop_streak=2), runs)
        self.assertEqual(rules(out), ["noop-streak"])
        self.assertEqual(out[0].link, "https://claude.ai/code/session_abc")

    def test_running_run_ignores_blocked(self):  # 1
        running = run("2026-11-23 14:00", ok=False, error=True, no_result=True, denials=1)
        self.assertEqual(go(agent(), [running, run("2026-11-23 12:03")]), [])

    def test_dead_run_only_run_error(self):  # 1: empty result_line > 6 h old
        a = agent(outcome_since="2026-11-01T00:00:00Z")
        dead = run("2026-11-23 08:00", ok=False, error=True, no_result=True, outcome="none",
                   missing="x")
        self.assertEqual(rules(go(a, [dead], times=[d("2026-11-23 12:01")])), ["run-error"])

    def test_missed_window_starts_before_previous_check(self):  # 2
        # Previous check started 12:30: it judged fires only up to ~11:45, so 12:00 is ours.
        out = routine_findings(agent(), INFO, [], [], NOW, d("2026-11-23 12:40"),
                               check_started=d("2026-11-23 12:30"))
        self.assertEqual(rules(out), ["missed-run"])

    def test_missed_run_within_grace_no_finding(self):  # 11
        now = d("2026-11-23 12:30")
        self.assertEqual(routine_findings(agent(), INFO, [], [], now, START, check_started=START), [])

    def test_long_downtime_clamped_no_bad_cron(self):  # 8
        old = NOW - timedelta(days=12)
        out = routine_findings(agent(), INFO, [], [], NOW, old, check_started=old)
        self.assertEqual(rules(out), ["missed-run"])

    def test_missed_run_holds_24h(self):  # 5
        out = go(agent(), [], times=[])
        self.assertEqual(out[0].hold_until, d("2026-11-24 12:00"))

    def test_blocked_newest_finished_before_window(self):  # 5
        newest = run("2026-11-22 12:03", blocked=["blocked: x"])
        out = routine_findings(agent(), INFO, [newest], [d("2026-11-23 12:03")], NOW, START)
        self.assertEqual(rules(out), ["blocked"])

    def test_broken_noop_streak(self):  # 11
        runs = [run("2026-11-23 12:03", outcome="noop"), run("2026-11-22 12:03", outcome="did"),
                run("2026-11-21 12:03", outcome="noop")]
        self.assertEqual(go(agent(noop_streak=2), runs), [])

    def test_scraper_doctor_quoted_blocked_ignored(self):  # 9
        a = agent(id="scraper-doctor", quotes_reports=True)
        self.assertEqual(go(a, [run(blocked=["blocked: quoted scraper line"])]), [])
        self.assertEqual(rules(go(a, [run(denials=1)])), ["blocked"])


# Recorded result lines from 2026-11-24 (Region D cse_01EXMPLDi1xs3TZLsZEwbm6D and the
# scraper doctor cse_01EXMPLGy4BM8RfW8zzXnvbf): runs killed by Claude's usage limit.
LIMIT_1 = "result: success is_error=true turns=1 duration=1s — You've hit your 5-hour limit · resets 12:10am (UTC)"
LIMIT_2 = "result: success is_error=true turns=256 duration=4631s — You've hit your 5-hour limit · resets 5:10am (UTC)"


class UsageLimitTests(unittest.TestCase):
    A = dict(outcome_since="2026-11-01T00:00:00Z")

    def limited(self, line=LIMIT_1):
        return run(ok=False, error=True, outcome="none", result_line=line)

    def test_usage_limit_is_one_finding_not_run_error_plus_no_outcome(self):
        out = go(agent(**self.A), [self.limited()])
        self.assertEqual(rules(out), ["usage-limit"])
        self.assertIn("Claude usage limit", out[0].lines[0])
        self.assertIn("resets 12:10am (UTC)", out[0].lines[0])
        self.assertEqual(out[0].key, "a1:usage-limit")
        self.assertEqual(out[0].link, "https://claude.ai/code/session_abc")

    def test_usage_limit_long_run_cut_off(self):
        out = go(agent(**self.A), [self.limited(LIMIT_2)])
        self.assertEqual(rules(out), ["usage-limit"])
        self.assertIn("resets 5:10am (UTC)", out[0].lines[0])

    def test_usage_limit_wordings(self):
        for text in ("You've hit your limit · resets 3pm", "Claude usage limit reached",
                     "Session limit reached ∙ resets 9pm", "You've hit your weekly limit",
                     "Claude AI usage limit reached|1764000000"):
            line = "result: success is_error=true turns=1 duration=1s — " + text
            out = go(agent(**self.A), [run(ok=False, error=True, outcome="none", result_line=line)])
            self.assertEqual(rules(out), ["usage-limit"], text)

    def test_successful_run_mentioning_a_limit_is_not_usage_limit(self):
        line = "result: success is_error=false turns=9 duration=60s — did: noted the usage limit"
        self.assertEqual(go(agent(**self.A), [run(result_line=line, outcome="did")]), [])

    def test_usage_limit_loaded_from_a_real_summary_file(self):
        import json
        import tempfile
        from pathlib import Path

        from fleet_lib.runs import load_runs
        with tempfile.TemporaryDirectory() as tmp:
            sub = Path(tmp) / "trig_1"
            sub.mkdir()
            (sub / "cse_01EXMPLDi1xs3TZLsZEwbm6D.json").write_text(json.dumps({
                "trigger_id": "trig_1", "session_id": "cse_01EXMPLDi1xs3TZLsZEwbm6D",
                "created_at": "2026-11-23T12:03:27.486854Z", "result_line": LIMIT_1,
                "final_text": "You've hit your 5-hour limit · resets 12:10am (UTC)",
                "denial_lines": []}))
            runs = load_runs(Path(tmp), "trig_1", since=START)
        self.assertEqual(rules(go(agent(**self.A), runs)), ["usage-limit"])


if __name__ == "__main__":
    unittest.main()
