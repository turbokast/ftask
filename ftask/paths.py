"""Where ftask keeps its data and configuration, per platform.

Linux / BSD  data    $XDG_DATA_HOME/ftask   (default ~/.local/share/ftask)
             config  $XDG_CONFIG_HOME/ftask (default ~/.config/ftask)
macOS        data and config  ~/Library/Application Support/ftask
Windows      data  %LOCALAPPDATA%\\ftask   config  %APPDATA%\\ftask
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

APP = "ftask"


def _base(kind: str) -> Path:
    """Platform base directory for `data` or `config` (without the app name)."""
    home = Path.home()
    if sys.platform == "darwin":
        return home / "Library" / "Application Support"
    if sys.platform == "win32":
        var, fallback = ("LOCALAPPDATA", "AppData/Local") if kind == "data" else ("APPDATA", "AppData/Roaming")
        return Path(os.environ.get(var) or home / fallback)
    if kind == "data":
        return Path(os.environ.get("XDG_DATA_HOME") or home / ".local" / "share")
    return Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config")


def data_dir() -> Path:
    return _base("data") / APP


def config_dir() -> Path:
    return _base("config") / APP


# Names somebody may take for FTASK_DB: they start as ours do and have a word for a database in them, such as FTASK_DATABASE, FTASK_DB_PATH,
# FTASK_TEST_DB, FOUNDER_TASKS_DB. Not a limit (FTASK_MAX_DB_BYTES), nor another program's (REPLY_WATCH_FTASK_DB). A new setting of ours must not match.
_NOT_FTASK_DB = re.compile(r"(?!.*_(MAX|BYTES))(FTASKS?|FOUNDER_?TASKS?)_?(.*_)?(DBS?|DATABASE|SQLITE3?|DATA(?=_?(DIR|PATH|FILE|$)))"
                           r"_?(PATH|FILE|DIR|NAME|URL|URI)?(_.*)?")


def misnamed_db_setting():
    """The name of a variable that looks meant for FTASK_DB, while FTASK_DB itself is not set; else None."""
    if os.environ.get("FTASK_DB"):
        return None
    return next((n for n in sorted(os.environ) if n != "FTASK_DB" and os.environ[n].strip()
                 and _NOT_FTASK_DB.fullmatch(n.upper())), None)


def default_db_path() -> Path:
    env = os.environ.get("FTASK_DB")
    if env:
        return Path(env).expanduser()
    return data_dir() / "tasks.db"


def real_db_path() -> Path:
    """The per-user database, ignoring FTASK_DB (hooks only run for this one; see hooks.py)."""
    return data_dir() / "tasks.db"


def hooks_dir() -> Path:
    return config_dir() / "hooks"


def config_dir_at(home: Path) -> Path:
    """The config directory under a given home directory (auth.py takes the home from the password database, not $HOME)."""
    if sys.platform == "darwin":
        base = home / "Library" / "Application Support"
    else:
        base = home / ".config"
    return app_dir_in(base)


def app_dir_in(base: Path) -> Path:
    return base / APP
