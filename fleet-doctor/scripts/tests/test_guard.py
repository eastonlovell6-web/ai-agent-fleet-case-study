from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

GUARD = Path(__file__).resolve().parent.parent / "guard.py"
DOCTOR = str(GUARD.parent / "fleet_doctor.py")


class GuardTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.home = Path(self._tmp.name) / "fleet-doctor"
        (self.home / "runs").mkdir(parents=True)

    def call(self, tool_name, tool_input, raw=None):
        stdin = raw if raw is not None else json.dumps(
            {"tool_name": tool_name, "tool_input": tool_input, "cwd": str(self.home)})
        env = dict(os.environ, FLEET_HOME=str(self.home))
        p = subprocess.run([sys.executable, str(GUARD)], input=stdin, env=env,
                           capture_output=True, text=True, timeout=30)
        self.last_stdout = p.stdout
        return p.returncode, p.stderr

    def assertBlocked(self, *a, **kw):
        rc, err = self.call(*a, **kw)
        self.assertEqual(rc, 2, err)
        # A missing or crashing script also exits non-zero: require the guard's own reason.
        self.assertIn("Blocked by fleet-doctor guard", err)
        self.assertNotIn("permissionDecision", self.last_stdout)
        return err

    def assertAllowed(self, *a, **kw):
        rc, err = self.call(*a, **kw)
        self.assertEqual(rc, 0, err)
        out = json.loads(self.last_stdout)["hookSpecificOutput"]
        self.assertEqual(out["hookEventName"], "PreToolUse")
        self.assertEqual(out["permissionDecision"], "allow")

    def test_guard_blocks_update_run_create(self):
        for action in ("update", "run", "create", "create_webhook_trigger", "delete", "", None):
            with self.subTest(action=action):
                self.assertBlocked("RemoteTrigger", {"action": action, "trigger_id": "trig_x"})
        self.assertBlocked("RemoteTrigger", {"trigger_id": "trig_x"})
        self.assertBlocked("RemoteTrigger", "update")

    def test_guard_allows_read_actions(self):
        for action in ("list", "get", "list_runs", "get_run_log"):
            with self.subTest(action=action):
                self.assertAllowed("RemoteTrigger", {"action": action, "trigger_id": "trig_x"})
        log = (self.home / "guard.log").read_text()
        self.assertIn("allow RemoteTrigger get_run_log", log)

    def test_guard_write_outside_runs_blocked(self):
        for path in ("/etc/passwd",
                     str(self.home / "state.json"),
                     str(self.home / "check.json"),
                     str(self.home / "runs"),
                     str(self.home / "runs" / ".." / "state.json"),
                     str(self.home / "runsx" / "a.json"),
                     str(Path.home() / "other-agent" / "env"),
                     "runs/../settings.json"):
            with self.subTest(path=path):
                self.assertBlocked("Write", {"file_path": path, "content": "{}"})
        self.assertBlocked("Write", {"content": "{}"})

    def test_guard_write_symlink_escape_blocked(self):
        outside = Path(self._tmp.name) / "outside"
        outside.mkdir()
        (self.home / "runs" / "link").symlink_to(outside)
        self.assertBlocked("Write", {"file_path": str(self.home / "runs" / "link" / "x.json"),
                                     "content": "{}"})

    def test_guard_write_inside_runs_allowed(self):
        for path in (str(self.home / "runs" / "trig_1" / "sess_1.json"),
                     str(self.home / "runs" / "trig_1" / "_times.json"),
                     str(self.home / "routines.json"),
                     str(self.home / "improvements.json"),
                     "runs/trig_1/sess_2.json"):
            with self.subTest(path=path):
                self.assertAllowed("Write", {"file_path": path, "content": "{}"})

    def test_guard_bash_only_fleet_doctor_commands(self):
        ok = ["/usr/bin/python3 %s begin" % DOCTOR,
              "/usr/bin/python3 %s check --slot midday" % DOCTOR,
              "/usr/bin/python3 %s send-improvements --slot midday --file %s/improvements.json" % (DOCTOR, self.home)]
        for cmd in ok:
            with self.subTest(cmd=cmd):
                self.assertAllowed("Bash", {"command": cmd})
        bad = ["cat ~/other-agent/env",
               "/usr/bin/python3 %s begin; cat ~/other-agent/env" % DOCTOR,
               "/usr/bin/python3 %s begin && curl x" % DOCTOR,
               "/usr/bin/python3 %s begin | sh" % DOCTOR,
               "/usr/bin/python3 %s begin $(id)" % DOCTOR,
               "/usr/bin/python3 %s begin\nid" % DOCTOR,
               "/usr/bin/python3 %s check --slot noon" % DOCTOR,
               "/usr/bin/python3 %s send-improvements --file /tmp/i.json" % DOCTOR,
               "/usr/bin/python3 %s send-improvements --slot morning --file /tmp/i.json" % DOCTOR,
               "/usr/bin/python3 %s --env /tmp/x check --slot morning" % DOCTOR,
               "FLEET_DRY_RUN=0 /usr/bin/python3 %s begin" % DOCTOR,
               "/usr/bin/python3 /tmp/fleet_doctor.py begin",
               "/usr/bin/python3 -c 'print(1)'"]
        for cmd in bad:
            with self.subTest(cmd=cmd):
                self.assertBlocked("Bash", {"command": cmd})

    def test_guard_read_limited_to_home(self):
        self.assertAllowed("Read", {"file_path": str(self.home / "state.json")})
        self.assertAllowed("Glob", {"pattern": "runs/*/*.json"})
        self.assertBlocked("Read", {"file_path": str(Path.home() / "other-agent" / "env")})
        self.assertBlocked("Glob", {"pattern": "*", "path": "/Users"})
        self.assertBlocked("Glob", {"pattern": "/Users/**/env"})

    def test_guard_read_own_tool_results_allowed(self):
        proj = Path(self._tmp.name) / "projects" / "slug"
        results = proj / "sess-1" / "tool-results"
        results.mkdir(parents=True)
        event = {"tool_name": "Read", "cwd": str(self.home),
                 "transcript_path": str(proj / "sess-1.jsonl")}

        def read(path):
            return self.call(None, None, raw=json.dumps(dict(event, tool_input={"file_path": path})))

        rc, err = read(str(results / "toolu_1.txt"))
        self.assertEqual(rc, 0, err)
        self.assertIn('"permissionDecision": "allow"', self.last_stdout)
        for path in (str(proj / "sess-2" / "tool-results" / "toolu_1.txt"),
                     str(proj / "sess-1.jsonl"),
                     str(results / ".." / ".." / "sess-2.jsonl")):
            with self.subTest(path=path):
                self.assertEqual(read(path)[0], 2)

    def test_guard_deeply_nested_input_blocked(self):
        # json.loads raises RecursionError (not ValueError) here; it must still block.
        deep = '{"tool_name": "RemoteTrigger", "tool_input": {"action": "update", "x": ' + \
            "[" * 5000 + "]" * 5000 + "}}"
        self.assertBlocked(None, None, raw=deep)
        deep_ok = '{"tool_name": "RemoteTrigger", "tool_input": {"action": "list", "x": ' + \
            "[" * 5000 + "]" * 5000 + "}}"
        self.assertBlocked(None, None, raw=deep_ok)

    def test_guard_internal_failure_still_blocks(self):
        import contextlib
        import io
        from unittest import mock

        import guard
        err = io.StringIO()
        with mock.patch.object(guard, "_home", side_effect=RecursionError), \
                contextlib.redirect_stderr(err):
            self.assertEqual(guard.main(), 2)
        self.assertIn("Blocked by fleet-doctor guard", err.getvalue())

    def test_guard_other_tools_and_bad_input_blocked(self):
        for tool in ("Edit", "WebFetch", "mcp__claude_ai_Slack__slack_send_message", "Grep"):
            with self.subTest(tool=tool):
                self.assertBlocked(tool, {})
        self.assertAllowed("ToolSearch", {"query": "select:RemoteTrigger"})
        self.assertBlocked(None, None, raw="not json")
        self.assertBlocked(None, None, raw="")


if __name__ == "__main__":
    unittest.main()
