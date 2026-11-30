import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fleet_lib.alerts import (
    TODO,
    apply_todo,
    begin_check,
    finish_check,
    held_findings,
    load_state,
    plan_messages,
    save_state,
    take_pending_findings,
)
from fleet_lib.findings import Finding

T0 = datetime(2026, 11, 23, 14, 0, tzinfo=timezone.utc)
EMPTY = {"open": {}}


def f(key="a:missed-run", name="Agent A", rule="missed-run"):
    return Finding(key=key, agent_id=key.split(":")[0], agent_name=name, rule=rule)


class PlanMessagesTest(unittest.TestCase):
    def test_new_alert(self):
        dues, state = plan_messages([f()], EMPTY, T0)
        self.assertEqual([(d.kind, d.finding.key) for d in dues], [("alert", "a:missed-run")])
        entry = state["open"]["a:missed-run"]
        self.assertEqual(entry["first_sent"], "2026-11-23T14:00:00Z")
        self.assertIsNone(entry["reminder_sent"])
        self.assertEqual(entry["agent_name"], "Agent A")

    def test_input_state_not_mutated(self):
        _, state = plan_messages([f()], EMPTY, T0)
        before = json.dumps(state, sort_keys=True)
        plan_messages([], state, T0 + timedelta(hours=1))
        self.assertEqual(json.dumps(state, sort_keys=True), before)
        self.assertEqual(EMPTY, {"open": {}})

    def test_silent_before_48h(self):
        _, state = plan_messages([f()], EMPTY, T0)
        dues, state = plan_messages([f()], state, T0 + timedelta(hours=47, minutes=59))
        self.assertEqual(dues, [])
        self.assertEqual(state["open"]["a:missed-run"]["last_seen"], "2026-11-25T13:59:00Z")

    def test_reminder_after_48h(self):
        _, state = plan_messages([f()], EMPTY, T0)
        dues, state = plan_messages([f()], state, T0 + timedelta(hours=48))
        self.assertEqual([d.kind for d in dues], ["reminder"])
        self.assertEqual(state["open"]["a:missed-run"]["reminder_sent"], "2026-11-25T14:00:00Z")

    def test_no_second_reminder(self):
        _, state = plan_messages([f()], EMPTY, T0)
        _, state = plan_messages([f()], state, T0 + timedelta(hours=48))
        dues, _ = plan_messages([f()], state, T0 + timedelta(days=10))
        self.assertEqual(dues, [])

    def test_cleared_then_new(self):
        _, state = plan_messages([f()], EMPTY, T0)
        dues, state = plan_messages([], state, T0 + timedelta(hours=5))
        self.assertEqual(dues, [])
        self.assertEqual(state["open"], {})
        self.assertEqual(state["cleared_today"], ["Agent A"])
        dues, state = plan_messages([f()], state, T0 + timedelta(hours=10))
        self.assertEqual([d.kind for d in dues], ["alert"])
        self.assertEqual(state["cleared_today"], [])

    def test_unrelated_open_key_untouched(self):
        _, state = plan_messages([f(), f("b:blocked", "Agent B", "blocked")], EMPTY, T0)
        _, state = plan_messages([f("b:blocked", "Agent B", "blocked")], state, T0 + timedelta(hours=1))
        self.assertEqual(list(state["open"]), ["b:blocked"])
        self.assertEqual(state["cleared_today"], ["Agent A"])


class StateFileTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.path = Path(self.dir.name) / "alerts.json"

    def test_missing_and_corrupt_load_empty(self):
        self.assertEqual(load_state(self.path), {"open": {}})
        self.path.write_text("{not json")
        self.assertEqual(load_state(self.path), {"open": {}})
        self.path.write_text("[1]")
        self.assertEqual(load_state(self.path), {"open": {}})

    def test_roundtrip_atomic(self):
        _, state = plan_messages([f()], EMPTY, T0)
        save_state(self.path, state)
        self.assertEqual(load_state(self.path), state)
        self.assertEqual([p.name for p in Path(self.dir.name).iterdir()], ["alerts.json"])


class CheckLifecycleTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.path = Path(self.dir.name) / "check.json"

    def test_first_ever_check_is_clean(self):
        self.assertIsNone(begin_check(self.path, T0))
        self.assertEqual(take_pending_findings(self.path), [])

    def test_finished_check_is_clean(self):
        begin_check(self.path, T0)
        finish_check(self.path, T0 + timedelta(minutes=2))
        self.assertIsNone(begin_check(self.path, T0 + timedelta(hours=5)))

    def test_unfinished_previous_check(self):
        begin_check(self.path, T0)
        got = begin_check(self.path, T0 + timedelta(hours=5))
        self.assertEqual(got.key, "fleet-doctor:unfinished")
        self.assertEqual(got.agent_id, "fleet-doctor")
        self.assertEqual(got.agent_name, "Fleet doctor")
        self.assertEqual(got.rule, "unfinished")
        self.assertTrue(got.todo)
        data = json.loads(self.path.read_text())
        self.assertEqual(data["started"], "2026-11-23T19:00:00Z")
        self.assertEqual(data["finished"], None)
        # separate process: take the pending finding, then it is gone
        pending = take_pending_findings(self.path)
        self.assertEqual([p.key for p in pending], ["fleet-doctor:unfinished"])
        self.assertEqual(take_pending_findings(self.path), [])
        self.assertEqual(json.loads(self.path.read_text())["started"], "2026-11-23T19:00:00Z")

    def test_started_after_finished_is_unfinished(self):
        begin_check(self.path, T0)
        finish_check(self.path, T0 + timedelta(minutes=1))
        begin_check(self.path, T0 + timedelta(hours=5))
        got = begin_check(self.path, T0 + timedelta(hours=10))
        self.assertIsNotNone(got)

    def test_two_unfinished_checks_in_a_row_keep_both(self):
        # 11-24: 00:30Z never finished, then 14:30Z died too: 19:30Z must report both.
        begin_check(self.path, T0)
        begin_check(self.path, T0 + timedelta(hours=5))
        got = begin_check(self.path, T0 + timedelta(hours=10))
        text = " ".join(got.lines)
        self.assertIn("2026-11-23T14:00:00Z", text)
        self.assertIn("2026-11-23T19:00:00Z", text)
        pending = take_pending_findings(self.path)
        self.assertEqual([p.key for p in pending], ["fleet-doctor:unfinished"])
        self.assertEqual(pending[0].lines, got.lines)

    def test_same_unfinished_check_not_repeated(self):
        begin_check(self.path, T0)
        begin_check(self.path, T0 + timedelta(hours=5))
        data = json.loads(self.path.read_text())
        data["started"] = "2026-11-23T14:00:00Z"  # a re-read of the same dead check
        self.path.write_text(json.dumps(data))
        got = begin_check(self.path, T0 + timedelta(hours=10))
        self.assertEqual(len(got.lines), 1)

    def write_log(self, body):
        log = Path(self.dir.name) / "fleet-doctor.log"
        log.write_text(body)
        return log

    def test_unfinished_cause_from_log(self):
        # Recorded 2026-11-24 14:30Z log: the session hit a model safeguard and exited 1.
        log = self.write_log(
            "2026-11-23T13:59:55Z run.sh: start slot=midday today=\"Monday\" repo=/r dry_run=0\n"
            "2026-11-23T14:00:00Z begin since=2026-11-22T22:30:10Z refetch=0\n"
            "API Error: Sonnet 5.5's safeguards flagged this message (https://www.anthropic.com/legal/aup). "
            "This sometimes happens with safe, normal conversations.\n"
            "\n"
            "Try rephrasing the request in a new session or change your model.\n"
            "2026-11-23T14:05:05Z run.sh: end slot=midday exit=1\n"
            "2026-11-23T18:59:56Z run.sh: start slot=evening today=\"Monday\" repo=/r dry_run=0\n")
        begin_check(self.path, T0)
        got = begin_check(self.path, T0 + timedelta(hours=5), log_path=log)
        text = " ".join(got.lines)
        self.assertIn("exit=1", text)
        self.assertIn("safeguards flagged", text)
        self.assertNotIn("awake", got.todo)
        self.assertIn("fleet-doctor.log", got.todo)
        self.assertEqual(take_pending_findings(self.path)[0].todo, got.todo)

    def test_unfinished_session_stopped_itself(self):
        # Recorded 2026-11-24 00:30Z log: a classifier stopped a write and the session quit (exit 0).
        log = self.write_log(
            "2026-11-23T14:00:00Z begin since=2026-11-22T22:30:10Z refetch=0\n"
            "Step 3d is not finished. A safety classifier stopped my write of the 21:11 sync job run summary.\n"
            "I'm stopping here.\n"
            "2026-11-23T14:02:09Z run.sh: end slot=evening exit=0\n")
        begin_check(self.path, T0)
        got = begin_check(self.path, T0 + timedelta(hours=5), log_path=log)
        text = " ".join(got.lines)
        self.assertIn("exit=0", text)
        self.assertIn("classifier stopped my write", text)
        self.assertNotIn("awake", got.todo)

    def test_unfinished_without_cause_keeps_sleep_hint(self):
        log = self.write_log("2026-11-23T14:00:00Z begin since=x refetch=0\n")  # no end line
        begin_check(self.path, T0)
        got = begin_check(self.path, T0 + timedelta(hours=5), log_path=log)
        self.assertIn("awake", got.todo)
        got2 = begin_check(Path(self.dir.name) / "other.json", T0)
        self.assertIsNone(got2)
        begin_check(self.path, T0 + timedelta(hours=6), log_path=Path(self.dir.name) / "nope.log")
        self.assertIn("awake", take_pending_findings(self.path)[0].todo)

    def test_corrupt_check_file_is_clean(self):
        self.path.write_text("garbage")
        self.assertIsNone(begin_check(self.path, T0))


