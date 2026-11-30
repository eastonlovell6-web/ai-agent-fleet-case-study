"""Slack message text. Everything quoted from run logs goes through escape()."""
from __future__ import annotations

import re
from typing import List

from .alerts import Due
from .runs import parse_time
from .tz import LOCAL_TZ

ZWSP = "​"
_MENTION = re.compile(r"@(channel|here|everyone)", re.IGNORECASE)


def escape(text: str, limit: int = 300) -> str:
    text = " ".join(str(text).split())
    text = text.replace("`", "")
    text = _MENTION.sub(lambda m: "@" + ZWSP + m.group(1), text)
    text = text.replace("<!", "<" + ZWSP + "!")
    text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    if len(text) > limit:
        text = text[: limit - 1]
        text = re.sub(r"&[a-z]*$", "", text).rstrip() + "…"
    return text


def _prefix(trial: bool) -> str:
    return "[trial] " if trial else ""


def _safe_link(link: str) -> bool:
    prefix = "https://claude.ai/code/"
    return link.startswith(prefix) and re.fullmatch(r"[A-Za-z0-9_-]+", link[len(prefix):]) is not None


def render_due(due: Due, trial: bool) -> str:
    f = due.finding
    name = escape(f.agent_name, 80)
    if due.kind == "reminder":
        title = "🔴 Reminder (2 days): " + name
    else:
        title = "🔴 Needs you: " + name
    out = [_prefix(trial) + title]
    out.extend(escape(line) for line in f.lines)
    if f.link and _safe_link(f.link):
        out.append("Run: " + f.link)
    if f.todo:
        out.append("What to do: " + escape(f.todo))
    return "\n".join(out)


def render_heartbeat(n_agents: int, open_state: dict, cleared: List[str], trial: bool,
                     n_sent: int = 0) -> str:
    """n_sent = alerts/reminders posted this check; open_state lists keys first
    alerted in an earlier check."""
    open_ = open_state.get("open", open_state) if isinstance(open_state, dict) else {}
    # One entry per agent; "reminded <day>" from the latest reminder on any of its keys.
    reminded = {}  # type: dict
    for k, e in open_.items():
        name = escape(e.get("agent_name", k), 60)
        reminded.setdefault(name, None)
        rs = e.get("reminder_sent")
        if rs:
            try:
                t = parse_time(rs)
            except (ValueError, TypeError, AttributeError):
                continue
            if reminded[name] is None or t > reminded[name]:
                reminded[name] = t
    items = {}
    for name, t in reminded.items():
        items[name] = name + (", reminded " + t.astimezone(LOCAL_TZ).strftime("%a") if t else "")
    text = "✅ Fleet check: %d agents, %d need you" % (n_agents, n_sent)
    if items:
        text += " (%d open: %s)" % (len(items), ", ".join(sorted(items.values())))
    # An agent with another key still open isn't "cleared"; each name once.
    gone = []  # type: List[str]
    for c in cleared:
        name = escape(c, 60)
        if name not in reminded and name not in gone:
            gone.append(name)
    if gone:
        text += " · cleared: " + ", ".join(gone)
    return _prefix(trial) + text


def render_improvement(item: dict, trial: bool) -> str:
    name = escape(item.get("agent_name") or item["agent_id"], 80)
    return "\n".join([
        _prefix(trial) + "💡 Improvement: " + name,
        "Evidence: " + escape(item.get("evidence", ""), 400),
        "Suggestion: " + escape(item.get("suggestion", ""), 400),
    ])
