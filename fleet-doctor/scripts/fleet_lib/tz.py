"""The fleet's local time zone: slots, Friday improvements and heartbeat day names use it.
Set FLEET_TZ (an IANA name) to change it."""
import os
from zoneinfo import ZoneInfo

LOCAL_TZ = ZoneInfo(os.environ.get("FLEET_TZ") or "America/Denver")
