#!/usr/bin/env python3
"""Fleet doctor CLI: begin | check | send-improvements. Report only; stdlib only."""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from fleet_lib.alerts import (  # noqa: E402
    apply_todo, begin_check, finish_check, held_findings, load_state, plan_messages,
    save_state, take_pending_findings,
)
from fleet_lib.findings import Finding  # noqa: E402
from fleet_lib import funnel  # noqa: E402
from fleet_lib.registry import load_registry  # noqa: E402
from fleet_lib.render import render_due, render_heartbeat, render_improvement  # noqa: E402
from fleet_lib.routine_rules import RoutineInfo, routine_findings  # noqa: E402
from fleet_lib.runs import load_runs, no_result_runs, parse_time, prune  # noqa: E402
from fleet_lib import slack  # noqa: E402
from fleet_lib.slack import post  # noqa: E402
from fleet_lib.tz import LOCAL_TZ  # noqa: E402

# The checkout whose data branches the zero-output check reads (the monitored repo).
REPO_ROOT = Path(os.environ.get("FLEET_DATA_REPO") or Path(__file__).resolve().parents[2])
RETENTION = timedelta(days=14)
# Copy window: runs created after (previous check's start - COPY_MARGIN) are copied and
# scanned for blocks. Covers runs created while the previous session was running.
COPY_MARGIN = timedelta(hours=2)
MAX_LOOKBACK = timedelta(days=8)  # long downtime: don't page further back than this
REFETCH_FOR = timedelta(hours=24)  # summaries with an empty result_line are re-fetched this long
# Patched in tests: reads a pipeline's data branch (git fetch + show) from REPO_ROOT.
output_reader = funnel.data_branch_reader


