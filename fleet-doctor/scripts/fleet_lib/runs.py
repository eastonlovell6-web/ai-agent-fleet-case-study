from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional

IGNORED = {"_times.json"}


@dataclass
class RunSummary:
    trigger_id: str
    session_id: str
    created_at: datetime
    ok: bool = False
    error: bool = False
    # "did" | "noop" | "none" (no outcome label) | "unknown" (none found, but the
    # text was truncated by get_run_log, so the label may have been cut off)
    outcome: str = "none"
    missing: Optional[str] = None
    blocked: List[str] = field(default_factory=list)
    denials: int = 0
    unreadable: bool = False
    # result_line was "": the run is still going (if recent) or died without a result.
    no_result: bool = False
    # The text after the last noop: label, up to the next label ("" when there is none).
    noop_reason: str = ""
    # The raw result line ("result: <subtype> is_error=... — <text>"), for rules that read it.
    result_line: str = ""


def parse_time(s: str) -> datetime:
    s = s.strip().replace("Z", "+00:00")
    # 3.9 fromisoformat accepts only 3 or 6 fractional digits: normalize to 6.
    s = re.sub(r"\.(\d+)", lambda m: "." + m.group(1)[:6].ljust(6, "0"), s, count=1)
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _mtime(path: Path) -> datetime:
    return datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)


# get_run_log prints each event on one line (newlines become spaces), so an outcome
# label can sit mid-line: take the last `did:` / `noop:` anywhere.
OUTCOME_RE = re.compile(r"(?<![A-Za-z0-9_])(did|noop)[*`_ ]*:", re.IGNORECASE)
# get_run_log cuts long event text with "… [+N chars]".
TRUNCATED_RE = re.compile(r"\[\+\d+ chars\]")


def _last_outcome(text: str) -> str:
    found = OUTCOME_RE.findall(text or "")
    return found[-1].lower() if found else "none"


def _outcome(final_text: str, result_line: str) -> str:
    outcome = _last_outcome(final_text)
    if outcome == "none":
        outcome = _last_outcome(result_line)
    if outcome == "none" and TRUNCATED_RE.search(final_text or ""):
        return "unknown"
    return outcome


# Labels every routine's prompt requires it to write. get_run_log flattens a message onto one line, so
# a label can sit anywhere: a value runs to the next label or the end of the line.
LABEL_RE = re.compile(r"(?<![A-Za-z0-9_])(did|noop|blocked|missing)[*`_ ]*:", re.IGNORECASE)
BLOCKED_MAX = 200


def _value(text: str, start: int) -> str:
    """Text from start to the next label or end of line."""
    end = text.find("\n", start)
    end = len(text) if end < 0 else end
    nxt = LABEL_RE.search(text, start, end)
    return text[start:nxt.start() if nxt else end]


def _is_none(value: str) -> bool:
    return value.strip("*`_ \t.!,;").lower() == "none"


MISSING_MAX = 200
# get_run_log joins lines with ONE space, so "missing: none" can run straight into the
# summary ("missing: none Summary: ..."). "none" followed by a capitalised word is that
# join; "none of the API scopes ..." stays a real value. Markdown may sit between
# them ("missing: none **Run summary**", "none ## Heading", "none - **Item").
NONE_JOINED_RE = re.compile(r"(?i:none)[\s.!,;*_`#>~-]+[A-Z]")
# "none" followed by an aside: "none (the stale id was re-resolved ...)",
# "none — all tools worked", "none -- ok". The run is saying nothing was missing.
NONE_ASIDE_RE = re.compile(r"(?i:none)\s*(?:\(|—|–|--)")


def _missing_value(raw: str) -> Optional[str]:
    value = raw.strip("*`_ \t\r")
    if not value or _is_none(value) or NONE_JOINED_RE.match(value) or NONE_ASIDE_RE.match(value):
        return None
    return value[:MISSING_MAX]


