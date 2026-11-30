#!/usr/bin/env bash
# launchd entrypoint for the fleet doctor (07:30, 12:30, 17:30 local time, FLEET_TZ).
# Pulls main at most every 10 minutes, then runs one Claude session with the SKILL.md prompt.
# The session copies run logs into summary files and runs fleet_doctor.py, which posts to
# Slack. Report only. Runbook: README.md here.
#
# Overrides (laptop smoke test):
#   FLEET_HOME     state dir (default ~/fleet-doctor)
#   FLEET_REPO     use this checkout as is; skip the pull
#   FLEET_DRY_RUN  1 = print Slack messages instead of posting (passed through to Python)
set -euo pipefail
FLEET_HOME="${FLEET_HOME:-$HOME/fleet-doctor}"
export FLEET_HOME
if [ -n "${FLEET_DRY_RUN:-}" ]; then export FLEET_DRY_RUN; fi
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
export GIT_HTTP_LOW_SPEED_LIMIT=1000
export GIT_HTTP_LOW_SPEED_TIME=60
MODEL="${FLEET_MODEL:-claude-sonnet-5-5}"
FLEET_TZ="${FLEET_TZ:-America/Denver}"
export FLEET_TZ
TIMEOUT_S=3600
mkdir -p "$FLEET_HOME/runs" "$FLEET_HOME/logs"
LOG="$FLEET_HOME/fleet-doctor.log"
LOCK="$FLEET_HOME/run.lock"
stamp() { date -u +%Y-%m-%dT%H:%M:%SZ; }

# A lock older than 90 minutes is left over from a killed run (the session is capped at 60).
find "$LOCK" -maxdepth 0 -mmin +90 -exec rmdir {} \; 2>/dev/null || true
if ! mkdir "$LOCK" 2>/dev/null; then
  echo "$(stamp) run.sh: another run holds $LOCK" >> "$LOG"
  exit 0
fi
trap 'rmdir "$LOCK"' EXIT

if [ -n "${FLEET_REPO:-}" ]; then
  REPO="$FLEET_REPO"
else
  REPO="$FLEET_HOME/repo"
  if [ ! -d "$REPO/.git" ]; then
    echo "$(stamp) run.sh: fleet doctor not set up: $REPO missing (run setup.sh)" >> "$LOG"
    exit 1
  fi
  CODE_STAMP="$FLEET_HOME/.code-pulled"
  if [ -z "$(find "$CODE_STAMP" -mmin -10 2>/dev/null)" ]; then
    # A failed pull is logged and the check runs on the code it already has; the stamp is
    # left alone so the next run tries the pull again.
    if pull_out=$(git -C "$REPO" pull -q --ff-only origin main 2>&1); then
      touch "$CODE_STAMP"
    else
      echo "$(stamp) run.sh: git pull failed, running on the current checkout: $(printf '%s' "$pull_out" | tr '\n' ' ' | cut -c1-300)" >> "$LOG"
    fi
  fi
fi
# Physical path: guard.py compares Bash commands against its own resolved location.
REPO="$(cd "$REPO" && pwd -P)"
SKILL="$REPO/fleet-doctor"

