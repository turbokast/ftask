"""Optional "lines file": the company's list of product lines, used to say which line a task belongs to.

Format (JSON, written and kept by whoever owns the list; the board never writes it and never depends on its location):

    {"roles": ["client", "product", ...],
     "lines": {"<line id>": {"role": "client", "group": "Client work"}, ...}}

Role and group names are yours; the board only shows them and the budget file groups roles into buckets.

Where it is found, first match wins:
  1. the environment variable FTASK_LINES (a path);
  2. the file ~/.config/ftask/lines-file (or $XDG_CONFIG_HOME/ftask/lines-file), whose first non-empty line
     is an absolute path. Like `notify-on`, this pointer is only read for the real database, so a test or a scratch
     database set with FTASK_DB never picks up the live list by accident.

A missing, unreadable or invalid file simply means "no lines file": nothing warns and nothing is added to the output.
Python 3 standard library only.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from . import paths

_CACHE: dict = {}  # path -> (mtime_ns, size, parsed or None)


def _real_db(db_path) -> bool:
    if db_path is None:
        return True
    try:
        base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
        return Path(db_path).resolve() == paths.real_db_path().resolve()
    except OSError:
        return False


def lines_path(db_path=None):
    """The path of the lines file to use, or None. See the module docstring for where it comes from."""
    env = (os.environ.get("FTASK_LINES") or "").strip()
    if env:
        return Path(env).expanduser()
    if not _real_db(db_path):
        return None
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    try:
        text = (paths.config_dir() / "lines-file").read_text(encoding="utf-8")
    except OSError:
        return None
    for ln in text.splitlines():
        ln = ln.strip()
        if ln:
            p = Path(ln).expanduser()
            return p if p.is_absolute() else None
    return None


def _parse(path: Path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("lines"), dict):
        return None
    out = {}
    for lid, meta in data["lines"].items():
        if isinstance(lid, str) and isinstance(meta, dict):
            out[lid] = {"role": meta.get("role") if isinstance(meta.get("role"), str) else None,
                        "group": meta.get("group") if isinstance(meta.get("group"), str) else None}
    return out


def load(db_path=None):
    """{"path": str, "lines": {id: {"role", "group"}}} when a valid lines file is configured, else None.
    Re-read only when the file changes (the board is a long-running process)."""
    p = lines_path(db_path)
    if p is None:
        return None
    try:
        stt = p.stat()
    except OSError:
        return None
    sig = (stt.st_mtime_ns, stt.st_size)
    hit = _CACHE.get(str(p))
    if hit is None or hit[0] != sig:
        hit = (sig, _parse(p))
        _CACHE[str(p)] = hit
    return None if hit[1] is None else {"path": str(p), "lines": hit[1]}


def annotate(task: dict, lf) -> dict:
    """Add `line_role` and `line_group` (None for an unknown or empty line) to a task dict when `lf`, the result of
    load(), is not None. Without a lines file the task is returned unchanged."""
    if lf is not None:
        meta = lf["lines"].get(task.get("line") or "") or {}
        task["line_role"] = meta.get("role")
        task["line_group"] = meta.get("group")
    return task


def unknown(line, db_path=None) -> bool:
    """True when a lines file is in use and does not list this line id."""
    lf = load(db_path)
    return bool(line) and lf is not None and line not in lf["lines"]
