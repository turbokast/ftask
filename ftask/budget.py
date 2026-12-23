"""Optional weekly hours budget: how the human wants to split their time, and the one rank formula behind the optional
"budget" order of the To do list.

Format of the budget file (JSON, written and kept by the human or their agents; the board never writes it):

    {"weekly_hours": 30,
     "buckets": {"clients":  {"share": 0.6,  "roles": ["client"],               "label": "Client work",  "points": 40},
                 "products": {"share": 0.25, "roles": ["product", "trial"],     "label": "Products",     "points": 25},
                 "own":      {"share": 0.15, "roles": ["own", "learning"],      "label": "Own projects", "points": 10}}}

Bucket ids, roles and labels are yours: nothing is built in. `points` (optional, 0 to 100) is what a task in the bucket
adds to its rank in the "budget" order; when left out it is the share times 50, rounded (0.6 -> 30).

A role (the lines file's `role` of a task's line) that is in no bucket, and a task with no line or an unknown line (or no
lines file at all), fall in the implicit bucket "other", which has no budget. Shares need not add up to 1.

Where it is found, first match wins:
  1. the environment variable FTASK_BUDGET (a path);
  2. the file ~/.config/ftask/budget-file (or $XDG_CONFIG_HOME/ftask/budget-file), whose first non-empty
     line is an absolute path. Like the lines-file pointer this is only read for the real database, so a test or a scratch
     database set with FTASK_DB never picks up the live budget by accident.

A missing, unreadable or invalid file simply means "no budget": nothing warns, nothing is added to any output and nothing
else changes anywhere. Python 3 standard library only.
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path

from . import lines as ln
from . import paths

OTHER = "other"
MAX_BUCKETS = 20
MAX_HOURS = 168  # hours in a week

_CACHE: dict = {}  # path -> (mtime_ns, size, parsed or None)


def budget_path(db_path=None):
    """The path of the budget file to use, or None. See the module docstring for where it comes from."""
    env = (os.environ.get("FTASK_BUDGET") or "").strip()
    if env:
        return Path(env).expanduser()
    if not ln._real_db(db_path):
        return None
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    try:
        text = (paths.config_dir() / "budget-file").read_text(encoding="utf-8")
    except OSError:
        return None
    for line in text.splitlines():
        line = line.strip()
        if line:
            p = Path(line).expanduser()
            return p if p.is_absolute() else None
    return None


def _num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and v == v and v not in (float("inf"), float("-inf"))


def parse(data):
    """Validate the parsed JSON of a budget file. Returns {"weekly_hours", "buckets": {id: {"share", "roles", "label",
    "points"}}}
    or None when anything is wrong (wrong type, out of range, a role in two buckets, a bucket called "other")."""
    if not isinstance(data, dict) or not _num(data.get("weekly_hours")) or not 0 < data["weekly_hours"] <= MAX_HOURS:
        return None
    raw = data.get("buckets")
    if not isinstance(raw, dict) or not 1 <= len(raw) <= MAX_BUCKETS:
        return None
    buckets, seen = {}, set()
    for bid, b in raw.items():
        if not isinstance(bid, str) or not bid.strip() or bid == OTHER or not isinstance(b, dict):
            return None
        if not _num(b.get("share")) or not 0 <= b["share"] <= 1:
            return None
        roles = b.get("roles")
        if not isinstance(roles, list) or not roles or not all(isinstance(r, str) and r.strip() for r in roles):
            return None
        if len(set(roles)) != len(roles) or seen & set(roles):
            return None
        seen |= set(roles)
        label = b.get("label", bid)
        if not isinstance(label, str) or not label.strip() or len(label) > 100:
            return None
        pts = b.get("points", int(float(b["share"]) * 50 + 0.5))
        if not isinstance(pts, int) or isinstance(pts, bool) or not 0 <= pts <= MAX_POINTS:
            return None
        buckets[bid] = {"share": float(b["share"]), "roles": list(roles), "label": label.strip(), "points": pts}
    return {"weekly_hours": float(data["weekly_hours"]), "buckets": buckets}


def _parse_file(path: Path):
    try:
        return parse(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return None


def load(db_path=None):
    """{"path": str, "weekly_hours": float, "buckets": {...}} when a valid budget file is configured, else None.
    Re-read only when the file changes (the board is a long-running process)."""
    p = budget_path(db_path)
    if p is None:
        return None
    try:
        stt = p.stat()
    except OSError:
        return None
    sig = (stt.st_mtime_ns, stt.st_size)
    hit = _CACHE.get(str(p))
    if hit is None or hit[0] != sig:
        hit = (sig, _parse_file(p))
        _CACHE[str(p)] = hit
    if hit[1] is None:
        return None
    return {"path": str(p), **hit[1]}


def bucket_of(role, cfg) -> str:
    """The bucket id for a line role (OTHER for a role no bucket lists, or for no role)."""
    if role:
        for bid, b in cfg["buckets"].items():
            if role in b["roles"]:
                return bid
    return OTHER


# --------------------------------------------------------------------------
# the order of the To do list ("budget" order). ONE function, documented in the README.
# --------------------------------------------------------------------------

MAX_POINTS = 100


def points_of(bucket, cfg) -> int:
    """What a task in `bucket` adds to its rank (0 for "other" or an unknown bucket)."""
    return int(((cfg or {}).get("buckets", {}).get(bucket) or {}).get("points", 0))

UNBLOCKING_KINDS = ("sign-in", "pay", "call")  # they unblock other work
NEEDS_NOW_PRIORITY = 10  # an agent's "needs you now"
MAX_AGE_DAYS = 14
QUICK_MINUTES = 5


def _age_days(created_at, now_dt) -> int:
    try:
        created = datetime.fromisoformat(str(created_at).replace("Z", "+00:00"))
        if created.tzinfo is None:
            created = created.replace(tzinfo=timezone.utc)
    except ValueError:
        return 0
    return max(0, int((now_dt - created).total_seconds() // 86400))


def rank_task(task: dict, bucket: str, now_dt=None, points: int = 0):
    """(rank, why) for one open task: higher first. Start 0, then add:
        +100  priority at or below 10 (an agent's "needs you now")
        +points  the bucket's points from the budget file (`points`, or share x 50); "other" adds 0
        +5    kind sign-in, pay or call (they unblock others)
        +1    per full day the task has been open, at most 14
        +5    minutes at or below 5 (a task with no estimate gets nothing)
    `why` is a short text naming the parts. Ties are the caller's: older first (created_at, then id)."""
    now_dt = now_dt or datetime.now(timezone.utc)
    score, parts = 0, []
    if task.get("priority") is not None and task["priority"] <= NEEDS_NOW_PRIORITY:
        score += 100
        parts.append("needs you now +100")
    pts = int(points or 0)
    if pts and bucket != OTHER:
        score += pts
        parts.append(f"{bucket} +{pts}")
    if task.get("kind") in UNBLOCKING_KINDS:
        score += 5
        parts.append(f"{task['kind']} unblocks others +5")
    days = min(MAX_AGE_DAYS, _age_days(task.get("created_at"), now_dt))
    if days:
        score += days
        parts.append(f"{days} day{'s' if days != 1 else ''} open +{days}")
    if task.get("minutes") is not None and task["minutes"] <= QUICK_MINUTES:
        score += 5
        parts.append("quick +5")
    return score, ", ".join(parts) or "no points"
