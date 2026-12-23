"""A phone alert when an urgent task for the human arrives.

Off unless ~/.config/ftask/alerts.json (or FTASK_ALERTS) exists, and only ever for the real database:

    {"ntfy_topic": "<random topic the human subscribed to in the ntfy app>",
     "server": "https://ntfy.sh",            # optional
     "max_priority": 10,                     # optional: priority 10 or lower is "urgent" (agents' rule: 10 urgent)
     "quiet": "22:00-07:00",                 # optional, in the board's zone (settings timezone): an alert in these hours is delivered at the end
     "board_url": "https://board.example.ts.net/",   # optional: tapping the alert opens the task here
     "min_gap_s": 120}                       # optional: at most one alert in this many seconds

What is sent: a fixed sentence ("An urgent task needs you on the board."). Never the title, project, steps or any name:
the default server is a public relay. Sent once, when the task is created open, with a 4-second timeout; any failure is
written to the hooks log and never stops the task being added. Agents' own tasks and notices never alert.
"""
from __future__ import annotations

import json
import os
import time
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path
from . import paths

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None

TEXT = "An urgent task needs you on the board."
DEFAULTS = {"server": "https://ntfy.sh", "max_priority": 10, "quiet": "22:00-07:00", "board_url": "", "min_gap_s": 120}


def config_path() -> Path:
    env = (os.environ.get("FTASK_ALERTS") or "").strip()
    if env:
        return Path(env).expanduser()
    return paths.config_dir() / "alerts.json"


def load(db_path=None):
    """The config dict, or None (alerts off). Off for any database but the real one unless FTASK_ALERTS is set."""
    from . import lines as ln
    if not (os.environ.get("FTASK_ALERTS") or "").strip() and not ln._real_db(db_path):
        return None
    try:
        cfg = json.loads(config_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(cfg, dict) or not isinstance(cfg.get("ntfy_topic"), str) or len(cfg["ntfy_topic"]) < 12:
        return None
    return {**DEFAULTS, **cfg}


def wants_alert(task: dict, cfg: dict) -> bool:
    from . import store as st
    return (task.get("status") == "open" and task.get("kind") != "notice"
            and int(task.get("priority", 100)) <= int(cfg["max_priority"]) and not st.is_agent_task(task))


def deliver_at(now: datetime, quiet: str):
    """None to send now, or the UTC unix time of the end of the quiet hours (the board's zone) when `now` falls inside them."""
    if not quiet or ZoneInfo is None:
        return None
    try:
        a, b = [tuple(int(x) for x in part.split(":")) for part in quiet.split("-")]
    except ValueError:
        return None
    from . import settings
    local = now.astimezone(settings.tz())
    start = local.replace(hour=a[0], minute=a[1], second=0, microsecond=0)
    end = local.replace(hour=b[0], minute=b[1], second=0, microsecond=0)
    if start <= end:
        inside = start <= local < end
    else:   # over midnight, e.g. 22:00-07:00
        inside = local >= start or local < end
        if local >= start:
            end += timedelta(days=1)
    return int(end.timestamp()) if inside else None


def _state_path(db_path) -> Path:
    return Path(db_path).parent / "alerts-state.json"


def send(task: dict, db_path, cfg=None, now=None, opener=None) -> str:
    """Send the alert for this task if it wants one. Returns what happened ("off", "skip", "gap", "sent", "error: ...")."""
    cfg = cfg if cfg is not None else load(db_path)
    if not cfg:
        return "off"
    if not wants_alert(task, cfg):
        return "skip"
    now = now or datetime.now().astimezone()
    state = _state_path(db_path)
    try:
        last = json.loads(state.read_text()).get("last", 0)
    except (OSError, ValueError):
        last = 0
    if now.timestamp() - last < int(cfg["min_gap_s"]):
        return "gap"
    headers = {"Title": "ftask", "Priority": "high", "Tags": "bell"}
    if cfg.get("board_url"):
        headers["Click"] = cfg["board_url"].rstrip("/") + "/#task=" + task["id"]
    at = deliver_at(now, cfg.get("quiet", ""))
    if at:
        headers["At"] = str(at)
    req = urllib.request.Request(cfg["server"].rstrip("/") + "/" + cfg["ntfy_topic"], data=TEXT.encode("utf-8"),
                                 headers=headers, method="POST")
    try:
        with (opener or urllib.request.urlopen)(req, timeout=4) as r:
            r.read()
    except Exception as e:  # noqa: BLE001 - an alert must never stop a task being added
        return f"error: {type(e).__name__}"
    try:
        state.write_text(json.dumps({"last": now.timestamp()}))
    except OSError:
        pass
    return "sent" + (" (after quiet hours)" if at else "")
