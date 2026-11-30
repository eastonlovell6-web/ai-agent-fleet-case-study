from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import List, Set

MAX_WINDOW = timedelta(days=8)
_RANGES = [(0, 59), (0, 23), (1, 31), (1, 12), (0, 7)]


def _parse_field(text: str, lo: int, hi: int) -> Set[int]:
    if text == "*":
        return set(range(lo, hi + 1))
    out: Set[int] = set()
    for part in text.split(","):
        if not part:
            raise ValueError("empty cron list item in %r" % text)
        if "-" in part:
            a, _, b = part.partition("-")
            if not (a.isdigit() and b.isdigit()):
                raise ValueError("unsupported cron syntax: %r" % part)
            a_i, b_i = int(a), int(b)
            if a_i > b_i or a_i < lo or b_i > hi:
                raise ValueError("cron range out of bounds: %r" % part)
            out.update(range(a_i, b_i + 1))
        else:
            if not part.isdigit():
                raise ValueError("unsupported cron syntax: %r" % part)
            n = int(part)
            if n < lo or n > hi:
                raise ValueError("cron value out of bounds: %r" % part)
            out.add(n)
    return out


def cron_fires(expr: str, start: datetime, end: datetime) -> List[datetime]:
    """UTC fire times in (start, end], minute resolution. Supports *, numbers,
    comma lists and a-b ranges. Day-of-week 0 or 7 = Sunday."""
    fields = expr.split()
    if len(fields) != 5:
        raise ValueError("cron needs 5 fields: %r" % expr)
    mins, hours, doms, months, dows = [
        _parse_field(f, lo, hi) for f, (lo, hi) in zip(fields, _RANGES)
    ]
    dows = {d % 7 for d in dows}
    dom_star, dow_star = fields[2] == "*", fields[4] == "*"
    if end - start > MAX_WINDOW:
        raise ValueError("window longer than 8 days")

    def utc(dt: datetime) -> datetime:
        return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)

    start, end = utc(start), utc(end)
    t = start.replace(second=0, microsecond=0)
    if t <= start:
        t += timedelta(minutes=1)
    out: List[datetime] = []
    while t <= end:
        cron_dow = (t.weekday() + 1) % 7  # Python Mon=0 -> cron Sun=0
        dom_ok, dow_ok = t.day in doms, cron_dow in dows
        if dom_star or dow_star:
            day_ok = dom_ok and dow_ok
        else:
            day_ok = dom_ok or dow_ok  # standard cron: either when both restricted
        if t.minute in mins and t.hour in hours and t.month in months and day_ok:
            out.append(t)
        t += timedelta(minutes=1)
    return out
