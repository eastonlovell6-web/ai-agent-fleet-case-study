from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional


@dataclass
class Agent:
    id: str
    name: str
    kind: str  # "routine" | "launchd"
    trigger_id: Optional[str]
    grace_minutes: int = 45
    noop_normal: bool = False
    noop_streak: int = 3
    floors: List[str] = field(default_factory=list)
    # ISO UTC: first run carrying did:/noop: lines. Older runs are not judged for them.
    outcome_since: Optional[str] = None
    # The agent quotes other agents' reports in its final message (a reviewer/doctor agent),
    # so `blocked:` text in its output is not its own; only real permission denials count.
    quotes_reports: bool = False
    # Optional zero-output check (see funnel.py); the raw registry dict.
    output_check: Optional[dict] = None


def load_registry(path: Path) -> List[Agent]:
    data = json.loads(Path(path).read_text())
    agents = []
    for e in data["agents"]:
        if e["kind"] not in ("routine", "launchd"):
            raise ValueError("bad kind for %s: %r" % (e.get("id"), e["kind"]))
        agents.append(
            Agent(
                id=e["id"],
                name=e["name"],
                kind=e["kind"],
                trigger_id=e.get("trigger_id"),
                grace_minutes=e.get("grace_minutes", 45),
                noop_normal=e.get("noop_normal", False),
                noop_streak=e.get("noop_streak", 3),
                floors=list(e.get("floors", [])),
                outcome_since=e.get("outcome_since"),
                quotes_reports=bool(e.get("quotes_reports", False)),
                output_check=e.get("output_check"),
            )
        )
    return agents
