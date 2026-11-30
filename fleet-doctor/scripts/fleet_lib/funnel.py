"""Zero-output check: alert when a pipeline run produced nothing, and say why.

Some agents run fine, report `did:`, and still produce zero useful output: the input
was empty, a filter rejected everything, or an enrichment provider ran out of credits.
"It ran" is not "it worked", so for these agents the doctor reads the pipeline's own
run records and names the funnel stage that hit zero first.

The pipeline commits `runs.csv` (one row per run) and `reports/<period>.json` to a data
branch. The doctor fetches that branch read-only and judges the latest row per period.
A period whose latest row is not `ok`, or is `ok` with an output count of 0, is a finding
keyed by the period, so each period alerts once (plus the usual 48 h reminder) and clears
7 days after its run.

Configured per agent in the registry:

    "output_check": {
      "branch": "pipeline-data",              # data branch to read
      "dir": "data/my-pipeline",              # folder holding runs.csv and reports/
      "stages": [["candidates", "candidates"],   # [runs.csv column, label], in funnel order
                 ["qualified", "qualified"],
                 ["enriched", "enriched"]],
      "output": "rows_written",               # runs.csv column that must be > 0
      "unit": "records"                       # what the output is called in messages
    }
"""
from __future__ import annotations

import csv
import io
import json
import subprocess
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from fleet_lib.findings import Finding
from fleet_lib.runs import parse_time

FLOOR = "zero-output"
WINDOW = timedelta(days=7)
ZERO_TODO = ("Read the reason above. An empty input is a quiet period; a failed fetch, provider "
             "errors or missing tools need fixing before the next run.")


@dataclass
class OutputCheck:
    branch: str
    dir: str
    stages: List[Tuple[str, str]] = field(default_factory=list)
    output: str = "rows_written"
    unit: str = "records"

    @classmethod
    def from_dict(cls, d: dict) -> "OutputCheck":
        return cls(branch=d["branch"], dir=d["dir"].strip("/"),
                   stages=[(str(c), str(label)) for c, label in d.get("stages", [])],
                   output=d.get("output", "rows_written"), unit=d.get("unit", "records"))


def _int(v) -> int:
    try:
        return int(str(v).strip())
    except (TypeError, ValueError):
        return 0


def _provider_issues(report: dict) -> List[str]:
    out = []
    for name, p in sorted((report.get("providers") or {}).items()):
        if not isinstance(p, dict):
            continue
        bits = ["%s %d" % (k, _int(p.get(k))) for k in ("errors", "http_429", "exhausted", "dropped")
                if _int(p.get(k)) > 0]
        if bits:
            out.append("%s (%s of %d calls)" % (name, ", ".join(bits), _int(p.get("calls"))))
    return out


def zero_reason(row: Dict[str, str], report: Optional[dict], cfg: OutputCheck) -> List[str]:
    """Lines explaining why a run produced nothing: the funnel stage that hit 0 first,
    then what the run itself flagged (provider errors, missing tools, anomalies)."""
    report = report or {}
    period = row.get("period") or "unknown period"
    notes = (row.get("notes") or "").strip()
    lines = []
    if (row.get("status") or "").strip() != "ok":
        lines.append("Run for %s failed: %s" % (period, notes or "no note recorded"))
    else:
        counts = [(label, _int(row.get(col))) for col, label in cfg.stages]
        first_zero = next((i for i, (_, n) in enumerate(counts) if n == 0), None)
        if first_zero == 0:
            lines.append("Why: the input for %s was empty (0 %s)." % (period, counts[0][0]))
        elif first_zero is not None:
            prev_label, prev_n = counts[first_zero - 1]
            lines.append("Why: %d %s, but 0 %s." % (prev_n, prev_label, counts[first_zero][0]))
        else:
            last_label, last_n = counts[-1] if counts else ("items", 0)
            lines.append("Why: %d %s, but no %s were written." % (last_n, last_label, cfg.unit))
        funnel = " → ".join("%d %s" % (n, label) for label, n in counts)
        lines.append("Funnel: %s → 0 %s." % (funnel, cfg.unit) if funnel else "Funnel: 0 %s." % cfg.unit)
        if notes:
            lines.append("Run notes: " + notes[:200])
    issues = _provider_issues(report)
    if issues:
        lines.append("Provider problems: " + "; ".join(issues)[:300])
    missing = [str(t) for t in report.get("tools_missing") or [] if str(t).strip()]
    if missing:
        lines.append("Missing tools: " + ", ".join(missing)[:200])
    anomalies = [str(a) for a in report.get("anomalies") or [] if str(a).strip()]
    for a in anomalies[:3]:
        lines.append("Anomaly: " + a[:200])
    if not report:
        lines.append("(No run report found for this period; reason is from runs.csv only.)")
    return lines