def _parse_text(text: str):
    missing = None
    blocked = []  # type: List[str]
    for m in LABEL_RE.finditer(text or ""):
        kind = m.group(1).lower()
        value = _value(text, m.end())
        if kind == "missing":
            # the last missing: line wins
            missing = _missing_value(value)
        elif kind == "blocked" and _missing_value(value) is not None:  # same none rules as missing:
            snippet = (text[m.start():m.end()] + value).strip()
            blocked.append(snippet[:BLOCKED_MAX])
    return missing, blocked


# The outcome rule puts the outcome FIRST: line 1 is did:/noop:, line 2 is missing:, then a
# blank line and the summary. Leading whitespace and markdown (* - > `) are ignored.
FIRST_OUTCOME_RE = re.compile(r"\A[\s*\->`]*(did|noop)[*`_ ]*:", re.IGNORECASE)
LINE_MISSING_RE = re.compile(r"[\s*\->`]*missing[*`_ ]*:", re.IGNORECASE)
def _first_lines(text: str):
    """(outcome, missing) from an outcome-first message, or None when it isn't one.

    It is one only if line 1 is did:/noop: AND line 2 is missing: (the required shape);
    anything else, such as an old-style message that happens to start with did:, is
    None and keeps the old last-label parsing. In a flattened log (one line) the next
    label after the outcome must be missing:, and its value also stops at a double
    space (the flattened blank line before the summary)."""
    m = FIRST_OUTCOME_RE.match(text or "")
    if not m:
        return None
    outcome = m.group(1).lower()
    nl = text.find("\n", m.end())
    if nl >= 0:
        end = text.find("\n", nl + 1)
        line = text[nl + 1:] if end < 0 else text[nl + 1:end]
        mm = LINE_MISSING_RE.match(line)
        if not mm:
            return None
        if end >= 0:  # line 3 must be blank (or absent): the exact required shape
            end3 = text.find("\n", end + 1)
            line3 = text[end + 1:] if end3 < 0 else text[end + 1:end3]
            if line3.strip():
                return None
        value = _value(line, mm.end())
    else:
        nxt = LABEL_RE.search(text, m.end())
        if not nxt or nxt.group(1).lower() != "missing":
            return None
        value = _value(text, nxt.end())
        gap = re.search(r"\S\s{2,}", value)
        if gap:
            value = value[:gap.start() + 1]
    return outcome, _missing_value(value)


NOOP_REASON_MAX = 200


def _noop_reason(text: str) -> str:
    last = None
    for m in OUTCOME_RE.finditer(text or ""):
        last = m
    if last is None or last.group(1).lower() != "noop":
        return ""
    rest = text[last.end():]
    nxt = LABEL_RE.search(rest)
    reason = rest[:nxt.start()] if nxt else rest
    reason = reason.split("\n", 1)[0]
    return reason.strip("*`_ \t\r")[:NOOP_REASON_MAX]


RESULT_TEXT_RE = re.compile(r"\A.*? \u2014 ", re.S)
# "[<time>] assistant: <text>" as get_run_log prints an assistant message.
ASSISTANT_TEXT_RE = re.compile(r"\A(?:\[[^\]]*\]\s*)?assistant:\s*")
TRUNC_TAIL_RE = re.compile(r"\u2026? ?\[\+\d+ chars\]\s*\Z")
MATCH_CHARS = 60


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", TRUNC_TAIL_RE.sub("", s or "")).strip()


def _resumed_after_result(result_line: str, final_text: str) -> bool:
    """True when the last assistant message is not the result's text: the run posted an
    interim result (e.g. it backgrounded a task and waited for its notification) and then
    kept working, so it was still going when copied. Finished runs repeat their final
    message in the result line (98 of 99 stored runs when this was measured; the one
    exception was exactly this case)."""
    m = RESULT_TEXT_RE.match(result_line or "")
    result_text = _norm(result_line[m.end():]) if m else ""
    final = _norm(final_text)
    if not result_text or not final:
        return False
    n = min(len(result_text), len(final), MATCH_CHARS)
    return result_text[:n] != final[:n]


