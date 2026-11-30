#!/usr/bin/env python3
"""Work ledger for fanning one job out to several parallel subagents.

The orchestrator (the main session) is the only writer of the ledger. Each
subagent gets its own scratch folder holding only its own items, and writes
results only there. The orchestrator then ingests each agent's results,
naming the agent itself on the command line, so a result is accepted only for
an id that was assigned to that agent. This is the "own branch + separate
merge job + identity stamped from outside" pattern, for files instead of git.

Stdlib only. Every command prints one JSON object.

  fanout.py init     --db D --items items.jsonl [--id-field row_id]
  fanout.py assign   --db D --scratch DIR --agents N
  fanout.py ingest   --db D --agent agent-01 [--results FILE]
  fanout.py status   --db D
  fanout.py requeue  --db D --agent agent-01
  fanout.py overlap  --db D --field quotes [--min-shared 3] [--min-len 20]
  fanout.py export   --db D --out merged.jsonl
"""

from __future__ import annotations

import argparse
import collections
import json
import os
import re
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS items (
  id TEXT PRIMARY KEY,
  seq INTEGER NOT NULL,
  payload TEXT NOT NULL,
  agent TEXT,
  status TEXT NOT NULL DEFAULT 'open',  -- open | assigned | done | failed
  attempts INTEGER NOT NULL DEFAULT 0,
  result TEXT,
  error TEXT,
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS agents (
  agent TEXT PRIMARY KEY,
  scratch TEXT NOT NULL,
  created_at TEXT NOT NULL
);
"""

AGENT_RE = re.compile(r"^agent-\d{2,3}$")
# A result whose error looks like one of these is a budget or rate problem,
# not a real "no match". Seen live: an enrichment provider ran out of credits mid-batch and came
# back as a bare "Error", indistinguishable from no-match.
QUOTA_HINTS = ("credit", "quota", "rate limit", "rate-limit", "429", "limit reached", "insufficient")


class FanoutError(Exception):
    pass


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def connect(db: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    return conn


def _read_jsonl(path: Path) -> list[dict]:
    rows = []
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as err:
            raise FanoutError(f"{path}:{n}: not JSON ({err.msg})") from err
        if not isinstance(row, dict):
            raise FanoutError(f"{path}:{n}: each line must be a JSON object")
        rows.append(row)
    return rows


def _id_field(conn) -> str:
    row = conn.execute("SELECT value FROM meta WHERE key='id_field'").fetchone()
    if row is None:
        raise FanoutError("ledger not initialised; run init first")
    return row["value"]


def cmd_init(args) -> dict:
    conn = connect(args.db)
    if conn.execute("SELECT 1 FROM meta WHERE key='id_field'").fetchone():
        raise FanoutError("ledger already initialised; use a new --db per job")
    rows = _read_jsonl(Path(args.items))
    seen: set[str] = set()
    for n, row in enumerate(rows, 1):
        raw = row.get(args.id_field)
        if raw is None or str(raw).strip() == "":
            raise FanoutError(f"item {n} has no {args.id_field!r}; the orchestrator must assign ids")
        key = str(raw).strip()
        if key in seen:
            raise FanoutError(f"duplicate id {key!r}; ids must be unique")
        seen.add(key)
    ts = now()
    with conn:
        conn.execute("INSERT INTO meta VALUES ('id_field', ?)", (args.id_field,))
        conn.executemany(
            "INSERT INTO items (id, seq, payload, updated_at) VALUES (?, ?, ?, ?)",
            [(str(r[args.id_field]).strip(), n, json.dumps(r, ensure_ascii=False), ts) for n, r in enumerate(rows)],
        )
    return {"items": len(rows), "id_field": args.id_field}


def cmd_assign(args) -> dict:
    if args.agents < 1:
        raise FanoutError("--agents must be at least 1")
    conn = connect(args.db)
    id_field = _id_field(conn)
    open_rows = conn.execute("SELECT id, payload FROM items WHERE status='open' ORDER BY seq").fetchall()
    if not open_rows:
        return {"assigned": 0, "agents": []}
    taken = {r["agent"] for r in conn.execute("SELECT agent FROM agents")}
    names, n = [], 1
    while len(names) < min(args.agents, len(open_rows)):
        name = f"agent-{n:02d}"
        if name not in taken:
            names.append(name)
        n += 1
    # Contiguous chunks keep related rows together (same company, same meeting).
    size = -(-len(open_rows) // len(names))
    scratch_root = Path(args.scratch)
    out, ts = [], now()
    with conn:
        for i, name in enumerate(names):
            chunk = open_rows[i * size:(i + 1) * size]
            if not chunk:
                continue
            folder = scratch_root / name
            folder.mkdir(parents=True, exist_ok=False)
            with (folder / "input.jsonl").open("w", encoding="utf-8") as fh:
                for r in chunk:
                    fh.write(r["payload"] + "\n")
            (folder / "results.jsonl").touch()
            (folder / "README.txt").write_text(
                f"You are {name}. Work only on the items in input.jsonl.\n"
                f"Write one JSON object per finished item to results.jsonl in this folder, appending as you go\n"
                f"(that is your checkpoint). Copy each item's {id_field!r} exactly; never use row numbers.\n"
                f"On failure write {{\"{id_field}\": ..., \"error\": \"<exact message>\"}}.\n"
                f"Keep every temp file inside this folder. Do not read or write other agents' folders.\n",
                encoding="utf-8",
            )
            conn.execute("INSERT INTO agents VALUES (?, ?, ?)", (name, str(folder.resolve()), ts))
            conn.executemany(
                "UPDATE items SET agent=?, status='assigned', attempts=attempts+1, updated_at=? WHERE id=?",
                [(name, ts, r["id"]) for r in chunk],
            )
            out.append({"agent": name, "items": len(chunk), "scratch": str(folder.resolve())})
    return {"assigned": sum(a["items"] for a in out), "agents": out}


def cmd_ingest(args) -> dict:
    if not AGENT_RE.match(args.agent):
        raise FanoutError(f"bad agent name {args.agent!r}")
    conn = connect(args.db)
    id_field = _id_field(conn)
    agent = conn.execute("SELECT scratch FROM agents WHERE agent=?", (args.agent,)).fetchone()
    if agent is None:
        raise FanoutError(f"unknown agent {args.agent!r}")
    path = Path(args.results) if args.results else Path(agent["scratch"]) / "results.jsonl"
    rows = _read_jsonl(path) if path.exists() else []
    mine = {r["id"]: r["status"] for r in conn.execute("SELECT id, status FROM items WHERE agent=?", (args.agent,))}
    accepted, rejected, seen = 0, [], set()
    ts = now()
    with conn:
        for n, row in enumerate(rows, 1):
            raw = row.get(id_field)
            key = None if raw is None else str(raw).strip()
            if not key:
                rejected.append({"line": n, "reason": f"no {id_field}"})
            elif key in seen:
                rejected.append({"line": n, "id": key, "reason": "duplicate in results file"})
            elif RESERVED & set(row):
                bad = ", ".join(sorted(RESERVED & set(row)))
                rejected.append({"line": n, "id": key, "reason": f"reserved field {bad} (the orchestrator stamps these)"})
            elif key not in mine:
                owner = conn.execute("SELECT agent FROM items WHERE id=?", (key,)).fetchone()
                reason = "unknown id (positional index or invented?)" if owner is None else f"assigned to {owner['agent']}, not {args.agent}"
                rejected.append({"line": n, "id": key, "reason": reason})
            elif mine[key] == "done" and not args.allow_overwrite:
                seen.add(key)  # already ingested on an earlier pass; re-ingest is a no-op
            else:
                seen.add(key)
                err = row.get("error")
                status = "failed" if err else "done"
                conn.execute(
                    "UPDATE items SET status=?, result=?, error=?, updated_at=? WHERE id=?",
                    (status, json.dumps(row, ensure_ascii=False), str(err) if err else None, ts, key),
                )
                accepted += 1
    missing = sorted(k for k, s in mine.items() if s == "assigned" and k not in seen)
    return {"agent": args.agent, "accepted": accepted, "rejected": rejected, "missing": len(missing), "missing_ids": missing[:20]}


def _quota_warnings(conn) -> list[dict]:
    warnings = []
    for agent in [r["agent"] for r in conn.execute("SELECT agent FROM agents ORDER BY agent")]:
        errs = [r["error"] for r in conn.execute("SELECT error FROM items WHERE agent=? AND status='failed'", (agent,))]
        finished = conn.execute("SELECT COUNT(*) c FROM items WHERE agent=? AND status IN ('done','failed')", (agent,)).fetchone()["c"]
        if len(errs) < 5 or not finished:
            continue
        top, count = collections.Counter(e.strip().lower() for e in errs).most_common(1)[0]
        hinted = any(h in top for h in QUOTA_HINTS)
        if hinted or (count / finished >= 0.8):
            warnings.append({
                "agent": agent,
                "error": top[:200],
                "count": count,
                "of": finished,
                "why": "looks like credits/rate limit" if hinted else "same error on >=80% of results; check budget before trusting these as no-match",
            })
    return warnings


def cmd_status(args) -> dict:
    conn = connect(args.db)
    _id_field(conn)
    totals = {r["status"]: r["c"] for r in conn.execute("SELECT status, COUNT(*) c FROM items GROUP BY status")}
    per_agent = {}
    for r in conn.execute("SELECT agent, status, COUNT(*) c FROM items WHERE agent IS NOT NULL GROUP BY agent, status"):
        per_agent.setdefault(r["agent"], {})[r["status"]] = r["c"]
    return {"totals": totals, "agents": per_agent, "warnings": _quota_warnings(conn)}


def cmd_requeue(args) -> dict:
    """Put a stalled or failed agent's unfinished items back to open.

    One helper failing costs only its own unfinished items; ingest its
    checkpoint first so finished work is kept, then assign again.
    """
    conn = connect(args.db)
    _id_field(conn)
    statuses = ("assigned", "failed") if args.include_failed else ("assigned",)
    marks = ",".join("?" * len(statuses))
    with conn:
        cur = conn.execute(
            f"UPDATE items SET status='open', agent=NULL, updated_at=? WHERE agent=? AND status IN ({marks})",
            (now(), args.agent, *statuses),
        )
    return {"agent": args.agent, "requeued": cur.rowcount}


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


def _values(result: dict, field: str) -> list[str]:
    value = result
    for part in field.split("."):
        value = value.get(part) if isinstance(value, dict) else None
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [v for v in value if isinstance(v, str)]
    return []


def cmd_overlap(args) -> dict:
    """Flag pairs of results that share identical long text values.

    Two different items (meetings, profiles, posts) should almost never
    quote the same sentences. Seen live: 26 shared quotes exposed one call
    extracted from another meeting's transcript after a temp file was
    overwritten.
    """
    conn = connect(args.db)
    _id_field(conn)
    index: dict[str, set[str]] = collections.defaultdict(set)
    agent_of = {}
    for r in conn.execute("SELECT id, agent, result FROM items WHERE status='done'"):
        agent_of[r["id"]] = r["agent"]
        for v in _values(json.loads(r["result"]), args.field):
            nv = _norm(v)
            if len(nv) >= args.min_len:
                index[nv].add(r["id"])
    pairs: collections.Counter = collections.Counter()
    for ids in index.values():
        ids_sorted = sorted(ids)
        for i, a in enumerate(ids_sorted):
            for b in ids_sorted[i + 1:]:
                pairs[(a, b)] += 1
    flagged = [
        {"a": a, "b": b, "shared": c, "agents": [agent_of[a], agent_of[b]]}
        for (a, b), c in pairs.most_common()
        if c >= args.min_shared
    ]
    return {"field": args.field, "flagged": flagged}


RESERVED = frozenset({"_id", "_agent", "_status"})


def cmd_export(args) -> dict:
    conn = connect(args.db)
    _id_field(conn)
    n = 0
    with open(args.out, "w", encoding="utf-8") as fh:
        for r in conn.execute("SELECT id, agent, status, result, error FROM items ORDER BY seq"):
            rec = {"_id": r["id"], "_agent": r["agent"], "_status": r["status"]}
            if r["result"]:
                # A result can never replace the orchestrator's id, agent or status stamps.
                rec.update((k, v) for k, v in json.loads(r["result"]).items() if k not in RESERVED)
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
            n += 1
    return {"exported": n, "out": os.path.abspath(args.out)}


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("init")
    s.add_argument("--db", required=True)
    s.add_argument("--items", required=True)
    s.add_argument("--id-field", default="row_id")
    s.set_defaults(fn=cmd_init)

    s = sub.add_parser("assign")
    s.add_argument("--db", required=True)
    s.add_argument("--scratch", required=True)
    s.add_argument("--agents", type=int, required=True)
    s.set_defaults(fn=cmd_assign)

    s = sub.add_parser("ingest")
    s.add_argument("--db", required=True)
    s.add_argument("--agent", required=True)
    s.add_argument("--results")
    s.add_argument("--allow-overwrite", action="store_true")
    s.set_defaults(fn=cmd_ingest)

    s = sub.add_parser("status")
    s.add_argument("--db", required=True)
    s.set_defaults(fn=cmd_status)

    s = sub.add_parser("requeue")
    s.add_argument("--db", required=True)
    s.add_argument("--agent", required=True)
    s.add_argument("--include-failed", action="store_true")
    s.set_defaults(fn=cmd_requeue)

    s = sub.add_parser("overlap")
    s.add_argument("--db", required=True)
    s.add_argument("--field", required=True)
    s.add_argument("--min-shared", type=int, default=3)
    s.add_argument("--min-len", type=int, default=20)
    s.set_defaults(fn=cmd_overlap)

    s = sub.add_parser("export")
    s.add_argument("--db", required=True)
    s.add_argument("--out", required=True)
    s.set_defaults(fn=cmd_export)
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        out = args.fn(args)
    except (FanoutError, FileExistsError) as err:
        print(json.dumps({"error": str(err)}))
        return 1
    print(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