def _iso(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _read_json(path):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return None


def _paths(args):
    home = Path(args.home or os.environ.get("FLEET_HOME") or "~/fleet-doctor").expanduser()
    return {
        "home": home,
        "registry": Path(args.registry) if args.registry else HERE.parent / "agents.json",
        "env": Path(args.env).expanduser() if args.env else home / "env",
        "check": home / "check.json",
        "state": home / "state.json",
        "runs": home / "runs",
        "routines": home / "routines.json",
        "trial": home / "trial-until",
        "improvements": home / "improvements-sent.json",
        "cmdlog": home / "fleet-doctor.log",
    }


def _now(args):
    return parse_time(args.now) if args.now else datetime.now(timezone.utc)


def _is_trial(p, now):
    try:
        return parse_time(Path(p["trial"]).read_text().strip()) > now
    except (OSError, ValueError):
        return False


def _prev_started(p, now, during_check):
    """When the previous check started. `begin` stores it as prev_started; a `check` run
    without `begin` (tests, manual) falls back to the last recorded start."""
    data = _read_json(p["check"])
    keys = ("prev_started", "started") if during_check else ("started",)
    if not during_check and _unfinished(data):
        # The last check died before finishing, so its window was never read: start from
        # the window it was given (prev_started), which chains back to the last good check.
        keys = ("prev_started", "started")
    t = None
    for k in keys:
        try:
            if isinstance(data, dict) and data.get(k):
                t = parse_time(data[k])
                break
        except (ValueError, TypeError, AttributeError):
            continue
    if t is None or t > now:
        t = now - timedelta(hours=24)
    return max(t, now - MAX_LOOKBACK)


def _unfinished(data):
    if not isinstance(data, dict) or not data.get("started"):
        return False
    try:
        return not data.get("finished") or parse_time(data["started"]) > parse_time(data["finished"])
    except (ValueError, TypeError, AttributeError):
        return False


def _log(p, now, line):
    try:
        p["home"].mkdir(parents=True, exist_ok=True)
        with open(p["cmdlog"], "a") as fh:
            fh.write("%s %s\n" % (_iso(now), line))
    except OSError:
        pass


def _times(p, trigger_id):
    data = _read_json(p["runs"] / trigger_id / "_times.json")
    out = []
    for s in data if isinstance(data, list) else []:
        try:
            out.append(parse_time(s))
        except (ValueError, TypeError, AttributeError):
            continue
    return out


def _truthy(v):
    return v is True or (isinstance(v, str) and v.strip().lower() == "true")


def _post(p, now, text):
    ok = post(text, p["env"])
    if not ok:
        _log(p, now, "post failed: %s" % (slack.last_error or "unknown"))
    return ok


def _routine_infos(p):
    data = _read_json(p["routines"])
    if not isinstance(data, list):
        return None
    infos = {}
    for e in data:
        try:
            infos[e["trigger_id"]] = RoutineInfo(
                e["trigger_id"], e["cron_expression"], _truthy(e.get("enabled")))
        except (KeyError, TypeError):
            continue
    return infos


def cmd_begin(args):
    """Prints {"since": S, "refetch": [...]}. The session copies every run created after S
    (and pages list_runs back to S); refetch lists "<trigger_id>/<session_id>" summaries
    whose result_line was empty (run still going), to be fetched again."""
    p = _paths(args)
    now = _now(args)
    prev = _prev_started(p, now, during_check=False)
    since = prev - COPY_MARGIN
    try:
        stale = no_result_runs(p["runs"], now - REFETCH_FOR)
    except OSError:
        stale = []
    if stale:
        since = min(since, stale[0].created_at - timedelta(minutes=1))
    refetch = ["%s/%s" % (r.trigger_id, r.session_id) for r in stale]
    begin_check(p["check"], now, extra={"prev_started": _iso(prev)}, log_path=p["cmdlog"])
    print(json.dumps({"since": _iso(since), "refetch": refetch}))
    _log(p, now, "begin since=%s refetch=%d" % (_iso(since), len(refetch)))
    return 0


def _gather_findings(p, agents, now, prev_started):
    # blocked_since: blocks are looked for in runs created after it (plus the newest
    # finished run). prev_started: missed-run judges fires from prev_started - grace - 15 min.
    blocked_since = prev_started - COPY_MARGIN
    findings = []
    unknown = set()  # agents with no routine data this time: their open alerts are kept
    infos = _routine_infos(p)
    if infos is None:
        findings.append(Finding(
            key="fleet-doctor:no-routine-data", agent_id="fleet-doctor",
            agent_name="Fleet doctor", rule="unfinished",
            lines=["routine data missing: the Claude session did not write routines.json"]))
    for a in agents:
        if a.kind != "routine" or not a.trigger_id:
            continue
        if infos is None:
            unknown.add(a.id)
            continue
        try:
            info = infos.get(a.trigger_id)
            if info is None:
                unknown.add(a.id)
                findings.append(Finding(
                    key="%s:routine-unlisted" % a.id, agent_id=a.id, agent_name=a.name,
                    rule="routine-unlisted", lines=["routine not listed by RemoteTrigger"]))
                continue
            runs = load_runs(p["runs"], a.trigger_id, since=now - RETENTION)
            findings.extend(routine_findings(
                a, info, runs, _times(p, a.trigger_id), now, blocked_since,
                check_started=prev_started))
        except Exception as e:
            findings.append(Finding(
                key="%s:run-unreadable" % a.id, agent_id=a.id, agent_name=a.name,
                rule="run-unreadable",
                lines=["could not evaluate runs: %s: %s" % (type(e).__name__, e)]))
    for a in agents:
        if not a.output_check:
            continue
        cfg = None
        try:
            cfg = funnel.OutputCheck.from_dict(a.output_check)
            since = parse_time(a.outcome_since) if a.outcome_since else now - funnel.WINDOW
            runs_text, load_report = output_reader(REPO_ROOT, cfg)
            findings.extend(funnel.output_findings(
                a.id, a.name, cfg, runs_text, load_report, now, since))
        except Exception as e:
            findings.append(funnel.unreadable_finding(a.id, a.name, cfg, e))
    findings.extend(take_pending_findings(p["check"]))
    seen, out = set(), []
    for f in findings:
        if f.key not in seen:
            seen.add(f.key)
            out.append(apply_todo(f))
    return out, unknown


def cmd_check(args):
    p = _paths(args)
    now = _now(args)
    prev_started = _prev_started(p, now, during_check=True)
    agents = load_registry(p["registry"])
    trial = _is_trial(p, now)
    findings, unknown = _gather_findings(p, agents, now, prev_started)

    old_state = load_state(p["state"])
    # Held findings (a missed fire < 24 h ago) stay open even when no longer re-detected.
    findings.extend(apply_todo(h) for h in held_findings(old_state, now, {f.key for f in findings}))
    dues, new_state = plan_messages(findings, old_state, now, keep=frozenset(unknown))
    sent, failed = [], 0
    for d in dues:
        if _post(p, now, render_due(d, trial)):
            sent.append(d.finding.key)
        else:
            failed += 1
            # Not posted: do not record it, so it retries on the next check.
            entries = new_state["open"]
            if d.kind == "alert":
                entries.pop(d.finding.key, None)
            elif d.finding.key in entries:
                entries[d.finding.key]["reminder_sent"] = None
    cleared = list(new_state.get("cleared_today", []))
    pending = list(old_state.get("cleared_since_heartbeat", []))
    for c in cleared:
        if c not in pending:
            pending.append(c)
    if args.slot == "morning":
        earlier = {k: e for k, e in new_state["open"].items() if k in old_state.get("open", {})}
        if _post(p, now, render_heartbeat(len(agents), {"open": earlier}, pending, trial, len(sent))):
            pending = []
        else:
            failed += 1
    new_state["cleared_since_heartbeat"] = pending
    save_state(p["state"], new_state)
    try:
        prune(p["runs"], now - RETENTION)
    except Exception:
        pass
    finish_check(p["check"], now)
    summary = {"sent": sent, "open": sorted(new_state["open"]), "cleared": cleared, "failed": failed}
    print(json.dumps(summary))
    _log(p, now, "check slot=%s sent=%d open=%d" % (args.slot, len(sent), len(summary["open"])))
    return 0


def cmd_send_improvements(args):
    p = _paths(args)
    now = _now(args)
    local = now.astimezone(LOCAL_TZ)
    if args.slot != "midday":
        print(json.dumps({"posted": 0, "reason": "improvements go out on the midday check only"}))
        _log(p, now, "send-improvements rejected: slot=%s" % args.slot)
        return 1
    if local.weekday() != 4:
        print(json.dumps({"posted": 0, "reason": "not Friday in the fleet's time zone"}))
        _log(p, now, "send-improvements rejected: not friday")
        return 1
    iso = local.isocalendar()
    week = "%d-W%02d" % (iso[0], iso[1])
    sent = _read_json(p["improvements"])
    weeks = sent.get("weeks", []) if isinstance(sent, dict) else []
    if week in weeks:
        print(json.dumps({"posted": 0, "reason": "already sent for %s" % week}))
        _log(p, now, "send-improvements rejected: already sent %s" % week)
        return 1
    items = _read_json(args.file)
    if isinstance(items, dict):
        items = items.get("items")
    if not isinstance(items, list):
        print(json.dumps({"posted": 0, "reason": "improvements file unreadable"}))
        return 1
    names = {a.id: a.name for a in load_registry(p["registry"])}
    trial = _is_trial(p, now)
    posted, rejected = 0, []
    for item in items:
        if posted >= 3:
            break
        if not isinstance(item, dict) or item.get("agent_id") not in names:
            rejected.append(item.get("agent_id") if isinstance(item, dict) else None)
            continue
        item = dict(item, agent_name=names[item["agent_id"]])
        if _post(p, now, render_improvement(item, trial)):
            posted += 1
    if posted:
        weeks.append(week)
        p["improvements"].parent.mkdir(parents=True, exist_ok=True)
        p["improvements"].write_text(json.dumps({"weeks": weeks}))
    print(json.dumps({"posted": posted, "rejected": rejected, "week": week}))
    _log(p, now, "send-improvements posted=%d week=%s" % (posted, week))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="fleet_doctor")
    ap.add_argument("--home")
    ap.add_argument("--registry")
    ap.add_argument("--env")
    ap.add_argument("--now", help="ISO time override (tests)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("begin").set_defaults(fn=cmd_begin)
    c = sub.add_parser("check")
    c.add_argument("--slot", choices=["morning", "midday", "evening"], required=True)
    c.set_defaults(fn=cmd_check)
    s = sub.add_parser("send-improvements")
    s.add_argument("--slot", choices=["morning", "midday", "evening"], required=True)
    s.add_argument("--file", required=True)
    s.set_defaults(fn=cmd_send_improvements)
    args = ap.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
