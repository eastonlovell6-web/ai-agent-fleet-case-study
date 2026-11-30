"""Post to a Slack channel or DM. The token is read here only and never printed.

Config (in the env file the doctor is pointed at, never in the repo):
    SLACK_BOT_TOKEN=xoxb-...
    SLACK_CHANNEL=C0123456789     # channel id, or a user id for a DM
"""
from __future__ import annotations

import json
import os
import re
import urllib.request
from pathlib import Path
from typing import Dict, Optional

URL = "https://slack.com/api/chat.postMessage"
TIMEOUT = 15


def _env(env_path: Path) -> Dict[str, str]:
    out = {}  # type: Dict[str, str]
    try:
        for line in Path(env_path).read_text().splitlines():
            m = re.match(r"\s*(?:export\s+)?(SLACK_BOT_TOKEN|SLACK_CHANNEL)=(.*)$", line)
            if m:
                out[m.group(1)] = m.group(2).strip().strip("'\"")
    except OSError:
        pass
    return out


last_error = None  # type: Optional[str]  # short, token-free reason for the most recent failure


def _once(token: str, channel: str, text: str) -> bool:
    global last_error
    body = json.dumps({"channel": channel, "text": text, "unfurl_links": False}).encode()
    req = urllib.request.Request(URL, data=body, headers={
        "Authorization": "Bearer " + token,
        "Content-Type": "application/json; charset=utf-8",
    })
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            data = json.loads(resp.read().decode())
    except Exception as e:
        last_error = type(e).__name__
        return False
    if data.get("ok"):
        return True
    last_error = re.sub(r"[^a-z0-9_]", "", str(data.get("error", "")).lower())[:40] or "not_ok"
    return False


def post(text: str, env_path: Path) -> bool:
    global last_error
    last_error = None
    if os.environ.get("FLEET_DRY_RUN") == "1":
        print(text)
        return True
    env = _env(env_path)
    token, channel = env.get("SLACK_BOT_TOKEN"), env.get("SLACK_CHANNEL")
    if not token or not channel:
        last_error = "token or channel missing"
        return False
    return _once(token, channel, text) or _once(token, channel, text)
