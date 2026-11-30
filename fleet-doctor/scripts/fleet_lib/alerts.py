"""Alert state, repeat policy and the doctor's own self-check.

Policy: a new key alerts once; if still firing 48 h later it gets one reminder;
then silence until it clears. A cleared key that fires again is new.
"""
from __future__ import annotations

import copy
import json
import os
import re
import tempfile
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .findings import Finding
from .runs import parse_time

REMINDER_AFTER = timedelta(hours=48)

TODO: Dict[str, str] = {
    "routine-unlisted": "The check could not read this routine (RemoteTrigger get failed or it is gone): open it on claude.ai and confirm it exists and is enabled.",
    "bad-cron": "Open the routine on claude.ai and fix its schedule so it matches the registry.",
    "missed-run": "Open the routine on claude.ai and check it is enabled and its last run.",
    "run-unreadable": "Open the routine's last run on claude.ai and check it finished and posted a summary.",
    "run-error": "Open the failed run on claude.ai, read the error, and re-run or fix the routine.",
    "usage-limit": "Claude's usage limit stopped the run, not the routine: re-run it after the reset if this run mattered, and avoid overlapping heavy sessions on the same account.",
    "no-outcome":"The run ended without a did:/noop: line — check that the routine's live prompt still has the RUN OUTCOME rule.",
    "blocked": "Open the run on claude.ai and clear whatever blocked it (permission, login or quota).",
    "missing": "Give the routine the tool or access it names (connector, env var or network allowlist), then check its next run.",
    "noop-problem": "The run did nothing because something failed or ran out: read its noop reason and fix that.",
    "noop-streak": "Check whether the agent has run out of work, or is silently failing to find any.",
    "local-unreadable": "Check the agent's run data (data branch or local state files) exists and is readable.",
    "zero-output": "Read the reason above: an empty input is a quiet period; failed fetches, provider errors or missing tools need fixing.",
    "unfinished": "Check the host was awake at check time and the fleet-doctor job still runs.",
}


def apply_todo(f: Finding) -> Finding:
    if f.todo:
        return f
    return replace(f, todo=TODO.get(f.rule, ""))


@dataclass
class Due:
    kind: str  # "alert" | "reminder"
    finding: Finding


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _read_json(path) -> Optional[dict]:
    try:
        data = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _write_json(path, data: dict) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as fh:
            json.dump(data, fh, indent=2, sort_keys=True)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def load_state(path) -> dict:
    data = _read_json(path)
    if data is None or not isinstance(data.get("open"), dict):
        return {"open": {}}
    return data


def save_state(path, state: dict) -> None:
    _write_json(path, state)


def _store_hold(entry: dict, f: Finding) -> None:
    """Remember what's needed to keep a held finding open after its rule stops firing."""
    if f.hold_until is None:
        return
    entry["hold_until"] = _iso(f.hold_until)
    entry["hold"] = {"agent_id": f.agent_id, "rule": f.rule, "lines": list(f.lines), "link": f.link}


def held_findings(state: dict, now: datetime, firing) -> List[Finding]:
    """Open entries whose hold_until is still ahead and whose key isn't firing now:
    returned as findings so the alert stays open (no clear, no new alert)."""
    out = []  # type: List[Finding]
    for key, e in (state.get("open") or {}).items():
        if key in firing or not isinstance(e, dict) or not isinstance(e.get("hold"), dict):
            continue
        try:
            until = parse_time(e["hold_until"])
            h = e["hold"]
            if until <= now:
                continue
            out.append(Finding(
                key=key, agent_id=h["agent_id"], agent_name=e.get("agent_name", key),
                rule=h["rule"], lines=list(h.get("lines") or []), link=h.get("link"),
                hold_until=until))
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
    return out


def plan_messages(
    findings: List[Finding], state: dict, now: datetime, keep=frozenset()
) -> Tuple[List[Due], dict]:
    """keep: agent ids that could not be checked this time (no routine data). Their open
    alerts are left as they are: neither cleared nor re-sent."""
    new = copy.deepcopy(state)
    open_ = new.setdefault("open", {})
    now_s = _iso(now)
    dues: List[Due] = []
    seen = set()
    for f in findings:
        seen.add(f.key)
        entry = open_.get(f.key)
        if entry is None:
            open_[f.key] = {
                "first_sent": now_s,
                "reminder_sent": None,
                "last_seen": now_s,
                "agent_name": f.agent_name,
            }
            _store_hold(open_[f.key], f)
            dues.append(Due("alert", f))
            continue
        entry["last_seen"] = now_s
        entry["agent_name"] = f.agent_name
        _store_hold(entry, f)
        if entry.get("reminder_sent") is None:
            try:
                age = now - parse_time(entry["first_sent"])
            except (KeyError, ValueError):
                age = timedelta(0)
            if age >= REMINDER_AFTER:
                entry["reminder_sent"] = now_s
                dues.append(Due("reminder", f))
    cleared = []
    for key in list(open_):
        if key not in seen and key.split(":", 1)[0] not in keep:
            cleared.append(open_.pop(key).get("agent_name", key))
    new["cleared_today"] = cleared
    return dues, new


def _finding_from_dict(d: dict) -> Finding:
    return Finding(
        key=d["key"], agent_id=d["agent_id"], agent_name=d["agent_name"],
        rule=d["rule"], lines=list(d.get("lines") or []),
        todo=d.get("todo", ""), link=d.get("link"),
    )


