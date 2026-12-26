"""The few names ftask uses for the agents' own tasks, and the default line. Nothing about one person, company, product
or channel is built in: each value comes from `settings.json` in the config folder (see paths.config_dir) or an
FTASK_* environment variable, and otherwise from the neutral defaults below.

    {"agent_project": "Agents",              tasks in this project are the agents' own work queue
     "agent_key_part": "agents",             ... and so are tasks whose key has /agents/ in it
     "agent_title_prefix": "",               ... and, if set (e.g. "Agent:"), tasks whose title starts with it
     "agent_marker": "agent does this",      the words `ftask agent defer` writes into waiting_on
     "default_line": "",                     the line an Ask falls back to when no product is picked ('' = the first)
     "ask_key_prefix": "ask/",               the key prefix of tasks made on the Ask page
     "unattended_actors": "",                 actor prefixes of runs nobody sits at: never a task's owner for replies
     "timezone": ""}                         IANA zone for call windows, quiet hours and the budget week
                                             ('' = this machine's zone, from TZ, the system's own files, or Windows)

The board hides the agents' own open tasks from To do and Waiting; `ftask agent ...` works only on them.
"""
from __future__ import annotations

import json
import os
import re

from . import osdep, paths

DEFAULTS = {
    "agent_project": "Agents",
    "agent_key_part": "agents",
    "agent_title_prefix": "",
    "agent_marker": "agent does this",
    "default_line": "",
    "ask_key_prefix": "ask/",
    "unattended_actors": "",
    "timezone": "",
}
ENV = {k: "FTASK_" + k.upper() for k in DEFAULTS}

_cache: dict = {"key": None, "value": None}


def _file():
    return paths.config_dir() / "settings.json"


def get() -> dict:
    """The settings now in force (file read again when it changes; env wins over the file)."""
    f = _file()
    try:
        mtime = f.stat().st_mtime
    except OSError:
        mtime = None
    key = (str(f), mtime, tuple(os.environ.get(v) for v in ENV.values()))
    if _cache["key"] == key:
        return _cache["value"]
    out = dict(DEFAULTS)
    if mtime is not None:
        try:
            data = json.loads(osdep.read_text(f))
        except (OSError, ValueError):
            data = {}
        if isinstance(data, dict):
            out.update({k: str(v).strip() for k, v in data.items() if k in DEFAULTS and isinstance(v, str)})
    out.update({k: os.environ[v].strip() for k, v in ENV.items() if os.environ.get(v) is not None})
    out["agent_key_part"] = out["agent_key_part"].strip("/")
    out["ask_key_prefix"] = (out["ask_key_prefix"].strip("/") or "ask") + "/"
    _cache.update(key=key, value=out)
    return out


def is_agent_task(t: dict, s: dict = None) -> bool:
    """A task that is the agents' own bookkeeping, not the human's work: the agent marker in waiting_on, the agent
    project, a key with /<agent_key_part>/ in it, or (when set) a title that starts with the agent title prefix.
    `s`: the settings, read once by a caller with many tasks."""
    s = s or get()
    marker, project, part, prefix = (s["agent_marker"].lower(), s["agent_project"].lower(), s["agent_key_part"],
                                     s["agent_title_prefix"].lower())
    return bool((marker and f"({marker})" in (t.get("waiting_on") or "").lower())
                or (project and (t.get("project") or "").strip().lower() == project)
                or (part and f"/{part}/" in "/" + (t.get("key") or ""))
                or (prefix and (t.get("title") or "").lower().startswith(prefix)))


def deferred_waiting_on(date: str) -> str:
    return f"date {date} ({get()['agent_marker'] or DEFAULTS['agent_marker']})"


def public() -> dict:
    """What the page is told of the settings (put in it, see AGENT in ui.html). Whose a task is comes with each task (store.sides)."""
    s = get()
    out = {k: s[k] for k in ("agent_project", "agent_key_part", "agent_title_prefix", "agent_marker", "ask_key_prefix")}
    out["timezone"] = tz_name()
    return out


def ask_prefix() -> str:
    """The key prefix of an ask from the Ask page (always ends in '/')."""
    return get()["ask_key_prefix"]


def key_without_agent_part(key: str) -> str:
    """The key's owner prefix before /<agent_key_part>/, or '' (used to file a notice the human must see)."""
    part = get()["agent_key_part"]
    m = re.match(rf"^(.*?)/{re.escape(part)}/", key or "") if part else None
    return m.group(1) if m else ""


def _system_zone() -> str:
    """This machine's IANA zone name, or 'UTC' when it cannot be told."""
    tz = (os.environ.get("TZ") or "").strip().lstrip(":")
    if tz and "/" in tz and not tz.startswith("/"):
        return tz
    if osdep.WINDOWS:
        return osdep.windows_time_zone() or "UTC"
    try:
        name = open("/etc/timezone", encoding="utf-8").read().strip()
        if name:
            return name
    except OSError:
        pass
    try:
        target = os.path.realpath("/etc/localtime")
        m = re.search(r"/zoneinfo/(?:posix/|right/)?(.+)$", target)
        if m:
            return m.group(1)
    except OSError:
        pass
    return "UTC"


def tz_name() -> str:
    """The zone call windows, quiet hours and the weekly budget are read in: the `timezone` setting, else the
    machine's own zone. An unknown name falls back to UTC (never an error on every page load)."""
    name = get()["timezone"] or _system_zone()
    try:
        from zoneinfo import ZoneInfo
        ZoneInfo(name)
        return name
    except Exception:
        return "UTC"


def tz():
    """tz_name() as a tzinfo (UTC when this machine has no tz database)."""
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(tz_name())
    except Exception:
        from datetime import timezone
        return timezone.utc