def _load_one(path: Path, trigger_id: str) -> RunSummary:
    try:
        data = json.loads(path.read_text())
        if not isinstance(data, dict):
            raise ValueError("not an object")
        created = parse_time(data["created_at"])
        result_line = data.get("result_line") or ""
        final_text = data.get("final_text") or ""
        missing, blocked = _parse_text(final_text)
        first = _first_lines(final_text)
        if first is None:  # old style: outcome last (runs from before the outcome-first rule)
            outcome = _outcome(final_text, result_line)
        else:
            outcome, missing = first
        if outcome in ("none", "unknown"):
            # A run can finish with its outcome, then post one more result with none (a
            # stray wake-up tick after the real work). Fall back
            # to the last result line that had an outcome label.
            earlier = data.get("outcome_result_line") or ""
            m = RESULT_TEXT_RE.match(earlier)
            text = TRUNC_TAIL_RE.sub("", earlier[m.end():] if m else "")
            if _last_outcome(text) != "none":
                outcome = _outcome(text, "")
                missing, blocked = _parse_text(text)
                final_text = text
                result_line = earlier
        if outcome in ("none", "unknown"):
            # The work was done by a background agent whose report carried the outcome
            # lines, and the main session relayed it without them. Use the last assistant
            # line with an outcome.
            line = data.get("outcome_assistant_line") or ""
            m = ASSISTANT_TEXT_RE.match(line)
            text = TRUNC_TAIL_RE.sub("", line[m.end():] if m else "")
            if _last_outcome(text) != "none":
                outcome = _outcome(text, "")
                missing, blocked = _parse_text(text)
        if _resumed_after_result(result_line, final_text):
            # Treat it like a run with no result yet: skipped while young, fetched again.
            result_line = ""
        is_err = "is_error=true" in result_line
        return RunSummary(
            trigger_id=data.get("trigger_id") or trigger_id,
            session_id=data.get("session_id") or path.stem,
            created_at=created,
            ok="success" in result_line and "is_error=false" in result_line,
            error=is_err or not result_line.strip(),
            no_result=not result_line.strip(),
            outcome=outcome,
            missing=missing,
            blocked=blocked,
            denials=len(data.get("denial_lines") or []),
            noop_reason=_noop_reason(final_text) if outcome == "noop" else "",
            result_line=result_line,
        )
    except Exception:
        try:
            created = _mtime(path)
        except OSError:
            created = datetime.fromtimestamp(0, tz=timezone.utc)
        return RunSummary(trigger_id, path.stem, created, unreadable=True)


def _files(runs_dir: Path, trigger_id: str) -> List[Path]:
    d = Path(runs_dir) / trigger_id
    if not d.is_dir():
        return []
    return [p for p in sorted(d.glob("*.json")) if p.name not in IGNORED]


def load_runs(runs_dir: Path, trigger_id: str, since: datetime) -> List[RunSummary]:
    runs = [_load_one(p, trigger_id) for p in _files(runs_dir, trigger_id)]
    runs = [r for r in runs if r.created_at >= since]
    runs.sort(key=lambda r: r.created_at, reverse=True)
    return runs


def no_result_runs(runs_dir: Path, newer_than: datetime) -> List[RunSummary]:
    """Readable summaries with an empty result_line created after newer_than: runs that
    were still going when copied, so the session must fetch their log again."""
    out = []  # type: List[RunSummary]
    root = Path(runs_dir)
    if not root.is_dir():
        return out
    for sub in sorted(root.iterdir()):
        if sub.is_dir():
            for p in _files(root, sub.name):
                r = _load_one(p, sub.name)
                if r.no_result and not r.unreadable and r.created_at > newer_than:
                    out.append(r)
    out.sort(key=lambda r: r.created_at)
    return out


def prune(runs_dir: Path, older_than: datetime) -> int:
    removed = 0
    root = Path(runs_dir)
    if not root.is_dir():
        return 0
    for sub in root.iterdir():
        if not sub.is_dir():
            continue
        for p in _files(root, sub.name):
            if _load_one(p, sub.name).created_at < older_than:
                p.unlink()
                removed += 1
    return removed
