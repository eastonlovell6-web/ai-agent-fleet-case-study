# Fleet doctor: runbook

A report-only monitor for a fleet of scheduled Claude Code agents ("routines"). It runs on
an always-on Mac as a launchd job, three times a day (07:30, 12:30, 17:30 in `FLEET_TZ`).
`run.sh` picks the slot from the local hour: before 10 is morning, before 15 is midday,
anything later is evening. Each run:

1. pulls `main` into `~/fleet-doctor/repo`, at most every 10 minutes;
2. starts `claude -p` with the prompt in `../SKILL.md`. The session copies new run logs from
   `RemoteTrigger` into `~/fleet-doctor/runs/<trigger_id>/<session_id>.json`, then runs
   `fleet_doctor.py check`;
3. `fleet_doctor.py` judges, renders and posts to Slack. It reads `SLACK_BOT_TOKEN` and
   `SLACK_CHANNEL` from `~/fleet-doctor/env`. The Claude session never sees the token.

It has to run under launchd in the GUI domain. Over SSH, `claude` can't reach the keychain
login, so `RemoteTrigger` fails.

## What it posts

- `🔴 Needs you: <agent>`: once per problem, with the evidence, a link to the run and what to
  do. One reminder if it is still open 48 h later, then silence until it clears.
- `✅ Fleet check: N agents, K need you`: a morning heartbeat, with what cleared since.
- `💡 Improvement`: at most 3 on Friday middays, each backed by evidence from the week's runs.

## Rules it checks

| Rule | Fires when |
|---|---|
| `missed-run` | a cron fire passed its grace window with no run (held open 24 h) |
| `run-error` | the newest run did not finish successfully |
| `usage-limit` | the run was killed by the Claude usage limit (not the routine's fault) |
| `no-outcome` | the run ended without the required `did:` / `noop:` line |
| `missing` | the run reported a tool or data it needed and did not have |
| `blocked` | a permission denial, or the run reported `blocked:` |
| `noop-streak` | the last N runs all did nothing (for agents where that is not normal) |
| `noop-problem` | a "nothing to do" run whose reason names an error, cap or quota |
| `zero-output` | a pipeline run that succeeded but produced 0 output, with the funnel stage that hit 0 |
| `unfinished` | the doctor's own previous check never finished, with the cause from its log |

## Safety

The run logs it reads contain text from outside (scraped pages, inbound email,
transcripts). The design assumes some of that text will try to give it instructions.

- `--tools RemoteTrigger,Write,Bash,Read,Glob,ToolSearch` and `--strict-mcp-config`. There is
  no `--allowedTools`: every approval is the guard's explicit PreToolUse `allow` decision, so
  if the guard can't run, Write, Bash and Read are left unapproved and headless `-p` denies them.
- `RemoteTrigger` needs no permission at all, `update` included, so the hook is the only thing
  that blocks a write to a routine. A permission `ask` rule would force approval, but it also
  overrides the hook's `allow`, so it can't be used. Three things keep the hook from failing open:
  - the guard exits 2 on any error, including deep-nesting `RecursionError`;
  - the hook command ends in `|| exit 2`, so a missing interpreter or a crash still blocks;
  - `run.sh` runs a preflight before every session: the exact hook command must block a
    synthetic `update` and a 5000-deep nested event, and allow `list_runs`. Otherwise the run
    is aborted and logged (`guard preflight FAILED`).
- `scripts/guard.py` is a PreToolUse hook for every tool. `run.sh` renders it into
  `~/fleet-doctor/settings.json` each run. It fails closed and allows only:
  - `RemoteTrigger` with `list`, `get`, `list_runs` or `get_run_log`;
  - `Write` to `runs/**`, `routines.json` or `improvements.json`;
  - `Bash` for exactly `fleet_doctor.py begin`, `check --slot …` or
    `send-improvements --slot midday --file …`;
  - `Read` and `Glob` inside `~/fleet-doctor`, plus `Read` of the session's own
    `tool-results/` folder, where Claude Code saves a large result for the model to read back.

  Every decision is appended to `~/fleet-doctor/guard.log`.
- Everything quoted from a run log into Slack goes through `render.escape()`: no `@channel`,
  no links, no code spans, length-capped.
- A session is killed after 60 minutes. That check never finishes, and the next check reports
  `🔴 Needs you: Fleet doctor` with the cause.

## Files in `~/fleet-doctor`

| File | What |
|---|---|
| `repo/` | checkout of main |
| `env` | `SLACK_BOT_TOKEN`, `SLACK_CHANNEL` (mode 600; read only by Python) |
| `fleet-doctor.log` | run.sh start/end lines, the session's final reply, command lines |
| `guard.log` | every hook decision (`allow` / `BLOCK`) |
| `logs/launchd.{log,err}` | launchd stdout/stderr (normally empty) |
| `runs/` | summary files, `_times.json` per routine; pruned after 14 days |
| `routines.json`, `improvements.json` | written by the session |
| `check.json`, `state.json`, `improvements-sent.json` | written by fleet_doctor.py |
| `trial-until` | UTC time; until then every message starts `[trial] ` |

## Configure

- `fleet-doctor/agents.json`: one entry per agent. Routines need their `trigger_id`. Optional
  fields: `grace_minutes`, `noop_normal`, `noop_streak`, `outcome_since`, `quotes_reports`,
  `output_check` (see `scripts/fleet_lib/funnel.py`).
- Environment: `FLEET_TZ` (default `America/Denver`), `FLEET_MODEL`, `FLEET_HOME`,
  `FLEET_DATA_REPO` (the checkout whose data branches `output_check` reads).

## First start (in a GUI login session, not SSH)

```bash
FLEET_REPO_URL=<git url of this repo> bash fleet-doctor/deploy/setup.sh
# fill in ~/fleet-doctor/env, then dry-run against a throwaway home:
d=$(mktemp -d)
FLEET_DRY_RUN=1 FLEET_HOME=$d FLEET_REPO=$HOME/fleet-doctor/repo \
  bash ~/fleet-doctor/repo/fleet-doctor/deploy/run.sh
tail -60 $d/fleet-doctor.log; grep -c BLOCK $d/guard.log
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.example.fleet-doctor.plist
```

Always dry-run against a throwaway `FLEET_HOME`. A dry run records the alerts as sent, so a
dry run against `~/fleet-doctor` would hide those alerts from the real job.

Run once now: `launchctl kickstart gui/$(id -u)/com.example.fleet-doctor`.
Stop: `launchctl bootout gui/$(id -u)/com.example.fleet-doctor`.

## Tests

Standard library only, Python 3.9+:

```bash
cd fleet-doctor/scripts && python3 -m unittest discover -s tests -t .
```
