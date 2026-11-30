#!/usr/bin/env bash
# One-time setup of the fleet doctor on an always-on Mac. Safe to rerun. It never loads the
# launchd job. Runbook: README.md here.
set -euo pipefail
FLEET_HOME="${FLEET_HOME:-$HOME/fleet-doctor}"
REPO_URL="${FLEET_REPO_URL:?set FLEET_REPO_URL to the git URL of the repo holding fleet-doctor/}"
LABEL=com.example.fleet-doctor
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"

command -v claude >/dev/null || { echo "claude (Claude Code CLI) not found" >&2; exit 1; }
[ -x /usr/bin/python3 ] || { echo "/usr/bin/python3 missing (xcode-select --install)" >&2; exit 1; }

mkdir -p "$FLEET_HOME/logs" "$FLEET_HOME/runs"
[ -d "$FLEET_HOME/repo/.git" ] || git clone -q "$REPO_URL" "$FLEET_HOME/repo"
git -C "$FLEET_HOME/repo" pull -q --ff-only origin main

# Slack config lives outside the repo; only fleet_doctor.py reads it.
if [ ! -f "$FLEET_HOME/env" ]; then
  printf 'SLACK_BOT_TOKEN=\nSLACK_CHANNEL=\n' > "$FLEET_HOME/env"
  chmod 600 "$FLEET_HOME/env"
  echo "Fill in $FLEET_HOME/env (SLACK_BOT_TOKEN, SLACK_CHANNEL)."
fi

# Trial: every message carries "[trial] " until this UTC time. Written once; delete it to rerun.
if [ ! -f "$FLEET_HOME/trial-until" ]; then
  date -u -v+3d +%Y-%m-%dT%H:%M:%SZ > "$FLEET_HOME/trial-until"
fi

mkdir -p "$HOME/Library/LaunchAgents"
sed -e "s#__RUN_SH__#$FLEET_HOME/repo/fleet-doctor/deploy/run.sh#" \
    -e "s#__LOGS__#$FLEET_HOME/logs#" -e "s#__HOME__#$HOME#" \
    "$FLEET_HOME/repo/fleet-doctor/deploy/$LABEL.plist" > "$PLIST"
plutil -lint "$PLIST" >/dev/null

echo "Trial until: $(cat "$FLEET_HOME/trial-until")"
echo "Next (README.md, 'First start'), in a GUI login session (not SSH):"
echo "  d=\$(mktemp -d); FLEET_DRY_RUN=1 FLEET_HOME=\$d FLEET_REPO=$FLEET_HOME/repo bash $FLEET_HOME/repo/fleet-doctor/deploy/run.sh; tail -60 \$d/fleet-doctor.log"
echo "(a throwaway FLEET_HOME: a dry run marks alerts as sent, so never dry-run against $FLEET_HOME)"
echo "then load the job:"
echo "  launchctl bootstrap gui/\$(id -u) $PLIST"
