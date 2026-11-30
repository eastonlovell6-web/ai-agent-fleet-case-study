import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import fleet_doctor

SCRAPER = "trig_EXAMPLE_SCRAPER_EAST"
FRI = "2026-11-27T19:00:00Z"  # Friday 12:00 in America/Denver (the default FLEET_TZ)
THU = "2026-11-26T19:00:00Z"


def run(argv, env=None):
    out = io.StringIO()
    with mock.patch.dict(os.environ, dict(env or {}, FLEET_DRY_RUN="1")):
        with contextlib.redirect_stdout(out):
            rc = fleet_doctor.main(argv)
    return rc, out.getvalue()


class CliTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name) / "home"
        self.home.mkdir()
        self.base = ["--home", str(self.home), "--env", str(Path(self.tmp.name) / "env")]
        self.pipeline_runs = None  # runs.csv text the fake data branch returns
        reader = mock.patch.object(fleet_doctor, "output_reader",
                                   lambda repo, cfg: (self.pipeline_runs, lambda period: None))
        reader.start()
        self.addCleanup(reader.stop)

    def test_cli_check_dry_run_end_to_end(self):
        (self.home / "routines.json").write_text(json.dumps(
            [{"trigger_id": SCRAPER, "cron_expression": "0 * * * *", "enabled": True}]))
        rc, out = run(self.base + ["--now", "2026-11-23T14:00:00Z", "begin"])
        self.assertEqual(json.loads(out)["since"], "2026-11-22T12:00:00Z")
        rc, out = run(self.base + ["--now", "2026-11-23T14:00:00Z", "check", "--slot", "morning"])
        self.assertEqual(rc, 0)
        self.assertIn("🔴 Needs you: Lead scraper (east)", out)
        self.assertIn("✅ Fleet check: 5 agents", out)
        summary = json.loads(out.strip().splitlines()[-1])
        self.assertIn("lead-scraper-east:missed-run", summary["open"])
        self.assertIn("finished", json.loads((self.home / "check.json").read_text()))
        # second check: no repeat alert
        rc, out = run(self.base + ["--now", "2026-11-23T20:00:00Z", "check", "--slot", "midday"])
        self.assertNotIn("Needs you: Lead scraper (east)", out)
        rc, out = run(self.base + ["--now", "2026-11-24T14:00:00Z", "check", "--slot", "morning"])
        self.assertIn("0 need you (", out)
        self.assertIn("Lead scraper (east)", out.split("✅")[1])

    def test_missing_routines_json_is_one_finding(self):
        rc, out = run(self.base + ["--now", "2026-11-23T14:00:00Z", "check", "--slot", "midday"])
        self.assertIn("routine data missing", out)

    def test_missing_routine_data_keeps_open_alerts_open(self):
        (self.home / "routines.json").write_text(json.dumps(
            [{"trigger_id": SCRAPER, "cron_expression": "0 * * * *", "enabled": True}]))
        run(self.base + ["--now", "2026-11-23T14:00:00Z", "check", "--slot", "midday"])
        (self.home / "routines.json").unlink()  # the next session failed to write it
        rc, out = run(self.base + ["--now", "2026-11-23T20:00:00Z", "check", "--slot", "midday"])
        summary = json.loads(out.strip().splitlines()[-1])
        self.assertIn("lead-scraper-east:missed-run", summary["open"])  # not "cleared"
        self.assertNotIn("Needs you: Lead scraper (east)", out)  # and not re-alerted

    def test_unlisted_routine_is_not_a_schedule_problem(self):
        (self.home / "routines.json").write_text("[]")  # get failed for every routine
        rc, out = run(self.base + ["--now", "2026-11-23T14:00:00Z", "check", "--slot", "midday"])
        self.assertNotIn("bad-cron", json.loads(out.strip().splitlines()[-1])["open"][0])
        self.assertNotIn("fix its schedule", out.lower())

    def _items(self, n, agent="lead-scraper-east"):
        f = self.home / "imp.json"
        f.write_text(json.dumps([{"agent_id": agent, "evidence": "e%d" % i, "suggestion": "s"}
                                 for i in range(n)] + [{"agent_id": "nope", "evidence": "x", "suggestion": "y"}]))
        return str(f)

    def test_improvements_max_3_once_per_week(self):
        f = self._items(5)
        rc, out = run(self.base + ["--now", FRI, "send-improvements", "--slot", "midday", "--file", f])
        self.assertEqual(rc, 0)
        self.assertEqual(out.count("💡 Improvement: Lead scraper (east)"), 3)
        self.assertEqual(json.loads((self.home / "improvements-sent.json").read_text()),
                         {"weeks": ["2026-W48"]})
        rc, out = run(self.base + ["--now", FRI, "send-improvements", "--slot", "midday", "--file", f])
        self.assertEqual(rc, 1)
        self.assertNotIn("💡", out)

    def test_improvements_rejected_not_friday(self):
        rc, out = run(self.base + ["--now", THU, "send-improvements", "--slot", "midday", "--file", self._items(1)])
        self.assertEqual(rc, 1)
        self.assertNotIn("💡", out)
        self.assertFalse((self.home / "improvements-sent.json").exists())

    def test_improvements_rejected_not_midday(self):
        for slot in ("morning", "evening"):
            rc, out = run(self.base + ["--now", FRI, "send-improvements", "--slot", slot,
                                       "--file", self._items(1)])
            self.assertEqual(rc, 1)
            self.assertNotIn("💡", out)
            self.assertIn("midday", json.loads(out)["reason"])
        self.assertFalse((self.home / "improvements-sent.json").exists())

    def test_failed_post_is_retried(self):
        (self.home / "routines.json").write_text(json.dumps(
            [{"trigger_id": SCRAPER, "cron_expression": "0 * * * *", "enabled": True}]))
        argv = self.base + ["--now", "2026-11-23T14:00:00Z", "check", "--slot", "midday"]
        with mock.patch.object(fleet_doctor, "post", return_value=False):
            rc, out = run(argv)
        self.assertGreater(json.loads(out.strip().splitlines()[-1])["failed"], 0)
        state = json.loads((self.home / "state.json").read_text())
        self.assertNotIn("lead-scraper-east:missed-run", state["open"])
        self.assertIn("post failed: unknown", (self.home / "fleet-doctor.log").read_text())
        rc, out = run(argv)
        self.assertIn("🔴 Needs you: Lead scraper (east)", out)

    def test_cleared_accumulates_until_heartbeat(self):
        (self.home / "state.json").write_text(json.dumps({"open": {
            "x:missed-run": {"first_sent": "2026-11-23T01:00:00Z", "reminder_sent": None,
                             "last_seen": "2026-11-23T01:00:00Z", "agent_name": "Gone agent"}}}))
        rc, out = run(self.base + ["--now", "2026-11-23T20:00:00Z", "check", "--slot", "midday"])
        self.assertEqual(json.loads((self.home / "state.json").read_text())["cleared_since_heartbeat"],
                         ["Gone agent"])
        rc, out = run(self.base + ["--now", "2026-11-24T14:00:00Z", "check", "--slot", "morning"])
        self.assertIn("cleared: Gone agent", out)
        self.assertEqual(json.loads((self.home / "state.json").read_text())["cleared_since_heartbeat"], [])

    def test_slack_post_sends_bearer_and_never_leaks_token(self):
        from fleet_lib import slack
        env = Path(self.tmp.name) / "env"
        env.write_text("SLACK_BOT_TOKEN='xoxb-SECRET123'\nSLACK_CHANNEL=C0TEST\n")
        seen = {}

        class Resp:
            def __init__(self, body): self.body = body
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self): return self.body

        def fake(req, timeout=None):
            seen["auth"] = req.get_header("Authorization")
            seen["body"] = json.loads(req.data)
            return Resp(b'{"ok": false, "error": "channel_not_found"}')

        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, {"FLEET_DRY_RUN": ""}):
            with mock.patch("urllib.request.urlopen", fake):
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    ok = slack.post("hello", env)
        self.assertFalse(ok)
        self.assertEqual(seen["auth"], "Bearer xoxb-SECRET123")
        self.assertEqual(seen["body"]["channel"], "C0TEST")
        self.assertEqual(slack.last_error, "channel_not_found")
        self.assertNotIn("SECRET123", out.getvalue() + err.getvalue())
        # via the CLI: the log carries only the error code
        (self.home / "routines.json").write_text("[]")
        with mock.patch.dict(os.environ, {"FLEET_DRY_RUN": ""}):
            with mock.patch("urllib.request.urlopen", fake):
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    fleet_doctor.main(self.base + ["--now", "2026-11-23T14:00:00Z", "check", "--slot", "midday"])
        log = (self.home / "fleet-doctor.log").read_text()
        self.assertIn("post failed: channel_not_found", log)
        self.assertNotIn("SECRET123", log + out.getvalue() + err.getvalue())

    def test_token_missing_logged(self):
        with mock.patch.dict(os.environ, {"FLEET_DRY_RUN": ""}):
            with contextlib.redirect_stdout(io.StringIO()):
                fleet_doctor.main(self.base + ["--now", "2026-11-23T14:00:00Z", "check", "--slot", "midday"])
        self.assertIn("post failed: token or channel missing", (self.home / "fleet-doctor.log").read_text())

    # --- final review #1 / #3 ---
    def _summary(self, trig, sid, created, result_line):
        d = self.home / "runs" / trig
        d.mkdir(parents=True, exist_ok=True)
        (d / (sid + ".json")).write_text(json.dumps({
            "trigger_id": trig, "session_id": sid, "created_at": created,
            "result_line": result_line, "final_text": "", "denial_lines": []}))

    def test_begin_since_is_previous_started_minus_2h(self):
        (self.home / "check.json").write_text(json.dumps(
            {"started": "2026-11-23T14:30:00Z", "finished": "2026-11-23T14:50:00Z"}))
        rc, out = run(self.base + ["--now", "2026-11-23T19:30:00Z", "begin"])
        got = json.loads(out)
        self.assertEqual(got["since"], "2026-11-23T12:30:00Z")
        self.assertEqual(got["refetch"], [])
        data = json.loads((self.home / "check.json").read_text())
        self.assertEqual(data["prev_started"], "2026-11-23T14:30:00Z")
        self.assertEqual(data["started"], "2026-11-23T19:30:00Z")

    def test_begin_after_a_crashed_check_covers_the_last_good_window(self):
        # 14:30 check finished; 19:30 check began and died; 00:30 must still copy from 12:30,
        # not 17:30, or runs between 14:35 and 17:30 are never read.
        (self.home / "check.json").write_text(json.dumps(
            {"started": "2026-11-23T14:30:00Z", "finished": "2026-11-23T14:35:00Z"}))
        run(self.base + ["--now", "2026-11-23T19:30:00Z", "begin"])
        rc, out = run(self.base + ["--now", "2026-11-24T00:30:00Z", "begin"])
        self.assertEqual(json.loads(out)["since"], "2026-11-23T12:30:00Z")
        state = json.loads((self.home / "check.json").read_text())
        self.assertEqual(state["prev_started"], "2026-11-23T14:30:00Z")

    def test_begin_reads_the_dead_checks_cause_from_fleet_doctor_log(self):
        # A recorded sequence: 00:30Z quit early (exit 0), 14:30Z hit a safeguard flag
        # (exit 1), 19:30Z must report both, each with its cause.
        run(self.base + ["--now", "2026-11-24T00:30:10Z", "begin"])
        with open(self.home / "fleet-doctor.log", "a") as fh:
            fh.write("A safety classifier stopped my write of the 21:11 sync job run summary.\n"
                     "2026-11-24T00:32:09Z run.sh: end slot=evening exit=0\n"
                     "2026-11-24T14:30:05Z run.sh: start slot=morning today=\"Tuesday\" repo=/r dry_run=0\n")
        run(self.base + ["--now", "2026-11-24T14:30:09Z", "begin"])
        with open(self.home / "fleet-doctor.log", "a") as fh:
            fh.write("API Error: Sonnet 5.5's safeguards flagged this message (https://www.anthropic.com/legal/aup).\n"
                     "2026-11-24T14:35:05Z run.sh: end slot=morning exit=1\n")
        run(self.base + ["--now", "2026-11-24T19:30:09Z", "begin"])
        pending = json.loads((self.home / "check.json").read_text())["pending_findings"]
        self.assertEqual([p["key"] for p in pending], ["fleet-doctor:unfinished"])
        lines = pending[0]["lines"]
        self.assertEqual(len(lines), 2)
        self.assertIn("2026-11-24T00:30:10Z", lines[0])
        self.assertIn("exit=0", lines[0])
        self.assertIn("classifier stopped my write", lines[0])
        self.assertIn("2026-11-24T14:30:09Z", lines[1])
        self.assertIn("exit=1", lines[1])
        self.assertIn("safeguards flagged", lines[1])
        self.assertNotIn("awake", pending[0]["todo"])

    def test_begin_lists_empty_result_runs_to_refetch(self):
        (self.home / "check.json").write_text(json.dumps(
            {"started": "2026-11-23T14:30:00Z", "finished": "2026-11-23T14:50:00Z"}))
        self._summary("trigX", "cse_running", "2026-11-23T09:00:00Z", "")
        self._summary("trigX", "cse_done", "2026-11-23T10:00:00Z", "result: success is_error=false")
        self._summary("trigX", "cse_ancient", "2026-11-20T10:00:00Z", "")
        rc, out = run(self.base + ["--now", "2026-11-23T19:30:00Z", "begin"])
        got = json.loads(out)
        self.assertEqual(got["refetch"], ["trigX/cse_running"])
        self.assertEqual(got["since"], "2026-11-23T08:59:00Z")  # far enough back to list it

    def test_in_progress_run_no_red(self):
        (self.home / "routines.json").write_text(json.dumps(
            [{"trigger_id": SCRAPER, "cron_expression": "0 14 * * *", "enabled": True}]))
        self._summary(SCRAPER, "cse_live", "2026-11-23T14:00:00Z", "")
        (self.home / "runs" / SCRAPER / "_times.json").write_text('["2026-11-23T14:00:00Z"]')
        (self.home / "check.json").write_text(json.dumps(
            {"started": "2026-11-23T14:30:00Z", "finished": "2026-11-23T14:50:00Z"}))
        run(self.base + ["--now", "2026-11-23T19:30:00Z", "begin"])
        rc, out = run(self.base + ["--now", "2026-11-23T19:40:00Z", "check", "--slot", "midday"])
        summary = json.loads(out.strip().splitlines()[-1])
        routine_keys = [k for k in summary["open"] if k.startswith("lead-scraper-east:")
                        and "local-unreadable" not in k]
        self.assertEqual(routine_keys, [])
        # still empty 7 h later: one run-error, no no-outcome
        rc, out = run(self.base + ["--now", "2026-11-23T21:30:00Z", "begin"])
        rc, out = run(self.base + ["--now", "2026-11-23T21:40:00Z", "check", "--slot", "evening"])
        summary = json.loads(out.strip().splitlines()[-1])
        keys = [k for k in summary["open"] if k.startswith("lead-scraper-east:")
                and "local-unreadable" not in k]
        self.assertEqual(keys, ["lead-scraper-east:run-error"])

    def test_missed_midnight_fire_caught_and_held(self):  # final review #2 / #5
        reg = json.loads((Path(fleet_doctor.HERE).parent / "agents.json").read_text())
        trig = [a for a in reg["agents"] if a["id"] == "lead-scraper-east"][0]["trigger_id"]
        (self.home / "routines.json").write_text(json.dumps(
            [{"trigger_id": trig, "cron_expression": "0 0 * * 1,4", "enabled": True}]))
        d = self.home / "runs" / trig
        d.mkdir(parents=True)
        (d / "_times.json").write_text('["2026-11-30T00:02:00Z"]')
        # evening check 00:30Z Thu: the 00:00 fire is still inside its 45 min grace
        (self.home / "check.json").write_text(json.dumps(
            {"started": "2026-12-02T19:30:00Z", "finished": "2026-12-02T19:40:00Z"}))

        def check(now, slot):
            run(self.base + ["--now", now, "begin"])
            rc, out = run(self.base + ["--now", now, "check", "--slot", slot])
            return out, json.loads(out.strip().splitlines()[-1])

        key = "lead-scraper-east:missed-run"
        out, s1 = check("2026-12-03T00:30:00Z", "evening")
        self.assertNotIn(key, s1["open"])
        out, s2 = check("2026-12-03T14:30:00Z", "morning")
        self.assertIn(key, s2["sent"])
        self.assertIn("expected run at 2026-12-03T00:00:00+00:00", out)
        out, s3 = check("2026-12-03T19:30:00Z", "midday")  # fire no longer in window: held
        self.assertIn(key, s3["open"])
        self.assertNotIn(key, s3["sent"])
        self.assertNotIn("Lead scraper (east)", s3["cleared"])
        out, s4 = check("2026-12-04T14:30:00Z", "morning")  # > 24 h after the fire
        self.assertNotIn(key, s4["open"])
        self.assertIn("Lead scraper (east)", s4["cleared"])

    def test_zero_output_alerts_once_with_reason(self):
        self.pipeline_runs = (
            "run_utc,period,status,candidates,qualified,enriched,contacts,rows_written,notes\n"
            "2026-12-02T14:40:00Z,2026-W48,ok,41,0,0,0,0,\n")
        now = "2026-12-02T19:30:00Z"
        run(self.base + ["--now", now, "begin"])
        rc, out = run(self.base + ["--now", now, "check", "--slot", "midday"])
        self.assertIn("Needs you: Weekly signal pipeline", out)
        self.assertIn("produced 0 leads for 2026-W48", out)
        self.assertIn("Why: 41 candidates, but 0 qualified.", out)
        summary = json.loads(out.strip().splitlines()[-1])
        self.assertIn("weekly-signal-pipeline:zero-output:2026-W48", summary["open"])
        run(self.base + ["--now", "2026-12-03T00:30:00Z", "begin"])
        rc, out = run(self.base + ["--now", "2026-12-03T00:30:00Z", "check", "--slot", "evening"])
        self.assertNotIn("produced 0 leads", out)  # alerted once, not every check

    def test_output_reader_failure_is_a_finding_not_a_crash(self):
        def boom(repo, cfg):
            raise RuntimeError("no copy of pipeline-data")
        with mock.patch.object(fleet_doctor, "output_reader", boom):
            run(self.base + ["--now", "2026-12-02T19:30:00Z", "begin"])
            rc, out = run(self.base + ["--now", "2026-12-02T19:30:00Z", "check", "--slot", "midday"])
        self.assertEqual(rc, 0)
        self.assertIn("could not read pipeline run data", out)


if __name__ == "__main__":
    unittest.main()