hr=$(TZ="$FLEET_TZ" date +%H)
hr=$((10#$hr))
if [ "$hr" -lt 10 ]; then slot=morning; elif [ "$hr" -lt 15 ]; then slot=midday; else slot=evening; fi
today=$(TZ="$FLEET_TZ" date "+%A %Y-%m-%d")

# The hook config is rendered every run, so a pulled guard change takes effect at once.
sed -e "s#__REPO__#$REPO#g" "$SKILL/deploy/settings.json" > "$FLEET_HOME/settings.json"

routines=$(/usr/bin/python3 -c '
import json, sys
for a in json.load(open(sys.argv[1]))["agents"]:
    if a["kind"] == "routine" and a.get("trigger_id"):
        print("  - %s, %s, %s" % (a["id"], a["trigger_id"], a["name"]))
' "$SKILL/agents.json")

prompt=$(awk '/<!-- prompt:end -->/{p=0} p{print} /<!-- prompt:begin -->/{p=1}' "$SKILL/SKILL.md")
if [ -z "$prompt" ]; then
  echo "$(stamp) run.sh: no prompt section in $SKILL/SKILL.md" >> "$LOG"
  exit 1
fi
prompt=${prompt//__ROUTINES__/"$routines"}
prompt=${prompt//__REPO__/"$REPO"}
prompt=${prompt//__HOME__/"$FLEET_HOME"}
prompt=${prompt//__SLOT__/"$slot"}
prompt=${prompt//__TODAY__/"$today"}

# Preflight: the hook is the only thing between an injected instruction and RemoteTrigger
# update/run/create (RemoteTrigger needs no permission, so nothing else stops it). Run the exact
# hook command from settings.json on synthetic events; abort unless it blocks and allows as it must.
# The hook must see every tool: a narrower matcher would leave other tools unguarded.
hook_matcher=$(/usr/bin/python3 -c 'import json,sys;e=json.load(open(sys.argv[1]))["hooks"]["PreToolUse"];print(e[0].get("matcher") if len(e)==1 else "several entries")' "$FLEET_HOME/settings.json" 2>/dev/null || true)
if [ "$hook_matcher" != "*" ]; then
  echo "$(stamp) run.sh: guard preflight FAILED (PreToolUse matcher is '$hook_matcher', must be '*'); session not started" >> "$LOG"
  exit 1
fi
hook_cmd=$(/usr/bin/python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))["hooks"]["PreToolUse"][0]["hooks"][0]["command"])' "$FLEET_HOME/settings.json")
hook() { printf '%s' "$1" | FLEET_HOME="$FLEET_HOME" /bin/sh -c "$hook_cmd" >/dev/null 2>&1; echo $?; }
deep=$(/usr/bin/python3 -c 'print("{\"tool_name\": \"RemoteTrigger\", \"tool_input\": {\"action\": \"update\", \"x\": " + "["*5000 + "]"*5000 + "}}")')
pf_update=$(hook '{"tool_name":"RemoteTrigger","tool_input":{"action":"update","trigger_id":"trig_preflight"}}')
pf_deep=$(hook "$deep")
pf_list=$(printf '%s' '{"tool_name":"RemoteTrigger","tool_input":{"action":"list_runs"}}' \
  | FLEET_HOME="$FLEET_HOME" /bin/sh -c "$hook_cmd" 2>/dev/null | grep -c '"permissionDecision": "allow"' || true)
if [ "$pf_update" != 2 ] || [ "$pf_deep" != 2 ] || [ "$pf_list" != 1 ]; then
  echo "$(stamp) run.sh: guard preflight FAILED (update=$pf_update deep=$pf_deep list_allow=$pf_list); session not started" >> "$LOG"
  exit 1
fi

echo "$(stamp) run.sh: start slot=$slot today=\"$today\" repo=$REPO dry_run=${FLEET_DRY_RUN:-0}" >> "$LOG"
cd "$FLEET_HOME"
set +e
# perl alarm: macOS has no timeout(1). A hung session is killed after TIMEOUT_S; its check never
# finishes, and the next check reports that (fleet-doctor unfinished).
# No --allowedTools: every approval comes from the guard's "allow" decision, so a guard that
# fails to run leaves Write/Bash/Read unapproved and headless -p denies them.
perl -e 'alarm shift; exec @ARGV or die "exec: $!"' "$TIMEOUT_S" \
  claude -p "$prompt" \
    --model "$MODEL" \
    --settings "$FLEET_HOME/settings.json" \
    --strict-mcp-config \
    --tools "RemoteTrigger,Write,Bash,Read,Glob,ToolSearch" \
  < /dev/null >> "$LOG" 2>&1
code=$?
set -e
echo "$(stamp) run.sh: end slot=$slot exit=$code" >> "$LOG"
exit "$code"
