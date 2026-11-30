from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fleet_lib.runs import load_runs, prune

OK_RESULT = "result: success is_error=false turns=37 duration=376s — did stuff"


def d(s):
    return datetime.fromisoformat(s).replace(tzinfo=timezone.utc)


class RunsTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.runs = Path(self._tmp.name)
        (self.runs / "trig1").mkdir()

    def write(self, sid, created="2026-11-23T10:00:00Z", result_line=None,
              final_text="", denial_lines=None, outcome_result_line=None,
              outcome_assistant_line=None):
        if result_line is None:  # a finished run repeats its final message, flattened
            result_line = (OK_RESULT.split(" \u2014 ")[0] + " \u2014 " + " ".join(final_text.split())
                           if final_text else OK_RESULT)
        p = self.runs / "trig1" / (sid + ".json")
        p.write_text(json.dumps({
            "trigger_id": "trig1", "session_id": sid, "created_at": created,
            "result_line": result_line, "final_text": final_text,
            "denial_lines": denial_lines or [],
            **({} if outcome_result_line is None else {"outcome_result_line": outcome_result_line}),
            **({} if outcome_assistant_line is None
               else {"outcome_assistant_line": outcome_assistant_line}),
        }))
        return p

    def one(self, **kw):
        self.write("s1", **kw)
        runs = load_runs(self.runs, "trig1", d("2026-01-01T00:00"))
        self.assertEqual(len(runs), 1)
        return runs[0]

    def test_did_line(self):
        r = self.one(final_text="Summary\n**did:** 7 enrolled, 1 CRM promotion\nmissing: none")
        self.assertEqual(r.outcome, "did")
        self.assertTrue(r.ok)
        self.assertFalse(r.error)
        self.assertEqual(r.created_at, d("2026-11-23T10:00"))

    def test_noop_line_last_wins(self):
        r = self.one(final_text="did: 3 enrolled\nnoop: 0 enrolled: cap reached")
        self.assertEqual(r.outcome, "noop")
        r = self.one(final_text="- NOOP: nothing\n`did: 2 things`")
        self.assertEqual(r.outcome, "did")

    def test_bold_closes_before_colon_and_quote(self):
        r = self.one(final_text="> **did**: 3 posted\n**missing**: Slack token")
        self.assertEqual(r.outcome, "did")
        self.assertEqual(r.missing, "Slack token")
        self.assertEqual(self.one(final_text="**noop**: nothing").outcome, "noop")

    def test_odd_fractional_seconds(self):
        r = self.one(created="2026-11-23T17:11:42.1234Z")
        self.assertEqual(r.created_at, datetime(2026, 11, 23, 17, 11, 42, 123400, tzinfo=timezone.utc))
        r = self.one(created="2026-11-23T17:11:42.123456789+00:00")
        self.assertEqual(r.created_at.microsecond, 123456)

    def test_no_outcome(self):
        self.assertEqual(self.one(final_text="hello").outcome, "none")

    def test_outcome_mid_line_flattened_log(self):
        # get_run_log joins a message's lines with spaces.
        text = "- Errors: none did: nothing posted noop: 0 meetings in window missing: none"
        self.assertEqual(self.one(final_text=text).outcome, "noop")
        self.assertEqual(self.one(final_text="Summary... **did:** 3 posted").outcome, "did")
        self.assertEqual(self.one(final_text="a candid: remark").outcome, "none")

    def test_outcome_falls_back_to_result_line(self):
        r = self.one(final_text="", result_line=OK_RESULT + " did: 4 enrolled")
        self.assertEqual(r.outcome, "did")
        r = self.one(final_text="long text… [+430 chars]",
                     result_line=OK_RESULT + " noop: nothing new")
        self.assertEqual(r.outcome, "noop")

    def test_truncated_without_outcome_is_unknown(self):
        r = self.one(final_text="Tier-1 contacts at one account; (3) a geocoding… [+430 chars]")
        self.assertEqual(r.outcome, "unknown")
        self.assertEqual(self.one(final_text="did: x … [+43 chars]").outcome, "did")

    def test_missing_none_is_none(self):
        self.assertIsNone(self.one(final_text="did: x\nmissing: none.").missing)
        self.assertIsNone(self.one(final_text="**missing:** None").missing)

    def test_missing_value(self):
        r = self.one(final_text="did: x\nmissing: Mailer API key")
        self.assertEqual(r.missing, "Mailer API key")

    def test_blocked_lines(self):
        r = self.one(final_text="did: x\nblocked: sync (permission denied)\nblocked: post",
                     denial_lines=["denied a", "denied b"])
        self.assertEqual(r.blocked, ["blocked: sync (permission denied)", "blocked: post"])
        self.assertEqual(r.denials, 2)

    def test_error_result(self):
        r = self.one(result_line="result: error_during_execution is_error=true turns=2")
        self.assertTrue(r.error)
        self.assertFalse(r.ok)
        r = self.one(result_line="")
        self.assertTrue(r.error)
        self.assertFalse(r.ok)

    def test_unreadable_file(self):
        (self.runs / "trig1" / "bad.json").write_text("{not json")
        (self.runs / "trig1" / "empty.json").write_text("")
        runs = load_runs(self.runs, "trig1", d("2026-01-01T00:00"))
        self.assertEqual(len(runs), 2)
        for r in runs:
            self.assertTrue(r.unreadable)
            self.assertFalse(r.ok)
        self.assertEqual({r.session_id for r in runs}, {"bad", "empty"})

    def test_load_runs_since_sorted(self):
        self.write("a", created="2026-11-20T10:00:00+00:00")
        self.write("b", created="2026-11-22T10:00:00.123456Z")
        self.write("c", created="2026-11-21T10:00:00Z")
        (self.runs / "trig1" / "_times.json").write_text("[]")
        runs = load_runs(self.runs, "trig1", d("2026-11-21T00:00"))
        self.assertEqual([r.session_id for r in runs], ["b", "c"])
        self.assertEqual(load_runs(self.runs, "nope", d("2026-01-01T00:00")), [])

    def test_prune_14_days(self):
        now = d("2026-11-23T12:00")
        self.write("old", created="2026-11-01T00:00:00Z")
        self.write("new", created="2026-11-20T00:00:00Z")
        (self.runs / "trig1" / "_times.json").write_text("[]")
        n = prune(self.runs, now - timedelta(days=14))
        self.assertEqual(n, 1)
        self.assertEqual(
            sorted(p.name for p in (self.runs / "trig1").iterdir()),
            ["_times.json", "new.json"],
        )

    # --- final review #1 / #4: flattened logs and in-progress runs ---
    def test_result_then_more_work_is_still_going(self):
        # Scraper A 2026-11-26: an interim result at 239s, then it kept working for an hour.
        r = self.one(
            result_line="result: success is_error=false turns=17 duration=239s \u2014 Step 1 "
                        "sourcing is running in the background. I'll wait for it to finish.",
            final_text="No actual job cards found, just CSS. Retrying once.")
        self.assertTrue(r.no_result)
        self.assertTrue(r.error)
        self.assertFalse(r.ok)

    def test_result_repeating_final_text_is_finished(self):
        text = "did: 34 leads\nmissing: none\n\n## Summary\n" + "x" * 500
        r = self.one(result_line="result: success is_error=false turns=27 duration=366s \u2014 "
                                 + " ".join(text.split())[:300] + "\u2026 [+250 chars]",
                     final_text=text)
        self.assertFalse(r.no_result)
        self.assertTrue(r.ok)
        self.assertEqual(r.outcome, "did")

    def test_empty_result_line_flagged_no_result(self):
        r = self.one(result_line="", final_text="")
        self.assertTrue(r.no_result)
        self.assertFalse(self.one().no_result)

    def test_missing_mid_line_flattened(self):
        r = self.one(final_text="Summary... did: 3 posted missing: CRM API key blocked: none")
        self.assertEqual(r.missing, "CRM API key")
        self.assertEqual(r.blocked, [])
        r = self.one(final_text="- Errors: none noop: nothing **missing:** none.")
        self.assertIsNone(r.missing)
        r = self.one(final_text="missing: old thing did: x missing: Slack token")
        self.assertEqual(r.missing, "Slack token")
        self.assertIsNone(self.one(final_text="nothing is unmissing: here").missing)

    def test_noop_reason_is_kept(self):
        r = self.one(final_text="noop: NotesAPI returned an error\nmissing: none\n\nSummary: ...")
        self.assertEqual(r.noop_reason, "NotesAPI returned an error")
        r = self.one(final_text="noop: 0 meetings in window missing: none Summary: ...")  # flattened
        self.assertEqual(r.noop_reason, "0 meetings in window")
        self.assertEqual(self.one(final_text="did: posted 2\nmissing: none").noop_reason, "")

    def test_flattened_blocked_none_is_none(self):
        # get_run_log joins lines with one space: "blocked: none" runs into the summary.
        r = self.one(final_text="did: posted 2 missing: none blocked: none Posted to #customer-testimonials")
        self.assertEqual(r.blocked, [])
        r = self.one(final_text="did: x blocked: none of the sync steps ran")  # a real value stays
        self.assertEqual(len(r.blocked), 1)

    def test_blocked_snippet_flattened(self):
        text = "did: 2 posted blocked: sync step (permission denied) noop: x " + "y" * 50
        self.assertEqual(self.one(final_text=text).blocked, ["blocked: sync step (permission denied)"])
        long = "did: x blocked: " + "z" * 500
        b = self.one(final_text=long).blocked
        self.assertEqual(len(b), 1)
        self.assertLessEqual(len(b[0]), 200)
        two = "blocked: a missing: none blocked: b"
        self.assertEqual(self.one(final_text=two).blocked, ["blocked: a", "blocked: b"])

    # --- outcome-first (rule 11 moved the two outcome lines to the top) ---
    def test_first_line_outcome_wins_over_later_prose(self):
        text = ("noop: 0 enrolled: Mailer lead cap reached\nmissing: none\n\n"
                "Summary\n- did: nothing new this run\n- earlier run did: 4 enrolled\nmissing: CRM key")
        r = self.one(final_text=text)
        self.assertEqual(r.outcome, "noop")
        self.assertIsNone(r.missing)
        r = self.one(final_text="**did:** 3 posted\n**missing:** Slack token\n\nSummary... noop: x missing: y")
        self.assertEqual(r.outcome, "did")
        self.assertEqual(r.missing, "Slack token")

    def test_first_line_ignores_leading_markup(self):
        for lead in ["  ", "\n", "- ", "> ", "`", "* ", "> - **"]:
            text = lead + "did: 2 posted\nmissing: none\n\nSummary... noop: later prose"
            self.assertEqual(self.one(final_text=text).outcome, "did", repr(lead))

    def test_first_line_flattened_log(self):
        # get_run_log joins lines with spaces; the blank line becomes a double space.
        text = "did: 3 posted missing: none  Summary: noop: later prose missing: CRM key"
        r = self.one(final_text=text)
        self.assertEqual(r.outcome, "did")
        self.assertIsNone(r.missing)
        r = self.one(final_text="noop: nothing missing: NotesAPI connector  Summary: 0 meetings")
        self.assertEqual(r.outcome, "noop")
        self.assertEqual(r.missing, "NotesAPI connector")

    def test_old_style_outcome_last_unchanged(self):
        text = "Summary\n- did: an earlier step\nblocked: sync (denied)\nnoop: 0 enrolled: cap\nmissing: Mailer key"
        r = self.one(final_text=text)
        self.assertEqual(r.outcome, "noop")
        self.assertEqual(r.missing, "Mailer key")
        self.assertEqual(r.blocked, ["blocked: sync (denied)"])

    def test_truncated_after_first_two_lines_is_parsed(self):
        text = "did: 7 enrolled, 1 CRM promotion\nmissing: none\n\nSummary: ingest 40 created… [+2310 chars]"
        r = self.one(final_text=text)
        self.assertEqual(r.outcome, "did")
        self.assertIsNone(r.missing)
        r = self.one(final_text="noop: nothing new missing: none  Tier-1 contacts at one account… [+430 chars]")
        self.assertEqual(r.outcome, "noop")

    def test_first_line_flattened_single_space_missing_none(self):
        # Recorded get_run_log text (watcher, 2026-11-24 00:18Z): the blank line became ONE space.
        text = ('noop: 0 meetings found in the "Calls" notes folder; nothing posted. '
                'missing: none Summary: Queried notes folder for meetings dated 2026-11-17 to 2026-11-25.')
        r = self.one(final_text=text)
        self.assertEqual(r.outcome, "noop")
        self.assertIsNone(r.missing)
        r = self.one(final_text="did: 2 posted missing: None. Summary: two testimonials")
        self.assertIsNone(r.missing)
        r = self.one(final_text="did: 2 posted missing: Slack token Summary: x")
        self.assertIsNotNone(r.missing)

    def test_stray_tick_after_finished_run_uses_outcome_result(self):
        # Recorded sync job run 2026-11-27 (cse_01EXMPLEXk76S971hAcp88PZ): it finished with
        # "did: noop: 0 changes ... missing: none", then a stray ScheduleWakeup tick
        # posted a last result with no outcome label. Fleet doctor alerted "no did:/noop:".
        stray = ("The outreach sync run finished fully in the previous turn, "
                 "with nothing left pending. I've stopped the stray wakeup.")
        done = ("result: success is_error=false turns=6 duration=52s \u2014 did: noop: 0 "
                "changes this run (0 enrollments) missing: none **Outreach sync "
                "run** - **Ingest:** 0 created\u2026 [+882 chars]")
        r = self.one(final_text=stray, outcome_result_line=done)
        self.assertEqual(r.outcome, "noop")
        self.assertIsNone(r.missing)
        self.assertTrue(r.ok)
        # The earlier result's missing: value is kept when it is real.
        done_gap = done.replace("missing: none", "missing: CRM API key")
        r = self.one(final_text=stray, outcome_result_line=done_gap)
        self.assertEqual(r.outcome, "noop")
        self.assertEqual(r.missing, "CRM API key **Outreach sync run** - **Ingest:** 0 created")
        # Old summaries without the field are unchanged.
        self.assertEqual(self.one(final_text=stray).outcome, "none")

    def test_relayed_background_agent_report_uses_outcome_assistant_line(self):
        # Recorded scraper B run 2026-11-30 (cse_01EXMPLFTZrsbip5MGGB2y7J): a background agent
        # did the work and its report began "did: ... missing: none". The main session
        # relayed it in its own words with no label. No result: line ever had did:, so
        # only the assistant line shows the outcome. Fleet doctor alerted "no did:/noop:".
        relayed = ("**Region B (Southeast) run complete \u2014 commit `abc1234` pushed to "
                   "`pipeline-data`, verified on remote.**")
        agent = ("[2026-11-30T01:58:56.490957Z] assistant: did: pushed commit `abc1234` to "
                 "the `pipeline-data` branch (23 ledger rows) for Region B. "
                 "missing: none Full step 9 summary follows. --- **Region B** \u2026 [+4828 chars]")
        r = self.one(final_text=relayed, outcome_result_line="", outcome_assistant_line=agent)
        self.assertEqual(r.outcome, "did")
        self.assertIsNone(r.missing)
        self.assertTrue(r.ok)
        # A real gap in the agent's report is kept.
        r = self.one(final_text=relayed, outcome_result_line="",
                     outcome_assistant_line=agent.replace("missing: none", "missing: Enricher credits"))
        self.assertEqual(r.missing, "Enricher credits Full step 9 summary follows. --- **Region B")
        # A result: line with an outcome still wins over the assistant line.
        done = OK_RESULT.split(" \u2014 ")[0] + " \u2014 noop: 0 new postings missing: none"
        r = self.one(final_text=relayed, outcome_result_line=done, outcome_assistant_line=agent)
        self.assertEqual(r.outcome, "noop")
        # Old summaries without the field are unchanged.
        self.assertEqual(self.one(final_text=relayed).outcome, "none")

    def test_none_with_aside_is_none(self):
        # Recorded watcher run 2026-11-28: "missing: none (the stale folder_id ... re-resolved ...)"
        # alerted "Needs you" though the run said nothing was missing.
        r = self.one(final_text=(
            "did: 1 posted\nmissing: none (the stale folder_id in instructions.md was "
            "successfully re-resolved via list_meeting_folders, as the file's own fallback "
            "instructs) One note worth flagging"))
        self.assertIsNone(r.missing)
        self.assertIsNone(self.one(final_text="did: x missing: none — all tools worked").missing)
        self.assertIsNone(self.one(final_text="did: x missing: none -- all good").missing)
        # A real gap that merely contains brackets later stays.
        r = self.one(final_text="did: x\nmissing: PeopleDB (sign-in refused)")
        self.assertEqual(r.missing, "PeopleDB (sign-in refused)")

    def test_real_missing_value_starting_with_none_word_is_kept(self):
        # Review #111-1: newline text is already clean; "none of ..." is a real gap.
        r = self.one(final_text="noop: x\nmissing: none of the Slack scopes were granted\n\nSummary")
        self.assertEqual(r.missing, "none of the Slack scopes were granted")
        r = self.one(final_text="noop: x missing: none of the Slack scopes were granted")
        self.assertEqual(r.missing, "none of the Slack scopes were granted")

    def test_flattened_none_into_markdown_summary_is_none(self):
        # Recorded get_run_log text (outreach sync, 2026-11-24): "missing: none" ran into
        # a bold markdown heading, which fleet doctor read as a gap and alerted "Needs you".
        text = ("did: 5 leads enrolled, 0 CRM promotions, 0 Slack posts missing: none "
                "**Outreach sync — run summary (2026-11-24)** - **DRY_RUN:** false "
                "- **Ingest:** 0 created, 0 merged, 1200 people total")
        r = self.one(final_text=text)
        self.assertEqual(r.outcome, "did")
        self.assertIsNone(r.missing)
        for tail in ["## Heading", "- **Item one", "_Note: x", "> Quote", "`Code` here", "~~Old~~"]:
            r = self.one(final_text="did: 2 posted missing: none " + tail)
            self.assertIsNone(r.missing, repr(tail))

    def test_real_gap_near_none_word_still_registers(self):
        r = self.one(final_text="did: x missing: none of the Slack token")
        self.assertEqual(r.missing, "none of the Slack token")
        r = self.one(final_text="did: x missing: nonexistent BOT token")
        self.assertEqual(r.missing, "nonexistent BOT token")
        r = self.one(final_text="did: x missing: **Slack token** and CRM key")
        self.assertEqual(r.missing, "Slack token** and CRM key")

    def test_blocked_before_outcome_flattened_missing_none(self):
        # Review #111-2: scraper puts blocked: first; falls back to old mode.
        text = ("blocked: step 5 (Enricher denied) did: 12 leads committed missing: none "
                "Region A, 40 postings, 12 practices")
        r = self.one(final_text=text)
        self.assertEqual(r.outcome, "did")
        self.assertIsNone(r.missing)
        self.assertEqual(r.blocked, ["blocked: step 5 (Enricher denied)"])

    def test_missing_value_capped(self):
        r = self.one(final_text="did: x missing: Slack token " + "y" * 500)
        self.assertLessEqual(len(r.missing), 200)
        self.assertTrue(r.missing.startswith("Slack token"))

    def test_old_style_starting_with_did_missing_unchanged(self):
        # Rule-11 shape needs line 3 blank or absent; otherwise it is an old-style message.
        text = "did: earlier step\nmissing: x was fixed earlier\nmore prose\nnoop: final\nmissing: none"
        r = self.one(final_text=text)
        self.assertEqual(r.outcome, "noop")
        self.assertIsNone(r.missing)
        r = self.one(final_text="did: 2 posted\nmissing: none")
        self.assertEqual(r.outcome, "did")

    def test_first_line_without_missing_falls_back_for_missing(self):
        r = self.one(final_text="did: x\nSummary...\nmissing: Slack token")
        self.assertEqual(r.outcome, "did")
        self.assertEqual(r.missing, "Slack token")

    def test_blocked_none_ignored(self):
        for t in ["blocked: none", "**Blocked:** None.", "did: x BLOCKED: none! missing: none", "blocked: `none`"]:
            self.assertEqual(self.one(final_text=t).blocked, [], t)


if __name__ == "__main__":
    unittest.main()