UNFINISHED_KEY = "fleet-doctor:unfinished"
CAUSE_TODO = ("Read that check's lines in fleet-doctor.log on the host: if the cause "
              "was a one-off (model safeguard flag, classifier stop, usage limit) the next check "
              "covers its window; otherwise fix what it names.")
_LOG_TAIL = 1024 * 1024
_END_RE = re.compile(r"run\.sh: end\b.*\bexit=(\d+)")
_LOG_LINE_RE = re.compile(r"^\d{4}-\d\d-\d\dT[\d:]+Z ")
# Lines in the session output that say why it stopped (first match wins).
_CAUSE_RE = re.compile(
    r"API Error|safeguards|classifier|hit your (?:[\w-]+ )?limit|usage limit|rate[- ]limit|"
    r"overloaded|timed? ?out|Traceback|\bError\b|\bkilled\b|stopping here",
    re.IGNORECASE)
CAUSE_MAX = 160


def _unfinished_cause(log_path, started: str) -> Tuple[Optional[str], Optional[str]]:
    """(exit code, cause line) of the check that began at `started`, read from the lines
    between its `begin` and the next `run.sh: end ... exit=N` in fleet-doctor.log.
    (None, None) when the log or that check's section can't be found."""
    if not log_path:
        return None, None
    try:
        p = Path(log_path)
        size = p.stat().st_size
        with open(p, "rb") as fh:
            if size > _LOG_TAIL:
                fh.seek(size - _LOG_TAIL)
            text = fh.read().decode("utf-8", errors="replace")
    except OSError:
        return None, None
    lines = text.splitlines()
    begin = started + " begin"
    idx = [i for i, ln in enumerate(lines) if ln.startswith(begin)]
    if not idx:
        return None, None
    code, cause = None, None
    for ln in lines[idx[-1] + 1:]:
        m = _END_RE.search(ln)
        if m:
            code = m.group(1)
            break
        if _LOG_LINE_RE.match(ln) and " begin " in ln:
            break  # the next check began without an end line: the session was killed
        if cause is None and not _LOG_LINE_RE.match(ln) and _CAUSE_RE.search(ln):
            cause = " ".join(ln.split())[:CAUSE_MAX]
    return code, cause


def _unfinished_finding(started: str, log_path) -> Finding:
    code, cause = _unfinished_cause(log_path, started)
    line = f"The previous check started {started} and never finished"
    if code is not None or cause:
        bits = ([f"session exit={code}"] if code is not None else []) + \
               ([f"cause: {cause}"] if cause else [])
        line += " (" + "; ".join(bits) + ")."
        todo = CAUSE_TODO
    else:
        line += "."
        todo = TODO["unfinished"]
    return Finding(key=UNFINISHED_KEY, agent_id="fleet-doctor", agent_name="Fleet doctor",
                   rule="unfinished", lines=[line], todo=todo)


def _merge(old: List[Finding], new: Optional[Finding]) -> List[Finding]:
    """Pending findings plus the new one, one per key: lines and todos are concatenated in
    order with duplicates dropped, so an unread earlier unfinished check is not lost."""
    out: Dict[str, Finding] = {}
    for f in old + ([new] if new else []):
        cur = out.get(f.key)
        if cur is None:
            out[f.key] = replace(f, lines=list(f.lines))
            continue
        lines = cur.lines + [ln for ln in f.lines if ln not in cur.lines]
        todo = cur.todo if not f.todo or f.todo in cur.todo else (cur.todo + " " + f.todo).strip()
        out[f.key] = replace(cur, lines=lines, todo=todo)
    return list(out.values())


def _pending(data: dict) -> List[Finding]:
    out = []
    for d in data.get("pending_findings") or []:
        try:
            out.append(_finding_from_dict(d))
        except (KeyError, TypeError):
            continue
    return out


def begin_check(path, now: datetime, extra: Optional[dict] = None,
                log_path=None) -> Optional[Finding]:
    """Record the start of a check. If the previous one never finished, return
    (and persist under pending_findings) the fleet-doctor:unfinished finding, merged with
    any unfinished finding still pending from an earlier dead check.
    extra: more keys to store for this check (fleet_doctor.py's windows).
    log_path: fleet-doctor.log, read for the dead check's exit code and cause."""
    data = _read_json(path) or {}
    started, finished = data.get("started"), data.get("finished")
    unfinished = None
    try:
        if started and (not finished or parse_time(started) > parse_time(finished)):
            unfinished = _unfinished_finding(started, log_path)
    except ValueError:
        pass
    pending = _merge(_pending(data), unfinished)
    record = dict(extra or {})
    record.update({
        "started": _iso(now),
        "finished": finished,
        "pending_findings": [asdict(f) for f in pending],
    })
    _write_json(path, record)
    if unfinished is None:
        return None
    return next(f for f in pending if f.key == UNFINISHED_KEY)


def take_pending_findings(path) -> List[Finding]:
    data = _read_json(path)
    if not data:
        return []
    pending = data.get("pending_findings") or []
    out = []
    for d in pending:
        try:
            out.append(_finding_from_dict(d))
        except (KeyError, TypeError):
            continue
    if pending:
        data["pending_findings"] = []
        _write_json(path, data)
    return out


def finish_check(path, now: datetime) -> None:
    data = _read_json(path) or {}
    data["finished"] = _iso(now)
    data.pop("prev_started", None)  # this check's windows are used up
    data.setdefault("started", None)
    data.setdefault("pending_findings", [])
    _write_json(path, data)
