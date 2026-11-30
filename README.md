# Running a fleet of AI agents in production: a case study

I built and operate a fleet of scheduled AI agents that do real work for a small B2B startup's
sales and marketing team: finding prospects, keeping outreach flowing, turning customer calls
into testimonials and product feedback, and writing release notes. This repo is a cleaned-up,
generic slice of that work: the monitoring and safety tooling I wrote to keep the fleet
honest, plus write-ups of the systems themselves.

**Author:** Easton Lovell

## The problem

Agents that run on a schedule fail quietly. In one month, every one of our five worst outages
was a run that **finished successfully and did nothing useful**: a sending cap hit, a lead
source run dry, a sync blocked by a permission check. Success/failure status saw none of it.
At the same time, these agents read untrusted text all day (scraped web pages, inbound email,
call transcripts), so anything that watches them has to assume that text will try to give it
orders.

## The fleet

```mermaid
flowchart TB
  subgraph Cloud["Scheduled cloud routines (Claude Code)"]
    S["Regional lead scrapers ×6"]
    W["Weekly registry-signal pipeline"]
    O["Outreach sync"]
    SD["Scraper doctor"]
    FW["Customer feedback watcher"]
    CL["Changelog writer"]
  end
  subgraph Host["Always-on Mac (launchd)"]
    FD["Fleet doctor<br/>3x daily"]
    NR["Weekly notes reviewer"]
  end
  DB[("Data branch<br/>leads + run reports")]
  SL["Slack"]
  GH["GitHub PRs"]

  S --> DB
  W --> DB
  DB --> O
  DB --> SD
  SD --> GH
  FW --> SL
  CL --> SL
  FD -- "read-only: run logs" --> Cloud
  FD -- "read-only" --> DB
  FD -- "alerts, heartbeat, improvements" --> SL
  NR --> GH
```

Around a dozen cloud routines plus a few local jobs, all monitored by one doctor.

## What's in this repo

| Path | What it is |
|---|---|
| [`fleet-doctor/`](fleet-doctor/) | **Working code.** A report-only monitor for the whole fleet, with ~1,800 lines of stdlib Python and 158 unit tests. [Runbook](fleet-doctor/deploy/README.md). |
| [`agent-fanout/`](agent-fanout/) | **Working code.** A small tool for splitting one job across parallel subagents safely: assigned ids, private scratch folders, id-checked merge, overlap detection. |
| [`docs/agent-safety.md`](docs/agent-safety.md) | The 11 rules every agent follows, each tied to a real failure. |
| [`docs/agent-and-skill-conventions.md`](docs/agent-and-skill-conventions.md) | How agents and skills are declared as folders that a dashboard discovers and a worker runs. |
| [`docs/case-studies/scraper-doctor.md`](docs/case-studies/scraper-doctor.md) | A self-healing reviewer that turns scraper run reports into a verified failure ledger and fix PRs. |
| [`docs/case-studies/lead-pipeline.md`](docs/case-studies/lead-pipeline.md) | The signal-driven lead pipeline the agents run. |

## The fleet doctor in one paragraph

Three times a day a launchd job starts a headless Claude session whose **only** job is to copy
run logs into files. Python then does all the judging: did each routine run when its cron said
it should, did it finish, did it say what it did (`did:` / `noop:`), was anything missing or
blocked, did a pipeline that "succeeded" actually produce output, and if not, which funnel
stage hit zero. Problems post once to Slack with what to do, get one reminder after 48 hours,
then stay quiet until they clear. A morning heartbeat says everything is fine, so silence
never has to mean that.

**Security model.** The model reads hostile text, so it gets no decisions and no secrets. A
fail-closed PreToolUse hook is the *only* source of tool approvals: it allows four read-only
API actions, writes to one folder, and three exact commands, and blocks everything else. A
preflight runs the exact hook command against synthetic attacks before every session and
refuses to start if the hook would let one through. The Slack token is read only by Python.

## Things I'd point a reviewer at

- [`guard.py`](fleet-doctor/scripts/guard.py): fail-closed hook design, including why a
  permission `ask` rule couldn't be used and how a crashed or missing hook still blocks.
- [`runs.py`](fleet-doctor/scripts/fleet_lib/runs.py): parsing outcome lines out of messy,
  truncated, flattened run logs; each odd case has a test built from a recorded run.
- [`funnel.py`](fleet-doctor/scripts/fleet_lib/funnel.py): "it ran" vs "it worked", with
  an alert that explains *why* the output was zero.
- [`alerts.py`](fleet-doctor/scripts/fleet_lib/alerts.py): alert/reminder/clear state
  machine, and the doctor reporting its *own* unfinished checks with the cause.

## Run the tests

```bash
cd fleet-doctor/scripts && python3 -m unittest discover -s tests -t .
cd ../../agent-fanout/scripts && python3 -m unittest discover -s tests -t .
```

Python 3.9+, standard library only.

## A note on what's here

This is a generic reconstruction published with my employer's permission. Names, IDs,
endpoints, vendors and business data are replaced or removed, and the production prompts,
lead sources and outreach systems are not included.
