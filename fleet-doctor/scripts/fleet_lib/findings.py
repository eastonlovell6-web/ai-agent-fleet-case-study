from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import List, Optional


@dataclass
class Finding:
    key: str  # f"{agent_id}:{rule}" unless a rule sets a sub-key
    agent_id: str
    agent_name: str
    rule: str
    lines: List[str] = field(default_factory=list)
    todo: str = ""  # filled by the todo mapper
    link: Optional[str] = None
    # Keep the alert open (not "cleared") until this time even if the rule stops firing.
    hold_until: Optional[datetime] = None
