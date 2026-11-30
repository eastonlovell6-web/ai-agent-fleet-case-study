from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import List, Optional

from .cron import MAX_WINDOW, cron_fires
from .findings import Finding
from .registry import Agent
from .runs import RunSummary, parse_time

PRE_FIRE = timedelta(minutes=5)
# A run with no result line this young is still going: it yields no findings yet.
RUNNING_FOR = timedelta(hours=6)
# missed-run re-checks fires from this long (plus grace) before the previous check started,
# because that check could judge only fires up to its own start minus grace.
MISSED_MARGIN = timedelta(minutes=15)
# A missed fire stays open this long, so later checks don't call it cleared.
MISSED_HOLD = timedelta(hours=24)


@dataclass
class RoutineInfo:
    trigger_id: str
    cron: str
    enabled: bool


def _link(session_id: str) -> str:
    if session_id.startswith("cse_"):
        session_id = "session_" + session_id[len("cse_"):]
    return "https://claude.ai/code/" + session_id


NOOP_PROBLEM_RE = re.compile(
    r"\b(errors?|failed|failures?|failing|cap|capped|quota|limits?|rate[- ]?limited|denied|"
    r"unauthori[sz]ed|forbidden|credits?|exhausted|time[d]? ?out|timeout|unavailable|unreachable)\b",
    re.IGNORECASE)
NEGATED_RE = re.compile(r"\b(no|without|zero|0)\s+(errors?|failures?)\b", re.IGNORECASE)


def noop_names_problem(reason: str) -> bool:
    return bool(NOOP_PROBLEM_RE.search(NEGATED_RE.sub(" ", reason or "")))


# A run killed by Claude's own usage limit ends with text like "You've hit your 5-hour
# limit · resets 12:10am (UTC)". The wording changes, so match the stable phrases.
USAGE_LIMIT_RE = re.compile(
    r"\bhit your (?:[\w-]+ )?limit\b|\b(?:usage|session|weekly|[0-9]+-hour) limit\b",
    re.IGNORECASE)
RESETS_RE = re.compile(r"\bresets?\s+([^\n·∙|]{1,60})", re.IGNORECASE)


def usage_limit_reset(run: RunSummary) -> Optional[str]:
    """For a failed run killed by Claude's usage limit: the reset text ("" when the message
    gives none). None when the run is not a usage-limit kill."""
    if run.ok and not run.error:
        return None
    line = run.result_line or ""
    if not USAGE_LIMIT_RE.search(line):
        return None
    m = RESETS_RE.search(line)
    return m.group(1).strip() if m else ""


def routine_findings(
    agent: Agent,
    info: RoutineInfo,
    runs: List[RunSummary],
    run_times: List[datetime],
    now: datetime,
    blocked_since: datetime,
    check_started: Optional[datetime] = None,
) -> List[Finding]:
    """blocked_since: runs created after it are scanned for blocks (the copy SINCE).
    check_started: when the previous check started; missed-run judges cron fires from
    check_started - grace - MISSED_MARGIN (at most 8 days back) up to now - grace.
    Defaults to blocked_since."""
    out = []  # type: List[Finding]

    def add(rule, lines, run=None, hold_until=None):
        out.append(
            Finding(
                key="%s:%s" % (agent.id, rule),
                agent_id=agent.id,
                agent_name=agent.name,
                rule=rule,
                lines=lines,
                link=_link(run.session_id) if run else None,
                hold_until=hold_until,
            )
        )

    grace = timedelta(minutes=agent.grace_minutes)
    if check_started is None:
        check_started = blocked_since
    if info.enabled:
        start = max(check_started - grace - MISSED_MARGIN, now - MAX_WINDOW)
        try:
            fires = cron_fires(info.cron, start, now - grace)
        except ValueError as e:
            add("bad-cron", ["cron %r: %s" % (info.cron, e)])
            fires = []
        for t in fires:
            if not any(t - PRE_FIRE <= rt <= t + grace for rt in run_times):
                add("missed-run", ["expected run at %s" % t.isoformat()],
                    hold_until=t + MISSED_HOLD)
                break  # one finding per agent: the earliest missed fire

    # A run with no result line that started < 6 h ago is still going: skip it entirely.
    runs = [r for r in runs
            if not (r.no_result and not r.unreadable and now - r.created_at < RUNNING_FOR)]
    if runs:
        newest = runs[0]
        reset = None if newest.unreadable else usage_limit_reset(newest)
        if reset is not None:
            # One finding: run-error and no-outcome would both blame the routine.
            when = " (resets %s)" % reset if reset else ""
            add("usage-limit", [
                "Claude usage limit hit%s: the run did nothing or was cut off (session %s)"
                % (when, newest.session_id)], newest)
        elif newest.unreadable:
            # Content is unknown: don't also guess run-error / no-outcome.
            add("run-unreadable", ["run summary unreadable (session %s)" % newest.session_id], newest)
        elif newest.error or not newest.ok:
            add("run-error", ["run did not finish successfully (session %s)" % newest.session_id], newest)
        since = None
        if agent.outcome_since:
            try:
                since = parse_time(agent.outcome_since)
            except (ValueError, TypeError):
                since = None  # malformed cutoff: skip no-outcome, never crash
        if (
            not newest.unreadable
            and not newest.no_result  # no result at all: run-error says it all
            and reset is None  # usage-limit kill: usage-limit says it all
            and newest.outcome == "none"
            and since is not None
            and newest.created_at > since
        ):
            add("no-outcome", ["run ended without a did:/noop: line"], newest)
        if newest.missing and not newest.no_result:
            add("missing", ["missing: " + newest.missing], newest)
        if agent.noop_normal and newest.outcome == "noop" and noop_names_problem(newest.noop_reason):
            # For agents where noop is normal, a noop that names an error, cap or quota
            # still counts.
            add("noop-problem", ["noop: " + newest.noop_reason], newest)
        # Truncated runs ("unknown") neither raise no-outcome nor count toward or break a
        # streak: the streak is over the last N runs whose outcome is known.
        known = [r for r in runs if r.outcome != "unknown"]
        if (
            not agent.noop_normal
            and len(known) >= agent.noop_streak
            and all(r.outcome == "noop" for r in known[: agent.noop_streak])
        ):
            add("noop-streak", ["last %d runs reported noop:" % agent.noop_streak], newest)

    def blocks(r):
        own = [] if agent.quotes_reports else list(r.blocked)
        if own or r.denials > 0:
            return own or ["%d permission denial(s)" % r.denials]
        return None

    # The newest finished run, or any run since the copy window opened.
    for i, r in enumerate(runs):
        if i > 0 and r.created_at <= blocked_since:
            continue
        lines = blocks(r)
        if lines:
            add("blocked", lines, r)
            break
    return out