class TodoTest(unittest.TestCase):
    def test_every_rule_has_todo(self):
        self.assertEqual(
            set(TODO),
            {
                "bad-cron", "missed-run", "run-unreadable", "run-error", "no-outcome",
                "blocked", "missing", "noop-streak", "noop-problem", "routine-unlisted", "local-unreadable",
                "zero-output", "unfinished", "usage-limit",
            },
        )
        for rule, text in TODO.items():
            self.assertTrue(text.strip(), rule)

    def test_apply_todo(self):
        got = apply_todo(f())
        self.assertEqual(got.todo, TODO["missed-run"])
        self.assertEqual(got.key, "a:missed-run")
        self.assertEqual(apply_todo(f(rule="no-such-rule")).todo, "")

    def test_apply_todo_keeps_existing(self):
        x = f()
        x.todo = "custom"
        self.assertEqual(apply_todo(x).todo, "custom")


class HoldTest(unittest.TestCase):  # final review #5
    def held(self, hold_until):
        x = f()
        x.lines = ["expected run at 2026-11-23T12:00:00+00:00"]
        x.hold_until = hold_until
        return x

    def test_missed_run_held_open_then_cleared(self):
        _, state = plan_messages([self.held(T0 + timedelta(hours=22))], EMPTY, T0)
        later = T0 + timedelta(hours=10)
        held = held_findings(state, later, set())
        self.assertEqual([h.key for h in held], ["a:missed-run"])
        self.assertEqual(held[0].lines, ["expected run at 2026-11-23T12:00:00+00:00"])
        dues, state2 = plan_messages(held, state, later)
        self.assertEqual(dues, [])
        self.assertEqual(state2["cleared_today"], [])
        self.assertEqual(held_findings(state2, T0 + timedelta(hours=23), set()), [])
        # a key that fires anyway is not duplicated
        self.assertEqual(held_findings(state, later, {"a:missed-run"}), [])

    def test_entries_without_hold_not_held(self):
        _, state = plan_messages([f()], EMPTY, T0)
        self.assertEqual(held_findings(state, T0 + timedelta(hours=1), set()), [])


class TodoWordingTest(unittest.TestCase):  # final review #6
    def test_missing_and_no_outcome_wording(self):
        self.assertEqual(TODO["missing"], "Give the routine the tool or access it names (connector, "
                         "env var or network allowlist), then check its next run.")
        self.assertEqual(TODO["no-outcome"], "The run ended without a did:/noop: line \u2014 check that "
                         "the routine's live prompt still has the RUN OUTCOME rule.")


if __name__ == "__main__":
    unittest.main()