def output_findings(agent_id: str, agent_name: str, cfg: OutputCheck, runs_text: Optional[str],
                    load_report: Callable[[str], Optional[dict]],
                    now: datetime, since: datetime) -> List[Finding]:
    """runs_text: runs.csv content, None when the file does not exist yet (no runs: fine)."""
    if not runs_text:
        return []
    latest = {}  # type: Dict[str, Tuple[datetime, Dict[str, str]]]
    for row in csv.DictReader(io.StringIO(runs_text)):
        period = (row.get("period") or "").strip()
        try:
            t = parse_time(row.get("run_utc") or "")
        except (ValueError, TypeError):
            continue
        if period not in latest or t >= latest[period][0]:
            latest[period] = (t, row)
    out = []
    for period, (t, row) in sorted(latest.items(), key=lambda kv: kv[1][0]):
        if t <= since or now - t > WINDOW:
            continue
        failed = (row.get("status") or "").strip() != "ok"
        if not failed and _int(row.get(cfg.output)) > 0:
            continue
        report = load_report(period) if period else None
        head = ("Run %s produced 0 %s for %s."
                % (t.strftime("%a %Y-%m-%d %H:%MZ"), cfg.unit, period or "unknown period"))
        out.append(Finding(
            key="%s:%s:%s" % (agent_id, FLOOR, period or "unknown"), agent_id=agent_id,
            agent_name=agent_name, rule=FLOOR,
            lines=[head] + zero_reason(row, report, cfg), todo=ZERO_TODO))
    return out


def _git(repo: Path, args: List[str], timeout: int) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(repo)] + args, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, timeout=timeout, text=True)


def data_branch_reader(repo: Path, cfg: OutputCheck, timeout: int = 90):
    """Fetch the data branch (read-only, own refspec so single-branch clones work) and
    return (runs_text, load_report). runs_text is None when runs.csv is not there yet.
    A failed fetch falls back to the last fetched copy; raises only when there is none."""
    ref = "refs/remotes/origin/" + cfg.branch
    try:
        _git(repo, ["fetch", "-q", "origin", "+refs/heads/%s:%s" % (cfg.branch, ref)], timeout)
    except subprocess.TimeoutExpired:
        pass
    if _git(repo, ["rev-parse", "-q", "--verify", ref], 30).returncode != 0:
        raise RuntimeError("no copy of %s (fetch failed and never fetched before)" % cfg.branch)

    def show(path: str) -> Optional[str]:
        p = _git(repo, ["show", "%s:%s/%s" % (ref, cfg.dir, path)], 30)
        return p.stdout if p.returncode == 0 else None

    def load_report(period: str) -> Optional[dict]:
        text = show("reports/%s.json" % period)
        if not text:
            return None
        try:
            data = json.loads(text)
        except ValueError:
            return None
        return data if isinstance(data, dict) else None

    return show("runs.csv"), load_report


def unreadable_finding(agent_id: str, agent_name: str, cfg: Optional[OutputCheck],
                       err: Exception) -> Finding:
    branch = cfg.branch if cfg else "the data branch"
    return Finding(key="%s:local-unreadable:data-branch" % agent_id, agent_id=agent_id,
                   agent_name=agent_name, rule="local-unreadable",
                   lines=["could not read pipeline run data: %s: %s" % (type(err).__name__, err)],
                   todo="Run `git fetch origin %s` in the monitored checkout and check the run "
                        "data files exist on that branch." % branch)
