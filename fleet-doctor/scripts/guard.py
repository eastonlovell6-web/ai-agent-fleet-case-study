#!/usr/bin/env python3
"""PreToolUse hook for the fleet doctor's Claude session. Fails closed.

Reads the hook JSON ({tool_name, tool_input, cwd, transcript_path}) on stdin. A permitted
call gets an explicit PreToolUse "allow" decision on stdout (exit 0): that decision is the
only approval it has. Anything else exits 2 and stderr tells the model why; any guard
failure also exits 2. Run logs the session reads quote
untrusted outside text (scraped pages, emails, transcripts), so this hook, not the prompt, is what keeps an injected
instruction from changing a routine, writing elsewhere or reading secrets.

  RemoteTrigger  only the read actions list, get, list_runs, get_run_log
  Write          only $FLEET_HOME/runs/**, $FLEET_HOME/routines.json, $FLEET_HOME/improvements.json
  Bash           only /usr/bin/python3 <this dir>/fleet_doctor.py begin | check --slot S |
                 send-improvements --slot midday --file PATH, with no shell metacharacters
  Read, Glob     only inside $FLEET_HOME; Read also this session's own tool-results folder
  ToolSearch     allowed (loads deferred tool schemas, touches nothing)
  anything else  blocked
"""
from __future__ import annotations

import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
DOCTOR = str(HERE / "fleet_doctor.py")
READ_ACTIONS = {"list", "get", "list_runs", "get_run_log"}
WRITE_FILES = ("routines.json", "improvements.json")
SHELL_META = re.compile(r"[;&|`$<>(){}\\\n\r*?~!#]")
BASH_ARGS = re.compile(
    r"^(begin|check --slot (morning|midday|evening)|send-improvements --slot midday --file [^\s'\"]+)$")


def _home():
    return os.path.realpath(os.path.expanduser(os.environ.get("FLEET_HOME") or "~/fleet-doctor"))


def _resolve(path, cwd):
    return os.path.realpath(os.path.join(cwd, os.path.expanduser(path)))


def _inside(path, root):
    return path.startswith(root.rstrip(os.sep) + os.sep)


def _tool_results_dir(event):
    """This session's own saved tool outputs: <transcript without .jsonl>/tool-results.

    Claude Code saves a large tool result (RemoteTrigger list, get_run_log) to a file there
    and has the model Read it back, so the copy step needs to read that one folder.
    """
    tp = event.get("transcript_path")
    if not isinstance(tp, str) or not tp.endswith(".jsonl"):
        return None
    return os.path.join(os.path.realpath(tp[:-len(".jsonl")]), "tool-results")


def decide(event, home):
    """Return (allowed, note). note is the reason for a block, or a log detail."""
    if not isinstance(event, dict):
        return False, "hook input is not a JSON object"
    tool = event.get("tool_name")
    ti = event.get("tool_input")
    if not isinstance(ti, dict):
        return False, "%s: tool_input is not an object" % tool
    cwd = event.get("cwd") if isinstance(event.get("cwd"), str) else home

    if tool == "RemoteTrigger":
        action = ti.get("action")
        if action in READ_ACTIONS:
            return True, str(action)
        return False, ("RemoteTrigger action %r is not allowed: the fleet doctor is report-only "
                       "and may use only list, get, list_runs and get_run_log" % (action,))

    if tool == "Write":
        path = ti.get("file_path")
        if not isinstance(path, str) or not path:
            return False, "Write without a file_path"
        real = _resolve(path, cwd)
        if _inside(real, os.path.join(home, "runs")) or real in (
                os.path.join(home, f) for f in WRITE_FILES):
            return True, real
        return False, ("Write to %s is not allowed: only %s/runs/, %s/routines.json and "
                       "%s/improvements.json" % (path, home, home, home))

    if tool == "Bash":
        cmd = ti.get("command")
        prefix = "/usr/bin/python3 %s " % DOCTOR
        if (isinstance(cmd, str) and cmd.startswith(prefix)
                and not SHELL_META.search(cmd) and BASH_ARGS.match(cmd[len(prefix):].strip())):
            return True, cmd[len(prefix):].strip()
        return False, ("Bash command not allowed. Only: %sbegin | check --slot "
                       "morning|midday|evening | send-improvements --slot midday --file PATH" % prefix)

    if tool in ("Read", "Glob"):
        path = ti.get("file_path") if tool == "Read" else ti.get("path")
        pattern = ti.get("pattern") if tool == "Glob" else None
        if tool == "Read" and not isinstance(path, str):
            return False, "Read without a file_path"
        if pattern is not None and (not isinstance(pattern, str) or pattern.startswith(("/", "~"))
                                    or ".." in pattern):
            return False, "Glob pattern must be relative to %s, without .." % home
        real = _resolve(path, cwd) if isinstance(path, str) and path else _resolve(".", cwd)
        if real == home or _inside(real, home):
            return True, real
        results = _tool_results_dir(event)
        if tool == "Read" and results and _inside(real, results):
            return True, real
        return False, "%s of %s is not allowed: only inside %s" % (tool, path or ".", home)

    if tool == "ToolSearch":
        return True, ""

    return False, "tool %r is not available to the fleet doctor" % (tool,)


def _log(home, allowed, tool, note):
    try:
        with open(os.path.join(home, "guard.log"), "a") as fh:
            fh.write("%s %s %s %s\n" % (
                datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "allow" if allowed else "BLOCK", tool, note[:200].replace("\n", " ")))
    except OSError:
        pass


ALLOW = json.dumps({"hookSpecificOutput": {
    "hookEventName": "PreToolUse",
    "permissionDecision": "allow",
    "permissionDecisionReason": "fleet-doctor guard: permitted read-only/copy call",
}})


MAX_DEPTH = 64


def _too_deep(value):
    """True if containers nest deeper than MAX_DEPTH. Iterative, so it can't recurse itself;
    newer Pythons parse very deep JSON without RecursionError, so this keeps the guard's
    answer the same on every version."""
    stack = [(value, 1)]
    while stack:
        v, d = stack.pop()
        if isinstance(v, (dict, list)):
            if d > MAX_DEPTH:
                return True
            stack.extend((c, d + 1) for c in (v.values() if isinstance(v, dict) else v))
    return False


def _run():
    home = _home()
    try:
        event = json.loads(sys.stdin.read())
        if _too_deep(event):
            event = None
    except Exception:  # ValueError, RecursionError on deep nesting, decode errors
        event = None
    try:
        allowed, note = decide(event, home)
    except Exception as e:  # fail closed
        allowed, note = False, "guard error: %s" % type(e).__name__
    tool = event.get("tool_name") if isinstance(event, dict) else None
    _log(home, allowed, tool if isinstance(tool, str) else None, note)
    if allowed:
        # The approval comes from here: run.sh pre-approves nothing the hook can approve,
        # so a hook that crashes, can't start or times out leaves the call unapproved,
        # and headless claude -p denies it.
        sys.stdout.write(ALLOW + "\n")
        sys.stdout.flush()
        return 0
    sys.stderr.write("Blocked by fleet-doctor guard: %s\n" % note)
    sys.stderr.flush()
    return 2


def main():
    try:
        return _run()
    except BaseException as e:  # noqa: B036 - any failure must block, never exit 0/1
        try:
            sys.stderr.write("Blocked by fleet-doctor guard: guard failure: %s\n" % type(e).__name__)
            sys.stderr.flush()
        except BaseException:
            pass
        return 2


if __name__ == "__main__":
    code = 2
    try:
        code = main()
    finally:
        os._exit(code)
