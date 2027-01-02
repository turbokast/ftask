"""SQLite store for ftask. Python 3 standard library only.

Every write runs inside BEGIN IMMEDIATE so concurrent processes (agents, cron,
the web server) serialise cleanly; WAL + busy_timeout make waiting cheap.
"""
from __future__ import annotations

import contextvars
import errno
import hashlib
import json
import os
import random
import re
import secrets
import shlex
import shutil
import sqlite3
import stat
import tempfile
import time
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import budget as bg, settings
from . import files as fs
from . import lines as ln
from . import redact
from . import osdep, paths

STATUSES = ("open", "waiting", "done", "cancelled")
CLOSED = ("done", "cancelled")
DEFAULT_PRIORITY = 100

# What kind of ask a task is (one place; empty is allowed). `line` is a short id of a product line (see lines.py).
KINDS = ("decide", "approve", "sign-in", "pay", "call", "console", "read", "post", "do", "notice")
# "notice": something an agent decided and did on its own recommendation (default and proceed): made already done, so
# it never sits in their To do; the board shows "Undo this",
# which sends the agent the message "Undo this, please."
# Kinds of work an agent can often do itself with a browser, saved logins, email and API keys. A new task of one of
# these kinds for the human must say what the agent tried first (`tried`), so the human is not handed work an agent
# could have done. The agents' own tasks are exempt.
TRY_FIRST_KINDS = ("do", "console", "sign-in")
# The agents' own queue. size says what sort of agent work a task is:
#   chore      a job that should be done when it comes due (the default for an agent task)
#   build      a project with a plan, advanced by the builds lane, never on the daily chore list
#   watch      waits for something outside (a reply, a page change); ops/watch reopens it on a hit or its deadline
#   recurring  a check that is meant to come back (weekly checks)
# lane says which kind of agent run takes it (inbox, chores, builds, marketplaces, events-seasonal, repo:<name>, ...).
SIZES = ("chore", "build", "watch", "recurring")
# A chore that came due and was parked again this many times may not be parked again: do it, promote it, or cancel it.
DEFER_CAP = 3
DEFER_REFUSED = ("{ref} has been put off {n} times already (last reason: {reason}). A chore may not be put off a "
                 "{nth} time. Do one of: (1) do it now and mark it done; (2) promote it if it is really a project: "
                 "`ftask agent promote {ref}` (size build, lane builds), or re-run add with --size build / watch / "
                 "recurring if that is what it is; (3) cancel it with the reason: `ftask agent drop {ref} --reason "
                 "'...'` (the human gets one notice). No endless snoozing.")
LANE_RE = re.compile(r"^[a-z0-9][a-z0-9:._-]*$")
TRIED_MISSING = ("a {kind} task for the human needs --tried: one or two sentences on what you tried yourself first "
                 "(a browser, saved logins, email, the API) and why it did not work. If you have not tried, try first.")
LINE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")  # no spaces, starts with a letter or digit (as the key slugs do)

ID_ALPHABET = "23456789abcdefghjkmnpqrstuvwxyz"  # no 0/1/i/l/o
ID_LEN = 6

LIMITS = {
    "project": 100,
    "title": 500,
    "why": 5000,
    "key": 200,
    "waiting_on": 1000,
    "created_by": 100,
    "note": 20000,
    "step_text": 2000,
    "step_value": 200000,
    "step_link": 2000,
    "steps": 100,
    "notify_cmd": 2000,
    "step_label": 100,
    "accept": 200,
    "file_label": 200,
    "choice": 200,
    "tried": 1000,
    "other": 2000,
    "message": 4000,
    "reply": 20000,
    "choices": 20,
    "line": 64,
    "approve_line": 500,
    "lane": 64,
    "defer_reason": 1000,
}

BUSY_TIMEOUT_MS = 30000
SECRETS_LOG = "secrets"  # task id of events about the secrets store that belong to no task (there is no such task row)


BOARD_KEY = "ftask/make-it-yours/"       # cards the board writes itself (yours.py): no agent makes or changes one


class FtaskError(Exception):
    """Base error; `code` is the CLI exit code."""

    code = 1


class ValidationError(FtaskError):
    code = 2


class NotFound(FtaskError):
    code = 3


class Ambiguous(FtaskError):
    code = 4


class HumansNote(ValidationError):
    """An agent would write over a note that is the human's own words."""


class StepChanged(FtaskError):
    """The step is not the one the page showed: an agent changed it after the human opened it."""
    code = 4


class ChatMoved(FtaskError):
    """The chat on this task is carried on in an ask (Store.move_chat)."""


class DatabaseBusy(FtaskError):
    code = 5


class StorageError(FtaskError):
    """Disk full / cannot write the file store."""

    code = 6


class TooLarge(ValidationError):
    pass


def not_attached(res, missed) -> FtaskError:
    """The error for a task that is saved without some of its files: `res` is the result of upsert (kept as `saved`), `missed` the (path, error) of
    each. It names the task: a retry of one without a key would make it a second time."""
    e = missed[0][1]
    e.args = (f"the task is on the board ({res['action']} {res['task']['id']}), but {'a file' if len(missed) == 1 else f'{len(missed)} files'} did not get there "
              f"(attach {'it' if len(missed) == 1 else 'them'} to that task; do not add the task again): " + "; ".join(f"{p}: {x}" for p, x in missed),)
    e.saved = res
    return e


# --------------------------------------------------------------------------
# time helpers
# --------------------------------------------------------------------------

def now() -> str:
    """UTC ISO-8601 with millisecond precision; lexicographically sortable."""
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


_REL = re.compile(r"^(\d+)\s*([smhdw])$")
_REL_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}


def _from_iso(s: str) -> datetime:
    """datetime.fromisoformat, with the three common forms Python 3.9 and 3.10 refuse: a final Z, +0100 without a colon, and a part of a second
    that has not 3 or 6 digits."""
    s = re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", re.sub(r"[zZ]$", "+00:00", s)) if "T" in s or " " in s else s
    return datetime.fromisoformat(re.sub(r"(?<=:\d\d)\.(\d+)", lambda m: "." + m[1][:6].ljust(6, "0"), s))


def parse_since(text: str) -> str:
    """Accept ISO date/datetime (UTC assumed when no offset) or relative like 2h, 7d."""
    s = (text or "").strip()
    if not s:
        raise ValidationError("empty time value")
    m = _REL.match(s)
    if m:
        try:
            dt = datetime.now(timezone.utc) - timedelta(seconds=int(m.group(1)) * _REL_UNITS[m.group(2)])
        except OverflowError:
            raise ValidationError(f"{text!r} is too long ago")
    else:
        try:
            dt = _from_iso(s)
        except ValueError:
            raise ValidationError(
                f"cannot parse time {text!r}; use ISO-8601 (2026-10-22, 2026-10-22T09:30:00Z) or relative (30m, 2h, 7d)"
            )
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
    try:
        return dt.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    except OverflowError:
        raise ValidationError(f"{text!r} is not a usable time")


# --------------------------------------------------------------------------
# schema / migrations
# --------------------------------------------------------------------------

MIGRATIONS = [
    # v1
    """
    CREATE TABLE tasks (
        id          TEXT PRIMARY KEY,
        key         TEXT UNIQUE,
        project     TEXT NOT NULL,
        title       TEXT NOT NULL,
        why         TEXT NOT NULL DEFAULT '',
        minutes     INTEGER,
        priority    INTEGER NOT NULL DEFAULT 100,
        status      TEXT NOT NULL DEFAULT 'open'
                    CHECK (status IN ('open','waiting','done','cancelled')),
        waiting_on  TEXT NOT NULL DEFAULT '',
        steps       TEXT NOT NULL DEFAULT '[]',
        steps_done  TEXT NOT NULL DEFAULT '[]',
        note        TEXT NOT NULL DEFAULT '',
        note_at     TEXT,
        created_by  TEXT NOT NULL DEFAULT '',
        created_at  TEXT NOT NULL,
        updated_at  TEXT NOT NULL,
        done_at     TEXT
    );
    CREATE INDEX idx_tasks_status ON tasks(status, priority, created_at);
    CREATE INDEX idx_tasks_project ON tasks(project COLLATE NOCASE);
    CREATE TABLE events (
        seq      INTEGER PRIMARY KEY AUTOINCREMENT,
        task_id  TEXT NOT NULL,
        at       TEXT NOT NULL,
        actor    TEXT NOT NULL,
        kind     TEXT NOT NULL,
        detail   TEXT NOT NULL DEFAULT '{}'
    );
    CREATE INDEX idx_events_task ON events(task_id, seq);
    CREATE INDEX idx_events_at ON events(at);
    """,
    # v2: file attachments (both directions), per-task notify command, task-level upload request,
    # and a registry of running `ftask wait` processes (so the UI can say whether anyone is listening)
    """
    ALTER TABLE tasks ADD COLUMN notify_cmd   TEXT NOT NULL DEFAULT '';
    ALTER TABLE tasks ADD COLUMN upload       INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE tasks ADD COLUMN accept       TEXT NOT NULL DEFAULT '';
    ALTER TABLE tasks ADD COLUMN upload_label TEXT NOT NULL DEFAULT '';
    CREATE TABLE files (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        task_id     TEXT NOT NULL,
        step_index  INTEGER,
        direction   TEXT NOT NULL CHECK (direction IN ('founder','agent')),
        label       TEXT NOT NULL DEFAULT '',
        name        TEXT NOT NULL,
        stored_path TEXT NOT NULL,
        size        INTEGER NOT NULL,
        sha256      TEXT NOT NULL,
        mime        TEXT NOT NULL,
        uploaded_by TEXT NOT NULL,
        created_at  TEXT NOT NULL
    );
    CREATE INDEX idx_files_task ON files(task_id, id);
    CREATE TABLE waiters (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        pid        INTEGER NOT NULL,
        pidstart   TEXT NOT NULL DEFAULT '',
        task_id    TEXT,
        key_prefix TEXT,
        for_kind   TEXT NOT NULL,
        created_at TEXT NOT NULL
    );
    """,
    # v3: who last acted on a task from the agent side (terminal pane, session, folder), so human
    # events can be pushed back to that agent (see hooks.owner_context and the FTASK_OWNER hook variable)
    """
    CREATE TABLE owners (
        task_id  TEXT PRIMARY KEY,
        context  TEXT NOT NULL DEFAULT '{}',
        at       TEXT NOT NULL
    );
    """,
    # v4: multiple-choice steps; the human's answers by step index ({"2": ["Sunday 19:00"]})
    """
    ALTER TABLE tasks ADD COLUMN answers TEXT NOT NULL DEFAULT '{}';
    """,
    # v5: which product line a task belongs to, and what kind of ask it is. Both optional, nullable, additive:
    # old agents never send them and old rows stay NULL (no rewrite of existing rows, so it is instant on a big table)
    """
    ALTER TABLE tasks ADD COLUMN line TEXT;
    ALTER TABLE tasks ADD COLUMN kind TEXT;
    CREATE INDEX idx_tasks_line ON tasks(line);
    """,
    # v6: what the agent tried before handing the human a do / console / sign-in task
    """
    ALTER TABLE tasks ADD COLUMN tried TEXT NOT NULL DEFAULT '';
    """,
    # v7: call windows:
    # a JSON list of "HH:MM-HH:MM" (every day) or "YYYY-MM-DD HH:MM-HH:MM" (that day only), in the board's zone
    """
    ALTER TABLE tasks ADD COLUMN call_windows TEXT NOT NULL DEFAULT '[]';
    """,
    # v8: the agents' own queue: which lane takes it, what size of work it is, who holds it until when,
    # and how often it came due and was parked again (with the last reason). Additive and nullable: old rows stay as
    # they are; a NULL size counts as a chore.
    """
    ALTER TABLE tasks ADD COLUMN lane TEXT;
    ALTER TABLE tasks ADD COLUMN size TEXT;
    ALTER TABLE tasks ADD COLUMN claimed_by TEXT NOT NULL DEFAULT '';
    ALTER TABLE tasks ADD COLUMN claim_until TEXT;
    ALTER TABLE tasks ADD COLUMN defers INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE tasks ADD COLUMN defer_reason TEXT NOT NULL DEFAULT '';
    CREATE INDEX idx_tasks_lane ON tasks(lane);
    """,
    # v9: agent runs: one row per agent session (seat = owns one area, worker = one job,
    # responder = answers one message) with how it started and ended, how often it was compacted and pushed to, and what it cost; and the
    # session id on every agent-side event, so a task links to the transcript that did the work. Additive.
    """
    ALTER TABLE events ADD COLUMN session TEXT;
    CREATE INDEX idx_events_session ON events(session);
    CREATE TABLE runs (
        session      TEXT PRIMARY KEY,
        kind         TEXT NOT NULL,
        seat         TEXT,
        lane         TEXT,
        model        TEXT,
        cwd          TEXT,
        pane         TEXT,
        actor        TEXT,
        source       TEXT,
        prev_session TEXT,
        started_at   TEXT NOT NULL,
        ended_at     TEXT,
        end_reason   TEXT,
        compactions  INTEGER NOT NULL DEFAULT 0,
        pushes       INTEGER NOT NULL DEFAULT 0,
        tokens_in    INTEGER,
        tokens_out   INTEGER,
        note         TEXT NOT NULL DEFAULT ''
    );
    CREATE INDEX idx_runs_started ON runs(started_at);
    """,
    # v10: what the human set on the board itself (routing.py): one JSON value per name. Additive.
    """
    CREATE TABLE prefs (
        name  TEXT PRIMARY KEY,
        value TEXT NOT NULL,
        at    TEXT NOT NULL
    );
    """,
]
RUN_KINDS = ("seat", "worker", "responder", "other")
CLAIM_HEARTBEAT_MIN = 90   # any event by the claim holder keeps its claim for at least this long


def default_db_path() -> Path:
    env = os.environ.get("FTASK_DB")
    if env:
        return Path(env).expanduser()
    wrong = paths.misnamed_db_setting()
    if wrong:
        raise ValidationError(f"{wrong} is set, but ftask does not know it: the setting is FTASK_DB. Nothing was read or saved. "
                              f"Set FTASK_DB to use another database, or unset {wrong} to use the usual board")
    return paths.real_db_path()


class Conn(sqlite3.Connection):
    """Connection that remembers its db path and the event seqs written in the open transaction."""

    db_path = None
    new_events = None


def connect(path=None) -> sqlite3.Connection:
    path = Path(path) if path else default_db_path()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    last_err = None
    for attempt in range(8):
        try:
            conn = sqlite3.connect(str(path), timeout=BUSY_TIMEOUT_MS / 1000.0, isolation_level=None, factory=Conn)
            conn.db_path = path
            conn.new_events = []
            conn.row_factory = sqlite3.Row
            conn.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA foreign_keys=ON")
            migrate(conn)
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass
            return conn
        except sqlite3.OperationalError as e:  # first-open races on WAL switch
            last_err = e
            try:
                conn.close()
            except Exception:
                pass
            time.sleep(0.05 * (attempt + 1) + random.random() * 0.05)
    raise DatabaseBusy(f"could not open database {path}: {last_err}")


def migrate(conn: sqlite3.Connection) -> None:
    if conn.execute("PRAGMA user_version").fetchone()[0] >= len(MIGRATIONS):
        return
    conn.execute("BEGIN IMMEDIATE")
    try:
        ver = conn.execute("PRAGMA user_version").fetchone()[0]  # re-check under the lock
        for i in range(ver, len(MIGRATIONS)):
            for stmt in _split_sql(MIGRATIONS[i]):
                conn.execute(stmt)
            conn.execute(f"PRAGMA user_version={i + 1}")
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def _split_sql(script: str):
    # our migration scripts contain no semicolons inside literals
    return [s.strip() for s in script.split(";") if s.strip()]


class _Tx:
    """with _Tx(conn): ...  -> BEGIN IMMEDIATE / COMMIT / ROLLBACK."""

    def __init__(self, conn):
        self.conn = conn

    def __enter__(self):
        try:
            self.conn.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as e:
            raise DatabaseBusy(f"database is busy: {e}")
        self.conn.new_events = []
        return self.conn

    def __exit__(self, et, ev, tb):
        if et is None:
            self.conn.execute("COMMIT")
            seqs, self.conn.new_events = self.conn.new_events, []
            if seqs:
                try:  # hooks must never break a write that has already committed
                    from . import hooks
                    hooks.after_commit(self.conn, seqs)
                except Exception:
                    pass
        else:
            self.conn.new_events = []
            self.conn.execute("ROLLBACK")
        return False


# --------------------------------------------------------------------------
# validation
# --------------------------------------------------------------------------

_CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


_SURROGATE = re.compile("[\ud800-\udfff]")     # half of a character: it cannot be stored as UTF-8


def _str(name, v, limit, *, required=False, multiline=False):
    if v is None:
        v = ""
    if not isinstance(v, str):
        raise ValidationError(f"{name} must be a string")
    v = v.replace("\r\n", "\n").strip() if not multiline else v.replace("\r\n", "\n")
    if multiline:
        v = v.strip("\n")
    if _CTRL.search(v) or _SURROGATE.search(v):
        raise ValidationError(f"{name} contains control characters")
    if required and not v.strip():
        raise ValidationError(f"{name} is required")
    if len(v) > limit:
        raise ValidationError(f"{name} is too long ({len(v)} > {limit} characters)")
    if not multiline and "\n" in v:
        raise ValidationError(f"{name} must be a single line")
    return v


_TURNS = {0x200B: "zero-width space", 0x2060: "word joiner", 0xFEFF: "zero-width no-break space", 0x202A: "left-to-right embedding", 0x202B: "right-to-left embedding",
          0x202C: "pop directional formatting", 0x202D: "left-to-right override", 0x202E: "right-to-left override", 0x2066: "left-to-right isolate",
          0x2067: "right-to-left isolate", 0x2068: "first strong isolate", 0x2069: "pop directional isolate"}
_MARKS = {0x200E: "left-to-right mark", 0x200F: "right-to-left mark", 0x061C: "Arabic letter mark"}


def _as_shown(name, v, also=()) -> None:
    """Refuse a character in an agent's text to approve that makes it read otherwise than it is stored: one that nobody sees, or one that turns
    the order round. Only here: their own words are never refused for it. U+200C and U+200D stay (Persian, joined emoji)."""
    for at, ch in enumerate(v, 1):
        what = _TURNS.get(ord(ch)) or (_MARKS.get(ord(ch)) if also else None)
        if what:
            raise ValidationError(f"{name} has an invisible character, U+{ord(ch):04X} ({what}), at character {at}: what they read must be "
                                  "exactly what is stored, so take it out and add the task again")


def _int(name, v, lo, hi, allow_none=False):
    if v is None or v == "":
        if allow_none:
            return None
        raise ValidationError(f"{name} is required")
    if isinstance(v, bool):
        raise ValidationError(f"{name} must be an integer")
    try:
        if isinstance(v, float):
            if v != int(v):
                raise ValueError
        i = int(v)
    except (TypeError, ValueError):
        raise ValidationError(f"{name} must be an integer, got {v!r}")
    if not lo <= i <= hi:
        raise ValidationError(f"{name} must be between {lo} and {hi}")
    return i


def normalize_link(v):
    v = _str("link", v, LIMITS["step_link"])
    if not v:
        return ""
    if re.fullmatch(r"/x/[a-z][a-z0-9-]{0,30}(/[A-Za-z0-9_-]+)*/?", v):    # a page of this board, whatever address they open it on
        return v
    if not re.match(r"^(https?://|mailto:|tel:|sms:)\S+$", v, re.I):
        raise ValidationError(f"link must be an http(s)://, mailto:, tel: or sms: address without spaces, got {v!r}; "
                              "for anything else put the text in --value so it gets a Copy button")
    if re.match(r"^(tel|sms):", v, re.I) and not re.fullmatch(r"(?i)(tel|sms):\+?[0-9][0-9 ()-]{4,30}", v):
        raise ValidationError(f"a tel: or sms: link must be a phone number such as tel:+442079460000, got {v!r}")
    return v


_ACCEPT_TOKEN = re.compile(r"^(\.[A-Za-z0-9_+-]{1,20}|[A-Za-z0-9.+-]+/(\*|[A-Za-z0-9.+_-]+))$")


def normalize_accept(v, what="accept"):
    """`accept` is the browser file-picker filter: comma list of .ext, type/* or type/sub (advisory only)."""
    v = _str(what, v, LIMITS["accept"])
    if not v:
        return ""
    toks = [t.strip() for t in v.split(",") if t.strip()]
    for t in toks:
        if not _ACCEPT_TOKEN.match(t):
            raise ValidationError(f"{what} entries must look like '.csv', 'video/*' or 'application/pdf', got {t!r}")
    return ",".join(toks)


def _abs_file(path, what):
    if not isinstance(path, str) or not path.strip():
        raise ValidationError(f"{what} must be a file path")
    p = os.path.abspath(os.path.expanduser(path))
    try:
        st = os.stat(p)
    except OSError as e:
        raise ValidationError(f"{what}: cannot read {path!r}: {e.strerror or e}")
    if not stat.S_ISREG(st.st_mode):
        raise ValidationError(f"{what}: {path!r} is not a regular file")
    return p


def _attach_list(v, what):
    if v is None or v == "" or v == []:
        return []
    items = [v] if isinstance(v, str) else v
    if not isinstance(items, list):
        raise ValidationError(f"{what} must be a path or a list of paths")
    return [_abs_file(x, what) for x in items]


# A last step that only says to press Done: the Done button is right under the steps. A bare one (text only, nothing to copy, open, answer or upload) is
# dropped when a task is created; a task that already has one keeps it (dropping it would change the step count and clear their
# ticks), and the board does not show it.
PRESS_DONE_RE = re.compile(r"^\W*(?:then\s+|and\s+|finally,?\s+)?(?:when[^,]{0,30},\s*)?(?:press|click|tap|hit)\s+(?:the\s+)?\W*done\b", re.I)
PRESS_DONE_MORE = re.compile(r"\bthen\b|\band\b|;|\balso\b", re.I)   # "Press Done, then reply ...": a second instruction, kept


def is_press_done(step) -> bool:
    if not isinstance(step, dict) or set(step) - {"text"}:
        return False
    t = str(step.get("text") or "").strip()
    m = PRESS_DONE_RE.match(t)
    return len(t) <= 100 and bool(m) and not PRESS_DONE_MORE.search(t[m.end():])


# A step's brief: what the human needs in front of them for that step (facts, a script, the history), drawn by the board
# under the step text.
#   facts:   [[label, value], ...]        e.g. ["Best time", "12:00 to 13:00"]; a value starting http(s):// is shown as a link
#   history: [[when, text], ...]          earlier calls and events, newest first
#   script:  [{"title", "say", "note"}]   what to say, in order; "say" is read out, "note" is a quiet hint
# Plain text only (the page escapes it); on air the whole brief is hidden.
BRIEF_LIMITS = {"facts": 30, "history": 15, "script": 14, "label": 40, "value": 600, "when": 40, "text": 400,
                "title": 80, "say": 900, "note": 400}


def normalize_brief(b, i):
    if b is None:
        return None
    if not isinstance(b, dict) or set(b) - {"facts", "history", "script"}:
        raise ValidationError(f"step {i} brief must be an object with facts, history and/or script")
    L, out = BRIEF_LIMITS, {}

    def pairs(name, a, b_, la, lb):
        rows = b.get(name) or []
        if not isinstance(rows, list) or len(rows) > L[name]:
            raise ValidationError(f"step {i} brief {name} must be a list of at most {L[name]} pairs")
        res = []
        for r in rows:
            if not (isinstance(r, (list, tuple)) and len(r) == 2):
                raise ValidationError(f"step {i} brief {name}: each item is a [{a}, {b_}] pair")
            res.append([_str(f"step {i} brief {a}", r[0], la, required=True), _str(f"step {i} brief {b_}", r[1], lb, multiline=True) or ""])
        return res

    if "facts" in b:
        out["facts"] = pairs("facts", "label", "value", L["label"], L["value"])
    if "history" in b:
        out["history"] = pairs("history", "when", "text", L["when"], L["text"])
    if "script" in b:
        rows = b.get("script") or []
        if not isinstance(rows, list) or len(rows) > L["script"]:
            raise ValidationError(f"step {i} brief script must be a list of at most {L['script']} parts")
        sc = []
        for r in rows:
            if not isinstance(r, dict) or set(r) - {"title", "say", "note"}:
                raise ValidationError(f"step {i} brief script: each part is an object with title, say and note")
            part = {"title": _str(f"step {i} brief script title", r.get("title"), L["title"], required=True)}
            for k in ("say", "note"):
                v = _str(f"step {i} brief script {k}", r.get(k), L[k], multiline=True)
                if v:
                    part[k] = v
            sc.append(part)
        out["script"] = sc
    return out or None


def normalize_steps(steps, attach_out=None):
    """Validate steps. `attach` (path or list of paths) is not stored in the step: it is collected into
    attach_out as (step_index, absolute_path) and copied in after the task is saved."""
    if steps is None:
        return []
    if not isinstance(steps, list):
        raise ValidationError("steps must be a list")
    if len(steps) > LIMITS["steps"]:
        raise ValidationError(f"too many steps (max {LIMITS['steps']})")
    out = []
    for i, s in enumerate(steps, 1):
        if isinstance(s, str):
            s = {"text": s}
        if not isinstance(s, dict):
            raise ValidationError(f"step {i} must be a string or an object with text/value/link")
        unknown = set(s) - {"text", "value", "link", "upload", "accept", "label", "attach", "choices", "multi", "login", "secret",
                            "approve", "to", "subject", "not_before", "brief"}
        if unknown:
            raise ValidationError(f"step {i} has unknown fields: {', '.join(sorted(unknown))}")
        step = {"text": _str(f"step {i} text", s.get("text"), LIMITS["step_text"], required=True)}
        value = s.get("value")
        if value is not None and value != "":
            if not isinstance(value, str):
                raise ValidationError(f"step {i} value must be a string")
            value = value.replace("\r\n", "\n")
            if _CTRL.search(value) or _SURROGATE.search(value):
                raise ValidationError(f"step {i} value contains control characters")
            if len(value) > LIMITS["step_value"]:
                raise ValidationError(f"step {i} value is too long")
            step["value"] = value  # kept byte-exact (it is meant to be pasted)
        link = s.get("link")
        if link:
            try:
                step["link"] = normalize_link(link)
            except ValidationError as e:
                raise ValidationError(f"step {i}: {e}")
        up = s.get("upload")
        if up is not None and not isinstance(up, bool):
            raise ValidationError(f"step {i} upload must be true or false")
        accept = normalize_accept(s.get("accept"), f"step {i} accept")
        label = _str(f"step {i} label", s.get("label"), LIMITS["step_label"])
        if (accept or label) and not up:
            raise ValidationError(f"step {i}: accept/label only make sense with \"upload\": true")
        if up:
            step["upload"] = True
            if accept:
                step["accept"] = accept
            if label:
                step["label"] = label
        brief = normalize_brief(s.get("brief"), i)
        if brief:
            step["brief"] = brief
        choices = _choices(s.get("choices"), i)
        multi = s.get("multi")
        if multi is not None and not isinstance(multi, bool):
            raise ValidationError(f"step {i} multi must be true or false")
        if multi and not choices:
            raise ValidationError(f"step {i}: multi only makes sense with choices")
        if choices:
            step["choices"] = choices
            if multi:
                step["multi"] = True
        login = _login_step(s.get("login"), i)
        if login:
            if choices or up:
                raise ValidationError(f"step {i}: a login step cannot also be a question or a file request")
            step["login"] = login
        secret = _secret_step(s.get("secret"), i)
        if secret:
            if choices or up or login:
                raise ValidationError(f"step {i}: a secret step cannot also be a question, a file request or a login")
            step["secret"] = secret
        approve = _approve_fields(s, step, i)
        if approve:
            if choices or up or login or secret:
                raise ValidationError(f"step {i}: an approve step cannot also be a question, a file request, a login or a secret")
            step.update(approve)
        out.append(step)
        if attach_out is not None:
            for path in _attach_list(s.get("attach"), f"step {i} attach"):
                attach_out.append((i - 1, path))
    return out


def _iso_utc_ms(dt) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _approve_fields(s, step, i):
    """The approve-step keys of one step: {"approve": True, "to"?, "subject"?, "not_before"?} or None. A step that approves
    an exact text carries that text in `value`; `to` and `subject` are short lines shown above it; `not_before` (ISO-8601,
    a time without an offset counts as UTC) is the time before which the approved text must not be used, kept as UTC."""
    approve = s.get("approve")
    if approve is not None and not isinstance(approve, bool):
        raise ValidationError(f"step {i} approve must be true or false")
    to = _str(f"step {i} to", s.get("to"), LIMITS["approve_line"])
    subject = _str(f"step {i} subject", s.get("subject"), LIMITS["approve_line"])
    nb = s.get("not_before")
    if nb is not None and nb != "" and not isinstance(nb, str):
        raise ValidationError(f"step {i} not_before must be an ISO-8601 time")
    nb = (nb or "").strip()
    if not approve:
        if to or subject or nb:
            raise ValidationError(f"step {i}: to/subject/not_before only make sense with \"approve\": true")
        return None
    if not (step.get("value") or "").strip():
        raise ValidationError(f"step {i}: an approve step needs a value (the exact text to approve)")
    _as_shown(f"step {i} value", step["value"])
    _as_shown(f"step {i} to", to, _MARKS)
    _as_shown(f"step {i} subject", subject, _MARKS)
    out = {"approve": True}
    if to:
        out["to"] = to
    if subject:
        out["subject"] = subject
    if nb:
        try:
            dt = _from_iso(nb)
        except ValueError:
            raise ValidationError(f"step {i} not_before must be an ISO-8601 time such as 2026-12-08T09:00:00Z, got {nb!r}") from None
        out["not_before"] = _iso_utc_ms(dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc))
    return out


def _login_step(v, i):
    """Login steps belong to the private edition (a password store); here they are refused."""
    if v is None or v == {}:
        return None
    kind = "login"
    raise ValidationError(f"step {i} {kind}: login and secret steps are not part of the open-source edition")

def _secret_step(v, i):
    """Secret steps belong to the private edition (a secrets store); here they are refused."""
    if v is None or v == {}:
        return None
    kind = "secret"
    raise ValidationError(f"step {i} {kind}: login and secret steps are not part of the open-source edition")

def _choices(v, i):
    """A question step's options: 2 to LIMITS["choices"] distinct non-empty strings, order kept."""
    if v is None or v == []:
        return []
    if not isinstance(v, list):
        raise ValidationError(f"step {i} choices must be a list of strings")
    out = []
    for c in v:
        if isinstance(c, str) and len(c.strip()) > LIMITS["choice"]:
            raise ValidationError(f"step {i} choice is too long ({len(c.strip())} > {LIMITS['choice']} characters): a choice "
                                  "is a button, so keep it to the decision and put the detail in the step text or --why")
        c = _str(f"step {i} choice", c, LIMITS["choice"], required=True)
        if c in out:
            raise ValidationError(f"step {i} has the choice {c!r} twice")
        out.append(c)
    if not 2 <= len(out) <= LIMITS["choices"]:
        raise ValidationError(f"step {i} needs 2 to {LIMITS['choices']} choices (got {len(out)})")
    return out


FIELD_ORDER = ("project", "title", "why", "minutes", "priority", "key", "waiting_on", "steps", "created_by", "status",
               "notify_cmd", "upload", "accept", "upload_label", "attach", "line", "kind", "tried", "call_windows",
               "lane", "size", "defer_reason")


def _check_tried(task, kind, tried, actor) -> None:
    """Refuse a human task of a try-first kind that does not say what the agent tried (see TRY_FIRST_KINDS)."""
    if kind not in TRY_FIRST_KINDS or (tried or "").strip() or _actor(actor) == "founder":
        return
    if is_agent_task({"project": task.get("project"), "title": task.get("title"), "key": task.get("key"),
                      "waiting_on": task.get("waiting_on")}):
        return
    raise ValidationError(TRIED_MISSING.format(kind=kind))


def normalize_line(v):
    """A line id ('' or None clears it, giving None)."""
    v = _str("line", v, LIMITS["line"])
    if not v:
        return None
    if not LINE_RE.match(v):
        raise ValidationError(f"line must be a short id of letters, digits, '.', '_' or '-' (no spaces), got {v!r}")
    return v


_WAIT_DATE = re.compile(r"\s*date\s+(\d{4}-\d+-\d+(?:st|nd|rd|th)?)", re.I)


def _waiting_on(value) -> str:
    """'date YYYY-MM-DD ...' is what brings an agent's job back on its day: a day that does not exist would never come."""
    text = _str("waiting_on", value, LIMITS["waiting_on"])
    m = _WAIT_DATE.match(text or "")
    if m:
        try:
            datetime.strptime(m[1], "%Y-%m-%d")
            ok = len(m[1]) == 10
        except ValueError:
            ok = False
        if not ok:
            raise ValidationError(f"waiting_on: {m[1]} is not a day in the calendar (write YYYY-MM-DD); the task would never come back")
    return text


CALL_WINDOW_RE = re.compile(r"^(?:(\d{4}-\d{2}-\d{2}) )?([01]\d|2[0-3]):([0-5]\d)-([01]\d|2[0-3]|24):([0-5]\d)$")
MAX_CALL_WINDOWS = 8


def normalize_call_windows(v):
    """Times a task may show in To do: a list of "HH:MM-HH:MM" (every day) or
    "YYYY-MM-DD HH:MM-HH:MM" (that day only), in the board's zone. [] or None: always shown. Outside them the board lists it
    under Waiting with its next time."""
    if v is None or v == "":
        return []
    if isinstance(v, str):
        v = [x for x in re.split(r"\s*(?:,|;|\bor\b)\s*", v) if x.strip()]
    if not isinstance(v, list):
        raise ValidationError("call_windows must be a list of \"HH:MM-HH:MM\" or \"YYYY-MM-DD HH:MM-HH:MM\"")
    if len(v) > MAX_CALL_WINDOWS:
        raise ValidationError(f"call_windows: at most {MAX_CALL_WINDOWS} windows")
    out = []
    for w in v:
        w = re.sub(r"\s*-\s*", "-", str(w).strip()).replace(".", ":")
        m = CALL_WINDOW_RE.match(w)
        if not m:
            raise ValidationError(f"call window {w!r} must look like 08:00-08:30 or 2026-12-17 14:00-14:30 (the board's time zone)")
        if m.group(1):
            try:
                datetime.strptime(m.group(1), "%Y-%m-%d")
            except ValueError:
                raise ValidationError(f"call window {w!r}: {m.group(1)} is not a date") from None
        a, b = f"{m.group(2)}:{m.group(3)}", f"{m.group(4)}:{m.group(5)}"
        if not a < b or b > "24:00":
            raise ValidationError(f"call window {w!r}: the end must be after the start, on the same day")
        if w not in out:
            out.append(w)
    return out


def normalize_lane(v):
    """A lane id ('' or None clears it, giving None): lower case, digits and . _ - : (e.g. chores, repo:shop)."""
    v = _str("lane", v, LIMITS["lane"])
    if not v:
        return None
    v = v.lower()
    if not LANE_RE.match(v):
        raise ValidationError(f"lane must be a short id of lower-case letters, digits, '.', '_', '-' or ':', got {v!r}")
    return v


def normalize_size(v):
    """One of SIZES ('' or None clears it, giving None, which counts as a chore)."""
    v = _str("size", v, 20)
    if not v:
        return None
    if v not in SIZES:
        raise ValidationError(f"size must be one of {', '.join(SIZES)}, got {v!r}")
    return v


def normalize_kind(v):
    """One of KINDS ('' or None clears it, giving None)."""
    v = _str("kind", v, 40)
    if not v:
        return None
    if v not in KINDS:
        raise ValidationError(f"kind must be one of {', '.join(KINDS)}, got {v!r}")
    return v


def normalize_fields(data: dict) -> dict:
    """Validate the fields that are present; return only those."""
    if not isinstance(data, dict):
        raise ValidationError("task must be a JSON object")
    data = dict(data)
    if "by" in data and "created_by" not in data:
        data["created_by"] = data.pop("by")
    unknown = set(data) - set(FIELD_ORDER) - {"id"}
    if unknown:
        raise ValidationError(f"unknown task fields: {', '.join(sorted(unknown))}")
    out = {}
    if "project" in data:
        out["project"] = _str("project", data["project"], LIMITS["project"], required=True)
    if "title" in data:
        out["title"] = _str("title", data["title"], LIMITS["title"], required=True)
    if "why" in data:
        out["why"] = _str("why", data["why"], LIMITS["why"], multiline=True)
    if "minutes" in data:
        out["minutes"] = _int("minutes", data["minutes"], 0, 100000, allow_none=True)
    if "priority" in data:
        out["priority"] = _int("priority", data["priority"], -1000000, 1000000)
    if "key" in data:
        k = _str("key", data["key"], LIMITS["key"])
        if k and re.search(r"\s", k):
            raise ValidationError("key must not contain whitespace")
        out["key"] = k or None
    if "waiting_on" in data:
        out["waiting_on"] = _waiting_on(data["waiting_on"])
    attach = []
    if "steps" in data:
        out["steps"] = normalize_steps(data["steps"], attach)
    if "attach" in data:
        attach.extend((None, p) for p in _attach_list(data["attach"], "attach"))
    if attach:
        out["_attach"] = attach
    if "notify_cmd" in data:
        out["notify_cmd"] = _str("notify_cmd", data["notify_cmd"], LIMITS["notify_cmd"])
    if "upload" in data:
        if data["upload"] is not None and not isinstance(data["upload"], bool):
            raise ValidationError("upload must be true or false")
        out["upload"] = bool(data["upload"])
    if "accept" in data:
        out["accept"] = normalize_accept(data["accept"])
    if "upload_label" in data:
        out["upload_label"] = _str("upload_label", data["upload_label"], LIMITS["step_label"])
    if "line" in data:
        out["line"] = normalize_line(data["line"])
    if "kind" in data:
        out["kind"] = normalize_kind(data["kind"])
    if "tried" in data:
        out["tried"] = _str("tried", data["tried"], LIMITS["tried"], multiline=True).strip()
    if "call_windows" in data:
        out["call_windows"] = normalize_call_windows(data["call_windows"])
    if "lane" in data:
        out["lane"] = normalize_lane(data["lane"])
    if "size" in data:
        out["size"] = normalize_size(data["size"])
    if "defer_reason" in data:
        out["defer_reason"] = _str("defer_reason", data["defer_reason"], LIMITS["defer_reason"]).strip()
    if "created_by" in data:
        out["created_by"] = _str("created_by", data["created_by"], LIMITS["created_by"])
    if "status" in data:
        if data["status"] not in STATUSES:
            raise ValidationError(f"status must be one of {', '.join(STATUSES)}")
        out["status"] = data["status"]
    return out


_pid_start, _pid_alive = osdep.pid_start, osdep.pid_alive


AGENT_CREDENTIAL_REFUSAL = ("this text looks like a password, key or token, so it is refused (task text is read by every "
                            "agent and shown on the board). Keep the value in your own secrets store and name it here; "
                            "if it is not a secret, reword the part that "
                            "looks like one (a long run of letters and digits): of an id, a commit or "
                            "a file's hash the first 8 characters are enough; a long file or branch name can be shortened")


def _refuse_credential(text, actor="founder") -> None:
    """Messages, replies, task notes and own answers are read by agents and shown on the board: a password, key or token in one is refused,
    here as well as in the page (the page checks first so it is never sent). An agent is told what to do instead."""
    if redact.looks_like_credential(text):
        raise ValidationError(redact.CREDENTIAL_REFUSAL if _actor(actor) == "founder" else AGENT_CREDENTIAL_REFUSAL)


def _refuse_waiting(actor, *words) -> None:
    """What an agent's task waits for, and why it was put off, stand on the card and in the history like a note. The human's page has no
    box for either: it only puts back what was there."""
    if _actor(actor) != "founder":
        for text in words:
            _refuse_credential(text, actor)


def name_in_note(actor) -> str:
    """An agent's name as it stands in a note. One that looks like a key is cut short there (the history has it whole): else the line it
    signs is refused, and the human could not save the note again."""
    if not redact.looks_like_credential(actor):
        return actor
    cut = actor[:12] + "…"
    return "an agent" if redact.looks_like_credential(cut) else cut


def is_approval(a) -> bool:
    """An answer that is a decision on an approve step (a dict) rather than a list of chosen options."""
    return isinstance(a, dict)


SEEN_FIELDS = redact.SEEN_FIELDS
STAGE_PREFIX = ".ftask-backup-"       # the private folder a backup is put together in


def shown_step(steps, index, seen, kind) -> dict:
    """The step a click is about. `kind` is the field that makes it that kind of step (`choices`, `approve`). When the page
    showed one and it is no longer there (an agent removed it or put another kind in its place), that is a changed step too."""
    step = steps[index] if 0 <= index < len(steps) else None
    if seen is not None and (step is None or not step.get(kind)):
        raise StepChanged(f"the agent replaced or removed step {index + 1} after you opened it, so nothing was saved")
    if step is None:
        raise ValidationError(f"step index {index} out of range (task has {len(steps)} steps)")
    if step.get(kind):
        _check_seen(step, seen, index)
    return step


def _check_seen(step, seen, index) -> None:
    """`seen` is the step as the page showed it. A click is about what was on the screen, so a step that differs in any of
    SEEN_FIELDS (an agent changed it meanwhile) is refused and nothing is recorded. On air it is {"rev": redact.step_rev}.
    None: the caller showed nothing."""
    if seen is None:
        return
    if not isinstance(seen, dict):
        raise ValidationError("seen must be an object")
    same = seen["rev"] == redact.step_rev(step) if "rev" in seen else all(seen.get(k) == step.get(k) for k in SEEN_FIELDS)
    if not same:
        raise StepChanged(f"the agent changed step {index + 1} after you opened it, so nothing was saved: read it again, then decide")


STEP_GONE = "the agent changed or took away the step you chose it for. Read the steps as they are now, then attach it again where it belongs"
RELOAD = ". If it says this again, reload the page first"


def twins(steps) -> set:
    """The numbers (from 0) of the steps that ask for a file and that another one asks the same as, but for small words (_LOOSE_WORDS) and signs."""
    ups = [i for i, s in enumerate(steps) if s.get("upload")]
    if len(ups) < 2:
        return set()
    words = lambda s: [w for w in re.findall(r"\w+", " ".join(_plain_words(s)).casefold()) if w not in _LOOSE_WORDS]
    asks = {i: json.dumps([words(steps[i]), _wants(steps[i])]) for i in ups}
    every = list(asks.values())
    return {i for i in ups if every.count(asks[i]) > 1}


def step_since(before, steps, index) -> int:
    """Where step `index` of `before` is in `steps`, for a file that was on its way meanwhile: it goes where a file that was there already
    goes (_human_file_places), and is refused where that one would go under Files. One of several that ask the same is told from the others by the
    steps around it alone, above or below, so there any change refuses it."""
    if before == steps:
        return index
    at = _human_file_places(before, steps)[index]
    if at is None or not steps[at].get("upload") or index in twins(before) or at in twins(steps):
        raise StepChanged(STEP_GONE)
    return at


def marked_step(steps, mark) -> int:
    """Where the step is now that the page showed with this `mark`: redact.step_mark, then which of how many the same it was on the
    screen (".1.2": the first of two). The same step, as long as there are as many of them; else the one step that has its words,
    when nothing that it asks for changed (the page leaves the words out when another step had them too). An
    agent can put a step in above, or another in its place, before the file sets out. A step that has twins comes with the mark of the whole
    list (redact.list_mark) at the end: they are told apart by the steps around them ("For Martin", "For Marvin"), so not one of those may have changed."""
    mark, k, n, *among = mark.split(".")
    marks = [redact.step_mark(s) if s.get("upload") else "" for s in steps]
    same = [i for i, m in enumerate(marks) if m[:16] == mark[:16]]
    if same and len(same) == int(n) and 1 <= int(k) <= int(n):
        found = [same[int(k) - 1]]
    else:
        found = [] if same else [i for i, m in enumerate(marks) if mark[16:] and m[16:] == mark[16:]]
    if len(found) == 1 and among == ([redact.list_mark(steps)] if found[0] in twins(steps) else []):
        return found[0]
    raise StepChanged(STEP_GONE if among or not found else STEP_GONE + RELOAD)


def add_to_note(old, words, instead=None, known=False) -> str:
    """The stored note with `words` on a line of their own. When it still ends with `instead` (what this box stored a moment ago, and the
    human has changed since), they take its place. `known`: the board knows that this box did store it, so also when something was written below it."""
    if old and instead and instead.strip():
        words, instead, end = words.strip(), instead.strip(), old.rstrip()
        if end.lstrip() == instead or end.endswith("\n" + instead):
            return (end[:-len(instead)] + words).rstrip()      # no words: they took them back
        at = ("\n" + old + "\n").rfind("\n" + instead + "\n") if known else -1
        if at >= 0:
            above, below = old[:at], old[at + len(instead):]
            return above + words + below if words else "\n".join(x for x in (above.rstrip("\n"), below.removeprefix("\n")) if x)
    if not old or not words.strip():
        return old or words.strip()
    return old + "\n" + words.strip()


def merge_note(base, now_, saved, sent=(), out=(), known=False) -> str:
    """The note to store when the human saves `saved` from a box that showed `base`, and the stored note has become `now_`
    meanwhile (an agent, or their other device). Line by line: what was taken out of the note meanwhile goes unless they changed
    it, and what was added stays, below their words. `sent`: what this box sent before without hearing back; it may be stored or
    not, but its lines are their own earlier words, never somebody else's addition. `out`: the lines that those saves were the last
    to take out. `known`: which of those saves are stored is known, so every other line that went was taken out by another."""
    if base is None or base == now_:
        return saved
    lines = lambda *texts: {x.strip() for t in texts for x in t.split("\n")} - {""}
    was, is_, mine, own = lines(base), lines(now_), lines(saved), lines(*sent)
    gone = (was - is_) - set(out)            # a line they left out themselves was not taken out by another
    if sent and not known:
        gone &= own
    kept = "\n".join(x for x in saved.split("\n") if x.strip() not in gone).strip()
    added = "\n".join(x for x in now_.split("\n") if x.strip() in is_ - was - mine - own).strip()
    return "\n\n".join(x for x in (kept, added) if x) if added or kept != saved.strip() else saved


def _approve_same(old, new) -> bool:
    """The human's decision is about this exact content: the step's text, the text to approve, who it goes to, the subject,
    and not before when. A later time is still within what they approved; an earlier one, or none, is not."""
    before, after = old.get("not_before"), new.get("not_before")     # both UTC in one format, so they compare as text
    if before and (not after or after < before):
        return False
    return _same_text(old, new)


def _same_text(old, new) -> bool:
    return bool(new.get("approve")) and all(old.get(k) == new.get(k) for k in ("text", "value", "link", "to", "subject"))


def _text_mark(step) -> str:
    """Which text a decision was on: its wording, link, recipient, subject and the agent's words, as one hash for the history."""
    return text_sha256(json.dumps([step.get(k) or None for k in ("text", "value", "link", "to", "subject")], ensure_ascii=False))


def _stale_note(a, at, why=None, same=False, used=False) -> dict:
    """What takes the place of the decision `a` when it no longer counts. Their own version of the text stays in it as `words`
    (never `text`: nothing may send it), so that the board can show it again; not one that was sent already. `same`: the text they
    wrote it for is still the one they are asked to approve. `seq` is the decision's, so the board knows which words these are."""
    note = {"decision": "stale", "was": a.get("decision"), "at": at}
    if why:
        note["why"] = why
    if a.get("decision") == "changed" and a.get("text") and not used:
        note.update(words=a["text"], same=same, seq=a.get("seq"))
    elif _with_words(a.get("earlier")) and not used:      # they decided otherwise since: still there, but beside the box
        note.update(words=a["earlier"]["words"], same=False, seq=a["earlier"].get("seq"))
    return note


def _with_words(a) -> bool:
    return is_approval(a) and a.get("decision") == "stale" and bool(a.get("words"))


def _place_words(old_steps, notes, new_steps) -> dict:
    """Where their own versions go when the steps change: {old index: new index}. `notes`: the old indexes that have one. The very same
    text comes first, at its place or at another; then the step it became (same wording and recipient, its old place, or the only text
    left), where it is shown as approved for the earlier version. Never at a place that is another old text's. Without a text to
    approve that it can belong to, it goes nowhere."""
    places, to = [j for j, s in enumerate(new_steps) if s.get("approve")], {}
    own = {j for j in places if j < len(old_steps) and _same_text(old_steps[j], new_steps[j])}
    for i in notes:
        at = [i] if i in own else [j for j in places if j not in own and j not in to.values() and _same_text(old_steps[i], new_steps[j])]
        if at:
            to[i] = at[0]
    left = [i for i in notes if i not in to]
    free = [j for j in places if j not in own and j not in to.values() and not any(_same_text(s, new_steps[j]) for s in old_steps)]
    kind = lambda s: [s.get(k) for k in ("text", "to", "subject")]
    changed = [k for k, s in enumerate(old_steps) if s.get("approve") and not any(_same_text(s, n) for n in new_steps)]
    for i in left:
        was, now_ = [k for k in changed if kind(old_steps[k]) == kind(old_steps[i])], [j for j in free if kind(new_steps[j]) == kind(old_steps[i])]
        at = now_[was.index(i)] if i in was and len(was) == len(now_) else i if i in now_ else now_[0] if now_ else None     # several alike: in their order
        if at is not None and at not in to.values():
            to[i] = at
    for i in left:
        if i not in to and i in free and i not in to.values():
            to[i] = i
    left, free = [i for i in left if i not in to], [j for j in free if j not in to.values()]
    if len(left) == len(free) == 1:
        to[left[0]] = free[0]
    return to


def _questions(steps) -> list:
    """What the steps ask the human for (an answer, an approval, a file), each as one string. A change to any part of it is another
    question: it is also what clears the answer they gave (_carry_answers)."""
    return [q for q in map(_question, steps or []) if q]


def _question(s) -> str:
    """One step as the question it is, or "" when it asks for nothing. For a file: also which file (label, accept)."""
    if not isinstance(s, dict) or not (s.get("choices") or s.get("approve") or s.get("upload")):
        return ""
    return json.dumps([s.get(k) for k in ("text", "value", "link", "choices", "multi", "approve", "upload", "to", "subject", "label", "accept")], ensure_ascii=False)


def _asked_again(old_steps, old_answers, new_steps, new_answers) -> bool:
    """Is a question open now, word for word, that was not open before the change: one they had answered, whose answer went with the
    change (another number of steps resets every answer)? Counted, so that the same question twice, one of them answered, is no news."""
    def waiting(steps, answers):
        return [q for i, q in enumerate(map(_question, steps or []))
                if q and (i not in answers or (is_approval(answers[i]) and answers[i].get("decision") == "stale"))]
    left = waiting(old_steps, old_answers)
    for q in waiting(new_steps, new_answers):
        if q in left:
            left.remove(q)
        else:
            return True
    return False


def _asks_more(old_steps, new_steps) -> bool:
    """Do the new steps ask for anything the old ones did not, or for the same thing once more?"""
    left = _questions(old_steps)
    for q in _questions(new_steps):
        if q in left:
            left.remove(q)
        else:
            return True
    return False


def _carry_answers(old_steps, old_answers, old_done, new_steps, used=()):
    """What survives when an agent re-adds a task with different steps: (answers, ticked indexes, approvals cleared).

    Question answers: exactly as before (kept only while the step count is the same and that step's text, value, link and choices
    are unchanged; a different number of steps resets every tick and answer). An approval is kept while its approve step is
    unchanged at the same position (also when steps were added elsewhere); if its text, value, link, to or subject changed, or
    not_before was removed or moved earlier, it is replaced by a note {"decision": "stale", "was": ...} (the board then
    says to approve again) and its tick goes. Adding not_before or moving it later keeps the approval. The note holds the version
    they wrote themselves (_stale_note; `used`: the indexes of texts that were sent), and goes with its step to another place."""
    same_count = len(new_steps) == len(old_steps)
    answers, cleared, moved = {}, [], {}
    notes = {i: a if a.get("decision") == "stale" else _stale_note(a, now(), None, True, i in used) for i, a in old_answers.items() if is_approval(a)}
    place = _place_words(old_steps, [i for i, n in notes.items() if _with_words(n)], new_steps)
    for i, a in old_answers.items():
        to = place.get(i, i)
        if to != i:
            note = dict(notes[i], same=notes[i]["same"] and _same_text(old_steps[i], new_steps[to]))
            if a.get("decision") != "stale":
                cleared.append(to + 1)
                if _same_text(old_steps[i], new_steps[to]):
                    note["why"] = "moved"
            moved[to] = note if note["words"] != new_steps[to].get("value") else {k: v for k, v in note.items() if k not in ("words", "same", "seq")}
            continue
        if i >= len(new_steps):
            continue
        new = new_steps[i]
        if is_approval(a):
            if not new.get("approve"):
                continue
            same = _same_text(old_steps[i], new)
            if a.get("decision") == "stale":
                answers[i] = {**a, "same": a.get("same", False) and same} if a.get("words") else a
            elif _approve_same(old_steps[i], new):
                answers[i] = a
            else:                                  # only the send time moved: the board says so
                answers[i] = _stale_note(a, now(), "time" if same else None, same, i in used)
                cleared.append(i + 1)
            if _with_words(answers[i]) and (i not in place or answers[i]["words"] == new.get("value")):      # another text is here now, or the agent took their version over: it is in the box
                answers[i] = {k: v for k, v in answers[i].items() if k not in ("words", "same", "seq")}
        elif same_count and all(new.get(k) == old_steps[i].get(k) for k in ("text", "value", "link", "choices")):
            answers[i] = a
    answers.update(moved)
    live = lambda a: not (is_approval(a) and a.get("decision") == "stale")
    if same_count:
        at = _file_places(old_steps, new_steps)      # the tick of a step that asks for a file goes when the file does
        done = [i for i in old_done if i < len(new_steps) and i not in moved and (at.get(i) == i or not (old_steps[i].get("upload") or new_steps[i].get("upload"))) and all(new_steps[i].get(k) == old_steps[i].get(k) for k in ("text", "label")) and (i not in old_answers or (i in answers and live(answers[i])))]
    else:
        done = sorted(i for i, a in answers.items() if is_approval(a) and live(a))
    return answers, done, sorted(set(cleared))


_SMALL_WORDS = frozenset("the an of your please".split())
_LOOSE_WORDS = _SMALL_WORDS | frozenset("a this that now first".split())      # for a file of the agent's own
_AROUND = ".,;:!?()[]{}\"\u201c\u201d\u201e\u00ab\u00bb'"


def _plain_words(step) -> list:
    """The words of a step and its label in their order, without small words, capitals and the signs around a word. Everything else
    counts: Martin is not Marvin, "not signed" is not "signed", "plan A" is not "plan", An is a name, 6' is not 6", and an accent or a
    vowel sign can be all that tells two names apart."""
    text = unicodedata.normalize("NFC", f"{step['text']} {step.get('label') or ''}").replace("\u2019", "'")
    words = [w if re.search(r"\d['\"]|^[.,]\d", w) else w.strip(_AROUND) or w for w in text.split()]
    small = lambda i, w: w in _SMALL_WORDS or i == 0 and w in ("The", "Your", "Please")      # NOW TV, An Nguyen
    return [w.lower() for i, w in enumerate(words) if not small(i, w) and w not in ("-", "\u2013", "\u2014")] or [text]


def _wants(step) -> list:
    """What a step that asks for a file asks for besides its words, as the question it is (_question): another invoice number to copy, another
    page, other options or another sort of file is another request."""
    return [step.get(k) for k in ("value", "link", "choices")] + [sorted(re.split(r"[\s,]+", step.get("accept") or ""))] if step.get("upload") else []


def _human_file_places(old_steps, new_steps, keep=()) -> dict:
    """_file_places for what the human gave: only to a step that asks for the same thing. Steps that differ in small words alone are the same.
    One of its kind is found wherever it is, whatever stands above it. Of several the same, only what stands above can tell which is which
    ("For Martin", "For Marvin"): all that stood above the old one is right above the new one (more was put on top), or all above the new one
    stood right above the old one (whole parts before it went, each ending in the same step). One of those
    has to be the only one of its kind, before and now, and what was put on top may not be a name that stood below, nor any when fewer are
    left; or else everything from the old one down has to be as it was, with as many of them. More alike above goes first; no single best one: not sure.
    After that the only step with the same words, when just something else about it changed."""
    ids = {}
    rest = lambda s: {k: v for k, v in s.items() if k not in ("text", "label", "accept")}
    was, is_ = [[ids.setdefault(json.dumps([_plain_words(s), _wants(s), rest(s)], sort_keys=True), len(ids)) for s in steps] for steps in (old_steps, new_steps)]
    to = {i: i for i in keep}
    alike = [[0] * (len(is_) + 1) for _ in range(len(was) + 1)]      # how many steps right above i and j are the same
    for i, x in enumerate(was):
        for j, y in enumerate(is_):
            alike[i + 1][j + 1] = alike[i][j] + 1 if x == y else 0
    once = {x for x in was if was.count(x) == is_.count(x) == 1}
    for k in dict.fromkeys(was):
        a, b = [i for i, x in enumerate(was) if x == k and i not in to], [j for j, x in enumerate(is_) if x == k and j not in to.values()]
        if was.count(k) == is_.count(k) == 1:
            to.update(zip(a, b))
            continue
        fits = {}
        for i in a:
            for j in b:
                same = alike[i][j]
                top = is_[:j - same]
                top = top[len(top) - top[::-1].index(k):] if k in top else top      # what was put on top of it, back to the one before that is the same
                whole = same == i or same == j and same and was[i - same - 1] == k
                other = same == i and top and (is_.count(k) < was.count(k) or set(top) & set(was[i + 1:]))
                if whole and (i == j == same or was[i:] == is_[j:] and was.count(k) == is_.count(k) or not other and any(x in once for x in was[i - same:i])):
                    fits.setdefault((same, same == i == j), []).append((i, j))
        unsure_old, unsure_new = set(), set()
        for score in sorted(fits, reverse=True):
            here = [(i, j) for i, j in fits[score] if not {i} & (unsure_old | to.keys()) and not {j} & (unsure_new | set(to.values()))]
            olds, news = [i for i, _ in here], [j for _, j in here]
            for i, j in here:
                if olds.count(i) == news.count(j) == 1:
                    to[i] = j
                else:
                    unsure_old.add(i)
                    unsure_new.add(j)
    before, after = [_plain_words(s) for s in old_steps], [_plain_words(s) for s in new_steps]
    for i, w in enumerate(before):
        if i not in to and before.count(w) == after.count(w) == 1:
            j = after.index(w)
            o, s = old_steps[i], new_steps[j]
            plain = not any(s.get(k) for k in ("upload", "approve", "choices", "login", "secret")) and o.get("value") == s.get("value")      # asks for nothing any more
            if j not in to.values() and (plain or _wants(o) == _wants(s)):
                to[i] = j
    return {i: to.get(i) for i in range(len(was))}


def _one_letter(a, b) -> bool:
    """A typing slip in a long word: one letter more, less or other, or two that changed places; not the first, and no digit. Only for the
    agent's own files: one letter can be another name, so nothing of the human's goes by it."""
    if min(len(a), len(b)) < 6 or abs(len(a) - len(b)) > 1 or a[0] != b[0] or any(ch.isdigit() for ch in a + b):
        return False
    k = next((i for i, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
    return a[k + 1:] == b[k + 1:] or a[k:] == b[k + 1:] or a[k + 1:] == b[k:] or (a[k:k + 2] == b[k:k + 2][::-1] and a[k + 2:] == b[k + 2:])


def _file_places(old_steps, new_steps, agent=False) -> dict:
    """Where the files of each step go when an agent sends the steps again: {old index: new index, or None: under Files on the task}.
    A human's file never stands for something it was not given for (_human_file_places): when unsure it goes under Files, and the card
    asks. The agent's own (`agent`): the very same step first (several the same: by the step above or below them, then in their order when
    as many are left), then the only step with its words, then the only one where a typing slip in them was put right (_one_letter), then
    the step that took the place of theirs, between the same steps or at the same number."""
    if not agent:
        return _human_file_places(old_steps, new_steps)
    n, m = len(old_steps), len(new_steps)
    to, words = {}, lambda s: (s["text"], s.get("label"))
    was, is_ = [[json.dumps(s, sort_keys=True) for s in steps] for steps in (old_steps, new_steps)]
    left = lambda: ([i for i in range(n) if i not in to], [j for j in range(m) if j not in to.values()])

    def pair(old, new, fits):                                 # those that fit each other and no other
        found = [(i, j) for i in old for j in new if fits(i, j)]
        a, b = [i for i, _ in found], [j for _, j in found]
        to.update((i, j) for i, j in found if a.count(i) == b.count(j) == 1)
    beside = lambda x, i, by: x[i + by] if 0 <= i + by < len(x) else None
    for k in dict.fromkeys(was):
        same = lambda: [[x for x in some if keys[x] == k] for some, keys in zip(left(), (was, is_))]
        for by in (-1, 1):
            pair(*same(), lambda i, j: beside(was, i, by) == beside(is_, j, by))
        a, b = same()
        to.update(zip(a, b) if len(a) == len(b) else [(i, i) for i in a if i in b])
    before, after = [words(s) for s in old_steps], [words(s) for s in new_steps]
    pair(*left(), lambda i, j: before[i] == after[j] and before.count(before[i]) == after.count(before[i]) == 1)
    sort = lambda s: (bool(s.get("upload")), bool(s.get("approve")), *((s.get(k) or {}).get("name") for k in ("login", "secret")))
    old, new = [sort(s) for s in old_steps], [sort(s) for s in new_steps]
    loose = lambda s: list(dict.fromkeys(w for w in re.findall(r"\w+", f"{s['text']} {s.get('label') or ''}".casefold()) if w not in _LOOSE_WORDS))
    before, after = [loose(s) for s in old_steps], [loose(s) for s in new_steps]
    pair(*left(), lambda i, j: old[i] == new[j] and before[i] and before[i] == after[j])
    names = [{w.casefold() for s in steps for w in re.findall(r"\w+", f"{s['text']} {s.get('label') or ''}") if w != w.lower()} for steps in (old_steps, new_steps)]
    still = {w for ws in after for w in ws}      # a slip that was put right is gone; a contract that is still there is not a contact
    slip = lambda x, y: x == y or x not in still and x not in names[0] and y not in names[1] and _one_letter(x, y)      # a word with a capital can be a name
    pair(*left(), lambda i, j: old[i] == new[j] and before[i] and len(before[i]) == len(after[j]) and all(map(slip, before[i], after[j])))
    gaps, a, b = {}, *left()
    for side, some, at, sorts in ((0, a, dict(to), old), (1, b, {j: j for j in to.values()}, new)):
        for i in some:
            above, below = max((x for x in at if x < i), default=None), min((x for x in at if x > i), default=None)
            gaps.setdefault((at.get(above), at.get(below), sorts[i]), ([], []))[side].append(i)
    for a, b in gaps.values():
        if len(a) == len(b):
            to.update(zip(a, b))
    a, b = left()
    to.update((i, i) for i in a if i in b and old[i] == new[i])
    return {i: to.get(i) for i in range(n)}


_BLANK = "\u115f\u1160\u2800\u3164\uffa0"                  # letters and signs that draw nothing


def _actor(actor):
    """The name an event is stored under. One with nothing in it that can be seen counts as none."""
    actor = str(actor or "cli")
    if _CTRL.search(actor) or _SURROGATE.search(actor) or "\n" in actor:
        raise ValidationError("the --by label contains control characters")
    actor = actor.strip()[: LIMITS["created_by"]]
    return actor if any(unicodedata.category(ch)[0] in "LNPS" and ch not in _BLANK for ch in actor) else "cli"


# --------------------------------------------------------------------------
# row <-> dict
# --------------------------------------------------------------------------

def row_to_task(r: sqlite3.Row) -> dict:
    return {
        "id": r["id"],
        "key": r["key"],
        "project": r["project"],
        "title": r["title"],
        "why": r["why"],
        "minutes": r["minutes"],
        "priority": r["priority"],
        "status": r["status"],
        "waiting_on": r["waiting_on"],
        "steps": json.loads(r["steps"]),
        "steps_done": json.loads(r["steps_done"]),
        "answers": {int(k): v for k, v in json.loads(r["answers"]).items()},
        "note": r["note"],
        "note_at": r["note_at"],
        "created_by": r["created_by"],
        "created_at": r["created_at"],
        "updated_at": r["updated_at"],
        "done_at": r["done_at"],
        "notify_cmd": r["notify_cmd"],
        "upload": bool(r["upload"]),
        "accept": r["accept"],
        "upload_label": r["upload_label"],
        "line": r["line"],
        "kind": r["kind"],
        "tried": r["tried"] if "tried" in r.keys() else "",
        "call_windows": json.loads(r["call_windows"]) if "call_windows" in r.keys() else [],
        "lane": r["lane"] if "lane" in r.keys() else None,
        "size": r["size"] if "size" in r.keys() else None,
        "claimed_by": r["claimed_by"] if "claimed_by" in r.keys() else "",
        "claim_until": r["claim_until"] if "claim_until" in r.keys() else None,
        "defers": r["defers"] if "defers" in r.keys() else 0,
        "defer_reason": r["defer_reason"] if "defer_reason" in r.keys() else "",
    }


def row_to_event(r: sqlite3.Row) -> dict:
    d = {
        "seq": r["seq"],
        "task_id": r["task_id"],
        "at": r["at"],
        "actor": r["actor"],
        "kind": r["kind"],
        "detail": json.loads(r["detail"]),
    }
    keys = r.keys()
    for extra in ("task_key", "task_title", "task_project"):
        if extra in keys:
            d[extra] = r[extra]
    return d


VIA: contextvars.ContextVar = contextvars.ContextVar("ftask_via", default=None)


AGENT_SESSION: contextvars.ContextVar = contextvars.ContextVar("ftask_agent_session", default=None)     # set where one process serves several agents


def agent_session() -> str:
    """What tells this agent from another that goes by the same name: the id of its session, "" when it has none. It is kept in the
    `session` column of its events, which no event, task or `taken` that is read back includes."""
    said = AGENT_SESSION.get()
    return said if said is not None else next((os.environ[k] for k in ("FTASK_SESSION", "CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID") if os.environ.get(k)), "")


def _event(conn, task_id, actor, kind, detail=None, at=None):
    detail = dict(detail or {})
    if VIA.get() and _actor(actor) == "founder":
        detail["via"] = VIA.get()
    who = _actor(actor)
    session = None if who == "founder" else (agent_session() or None)
    cur = conn.execute(
        "INSERT INTO events(task_id, at, actor, kind, detail, session) VALUES (?,?,?,?,?,?)",
        (task_id, at or now(), who, kind, json.dumps(detail, ensure_ascii=False), session),
    )
    if who != "founder" and kind not in ("claimed", "released", "seen", "delivered"):
        # heartbeat: the claim holder working on its task keeps the claim (a lapsed claim returns the task to the queue)
        until = _iso_utc(datetime.now(timezone.utc) + timedelta(minutes=CLAIM_HEARTBEAT_MIN))
        conn.execute("UPDATE tasks SET claim_until=? WHERE id=? AND claimed_by=? AND claimed_by!='' "
                     "AND claim_until IS NOT NULL AND claim_until<?", (until, task_id, who, until))
    if getattr(conn, "new_events", None) is not None:
        conn.new_events.append(cur.lastrowid)
    return cur.lastrowid


def _parse_at(at):
    try:
        return _from_iso(str(at)).astimezone(timezone.utc)
    except (TypeError, ValueError):
        return None


OPEN_MIN_GAP_S = 60  # at most one "card opened" read event per task per this many seconds
SINGLE_EVENT_S = 60  # time_spent: one isolated human event counts as this long
STATS_BY = ("line", "kind", "project", "role")


def time_spent(events, cap_seconds=300) -> int:
    """Estimated active seconds the human spent on ONE task, from their own events on it.

    The rule: take the events whose actor is `founder`, the stored name for the human (everything an agent, a hook or the CLI recorded is ignored), sort
    them by time (the order of the list does not matter), and add up the gaps between consecutive events, each gap
    counted as at most `cap_seconds` (default 300: a longer gap means they walked away, so only the first five minutes
    are theirs). A single isolated event counts as 60 seconds (they must have looked at it for a moment); no human
    events count as 0. Events with an unreadable time are skipped. Two events at the very same instant give 0 for
    that gap. This is an estimate of attention, not a stopwatch: time reading before the first event is not seen,
    except through the `read` event the board records when a task is opened.

    `events`: dicts with `at` (ISO-8601, as the events table stores it) and `actor`. Returns whole seconds."""
    times = sorted(t for t in (_parse_at(e.get("at")) for e in events if e.get("actor") == "founder") if t is not None)
    if not times:
        return 0
    if len(times) == 1:
        return SINGLE_EVENT_S
    total = sum(min((b - a).total_seconds(), cap_seconds) for a, b in zip(times, times[1:]))
    return int(round(total))


def attribute_time(events, cap_seconds=300) -> dict:
    """The human's active seconds per task, from ONE timeline of their events across every task: {task_id: seconds}.

    Why one timeline: they work through many tasks in one sitting, so summing `time_spent` task by task counts the same
    minutes once for every task they had open. Here every
    second of their day is counted at most once. The rule: sort their events (actor `founder`, readable `at`, a `task_id`)
    by time and look at each gap between consecutive events:
      - a gap of at most `cap_seconds` is credited to the task of the event that ends it (they were working towards it);
      - a longer gap between two events on the SAME task counts `cap_seconds` for it (they read on, then walked away:
        the `time_spent` rule);
      - a longer gap that ends on a different task counts nothing (a new sitting).
    A task they touched that ends up with no time (an isolated event) counts SINGLE_EVENT_S, as in `time_spent`. So one
    task alone gives exactly `time_spent`; across tasks a minute of their day is counted once, not once per open task."""
    evs = sorted((t, e["task_id"]) for e in events if e.get("actor") == "founder" and e.get("task_id")
                 for t in [_parse_at(e.get("at"))] if t is not None)
    out, prev = {}, None
    for when, tid in evs:
        add = 0
        if prev is not None:
            gap = (when - prev[0]).total_seconds()
            add = gap if gap <= cap_seconds else (cap_seconds if prev[1] == tid else 0)
        out[tid] = out.get(tid, 0) + add
        prev = (when, tid)
    return {k: int(round(v)) or SINGLE_EVENT_S for k, v in out.items()}


# A `note-same` is only a mark (set_note), of a save the page may have tried again by itself: nothing the human did.
_DID = "actor='founder' AND kind!='note-same'"


def _founder_timeline(c, lo=None, hi=None) -> list:
    """Every human event (optionally lo <= at < hi, ISO strings), as dicts for attribute_time."""
    q, args = "SELECT task_id, at, actor FROM events WHERE " + _DID, []
    if lo:
        q += " AND at >= ?"; args.append(lo)
    if hi:
        q += " AND at < ?"; args.append(hi)
    return [{"task_id": r["task_id"], "at": r["at"], "actor": r["actor"]} for r in c.execute(q + " ORDER BY seq", args)]


def is_agent_task(t: dict) -> bool:
    """A task that is the agents' own bookkeeping, not the human's work (names from settings.py). The page hides these
    from To do and Waiting; it is sent the answer with every task (sides)."""
    return settings.is_agent_task(t)


def sides(t: dict, s: dict = None) -> dict:
    """Whose a task is, for the page: worked out here, from the real key, because on air the page gets no keys (redact.py).
    `s`: the settings (settings.get), read once by a caller with many tasks: each reading asks the disk whether the file changed."""
    s = s or settings.get()
    return {"agents_own": settings.is_agent_task(t, s), "is_ask": (t.get("key") or "").startswith(s["ask_key_prefix"])}


def _came_due(c, task_id) -> bool:
    """True when the task's last status change was waiting -> open (it came due, the tracker or watcher reopened it)."""
    r = c.execute("SELECT kind, detail FROM events WHERE task_id=? AND kind IN ('reopened','waiting','done','cancelled',"
                  "'created') ORDER BY seq DESC LIMIT 1", (task_id,)).fetchone()
    if not r or r["kind"] != "reopened":
        return False
    try:
        return json.loads(r["detail"] or "{}").get("from") == "waiting"
    except ValueError:
        return False


def _defer_check(c, t, old_status, new_status, new_waiting, actor, reason=None):
    """Parking an agent task again after it came due, or after an agent claimed it, is a defer: count it, keep the reason, and refuse the 4th defer of
    a chore (DEFER_CAP). Returns None (not a defer) or {"sets": {...}, "detail": {...}}. The human is never refused."""
    if not (old_status == "open" and new_status == "waiting" and is_agent_task({**t, "waiting_on": new_waiting})):
        return None
    # it came due (reopened from a date) or an agent took it from the queue (claimed): parking it again is a defer
    if not (t.get("claimed_by") or _came_due(c, t["id"])):
        return None
    n = int(t.get("defers") or 0)
    size = t.get("size") or "chore"
    reason = (reason or "").strip() or (new_waiting or "").strip()
    if size == "chore" and n >= DEFER_CAP and _actor(actor) != "founder":
        ref = t.get("key") or t["id"]
        raise ValidationError(DEFER_REFUSED.format(ref=ref, n=n, nth=_ordinal(n + 1),
                                                   reason=(t.get("defer_reason") or "none given")[:200]))
    return {"sets": {"defers": n + 1, "defer_reason": reason[: LIMITS["defer_reason"]]},
            "detail": {"defer": n + 1, "reason": reason[:300]}}


def _ordinal(n):
    return {1: "1st", 2: "2nd", 3: "3rd"}.get(n, f"{n}th")


def _alert(task, db_path) -> None:
    """The phone alert of an alerts.json written by hand, for a new urgent human task (see alerts.py; switched on on the board, the board
    tells the phone itself). Off without the file. Never raises."""
    try:
        from . import alerts
        from . import hooks
        r = alerts.send(task, db_path)
        if r not in ("off", "skip", "board"):
            with open(hooks.log_path(db_path), "a", encoding="utf-8") as f:
                f.write(f"{now()} alert {task.get('id')}: {r}\n")
    except Exception:  # noqa: BLE001
        pass


def _notes_came(rows, marks, sent=None, base=None) -> tuple:
    """Those of these notes that arrived with one of these marks: {mark: the lines it added}, and the lines that they were the last to take out.
    What any other save has touched since (their other device's, an agent's) is not among them. `sent`: {mark: what the box said}, `base`: what it
    showed at first: a line that went from the box counts as taken out also when somebody else had taken it out of the note before."""
    lines = lambda text: {x.strip() for x in (text or "").split("\n")}  # noqa: E731
    marks, sent = list(marks), sent or {}
    came, out, box, at = {}, set(), lines(base), 0       # `box`: the lines that were in the box since the last save that came
    for r in rows:
        d = json.loads(r["detail"])
        was, is_ = lines(d.get("previous")), lines(d.get("note"))
        mine = d.get("once") and d["once"] in marks
        if mine:
            came[d["once"]] = "\n".join(x.strip() for x in (d.get("note") or "").split("\n") if x.strip() not in was)
            n = marks.index(d["once"])
            if sent.get(d["once"]) is not None:
                says = lines(sent[d["once"]])
                out |= box.union(*(lines(sent.get(m)) for m in marks[at:n])) - says
                box, at = says, n + 1
        if r["kind"] == "note":      # a `note-same` says nothing of the note
            out = (out | was) - is_ if mine else out - was - is_
    return came, out


def _founder_events(c, task_ids) -> dict:
    """{task_id: [{"at", "actor", "kind"}...]} of the human's events on these tasks (agent events are not loaded)."""
    out = {}
    wanted = set(task_ids)
    if not wanted:
        return out
    if len(wanted) == 1:
        q, args = "SELECT task_id, at, actor, kind FROM events WHERE task_id=? AND " + _DID + " ORDER BY seq", list(wanted)
    else:
        q, args = "SELECT task_id, at, actor, kind FROM events WHERE " + _DID + " ORDER BY seq", []
    for r in c.execute(q, args):
        if r["task_id"] in wanted:
            out.setdefault(r["task_id"], []).append({"at": r["at"], "actor": r["actor"], "kind": r["kind"]})
    return out


def _new_id(conn) -> str:
    for _ in range(100):
        cand = "".join(random.choice(ID_ALPHABET) for _ in range(ID_LEN))
        if not conn.execute("SELECT 1 FROM tasks WHERE id=?", (cand,)).fetchone():
            return cand
    raise FtaskError("could not allocate a task id")


# --------------------------------------------------------------------------
# lookup
# --------------------------------------------------------------------------

def resolve(conn, ref: str) -> sqlite3.Row:
    """Find a task by id, then exact key, then unique id prefix."""
    ref = (ref or "").strip()
    if not ref:
        raise ValidationError("task id or key required")
    r = conn.execute("SELECT * FROM tasks WHERE id=?", (ref,)).fetchone()
    if r:
        return r
    r = conn.execute("SELECT * FROM tasks WHERE key=?", (ref,)).fetchone()
    if r:
        return r
    like = ref.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    rows = conn.execute("SELECT * FROM tasks WHERE id LIKE ? ESCAPE '\\' LIMIT 5", (like,)).fetchall()
    if len(rows) == 1 and len(ref) >= 3:
        return rows[0]
    if len(rows) > 1:
        raise Ambiguous(f"{ref!r} matches several tasks: " + ", ".join(r["id"] for r in rows))
    raise NotFound(f"no task with id or key {ref!r}")


# --------------------------------------------------------------------------
# files
# --------------------------------------------------------------------------

def file_to_dict(r, root: Path, task_key=None) -> dict:
    step_index = r["step_index"]
    return {
        "id": r["id"],
        "task_id": r["task_id"],
        "task_key": task_key,
        "step_index": step_index,
        "step": None if step_index is None else step_index + 1,
        "direction": r["direction"],
        "label": r["label"],
        "name": r["name"],
        "path": str(root / r["stored_path"]),
        "size": r["size"],
        "sha256": r["sha256"],
        "mime": r["mime"],
        "uploaded_by": r["uploaded_by"],
        "created_at": r["created_at"],
    }


def _root(c) -> Path:
    return fs.files_root(c.db_path)


CHAT_KINDS = ("message", "reply", "read")
# events that move the status of the human's chat messages: the push hook recording where a
# message went (`delivered`, or `routed` for an ask), an agent reading the task (`seen`, written by `ftask show`), an agent
# answering (`reply`, `handled`)
STATUS_KINDS = ("delivered", "routed", "seen", "handled")
DELIVERED_HOWS = ("pushed", "opened", "held", "opening", "busy", "responder", "queued")
FINAL_HOWS = ("pushed", "opened")   # it is in an agent's window: a later `held` or `queued` mark never undoes that


ASK_QUIET_S = 90 * 60           # an open ask with no word from its agent for this long is chased again


TAKEN_S = 15 * 60               # an agent that took a task and gave no sign of life on it for this long no longer keeps it from others
TAKEN_STEP = 110


NO_READERS = ("board/", "tracker/", "watch/")            # the board and scripts that only read: what they look at is not read by an agent


def _same_agent(session, name, other_session, other_name) -> bool:
    """By the session when either of the two has one, else by the name."""
    return session == other_session if session or other_session else name == other_name


def _taken(c, task_id):
    """Who has started on a task (Store.take), or None: nobody, it was closed since, or that agent has confirmed it (handled).
    Only what that same agent did counts as its sign of life, its answer or its end; `replied`: it has written to the human since."""
    r = c.execute("SELECT seq, actor, detail, session FROM events WHERE task_id=? AND kind='taken' ORDER BY seq DESC LIMIT 1", (task_id,)).fetchone()
    if not r:
        return None
    at, replied = "", False
    for e in c.execute("SELECT at, actor, kind, session, detail FROM events WHERE task_id=? AND seq>=? ORDER BY seq", (task_id, r["seq"])):
        if e["kind"] in ("done", "cancelled") or (e["kind"] == "released" and json.loads(e["detail"] or "{}").get("take") == r["seq"]):
            return None
        if e["actor"] == "founder" or e["actor"].startswith("board/") or not _same_agent(e["session"] or "", e["actor"], r["session"] or "", r["actor"]):
            continue
        if e["kind"] == "handled":
            return None
        at, replied = max(at, e["at"]), replied or e["kind"] == "reply"
    return {"seq": r["seq"], "by": r["actor"], "session": r["session"] or "", "step": json.loads(r["detail"] or "{}").get("step", ""), "replied": replied,
            "age": max(0.0, (datetime.now(timezone.utc) - _parse_at(at)).total_seconds())}


def _taken_out(t):
    """As the board and other agents may see it: without the session."""
    return t and {k: v for k, v in t.items() if k not in ("session", "seq")}


def is_ask_key(key) -> bool:
    return (key or "").startswith(settings.ask_prefix())


# A chat that has outgrown its task is moved to an ask (Store.move_chat). Three events hold it, all written in that one transaction:
#   `moved` on the task {"ask", "nonce", "closed": did this end the task, "once": the mark of the words that went along (move_chat)}: agents' replies go to that ask from here on, until the task is opened again;
#   `carried` on the ask {"task", "start", "end", "upto"}: the ask shows what was said and attached on the task between those two event
#   numbers. It is read from the task, never copied, and nothing that is said on the task later can change what the ask shows. A file that an
#   agent replaces there later is handed to the ask as it was (`kept` on the ask {"file_id", "name"}: Store.ingest), under its own id and where it lies in the store;
#   `done` on the task by the board {"moved_to"}: not their Done.
# A reply that was sent to the task and forwarded has "for" (the task) as the first thing in its detail. It answers what was carried, not
# what they wrote in the ask since.
FORWARDED = "(e.kind='reply' AND e.detail LIKE '{\"for\": \"%')"


def _opened_again(kind, detail) -> bool:
    return kind in ("reopened", "waiting") and json.loads(detail or "{}").get("from") in CLOSED


def _moved(c, task_id):
    """{"ask", "nonce", "seq"} of the last move of this task's chat while it holds, else None: never moved, or the task was opened again."""
    r = c.execute("SELECT seq, detail FROM events WHERE task_id=? AND kind='moved' ORDER BY seq DESC LIMIT 1", (task_id,)).fetchone()
    if not r or any(_opened_again(e["kind"], e["detail"]) for e in c.execute(
            "SELECT kind, detail FROM events WHERE task_id=? AND seq>? AND kind IN ('reopened','waiting')", (task_id, r["seq"]))):
        return None
    return {**json.loads(r["detail"]), "seq": r["seq"]}


def _threads(c, task_ids=None, between=None) -> dict:
    """The chat on each task (or only on `task_ids`), from the events table: {task_id: {"thread": [...], "unread_replies": n, "moved_to"}}.

    thread = the human's messages and the agents' replies in time order ({seq, at, kind, by, text}); in an ask that carries on the chat of
    a task, first what was said there, marked "earlier".
    unread_replies = agent replies the human has not yet seen: those after their last message or `read` mark.
    moved_to = {"ask", "nonce", "closed", "once": the mark of the words that went along, if any} while this chat is carried on in an ask, else None.
    opened_by_human = the event with which they put it back in To do themselves, or 0: no news to them (the alerts in ui.html).
    Each human message also carries "status": {"delivered": {"at", "how"} or None, "seen": at or None,
    "answered": at or None}: where the push hook put it, when an agent first read the task after it, and when an agent
    first replied or confirmed it (handled). `between`: only the events between these two numbers."""
    kinds = CHAT_KINDS + STATUS_KINDS + ("moved", "carried", "reopened", "waiting")
    q = "SELECT seq, task_id, at, actor, kind, detail FROM events WHERE kind IN (%s)" % ",".join("?" * len(kinds))
    args = list(kinds)
    if task_ids is not None:
        q += " AND task_id IN (%s)" % ",".join("?" * len(task_ids))
        args += task_ids
    if between:
        q += " AND seq>? AND seq<?"
        args += between
    out, seen = {}, {}                                      # seen: they have read the replies up to this event; it only ever goes up
    for r in c.execute(q + " ORDER BY seq", args).fetchall():
        tid = r["task_id"]
        e = out.setdefault(tid, {**_NO_THREAD, "thread": []})
        kind, agent = r["kind"], r["actor"] != "founder"
        d = json.loads(r["detail"] or "{}")
        if kind == "moved":
            e["moved_to"] = d
            seen[tid] = r["seq"]                            # what they had not read is unread in the ask
        elif kind in ("reopened", "waiting"):
            e["opened_by_human"] = r["seq"] if kind == "reopened" and not agent else 0
            if _opened_again(kind, r["detail"]):
                e["moved_to"] = None
        elif kind == "carried":
            if between is None:
                e["thread"] = [{**m, "earlier": True} for m in _threads(c, [d["task"]], (d["start"], d["end"])).get(d["task"], _NO_THREAD)["thread"]]
                seen[tid] = d["upto"]
        elif kind == "read":
            if not d.get("opened"):  # a card-opened mark (record_open) only measures time; it is not "replies seen"
                seen[tid] = max(seen.get(tid, 0), d.get("upto") or r["seq"])
        elif kind in ("delivered", "routed"):
            for m in e["thread"]:
                if m["kind"] == "message" and m["seq"] <= (d.get("upto") or r["seq"]) and d.get("how") in DELIVERED_HOWS:
                    old = m["status"]["delivered"]
                    if not (old and old["how"] in FINAL_HOWS):
                        m["status"]["delivered"] = {"at": r["at"], "how": d["how"]}
        elif kind == "message" and not agent:   # only the signed-in board writes messages; anything else is not part of the chat
            seen[tid] = max(seen.get(tid, 0), d.get("upto") or r["seq"])   # they were looking at the thread when they wrote
            e["thread"].append({"seq": r["seq"], "at": r["at"], "kind": kind, "by": r["actor"], "text": d.get("text", ""), **({"once": d["once"]} if d.get("once") else {}),
                                "status": {"delivered": None, "seen": None, "answered": None}})
        elif agent and kind in ("seen", "reply", "handled"):
            for m in e["thread"]:
                if m["kind"] == "message":
                    mark = m["status"]
                    if kind == "seen":
                        if m["seq"] <= (d.get("upto") or r["seq"]):
                            mark["seen"] = mark["seen"] or r["at"]
                    elif m.get("earlier") or not d.get("for"):
                        mark["answered"] = mark["answered"] or r["at"]
            if kind == "reply":
                e["thread"].append({"seq": r["seq"], "at": r["at"], "kind": kind, "by": r["actor"], "text": d.get("text", "")})
    for tid, e in out.items():
        if e["moved_to"] and not c.execute("SELECT 1 FROM tasks WHERE id=? AND status!='cancelled'", (e["moved_to"]["ask"],)).fetchone():
            e["moved_to"] = None                            # they cancelled that ask: the chat is the task's own again (as in Store._goes_to)
        e["unread_replies"] = sum(1 for m in e["thread"] if m["kind"] == "reply" and m["seq"] > seen.get(tid, 0))
    return out


_NO_THREAD = {"thread": [], "unread_replies": 0, "moved_to": None, "opened_by_human": 0}


def _as_ask(c, t) -> dict:
    """What only an ask has: who the human wants to do it (`wanted`: agent, model, effort), or None; and `from_task`, the task whose chat it
    carries on: {"id", "key", "title", "status", "files": those that were on it when the chat was moved}, or None."""
    if not is_ask_key(t["key"]):
        return t
    w = c.execute("SELECT detail FROM events WHERE task_id=? AND kind='wanted' ORDER BY seq DESC LIMIT 1", (t["id"],)).fetchone()
    t["wanted"] = (json.loads(w["detail"]) if w else None) or None
    r = c.execute("SELECT detail FROM events WHERE task_id=? AND kind='carried' ORDER BY seq DESC LIMIT 1", (t["id"],)).fetchone()
    d = json.loads(r["detail"]) if r else {}
    old = d and c.execute("SELECT id, key, title, status FROM tasks WHERE id=?", (d["task"],)).fetchone()
    t["from_task"] = None
    if old:
        ids = {json.loads(e["detail"]).get("file_id") for e in c.execute(
            "SELECT detail FROM events WHERE task_id=? AND seq>? AND seq<? AND kind IN ('upload','attached')", (old["id"], d["start"], d["end"]))}
        t["from_task"] = {**dict(old), "files": [file_to_dict(f, _root(c), old["key"]) for f in c.execute(
            "SELECT * FROM files WHERE task_id=? ORDER BY id", (old["id"],)) if f["id"] in ids]}
    return t


def _task(c, r) -> dict:
    """row -> task dict including its files and its chat thread."""
    t = ln.annotate(row_to_task(r), ln.load(c.db_path))
    root = _root(c)
    t["files"] = [file_to_dict(f, root, t["key"]) for f in
                  c.execute("SELECT * FROM files WHERE task_id=? ORDER BY id", (t["id"],))]
    t.update(_threads(c, [t["id"]]).get(t["id"], _NO_THREAD))
    t.update(sides(t))
    return t


IDS_MAX = 900  # SQLite before 3.32 takes at most 999 values in one statement


def _tasks(c, rows) -> list:
    """rows -> task dicts with their files and chat. Reads only these tasks' files and events, unless there are too many to name."""
    root = _root(c)
    ids = [r["id"] for r in rows]
    if len(ids) > IDS_MAX:
        ids = None
    q = "SELECT * FROM files" + ("" if ids is None else " WHERE task_id IN (%s)" % ",".join("?" * len(ids)))
    by_task = {}
    for f in c.execute(q + " ORDER BY id", ids or []):
        by_task.setdefault(f["task_id"], []).append(f)
    threads = _threads(c, ids)
    lf, names = ln.load(c.db_path), settings.get()
    out = []
    for r in rows:
        t = ln.annotate(row_to_task(r), lf)
        t["files"] = [file_to_dict(f, root, t["key"]) for f in by_task.get(t["id"], [])]
        t.update(threads.get(t["id"], _NO_THREAD))
        t.update(sides(t, names))
        out.append(t)
    return out


# --------------------------------------------------------------------------
# weekly hours budget (see budget.py)
# --------------------------------------------------------------------------

def _local_tz():
    """The board's zone (settings `timezone`, else this machine's); UTC when there is no tz database."""
    from . import settings
    return settings.tz()


def _as_utc(now):
    if now is None:
        return datetime.now(timezone.utc)
    if isinstance(now, str):
        now = _parse_at(now)
        if now is None:
            raise ValidationError("now must be an ISO-8601 time")
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc)


def week_bounds(now=None):
    """The ISO week that contains `now`, Monday 00:00 to the next Monday 00:00 in the board's zone (settings.tz), as aware datetimes
    in that zone (the week that has 23 or 25 hours at a clock change is handled: the end is the next local midnight)."""
    tz = _local_tz()
    local = _as_utc(now).astimezone(tz)
    monday = (local - timedelta(days=local.weekday())).date()
    nxt = monday + timedelta(days=7)
    return (datetime(monday.year, monday.month, monday.day, tzinfo=tz), datetime(nxt.year, nxt.month, nxt.day, tzinfo=tz))


def _iso_utc(dt) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _role_of(line, lf):
    return ((lf["lines"].get(line or "") if lf else None) or {}).get("role")


CALIBRATION_DAYS = 30
CALIBRATION_MIN_TASKS = 8
CALIBRATION_CLAMP = (0.5, 1.5)   # floor 0.5: measured time misses thinking done away from the board
_CALIBRATION_CACHE = {}   # db path -> (monotonic time, result); the board asks often, the answer moves slowly


def _calibration(c, now=None) -> dict:
    """Measured / estimated minutes per kind over the human's closes of the last CALIBRATION_DAYS days. Kinds with
    fewer than CALIBRATION_MIN_TASKS closes fall back to the overall ratio ("*"); ratios are clamped. {} when too little
    data. Cached for 10 minutes per database."""
    key = str(getattr(c, "db_path", ""))
    hit = _CALIBRATION_CACHE.get(key)
    if hit and time.monotonic() - hit[0] < 600 and now is None:
        return hit[1]
    since = _iso_utc((now or datetime.now(timezone.utc)) - timedelta(days=CALIBRATION_DAYS))
    rows = c.execute("SELECT * FROM tasks WHERE status IN ('done','cancelled') AND done_at >= ?", (since,)).fetchall()
    closer = {}
    for r in c.execute("SELECT task_id, actor FROM events WHERE kind IN ('done','cancelled') AND at >= ? ORDER BY seq", (since,)):
        closer[r["task_id"]] = r["actor"]
    tasks = [dict(r) for r in rows]
    tasks = [t for t in tasks if closer.get(t["id"]) == "founder" and not is_agent_task(t) and (t["minutes"] or 0) > 0]
    spent = attribute_time(_founder_timeline(c, since))
    groups = {}
    for t in tasks:
        for label in (t["kind"] or "unassigned", "*"):
            g = groups.setdefault(label, [0, 0, 0])
            g[0] += 1
            g[1] += t["minutes"]
            g[2] += spent.get(t["id"], 0) / 60.0
    out = {}
    lo, hi = CALIBRATION_CLAMP
    for label, (n, est, meas) in groups.items():
        if n >= CALIBRATION_MIN_TASKS and est:
            out[label] = round(min(hi, max(lo, meas / est)), 2)
    _CALIBRATION_CACHE[key] = (time.monotonic(), out)
    return out


def calibrated_minutes(minutes, kind, cal) -> float:
    """An estimate corrected by the human's measured ratio for its kind (or overall); unchanged without data."""
    if not minutes:
        return 0
    r = cal.get(kind or "unassigned", cal.get("*"))
    return minutes * r if r else minutes


def _budget_week(c, cfg, now=None) -> dict:
    """The week's budget against what the human really spent (see Store.budget_week)."""
    start, end = week_bounds(now)
    s_utc, e_utc = start.astimezone(timezone.utc), end.astimezone(timezone.utc)
    lf = ln.load(c.db_path)
    slots = {bid: {"id": bid, "label": b["label"], "share": b["share"], "roles": list(b["roles"]),
                   "budget_minutes": int(round(cfg["weekly_hours"] * 60 * b["share"]))} for bid, b in cfg["buckets"].items()}
    slots[bg.OTHER] = {"id": bg.OTHER, "label": "Other", "share": None, "roles": [], "budget_minutes": None}
    for g in slots.values():
        g.update(measured_seconds=0, open_tasks=0, asked_minutes=0, asked_minutes_estimated=0)
    task_row = {r["id"]: r for r in c.execute("SELECT id, line, status, minutes, waiting_on, project, title, key, kind FROM tasks")}
    try:
        cal = _calibration(c)
    except Exception:   # a convenience: never break the budget
        cal = {}
    # the human's events inside the week, per task: an event belongs to the week it happened in
    lo = _iso_utc(s_utc - timedelta(days=1))   # coarse SQL window, exact filter below (a stored time may be spelled differently)
    hi = _iso_utc(e_utc + timedelta(days=1))
    week_events = [e for e in _founder_timeline(c, lo, hi)
                   if (lambda w: w is not None and s_utc <= w < e_utc)(_parse_at(e["at"])) and e["task_id"] in task_row]
    # one timeline across all tasks, so a minute is never counted twice (see attribute_time)
    for tid, secs in attribute_time(week_events).items():
        slots[bg.bucket_of(_role_of(task_row[tid]["line"], lf), cfg)]["measured_seconds"] += secs
    for r in task_row.values():
        if r["status"] != "open" or is_agent_task(dict(r)):
            continue
        g = slots[bg.bucket_of(_role_of(r["line"], lf), cfg)]
        g["open_tasks"] += 1
        g["asked_minutes_estimated"] += r["minutes"] or 0
        g["asked_minutes"] += calibrated_minutes(r["minutes"], r["kind"], cal)   # what it will really take them
    for g in slots.values():
        g["asked_minutes"] = round(g["asked_minutes"])
    total_budget = int(round(cfg["weekly_hours"] * 60))
    total = {"id": "total", "label": "Total", "budget_minutes": total_budget,
             "measured_seconds": sum(g["measured_seconds"] for g in slots.values()),
             "open_tasks": sum(g["open_tasks"] for g in slots.values()),
             "asked_minutes": sum(g["asked_minutes"] for g in slots.values()),
             "asked_minutes_estimated": sum(g["asked_minutes_estimated"] for g in slots.values())}
    rows = list(slots.values())
    for g in rows + [total]:
        g["measured_minutes"] = round(g["measured_seconds"] / 60.0, 1)
        g["left_minutes"] = None if g["budget_minutes"] is None else round(max(0.0, g["budget_minutes"] - g["measured_seconds"] / 60.0), 1)
    return {"active": True, "path": cfg["path"], "weekly_hours": cfg["weekly_hours"],
            "week_start": start.isoformat(), "week_end": end.isoformat(), "buckets": rows, "total": total,
            "calibration": cal}


def _ranks(c, now=None) -> dict:
    """{task id: {"rank", "rank_why", "rank_later"}} for every open task, when a budget is in use, else {}. Never raises:
    the order is a convenience and must not break the board."""
    try:
        cfg = bg.load(c.db_path)
        if cfg is None:
            return {}
        now_dt = _as_utc(now)
        week = _budget_week(c, cfg, now_dt)
        left = {g["id"]: g["left_minutes"] for g in week["buckets"]}
        lf = ln.load(c.db_path)
        out = {}
        for r in c.execute("SELECT * FROM tasks WHERE status='open'"):
            t = row_to_task(r)
            bucket = bg.bucket_of(_role_of(t["line"], lf), cfg)
            score, why = bg.rank_task(t, bucket, now_dt, bg.points_of(bucket, cfg))
            later = bucket != bg.OTHER and left.get(bucket) == 0 and not is_agent_task(t)
            out[t["id"]] = {"rank": score, "rank_why": why, "rank_later": later}
        return out
    except Exception:
        return {}


# --------------------------------------------------------------------------
# approve steps: the human approves an exact text (an email), agents read what they approved
# --------------------------------------------------------------------------

DECISIONS = ("as_written", "changed", "refused")
APPROVED = ("as_written", "changed")


def text_sha256(text) -> str:
    """SHA-256 (hex) of a text's UTF-8 bytes, exactly as stored."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _approval_label(a, ref=None, step=None) -> str:
    d = a.get("decision")
    cmd = f" Read it with: ftask approved {ref} {step} --text-only" if ref and step else ""
    if d == "as_written":
        return f"APPROVED as written (sha256 {a['sha256'][:12]}).{cmd}"
    if d == "changed":
        return f"APPROVED with their changes (sha256 {a['sha256'][:12]}), not the agent's original text.{cmd}"
    if d == "refused":
        return "NOT to be sent"
    return "approval withdrawn: the text, link or a file changed, or the task was cancelled, after they decided"


SEND_MIN = 10          # an agent that took a send and went quiet holds it this long


def send_refusal(info) -> str:
    """Why nobody may send this approved text (an _approval_info) now, or ''. Who is sending it already is take_send's."""
    if info["used"]:
        return f"it was already used ({info['used_at']} by {info['used_by']}): do not send it again"
    if info["status"] == "cancelled":
        return "the task was cancelled, so do not send it"
    if not info["approved"]:
        why = {"refused": "the human refused it: do not send it", "pending": "the human has not decided yet",
               "stale": "the text, link or a file changed, or the task was cancelled, after they decided, so they must be asked again"}
        return "it is not approved: " + why.get(info["decision"], info["decision"])
    if not info["intact"]:
        return "the stored approval does not match its hash; do not send it"
    if not info["not_before_passed"]:
        return f"it is approved, but must not be used before {info['not_before']}"
    return ""


def _what(t, i) -> str:
    """What is sent at step `i` as it stands: the words (theirs, once they approved), to whom and under which subject, as a hash."""
    s, a = t["steps"][i], t["answers"].get(i)
    words = a.get("text") if is_approval(a) and a.get("decision") in APPROVED else s.get("value")
    return text_sha256(json.dumps([words or "", s.get("to") or "", s.get("subject") or ""], ensure_ascii=False))


def _mail_marks(s) -> list:
    """How an approve step is known again after a change, as hashes, the surest first: heading, words, recipient and subject; less and less of them;
    the recipient alone. The last one, heading and words without the recipient, is a guess. None where it has nothing to go by. A subject says more
    than the heading (headings are often numbers), but no subject says less: one may just have been added. (A new mail put before its
    look-alike under the same heading reads the same way: the claim is then at the new one, and holds the old one by its words.)"""
    text, value, to, subject = (s.get(k) or "" for k in ("text", "value", "to", "subject"))
    return [text_sha256(json.dumps(x, ensure_ascii=False)) if x else None for x in (
        [text, value, to, subject], subject and [value, to, subject], [text, value, to], [value, to, subject], [value, to], [text, to, subject], [text, to], to and [to], [text, value])]


def _open_sends(events) -> dict:
    """{claim: it} of the sends agents took and nobody said the end of, oldest first. `events`: a task's Store._send_events. `index` is the step
    it is at now, None while that step is gone. `marks`: which step it was taken at, when that went or the one it is at now is a guess."""
    held = {}
    for e in events:
        if e["kind"] == "updated":                       # the steps changed: each claim went with its own
            for claim, to in e["moved"].items():
                if claim in held:
                    held[claim] = {**held[claim], **to}
        elif e["kind"] == "used":                        # written before it named the claims it ends: those at its step
            for claim in [k for k, x in held.items() if (x["index"] == e["index"] if e["ended"] is None else k in e["ended"])]:
                del held[claim]
        else:
            old = held.pop(e["claim"], None)
            if not e["released"]:
                held[e["claim"]] = {**e, "at": old["at"] if old else e["at"], "first": old["first"] if old else e["seq"], "whats": (old["whats"] if old else []) + [e["what"]]}
    return held


def _move_sends(held, old_steps, new_steps) -> dict:
    """Where the open claims (_open_sends) go when an agent changes the steps: {claim: {"index": its step now, or None when it went, "marks"}}, only
    those with news. Every approve step finds its own first (_mail_marks), several alike in their order; a step that comes back gets its claim back.
    What is left may be another version of the step at its number, or of the only one left, unless it is for somebody else: a guess, so the claim
    keeps its marks and goes back to its own step when that turns up."""
    was = {i: _mail_marks(s) for i, s in enumerate(old_steps) if s.get("approve")}
    lost = {(x["left"], *x["marks"]): x["marks"] for x in held.values() if x.get("marks")}
    now_ = {j: _mail_marks(s) for j, s in enumerate(new_steps) if s.get("approve")}
    to = {}
    free = lambda: [j for j in now_ if j not in to.values()]
    for n in range(9):
        for olds in (was, lost) if n < 8 else (was,):
            for mark in dict.fromkeys(m[n] for k, m in olds.items() if k not in to and m[n]):
                a = [k for k, m in olds.items() if k not in to and m[n] == mark]
                b = [j for j in free() if now_[j][n] == mark]
                stay = [k for k in a if k in b] if len(a) != len(b) else []
                to.update({k: k for k in stay})
                to.update(zip([k for k in a if k not in stay], [j for j in b if j not in stay]))
        if n == 7:
            known = set(to)
    may = lambda i, j: not (old_steps[i].get("to") and new_steps[j].get("to"))
    to.update({i: i for i in was if i not in to and i in free() and may(i, i)})
    left, rest = [i for i in was if i not in to], free()
    if len(left) == len(rest) == 1 and may(left[0], rest[0]):
        to[left[0]] = rest[0]
    out = {}
    for claim, x in held.items():
        i, own = x["index"], (x["left"], *x["marks"]) if x.get("marks") else None
        if own in to:
            out[claim] = {"index": to[own], "marks": None}
        elif i in was and (to.get(i) != i or i not in known):      # a claim at a number without such a step (from before they moved along) stays as it is
            out[claim] = {"index": to.get(i), **({} if own or i in known else {"marks": was[i], "left": i})}
    return out


def _sends(t, i, events, now_dt):
    """(the live claims, those that lapsed with no word of how they ended) on step `i` of task `t`. Of the live ones the first has the send: the one
    taken for the words as they stand now, before one that is only at this step; then the one taken first. Those that lapsed: oldest first. `events`: the task's
    Store._send_events. A claim outlives a new decision: what it was taken for may be on its way at this moment.
    It goes with its step, and with its words when they stand at another step."""
    now_at = {j: _what(t, j) for j, s in enumerate(t["steps"]) if s.get("approve")}
    ours = [x for x in _open_sends(events).values() if x["index"] == i or x["what"] == now_at.get(i)]
    runs = lambda x: (_parse_at(x["until"]) or now_dt) > now_dt
    return sorted((x for x in ours if runs(x)), key=lambda x: (x["what"] != now_at.get(i), x["first"])), [x for x in ours if not runs(x)]


CHANGED = ("the text, the recipient or the subject is another than when you took this send. If the old one went out already, do not send this one: "
           "tell the human, who decides")


def look_first(info) -> str:
    """What the next one is told when agents took the send of this step and never said how it ended: the newest for these very words first."""
    rows = info["unfinished"]
    x = max(rows, key=lambda r: (r["same_text"], r["at"]))
    return (f"{x['by']} took the send of {'this text' if x['same_text'] else 'an earlier version of this text'} at {x['at']} and never said how it ended"
            + (f" (and {len(rows) - 1} more before)" if len(rows) > 1 else "") + ". Look whether it went out before you send")


def _unfinished(claims, what) -> list:
    return [{"by": x["by"], "at": x["at"], "same_text": what in x["whats"]} for x in claims]


def _approval_info(t, i, now_dt, used=None, sends=()) -> dict:
    """One approve step of task `t` (a task dict) with the human's decision on it, for `ftask approved` / `ready`.
    `used`: the latest `used` event of each step of the task ({index: {"seq", "at", "actor", "note"}}). `sends`: the task's Store._send_events."""
    used = (used or {}).get(i)
    s = t["steps"][i]
    a = t["answers"].get(i)
    a = a if is_approval(a) else None
    decision = (a or {}).get("decision") or "pending"
    approved = decision in APPROVED
    text = (a or {}).get("text") if approved else None
    intact = approved and isinstance(text, str) and text_sha256(text) == a.get("sha256")   # a hand-edited row is not trusted
    nb = s.get("not_before")
    nb_dt = _parse_at(nb) if nb else None
    passed = nb is None or nb_dt is None or nb_dt <= now_dt
    was_used = bool(approved and used and used["seq"] > (a.get("seq") or 0))
    live, lapsed = _sends(t, i, sends, now_dt) if approved and not was_used else ([], [])
    return {"task_id": t["id"], "key": t["key"], "project": t["project"], "title": t["title"], "status": t["status"],
            "step": i + 1, "index": i, "step_text": s["text"], "to": s.get("to"), "subject": s.get("subject"),
            "not_before": nb, "decision": decision, "approved": approved, "text": text,
            "sha256": a.get("sha256") if approved else None, "decided_at": (a or {}).get("at"),
            "not_before_passed": passed, "intact": intact if approved else None,
            "used": was_used, "used_at": used["at"] if was_used else None, "used_by": used["actor"] if was_used else None,
            "used_note": used["note"] if was_used else None,
            "sending": {k: live[0][k] for k in ("by", "at", "until")} if live else None,
            "unfinished": _unfinished(lapsed, _what(t, i)),
            "ready": bool(approved and intact and passed and not was_used and not live and t["status"] != "cancelled")}


def _damage(path) -> str:
    """'' when the database file at `path` is whole, else what is wrong. Damage bad enough makes the check itself fail."""
    c = sqlite3.connect(str(path))
    try:
        found = c.execute("PRAGMA integrity_check(1)").fetchone()[0]
        return "" if found == "ok" else found
    except sqlite3.DatabaseError as e:
        return str(e)
    finally:
        c.close()


def _has_file(task, step_index, path) -> bool:
    """Is this very file on the task already, at the same step? It is read only when its name and size fit."""
    try:
        name, size = fs.sanitize_name(os.path.basename(path)), os.path.getsize(path)
        marks = {f["sha256"] for f in task["files"] if (f["direction"], f["name"], f["step_index"], f["size"]) == ("agent", name, step_index, size)}
        if not marks:
            return False
        digest = hashlib.sha256()
        with open(path, "rb") as f:
            while chunk := f.read(fs.CHUNK):
                digest.update(chunk)
        return digest.hexdigest() in marks
    except OSError:
        return False


class Store:
    """Thin facade: each call opens a short-lived connection (cheap with WAL),
    so instances are safe to share between threads and processes."""

    def __init__(self, path=None):
        self.path = Path(path) if path else default_db_path()
        connect(self.path).close()  # create + migrate eagerly so errors surface early

    def _conn(self):
        return connect(self.path)

    # ---- reads ---------------------------------------------------------

    def version(self) -> int:
        c = self._conn()
        try:
            # the board's "opened" marks change nothing anyone sees, so they do not bump the version (each one used to make
            # every open board refetch the list)
            r = c.execute("SELECT seq FROM events WHERE NOT (kind='read' AND detail LIKE '%\"opened\"%') "
                          "ORDER BY seq DESC LIMIT 1").fetchone()
            return r[0] if r else 0
        finally:
            c.close()

    def get(self, ref) -> dict:
        c = self._conn()
        try:
            return _as_ask(c, _task(c, resolve(c, ref)))
        finally:
            c.close()

    def link_of(self, task_id, index) -> str | None:
        """The link of one step, for the address a click opens. By the whole id only: with the short ids of the command line somebody who
        has just the link cookie could find every task by trying letters."""
        c = self._conn()
        try:
            r = c.execute("SELECT steps FROM tasks WHERE id=?", (task_id,)).fetchone()
        finally:
            c.close()
        steps = json.loads(r["steps"]) if r else []
        return steps[index].get("link") if index < len(steps) else None

    def task_events(self, ref) -> list:
        c = self._conn()
        try:
            t = resolve(c, ref)
            rows = c.execute("SELECT * FROM events WHERE task_id=? ORDER BY seq", (t["id"],)).fetchall()
            return [row_to_event(r) for r in rows]
        finally:
            c.close()

    def list(self, statuses=("open", "waiting"), project=None, closed_limit=None, line=None, kind=None) -> list:
        if kind:
            kind = normalize_kind(kind)
        c = self._conn()
        try:
            return self._list(c, statuses, project, closed_limit, line, kind)
        finally:
            c.close()

    @staticmethod
    def _list(c, statuses, project, closed_limit=None, line=None, kind=None):
        q = "SELECT * FROM tasks"
        where, args = [], []
        if statuses:
            for s in statuses:
                if s not in STATUSES:
                    raise ValidationError(f"unknown status {s!r}")
            where.append("status IN (%s)" % ",".join("?" * len(statuses)))
            args += list(statuses)
        if project:
            where.append("project = ? COLLATE NOCASE")
            args.append(project)
        if line:
            where.append("line = ?")
            args.append(line)
        if kind:
            where.append("kind = ?")
            args.append(kind)
        if where:
            q += " WHERE " + " AND ".join(where)
        q += " ORDER BY priority ASC, created_at ASC, id ASC"
        rows = c.execute(q, args).fetchall()
        closed = [r for r in rows if r["status"] in CLOSED]
        if closed:
            closed.sort(key=lambda r: r["done_at"] or r["updated_at"], reverse=True)
            if closed_limit is not None:
                closed = closed[:closed_limit]  # before their files and chat are read: old closed tasks pile up
            rows = [r for r in rows if r["status"] not in CLOSED] + closed
        return _tasks(c, rows)

    DELTA_MAX = 200  # more changed tasks than this since the client's version: send the whole list instead

    def snapshot(self, closed_limit=300, since=None) -> dict:
        """One consistent read for the UI: tasks + per-project counts + version.

        With `since` (a version the client already holds) the reply is a delta: "order" lists every task id the full
        list would hold, in its order, and "tasks" holds only the tasks changed after that version (an event after it,
        or updated_at from 5 s before it on, which also catches a change that wrote no event). The phone board over
        Tailscale downloaded the whole 2 MB list on every change, and slow overlapping downloads undid fresh ticks."""
        c = self._conn()
        try:
            c.execute("BEGIN")
            version = c.execute("SELECT COALESCE(MAX(seq),0) FROM events").fetchone()[0]
            delta = self._delta(c, since, version, closed_limit) if since is not None else None
            if delta is not None:
                # with a budget in use, every open task's rank is sent (a rank also moves with the clock and with the
                # week's hours, not only with the task), so the page can refresh the ones it already holds
                ranks = _ranks(c)
                for t in delta["tasks"]:
                    t.update(ranks.get(t["id"], {}))
                if ranks:
                    delta["ranks"] = ranks
                c.execute("COMMIT")
                delta["version"] = version
                return delta
            tasks = self._list(c, None, None, closed_limit)
            counts, older = self._counts(c, {t["id"] for t in tasks})
            ranks = _ranks(c)
            for t in tasks:
                t.update(ranks.get(t["id"], {}))
            c.execute("COMMIT")
            out = {"version": version, "tasks": tasks, "counts": counts, "older": older}
            if ranks:
                out["ranks"] = ranks
            return out
        finally:
            c.close()

    def _delta(self, c, since, version, closed_limit):
        """The delta form of snapshot(), or None when the client must take the whole list."""
        try:
            since = int(since)
        except (TypeError, ValueError):
            return None
        if since <= 0 or since > version:
            return None
        base = c.execute("SELECT at FROM events WHERE seq=?", (since,)).fetchone()
        if not base:
            return None
        try:
            cutoff = (datetime.fromisoformat(base["at"].replace("Z", "+00:00")) - timedelta(seconds=5))
            cutoff = cutoff.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        except (AttributeError, ValueError):
            return None
        rows = c.execute("SELECT id, status, done_at, updated_at FROM tasks ORDER BY priority ASC, created_at ASC, id ASC").fetchall()
        live = [r["id"] for r in rows if r["status"] not in CLOSED]
        closed = sorted((r for r in rows if r["status"] in CLOSED), key=lambda r: r["done_at"] or r["updated_at"], reverse=True)
        if closed_limit is not None:
            closed = closed[:closed_limit]
        order = live + [r["id"] for r in closed]
        changed = {r[0] for r in c.execute("SELECT DISTINCT task_id FROM events WHERE seq > ?", (since,))}
        changed |= {r[0] for r in c.execute("SELECT id FROM tasks WHERE updated_at >= ?", (cutoff,))}
        changed &= set(order)
        if len(changed) > self.DELTA_MAX:
            return None
        sent = []
        if changed:
            q = "SELECT * FROM tasks WHERE id IN (%s)" % ",".join("?" * len(changed))
            sent = _tasks(c, c.execute(q, list(changed)).fetchall())
        counts, older = self._counts(c, set(order))
        return {"delta": True, "since": since, "order": order, "tasks": sent, "counts": counts, "older": older}

    @staticmethod
    def _counts(c, listed) -> tuple:
        """({project: {status: number of tasks}}, the same for the finished asks ("asks") and agents' own tasks ("agents") that are
        too old for the list). The page takes the ones it holds off by itself, and knew nothing of the older ones, so Done
        counted them as the human's."""
        counts, older = {}, {"asks": {}, "agents": {}}
        for r in c.execute("SELECT project, status, COUNT(*) n FROM tasks GROUP BY project, status"):
            counts.setdefault(r["project"], {s: 0 for s in STATUSES})[r["status"]] = r["n"]
        if sum(sum(n.values()) for n in counts.values()) > len(listed):      # the list holds every task that is not finished
            names = settings.get()
            for r in c.execute("SELECT id, project, status, key, title, waiting_on FROM tasks WHERE status IN ('done','cancelled')"):
                if r["id"] in listed:
                    continue
                side = sides(dict(r), names)
                if side["is_ask"] or side["agents_own"]:
                    by = older["asks" if side["is_ask"] else "agents"].setdefault(r["project"], {})
                    by[r["status"]] = by.get(r["status"], 0) + 1
        return counts, older

    def projects(self) -> list:
        c = self._conn()
        try:
            return [r[0] for r in c.execute("SELECT DISTINCT project FROM tasks ORDER BY project COLLATE NOCASE")]
        finally:
            c.close()

    def events(self, since=None, after_seq=None, limit=None) -> list:
        if limit is not None:
            limit = _int("limit", limit, 0, 1_000_000)
        c = self._conn()
        try:
            q = (
                "SELECT e.*, t.key AS task_key, t.title AS task_title, t.project AS task_project "
                "FROM events e LEFT JOIN tasks t ON t.id = e.task_id"
            )
            where, args = [], []
            if since:
                where.append("e.at > ?")
                args.append(since)
            if after_seq is not None:
                where.append("e.seq > ?")
                args.append(int(after_seq))
            if where:
                q += " WHERE " + " AND ".join(where)
            q += " ORDER BY e.seq"
            if limit:
                q += f" LIMIT {int(limit)}"
            return [row_to_event(r) for r in c.execute(q, args)]
        finally:
            c.close()

    def notes(self, since=None, recent_days=7) -> list:
        """Tasks carrying a human note and/or closed (done/cancelled) recently.

        With `since`: notes written after it, and tasks closed after it.
        Without: every task with a note, plus tasks closed in the last `recent_days`.
        """
        c = self._conn()
        try:
            close_since = since or (datetime.now(timezone.utc) - timedelta(days=recent_days)).isoformat(
                timespec="milliseconds"
            ).replace("+00:00", "Z")
            closed_rows = c.execute(
                "SELECT task_id, MAX(at) AS at, kind FROM events WHERE kind IN ('done','cancelled') AND at > ? "
                "GROUP BY task_id",
                (close_since,),
            ).fetchall()
            closed_at = {r["task_id"]: r["at"] for r in closed_rows}
            answered = {r["task_id"]: r["at"] for r in c.execute(
                "SELECT task_id, MAX(at) AS at FROM events WHERE kind='answer' AND actor=? AND at > ? GROUP BY task_id",
                ("founder", close_since))}
            out = []
            for r in c.execute("SELECT * FROM tasks ORDER BY updated_at DESC"):
                t = row_to_task(r)
                moved = _moved(c, t["id"]) if t["status"] in CLOSED and t["id"] in closed_at else None
                has_note = bool(t["note"]) and (not since or (t["note_at"] or "") > since)
                just_closed = t["status"] in CLOSED and t["id"] in closed_at
                if not (has_note or just_closed or t["id"] in answered):
                    continue
                out.append(
                    {
                        "id": t["id"],
                        "key": t["key"],
                        "project": t["project"],
                        "title": t["title"],
                        "status": t["status"],
                        "note": t["note"],
                        "note_at": t["note_at"],
                        "note_by": self._note_by(c, t["id"]) if t["note"] else "",
                        "closed_at": closed_at.get(t["id"]) if just_closed else None,
                        "steps_done": len(t["steps_done"]),
                        "steps_total": len(t["steps"]),
                        "answers": [dict({"step": i + 1, "question": t["steps"][i]["text"],
                                          "chosen": a if not is_approval(a) else [_approval_label(a, t["key"] or t["id"], i + 1)]},
                                         **({"approval": {k: a.get(k) for k in ("decision", "sha256", "at")}} if is_approval(a) else {}))
                                    for i, a in sorted(t["answers"].items()) if i < len(t["steps"])],
                        "answered_at": answered.get(t["id"]),
                        "waiting_on": t["waiting_on"],
                        "updated_at": t["updated_at"],
                        "moved_to": moved["ask"] if moved and moved["closed"] else None,
                    }
                )
            return out
        finally:
            c.close()

    # ---- writes --------------------------------------------------------

    def upsert(self, data: dict, actor="cli", reopen=False, board=False) -> dict:
        """Create a task, or update in place when `key` matches an existing one.

        A closed task is the record of what the human saw and did, so without `reopen` it is left exactly as it is
        (no field, step or file changes). Only a notice can still be corrected (as a notice): it is made
        already done, by an agent.

        Returns {"task", "action": created|updated|unchanged, "closed": bool,
        "reopened": bool, "changed": [field names], "attached": [...], "left_out": [{"path", "step"}, files
        given for a closed task that are not on it]}.
        """
        fields = normalize_fields(data)
        attach = fields.pop("_attach", [])
        if (fields.get("key") or "").startswith(BOARD_KEY) and not board:
            raise ValidationError("a key that starts with %s belongs to the board itself: propose a change with `ftask yours` or ftask_customise" % BOARD_KEY)
        c = self._conn()
        try:
            with _Tx(c):
                existing = None
                if fields.get("key"):
                    r = c.execute("SELECT * FROM tasks WHERE key=?", (fields["key"],)).fetchone()
                    existing = _task(c, r) if r else None
                st = fields.get("steps")
                if st and is_press_done(st[-1]) and not (existing and existing["steps"] and is_press_done(existing["steps"][-1])):
                    fields["steps"] = st[:-1]
                sealed = (existing is not None and existing["status"] in CLOSED and not reopen
                          and not (existing["kind"] == "notice" and fields.get("kind", "notice") == "notice"))
                if existing is None:
                    res = self._create(c, fields, actor)
                elif sealed:
                    res = {"task": existing, "action": "unchanged", "closed": True, "reopened": False, "changed": []}
                else:
                    res = self._update(c, existing, fields, actor, reopen)
        finally:
            c.close()
        if res.get("action") == "created":
            _alert(res["task"], self.path)
        res["attached"] = []
        res["left_out"] = [{"path": str(p), "step": None if i is None else i + 1} for i, p in attach
                           if not _has_file(res["task"], i, p)] if sealed else []
        if attach and not sealed:
            nsteps, missed = len(res["task"]["steps"]), []
            for idx, path in attach:
                if idx is not None and idx >= nsteps:
                    continue
                try:
                    res["attached"].append(self.attach_path(res["task"]["id"], path, step_index=idx, by=actor))
                except FtaskError as e:
                    missed.append((path, e))
                except (Exception, KeyboardInterrupt) as e:
                    e.saved = res
                    raise
            if missed:
                raise not_attached(res, missed)
            res["task"] = self.get(res["task"]["id"])
        return res

    def _create(self, c, f, actor):
        for req in ("project", "title"):
            if not f.get(req):
                raise ValidationError(f"{req} is required")
        _check_tried(f, f.get("kind"), f.get("tried", ""), actor)
        status = f.get("status") or ("done" if f.get("kind") == "notice" else "waiting" if f.get("waiting_on") else "open")
        if status == "waiting" and not f.get("waiting_on"):
            raise ValidationError("status waiting requires waiting_on")
        _refuse_waiting(actor, f.get("waiting_on"), f.get("defer_reason"))
        ts = now()
        tid = _new_id(c)
        c.execute(
            "INSERT INTO tasks(id,key,project,title,why,minutes,priority,status,waiting_on,steps,steps_done,"
            "note,created_by,created_at,updated_at,done_at,notify_cmd,upload,accept,upload_label,line,kind,tried,call_windows,"
            "lane,size) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                tid,
                f.get("key"),
                f["project"],
                f["title"],
                f.get("why", ""),
                f.get("minutes"),
                f.get("priority", DEFAULT_PRIORITY),
                status,
                f.get("waiting_on", "") if status == "waiting" else "",
                json.dumps(f.get("steps", []), ensure_ascii=False),
                "[]",
                "",
                _actor(f.get("created_by") or actor),
                ts,
                ts,
                ts if status in CLOSED else None,
                f.get("notify_cmd", ""),
                1 if f.get("upload") else 0,
                f.get("accept", ""),
                f.get("upload_label", ""),
                f.get("line"),
                f.get("kind"),
                f.get("tried", ""),
                json.dumps(f.get("call_windows", [])),
                f.get("lane"),
                f.get("size") or ("chore" if is_agent_task(f) else None),
            ),
        )
        _event(c, tid, actor, "created", {"key": f.get("key"), "project": f["project"], "title": f["title"]}, ts)
        task = _task(c, c.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone())
        return {"task": task, "action": "created", "closed": False, "reopened": False, "changed": []}

    @staticmethod
    def _move_files(c, task_id, old_steps, new_steps) -> dict:
        """The files go with their steps (_file_places). Returns {file id: its step now, from 1, or None}: only those that moved."""
        files = c.execute("SELECT id, step_index, direction FROM files WHERE task_id=? AND step_index IS NOT NULL ORDER BY id", (task_id,)).fetchall()
        places, moved = {who: _file_places(old_steps, new_steps, agent=who == "agent") for who in {f["direction"] for f in files}}, {}
        for f in files:
            to = places[f["direction"]].get(f["step_index"])      # None too for a file left at a number past the steps
            if to != f["step_index"]:
                c.execute("UPDATE files SET step_index=? WHERE id=?", (to, f["id"]))
                moved[str(f["id"])] = None if to is None else to + 1
        return moved

    def _update(self, c, ex, f, actor, reopen):
        changed = []
        sets = {}
        if "kind" in f and f["kind"] != ex["kind"]:   # turned into a try-first kind now: the same rule as a new task
            _check_tried({**ex, **f}, f["kind"], f.get("tried", ex.get("tried", "")), actor)
        for name in ("project", "title", "why", "minutes", "priority", "notify_cmd", "upload", "accept", "upload_label",
                     "line", "kind", "tried", "call_windows", "lane", "size"):
            # line and kind are optional: left out they keep their value; passed as "" they are cleared (stored as NULL)
            if name in f and f[name] != ex[name]:
                sets[name] = int(f[name]) if name == "upload" else json.dumps(f[name]) if name == "call_windows" else f[name]
                changed.append(name)
        steps_reset = False
        cleared, files_moved, sends_moved = [], {}, {}
        # it asks for something it did not ask for before, or for another file: news to the human (alerts.py)
        asks = ("upload" in sets and bool(sets["upload"])) or (bool(f.get("upload", ex["upload"])) and ("upload_label" in sets or "accept" in sets))
        answers, done = ex["answers"], ex["steps_done"]
        if "steps" in f and f["steps"] != ex["steps"]:
            sets["steps"] = json.dumps(f["steps"], ensure_ascii=False)
            changed.append("steps")
            at = _file_places(ex["steps"], f["steps"])
            asks = asks or _asks_more(ex["steps"], f["steps"])
            files_moved = self._move_files(c, ex["id"], ex["steps"], f["steps"])
            sends_moved = _move_sends(_open_sends(self._send_events(c, ex["id"]).get(ex["id"], ())), ex["steps"], f["steps"])
            answers, done, cleared = _carry_answers(ex["steps"], ex["answers"], ex["steps_done"], f["steps"], self._sent(c, ex["id"], ex["answers"]))
            left = {_question(ex["steps"][x["step_index"]]) for x in ex["files"] if x["direction"] == "founder" and at.get(x["step_index"], 0) is None}
            left = (left | {_question(ex["steps"][i]) for i in ex["steps_done"] if at.get(i, 0) is None and ex["steps"][i].get("upload")}) - {""}
            asks = asks or any(j not in at.values() and _question(s) in left for j, s in enumerate(f["steps"]))      # word for word the same, under another step
            asks = asks or _asked_again(ex["steps"], ex["answers"], f["steps"], answers)
            if len(f["steps"]) != len(ex["steps"]):
                sets["steps_done"] = json.dumps(done)
                steps_reset = ex["steps_done"] != done or ex["answers"] != answers
                if answers != ex["answers"]:
                    sets["answers"] = json.dumps({str(i): a for i, a in answers.items()}, ensure_ascii=False)
            else:
                if done != ex["steps_done"]:
                    sets["steps_done"] = json.dumps(done)
                if answers != ex["answers"]:
                    sets["answers"] = json.dumps({str(i): a for i, a in answers.items()}, ensure_ascii=False)
        is_closed = ex["status"] in CLOSED
        new_status = ex["status"]
        new_waiting = ex["waiting_on"]
        reopened = False
        if "waiting_on" in f:
            new_waiting = f["waiting_on"]
        if is_closed and reopen:
            reopened = True
            new_status = f.get("status") if f.get("status") in ("open", "waiting") else "open"
            if new_waiting and "status" not in f:
                new_status = "waiting"
        elif not is_closed:
            if "status" in f:
                new_status = f["status"]
            elif "waiting_on" in f:
                if new_waiting and ex["status"] == "open":
                    new_status = "waiting"
                elif not new_waiting and ex["status"] == "waiting":
                    new_status = "open"
        if is_closed and not reopened:
            new_waiting = ex["waiting_on"]  # leave closed tasks' waiting_on alone
        elif new_status != "waiting":
            new_waiting = ""
        elif not new_waiting:
            raise ValidationError("status waiting requires waiting_on")
        if f.get("defer_reason") != ex["defer_reason"]:
            _refuse_waiting(actor, f.get("defer_reason"))
        if new_waiting != ex["waiting_on"]:
            _refuse_waiting(actor, new_waiting)
            sets["waiting_on"] = new_waiting
            changed.append("waiting_on")
        status_changed = new_status != ex["status"]
        if status_changed and new_status in CLOSED:
            self._may_close(c, ex["id"], actor)
        defer = None
        if status_changed:
            sets["status"] = new_status
            sets["done_at"] = now() if new_status in CLOSED else None
            defer = _defer_check(c, {**ex, **{k: v for k, v in f.items() if k in ("project", "title", "key", "size")}},
                                 ex["status"], new_status, new_waiting, actor, f.get("defer_reason"))
            if defer:
                sets.update(defer["sets"])
            if new_status != "open" and ex.get("claimed_by"):
                sets["claimed_by"], sets["claim_until"] = "", None   # parked or closed: the claim ends
        if not sets:
            return {"task": ex, "action": "unchanged", "closed": is_closed and not reopened,
                    "reopened": False, "changed": []}
        ts = now()
        if status_changed and "cancelled" in (new_status, ex["status"]):   # on the way out too: see set_status
            sets.update(self._withdraw_approvals(c, {**ex, "answers": answers, "steps_done": done}, ts))
        sets["updated_at"] = ts
        cols = ", ".join(f"{k}=?" for k in sets)
        c.execute(f"UPDATE tasks SET {cols} WHERE id=?", list(sets.values()) + [ex["id"]])
        if changed:
            detail = {"fields": changed, "steps_reset": steps_reset}
            if files_moved:
                detail["files_moved"] = files_moved
            if sends_moved:
                detail["sends_moved"] = sends_moved     # an agent is sending, or never said how it ended: its claim goes with its step
            if cleared:
                detail["approvals_cleared"] = cleared   # the text of these approve steps changed after the human decided
            if asks:
                detail["asks"] = True
            if "priority" in changed:
                detail["priority_was"] = ex["priority"]     # for who is told only of what is urgent: did it become so now?
            _event(c, ex["id"], actor, "updated", detail, ts)
        if status_changed:
            kind = {"open": "reopened", "waiting": "waiting", "done": "done", "cancelled": "cancelled"}[new_status]
            detail = {"from": ex["status"], "waiting_on": new_waiting}
            if defer:
                detail.update(defer["detail"])
            _event(c, ex["id"], actor, kind, detail, ts)
        task = _task(c, c.execute("SELECT * FROM tasks WHERE id=?", (ex["id"],)).fetchone())
        return {"task": task, "action": "updated", "closed": is_closed and not reopened,
                "reopened": reopened, "changed": changed}

    def set_status(self, ref, status, actor="cli", waiting_on=None, defer_reason=None) -> dict:
        if status not in STATUSES:
            raise ValidationError(f"status must be one of {', '.join(STATUSES)}")
        if waiting_on is not None:
            waiting_on = _waiting_on(waiting_on)
        c = self._conn()
        try:
            with _Tx(c):
                t = resolve(c, ref)
                if status == "waiting":
                    wo = waiting_on if waiting_on is not None else t["waiting_on"]
                    if not wo:
                        raise ValidationError("waiting requires a reason: waiting_on text")
                else:
                    wo = ""
                _refuse_waiting(actor, *(new for new, old in ((wo, t["waiting_on"]), (defer_reason, t["defer_reason"])) if new != old))
                if t["status"] == status and (status != "waiting" or wo == t["waiting_on"]):
                    return {"task": _task(c, t), "changed": False}
                if status in CLOSED:
                    self._may_close(c, t["id"], actor)
                ts = now()
                tt = dict(t)
                defer = _defer_check(c, tt, t["status"], status, wo, actor, defer_reason) if t["status"] != status else None
                extra = dict(defer["sets"]) if defer else {}
                if status != "open" and tt.get("claimed_by"):
                    extra["claimed_by"], extra["claim_until"] = "", None
                # For good: reopening the task, by anyone, asks the human again. Also on the way out: a task cancelled
                # before 0.3 withdrew approvals still carries its own.
                if "cancelled" in (status, t["status"]):
                    extra.update(self._withdraw_approvals(c, row_to_task(t), ts))
                cols = "".join(f", {k}=?" for k in extra)
                c.execute(
                    f"UPDATE tasks SET status=?, waiting_on=?, done_at=?, updated_at=?{cols} WHERE id=?",
                    (status, wo, ts if status in CLOSED else None, ts, *extra.values(), t["id"]),
                )
                kind = {"open": "reopened", "waiting": "waiting", "done": "done", "cancelled": "cancelled"}[status]
                detail = {"from": t["status"], "waiting_on": wo}
                if defer:
                    detail.update(defer["detail"])
                _event(c, t["id"], actor, kind, detail, ts)
                return {"task": _task(c, c.execute("SELECT * FROM tasks WHERE id=?", (t["id"],)).fetchone()),
                        "changed": True}
        finally:
            c.close()

    # ---------------------------------------------------------------- the agents' own queue

    def _agent_row(self, c, ref):
        t = resolve(c, ref)
        if not is_agent_task(dict(t)):
            raise ValidationError(f"{ref} is a task for the human, not an agent task (see `ftask agent --help`: the agent "
                                  "project, a key with the agent part in it, or the agent marker in waiting_on)")
        return t

    def claim(self, ref, actor="cli", minutes=90, force=False) -> dict:
        """Take an agent task for `minutes` so no other session starts it. Refused while someone else's claim runs."""
        minutes = _int("minutes", minutes, 1, 60 * 24 * 30)
        actor = _actor(actor)
        c = self._conn()
        try:
            with _Tx(c):
                t = self._agent_row(c, ref)
                if t["status"] in CLOSED:
                    raise ValidationError(f"{ref} is {t['status']}")
                held = t["claimed_by"] and t["claim_until"] and t["claim_until"] > now() and t["claimed_by"] != actor
                if held and not force:
                    raise ValidationError(f"{ref} is claimed by {t['claimed_by']} until {t['claim_until']}; pick another "
                                          "task (`ftask agent next`) or wait")
                until = _iso_utc(datetime.now(timezone.utc) + timedelta(minutes=int(minutes)))
                c.execute("UPDATE tasks SET claimed_by=?, claim_until=?, updated_at=? WHERE id=?",
                          (actor, until, now(), t["id"]))
                _event(c, t["id"], actor, "claimed", {"until": until, "from": t["claimed_by"] or None})
                return _task(c, c.execute("SELECT * FROM tasks WHERE id=?", (t["id"],)).fetchone())
        finally:
            c.close()

    def release(self, ref, actor="cli") -> dict:
        actor = _actor(actor)
        c = self._conn()
        try:
            with _Tx(c):
                t = self._agent_row(c, ref)
                if t["claimed_by"]:
                    c.execute("UPDATE tasks SET claimed_by='', claim_until=NULL, updated_at=? WHERE id=?", (now(), t["id"]))
                    _event(c, t["id"], actor, "released", {"was": t["claimed_by"]})
                return _task(c, c.execute("SELECT * FROM tasks WHERE id=?", (t["id"],)).fetchone())
        finally:
            c.close()

    def next_agent_task(self, lane, actor="cli", minutes=90, sizes=("chore", "recurring"), force=False) -> dict | None:
        """Claim and return the most urgent open, unclaimed agent task in `lane` ('general' = no lane set), or None.
        Atomic: two sessions asking at once never get the same task. One task at a time: refused while
        the caller still holds a live claim on another open task, unless force."""
        minutes = _int("minutes", minutes, 1, 60 * 24 * 30)
        actor = _actor(actor)
        lane = normalize_lane(lane) or "general"
        c = self._conn()
        try:
            with _Tx(c):
                ts = now()
                held = c.execute("SELECT id, key FROM tasks WHERE claimed_by=? AND claimed_by!='' AND status='open' "
                                 "AND claim_until>?", (actor, ts)).fetchone()
                if held and not force and actor not in ("cli", ""):
                    ref = held["key"] or held["id"]
                    raise ValidationError(
                        f"you still hold {ref}: finish it (done), put it off (ftask agent defer {ref} --until ... "
                        f"--reason ...), or let it go (ftask agent release {ref}) before taking the next task. "
                        "One task at a time; --force only with a reason in the task's note.")
                lane_sql = "(lane IS NULL OR lane='general')" if lane == "general" else "lane=?"
                params = [] if lane == "general" else [lane]
                size_sql = " OR ".join(["size=?"] * len(sizes)) + (" OR size IS NULL" if "chore" in sizes else "")
                rows = c.execute(
                    f"SELECT * FROM tasks WHERE status='open' AND {lane_sql} AND ({size_sql}) "
                    "AND (claimed_by='' OR claim_until IS NULL OR claim_until<=?) "
                    "ORDER BY priority ASC, updated_at ASC", params + list(sizes) + [ts]).fetchall()
                for r in rows:
                    if not is_agent_task(dict(r)):
                        continue
                    until = _iso_utc(datetime.now(timezone.utc) + timedelta(minutes=int(minutes)))
                    c.execute("UPDATE tasks SET claimed_by=?, claim_until=?, updated_at=? WHERE id=?",
                              (actor, until, ts, r["id"]))
                    _event(c, r["id"], actor, "claimed", {"until": until, "lane": lane})
                    return _task(c, c.execute("SELECT * FROM tasks WHERE id=?", (r["id"],)).fetchone())
                return None
        finally:
            c.close()

    # ---------------------------------------------------------------- agent runs (v9)

    def run_start(self, session, kind="other", seat=None, lane=None, model=None, cwd=None, pane=None, actor=None,
                  source=None, prev_session=None) -> dict:
        """Record that an agent session started (or was resumed: the row reopens, its counts kept)."""
        if not session:
            raise ValidationError("a run needs a session id")
        kind = kind if kind in RUN_KINDS else "other"
        c = self._conn()
        try:
            with _Tx(c):
                ts = now()
                if c.execute("SELECT 1 FROM runs WHERE session=?", (session,)).fetchone():
                    c.execute("UPDATE runs SET ended_at=NULL, end_reason=NULL, source=?, pane=COALESCE(?, pane), "
                              "model=COALESCE(?, model) WHERE session=?", (source, pane, model, session))
                else:
                    c.execute("INSERT INTO runs(session, kind, seat, lane, model, cwd, pane, actor, source, prev_session, "
                              "started_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                              (session, kind, seat, lane, model, cwd, pane, actor, source, prev_session, ts))
                return dict(c.execute("SELECT * FROM runs WHERE session=?", (session,)).fetchone())
        finally:
            c.close()

    def run_bump(self, session, field) -> int:
        """Add one to a run's compactions or pushes (a row is made if the start was missed); returns the new count."""
        if field not in ("compactions", "pushes"):
            raise ValidationError("field must be compactions or pushes")
        c = self._conn()
        try:
            with _Tx(c):
                if not c.execute("SELECT 1 FROM runs WHERE session=?", (session,)).fetchone():
                    c.execute("INSERT INTO runs(session, kind, started_at) VALUES (?,?,?)", (session, "other", now()))
                c.execute(f"UPDATE runs SET {field}={field}+1 WHERE session=?", (session,))
                return c.execute(f"SELECT {field} FROM runs WHERE session=?", (session,)).fetchone()[0]
        finally:
            c.close()

    def run_end(self, session, reason="other", tokens_in=None, tokens_out=None, note=None, also=None) -> dict | None:
        """Record that a session ended, why, and what it cost. Claims it still held are released (logged); those of another
        session that goes by the same name stay. `also`: a second id that this same session's claims under its name may carry (FTASK_SESSION)."""
        c = self._conn()
        try:
            with _Tx(c):
                r = c.execute("SELECT * FROM runs WHERE session=?", (session,)).fetchone()
                if not r:
                    return None
                ts = now()
                c.execute("UPDATE runs SET ended_at=?, end_reason=?, tokens_in=COALESCE(?, tokens_in), "
                          "tokens_out=COALESCE(?, tokens_out), note=CASE WHEN ? IS NULL THEN note ELSE ? END "
                          "WHERE session=?", (ts, reason, tokens_in, tokens_out, note, note, session))
                released = []
                # this session's claims, whatever name they were made under; those of another session under the same name only when they carry no
                # session, that session's run has ended, or it is `also` and has no run of its own
                held = c.execute(
                    "SELECT t.id, t.key, t.claimed_by FROM tasks t LEFT JOIN events e ON e.seq="
                    "(SELECT seq FROM events WHERE task_id=t.id AND kind='claimed' ORDER BY seq DESC LIMIT 1) "
                    "LEFT JOIN runs owner ON owner.session=e.session WHERE t.claimed_by!='' AND "
                    "(e.session=? OR (t.claimed_by=? AND (e.session IS NULL OR owner.ended_at IS NOT NULL OR (e.session=? AND owner.session IS NULL))))",
                    (session, r["actor"] or "\x00", also)).fetchall()
                for t in held:
                    c.execute("UPDATE tasks SET claimed_by='', claim_until=NULL WHERE id=?", (t["id"],))
                    _event(c, t["id"], t["claimed_by"], "released", {"was": t["claimed_by"],
                                                                     "why": f"session ended ({reason})"})
                    released.append(t["key"] or t["id"])
                out = dict(c.execute("SELECT * FROM runs WHERE session=?", (session,)).fetchone())
                out["released"] = released
                return out
        finally:
            c.close()

    def runs(self, since=None, open_only=False, limit=50) -> list:
        """Recent runs, newest first, with the board tasks each touched and closed."""
        c = self._conn()
        try:
            q = ("SELECT r.*, (SELECT COUNT(DISTINCT task_id) FROM events e WHERE e.session=r.session) AS tasks_touched, "
                 "(SELECT COUNT(*) FROM events e WHERE e.session=r.session AND e.kind='done') AS tasks_done FROM runs r")
            where, args = [], []
            if since:
                where.append("r.started_at>=?")
                args.append(since)
            if open_only:
                where.append("r.ended_at IS NULL")
            if where:
                q += " WHERE " + " AND ".join(where)
            q += " ORDER BY r.started_at DESC LIMIT ?"
            args.append(int(limit))
            return [dict(r) for r in c.execute(q, args)]
        finally:
            c.close()

    def run_stats(self, since) -> dict:
        """Per kind of run since `since`: runs, still open, median hours, past 2 compactions, rotated, pushes, tokens,
        tasks touched/done, output tokens per task done. Human messages per task the runs touched, as a quality signal."""
        rows = self.runs(since=since, limit=100000)
        out = {}
        for r in rows:
            k = out.setdefault(r["kind"], {"runs": 0, "open": 0, "hours": [], "over_2_compactions": 0, "rotated": 0,
                                           "pushes": 0, "tokens_out": 0, "tasks_touched": 0, "tasks_done": 0})
            k["runs"] += 1
            k["open"] += r["ended_at"] is None
            end = _parse_at(r["ended_at"]) or datetime.now(timezone.utc)
            start = _parse_at(r["started_at"])
            if start:
                k["hours"].append((end - start).total_seconds() / 3600)
            k["over_2_compactions"] += (r["compactions"] or 0) >= 2
            k["rotated"] += r["end_reason"] in ("clear", "rotated")
            k["pushes"] += r["pushes"] or 0
            k["tokens_out"] += r["tokens_out"] or 0
            k["tasks_touched"] += r["tasks_touched"]
            k["tasks_done"] += r["tasks_done"]
        for k in out.values():
            h = sorted(k.pop("hours"))
            k["median_hours"] = round(h[len(h) // 2], 1) if h else None
            k["tokens_out_per_task_done"] = round(k["tokens_out"] / k["tasks_done"]) if k["tasks_done"] else None
        return out

    def promote(self, ref, actor="cli", size="build", lane=None) -> dict:
        """A chore that is really a project (or a watch, or a recurring check): change its size (and lane) so it leaves
        the daily chore list and the defer cap. Builds go to lane 'builds' unless a lane is given."""
        size = normalize_size(size) or "build"
        lane = normalize_lane(lane) if lane else ("builds" if size == "build" else None)
        c = self._conn()
        try:
            with _Tx(c):
                t = self._agent_row(c, ref)
                sets = {"size": size}
                if lane:
                    sets["lane"] = lane
                # the claim was for the old size's run; release it so the lane that now owns the task can take it
                sets["claimed_by"] = ""
                sets["claim_until"] = None
                cols = ", ".join(f"{k}=?" for k in sets)
                c.execute(f"UPDATE tasks SET {cols}, updated_at=? WHERE id=?", (*sets.values(), now(), t["id"]))
                _event(c, t["id"], actor, "updated", {"fields": ["size", "lane"] if lane else ["size"],
                                                      "promoted": {"size": size, "lane": lane},
                                                      "released": t["claimed_by"] or None})
                return _task(c, c.execute("SELECT * FROM tasks WHERE id=?", (t["id"],)).fetchone())
        finally:
            c.close()

    def calibration(self) -> dict:
        c = self._conn()
        try:
            return _calibration(c)
        finally:
            c.close()

    def agent_queue(self, lane=None) -> dict:
        """Per lane: open (due now), claimed, parked (waiting), chronic (put off DEFER_CAP+ times), builds; plus rows."""
        c = self._conn()
        try:
            ts = now()
            rows = [dict(r) for r in c.execute("SELECT * FROM tasks WHERE status IN ('open','waiting')")]
            out = {}
            items = []
            for r in rows:
                if not is_agent_task(r):
                    continue
                ln = r["lane"] or "general"
                if lane and ln != lane:
                    continue
                b = out.setdefault(ln, {"open": 0, "claimed": 0, "waiting": 0, "chronic": 0, "build": 0, "watch": 0})
                claimed = bool(r["claimed_by"] and r["claim_until"] and r["claim_until"] > ts)
                b["open" if r["status"] == "open" else "waiting"] += 1
                b["claimed"] += claimed
                b["chronic"] += (r["defers"] or 0) >= DEFER_CAP
                b["build"] += (r["size"] == "build")
                b["watch"] += (r["size"] == "watch")
                items.append({"id": r["id"], "key": r["key"], "title": r["title"], "status": r["status"], "lane": ln,
                              "size": r["size"] or "chore", "defers": r["defers"] or 0, "defer_reason": r["defer_reason"],
                              "waiting_on": r["waiting_on"], "priority": r["priority"],
                              "claimed_by": r["claimed_by"] if claimed else "", "claim_until": r["claim_until"] if claimed else None})
            items.sort(key=lambda x: (x["status"] != "open", -x["defers"], x["priority"]))
            return {"lanes": out, "tasks": items}
        finally:
            c.close()

    def agent_stats(self, since=None) -> dict:
        """What each agent actor did on agent tasks since `since`: done, cancelled, defers, claims, handled human
        actions; and how the human treated agents' work (their cancels and reopens of tasks they made)."""
        since = since or parse_since("7d")
        c = self._conn()
        try:
            tasks = {r["id"]: dict(r) for r in c.execute("SELECT * FROM tasks")}
            per = {}
            def b(a):
                return per.setdefault(a, {"done": 0, "cancelled": 0, "defers": 0, "claimed": 0, "handled": 0,
                                          "created": 0, "founder_cancelled": 0, "founder_reopened": 0})
            for e in c.execute("SELECT * FROM events WHERE at>=? ORDER BY seq", (since,)):
                t = tasks.get(e["task_id"])
                if not t:
                    continue
                a, k = e["actor"], e["kind"]
                if a == "founder":
                    if is_agent_task(t):
                        continue
                    maker = t["created_by"] or "cli"
                    if k == "cancelled":
                        b(maker)["founder_cancelled"] += 1
                    elif k == "reopened":
                        b(maker)["founder_reopened"] += 1
                    continue
                if k == "handled":
                    b(a)["handled"] += 1
                elif k == "created":
                    b(a)["created"] += 1
                elif k == "claimed":
                    b(a)["claimed"] += 1
                elif is_agent_task(t) and k in ("done", "cancelled"):
                    b(a)[k] += 1
                elif is_agent_task(t) and k == "waiting":
                    try:
                        if json.loads(e["detail"] or "{}").get("defer"):
                            b(a)["defers"] += 1
                    except ValueError:
                        pass
            return {"since": since, "actors": per}
        finally:
            c.close()

    def set_note(self, ref, note, actor="cli", base=None, sent=(), append=False, once=None, instead=None, over=()) -> dict:
        """`append`: `note` goes below what is stored, read in the same transaction, so nothing written at that moment is lost (streaming
        mode adds to a note the page cannot see). `once`: a mark for this save; sent again with it, it is not stored twice, nor put back over
        what was written since. `over`: the marks of earlier saves this one takes the place of: one of them that arrives only now is not stored.
        `instead`: see add_to_note; `over` has the mark it was sent with. The marks of `sent` are the last ones of `over`, in the same order (None: not known).
        `base`: the note as the page last showed or saved it ; `sent`: see merge_note."""
        note, added = _str("note", note, LIMITS["note"], multiline=True), None
        c = self._conn()
        try:
            with _Tx(c):
                t = resolve(c, ref)
                if once and c.execute("SELECT 1 FROM events WHERE task_id=? AND kind IN ('note', 'note-same') AND (json_extract(detail, '$.once')=? OR "
                                      "EXISTS (SELECT 1 FROM json_each(detail, '$.over') WHERE value=?)) LIMIT 1", (t["id"], once, once)).fetchone():
                    return {"task": _task(c, t), "changed": False}
                marked = list(over)[-len(sent):] if sent and len(over) >= len(sent) else [None] * len(sent)
                texts = {m: x for m, x in zip(marked, sent) if m}
                came, out = _notes_came(c.execute("SELECT kind, detail FROM events WHERE task_id=? AND kind IN ('note', 'note-same') ORDER BY seq", (t["id"],)),
                                        over, texts, base) if any(over) else ({}, ())
                if append:
                    old = t["note"] or ""
                    if note.strip():
                        self._leave_human_note(c, t, actor)      # before the length is looked at: the line goes in the thread then
                    merged = add_to_note(old, note, instead if came or not any(over) else None, bool(came))      # what never came is not in the note
                else:
                    # one that never came is not in the note: the same words there are somebody else's. Of one that came and whose text did not fit: what it added
                    own = [texts.get(m) or came[m] for m in over if m in came] + [x for m, x in zip(marked, sent) if not m]
                    merged = merge_note(base, t["note"] or "", note, own, out, bool(over) and all(over) and len(over) == len(sent))
                merged = _str("note", merged, LIMITS["note"], multiline=True)
                if merged != note:
                    note, added = merged, note
                marks = {**({"once": once} if once else {}), **({"over": [m for m in over if m]} if any(over) else {})}
                if t["note"] == note:
                    if marks:      # nothing to store (they took their words back), but it, or a save it takes the place of, may still arrive. Not a note of theirs: no agent is told
                        _event(c, t["id"], actor, "note-same", marks, now())
                    return {"task": _task(c, t), "changed": False}
                _refuse_credential(note if added is None else added, actor)
                self._leave_human_note(c, t, actor)
                ts = now()
                c.execute("UPDATE tasks SET note=?, note_at=?, updated_at=? WHERE id=?", (note, ts, ts, t["id"]))
                _event(c, t["id"], actor, "note", {"note": note, "previous": t["note"], **marks}, ts)
                return {"task": _task(c, c.execute("SELECT * FROM tasks WHERE id=?", (t["id"],)).fetchone()),
                        "changed": True}
        finally:
            c.close()

    @staticmethod
    def _withdraw_approvals(c, t, ts, why="cancelled") -> dict:
        """The columns that change when a task is cancelled, or an agent changes a file the human had before them when they
        decided (`why`): its approvals become stale, except a text already used: it was sent,
        so there is nothing left to decide, and it is never ready again."""
        sent = Store._sent(c, t["id"], t["answers"])
        gone = {i for i, a in t["answers"].items() if is_approval(a) and a.get("decision") != "stale" and i not in sent}
        if not gone:
            return {}
        answers = {i: _stale_note(a, ts, why, True) if i in gone else a for i, a in t["answers"].items()}
        return {"answers": json.dumps({str(i): a for i, a in answers.items()}, ensure_ascii=False),
                "steps_done": json.dumps([i for i in t["steps_done"] if i not in gone])}

    @staticmethod
    def _file_changed(c, task_id, by, ts, closed=False) -> bool:
        """An agent replaced or removed a file of its own: what the human approved with it in sight is to be decided again. The event
        says so as a changed text does (`approvals_cleared`): the alert on their phone goes by it. True when an approval ended.
        `closed`: on a closed task too, for `ftask import`, where the file is gone already and the human is told in the terminal."""
        t = _task(c, c.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone())
        cols = Store._withdraw_approvals(c, t, ts, "file")
        if cols and t["status"] in CLOSED and not closed:      # they would never hear of it
            raise ValidationError(f"the human approved a text with this file in sight and the task is {t['status']}: reopen the task first (add it again with reopen), then change the file; they are asked to approve again")
        if cols:
            c.execute(f"UPDATE tasks SET {', '.join(k + '=?' for k in cols)} WHERE id=?", (*cols.values(), task_id))
            was, left = t["answers"], json.loads(cols["answers"])
            _event(c, task_id, by, "updated", {"fields": ["files"], "steps_reset": False,
                                               "approvals_cleared": sorted(i + 1 for i in was if left[str(i)] != was[i])}, ts)
        return bool(cols)

    def _leave_human_note(self, c, t, actor) -> None:
        if _actor(actor) != "founder" and t["note"] and self.human_note(c, t["id"]):
            raise HumansNote("the note on this task is the human's own words and stays as it is: "
                             "write to them with `ftask reply`, or say what you did with `ftask handled`")

    @staticmethod
    def human_note(c, task_id) -> str:
        """What the human last wrote in the task's note ('' when they never did, cleared it, or put the agent's note they had changed back as
        it was). Once they had emptied it, the same words are their own."""
        note = None
        for r in c.execute("SELECT actor, detail FROM events WHERE task_id=? AND kind='note' ORDER BY seq DESC", (task_id,)):
            x = json.loads(r["detail"]).get("note") or ""
            if note is None:
                note = x if r["actor"] == "founder" else None
            elif r["actor"] != "founder":
                return "" if x.rstrip() == note.rstrip() else note      # words taken back on air leave no space at its end
            if note is not None and not x.strip():
                break
        return note if note and note.strip() else ""

    @staticmethod
    def _note_by(c, task_id) -> str:
        """Who last wrote the task's note ('' when nobody has)."""
        r = c.execute("SELECT actor FROM events WHERE task_id=? AND kind='note' ORDER BY seq DESC LIMIT 1", (task_id,)).fetchone()
        return r["actor"] if r else ""

    def add_to_note(self, ref, line, actor="cli") -> dict:
        """An agent's own record on a task (evidence, why it was dropped): a line added to the note, or, when the note is the
        human's, a line in the thread, so their words stay as they wrote them."""
        try:
            return self.set_note(ref, line, actor=actor, append=True)
        except HumansNote:
            return self.add_reply(ref, line, actor=actor)

    def add_message(self, ref, text, actor="founder", extra=None, once=None) -> dict:
        """The human's chat message to the agent that owns the task. Recorded only as the actor `founder` (the
        signed-in web board). Does not touch the task: status, note and ticks stay as they are. `once`: a mark kept with the message;
        the same message sent again with it (the answer to the first was lost) is stored only once."""
        if actor != "founder":
            raise ValidationError("a message is written by the human on the web board; agents answer with `ftask reply`")
        _refuse_credential(text)
        text = _str("message", text, LIMITS["message"], required=True, multiline=True)
        c = self._conn()
        try:
            with _Tx(c):
                t = resolve(c, ref)
                # also in an ask its chat moved to: what they had typed went along there, and the answer that said so may have been lost. Not in one they cancelled (_goes_to)
                had = once and c.execute("SELECT seq FROM events WHERE (task_id=? OR task_id IN (SELECT a.id FROM events m JOIN tasks a ON a.id=json_extract(m.detail, '$.ask') WHERE m.task_id=? AND m.kind='moved' AND a.status!='cancelled')) "
                                         "AND actor=? AND kind='message' AND json_extract(detail, '$.once')=? AND json_extract(detail, '$.text')=? LIMIT 1",
                                         (t["id"], t["id"], actor, once, text)).fetchone()
                if not had and self._goes_to(c, t["id"]):
                    raise ChatMoved("this chat is carried on in Ask: write there, or open the task again")
                seq = had["seq"] if had else _event(c, t["id"], actor, "message", {**(extra or {}), "text": text, **({"once": once} if once else {})})
                return {"task": _task(c, c.execute("SELECT * FROM tasks WHERE id=?", (t["id"],)).fetchone()), "seq": seq}
        finally:
            c.close()

    def record_delivery(self, ref, how, upto=None, actor="board/push") -> dict:
        """The push hook says where the human's messages up to event `upto` went (how: pushed, opened, held, opening, busy,
        responder, queued). Shown as the Delivered mark under their messages. Changes nothing on the task."""
        if how not in DELIVERED_HOWS:
            raise ValidationError("how must be one of: " + ", ".join(DELIVERED_HOWS))
        c = self._conn()
        try:
            with _Tx(c):
                t = resolve(c, ref)
                upto = upto or c.execute("SELECT MAX(seq) FROM events WHERE task_id=? AND actor='founder' AND kind='message'",
                                         (t["id"],)).fetchone()[0]
                if not upto:
                    return {"seq": None, "id": t["id"]}
                return {"seq": _event(c, t["id"], actor, "delivered", {"how": how, "upto": int(upto)}), "id": t["id"]}
        finally:
            c.close()

    def mark_seen(self, ref, actor) -> bool:
        """An agent read this task (`ftask show`): a `seen` event when a human message is newer than anything this agent has
        read, replied or confirmed since, so the board can show Seen under it and _wrote_since knows who has read what. One event per
        new message and agent, never by the human or the board itself. {"also": true} when another agent has it already and this one
        has done nothing here yet: a look in passing, which puts the message in nobody's hands (start_claim). Returns whether one
        was written. Reading must not wait for this mark: when the database is busy it is left out, and the next read writes it."""
        who = _actor(actor)
        if who == "founder" or who.startswith(NO_READERS):
            return False
        c = self._conn()
        try:
            c.execute("PRAGMA busy_timeout=300")
            t = resolve(c, ref)
            if not self._to_mark(c, t["id"], who):
                return False
            with _Tx(c):
                mark = self._to_mark(c, t["id"], who)
                if mark:
                    _event(c, t["id"], who, "seen", mark)
                return bool(mark)
        except DatabaseBusy:
            return False
        finally:
            c.close()

    def check_close(self, ref, actor) -> None:
        """Raises when an agent would close this task over a message of the human that it has not read; for a caller that writes something first."""
        c = self._conn()
        try:
            self._may_close(c, resolve(c, ref)["id"], actor)
        finally:
            c.close()

    @classmethod
    def _may_close(cls, c, task_id, actor) -> None:
        if cls._wrote_since(c, task_id, actor):
            raise ValidationError(f"the human wrote again after you last read this task: read it (`ftask show {task_id} --by={shlex.quote(_actor(actor))}`), answer that too, then close it")

    @staticmethod
    def _started(c, task_id) -> dict:
        """{session: detail of its `starting` event} of the agents that starter.py started for this ask."""
        return {r["session"]: json.loads(r["detail"]) for r in c.execute(
            "SELECT k.session, s.detail FROM events s JOIN events k ON k.seq=s.seq+1 AND k.task_id=s.task_id WHERE s.task_id=? AND s.kind='starting' "
            "AND k.kind='taken' AND k.session!=''", (task_id,))}

    @staticmethod
    def _carried(c, task_id):
        """The `carried` event of an ask that carries on the chat of a task (move_chat), or None."""
        r = c.execute("SELECT detail FROM events WHERE task_id=? AND kind='carried' ORDER BY seq DESC LIMIT 1", (task_id,)).fetchone()
        return json.loads(r["detail"]) if r else None

    @classmethod
    def _in_chat(cls, c, task_id, before=False):
        """(sql, args) for the events `e` of this chat: those of the task itself and, for an ask that carries on the chat of a task, what was said and
        read there between the move before it and this one (move_chat); `before`: and before that. What happens on that task later is about the task, not the ask."""
        d = cls._carried(c, task_id)
        return ("(e.task_id=? OR (e.task_id=? AND e.seq>? AND e.seq<?))", (task_id, d["task"], 0 if before else d["start"], d["end"])) if d else ("e.task_id=?", (task_id,))

    @classmethod
    def _their_messages(cls, c, task_id):
        """The seqs of their first message, also from before an earlier move, and of the newest in this chat; None when there is none."""
        def seq(which, before):
            chat, args = cls._in_chat(c, task_id, before)
            return c.execute(f"SELECT {which}(e.seq) FROM events e WHERE {chat} AND e.actor='founder' AND e.kind='message'", args).fetchone()[0]
        return seq("MIN", True), seq("MAX", False)

    @classmethod
    def _wrote_since(cls, c, task_id, actor):
        """The seq of their newest message when this agent has read (or answered, or confirmed) an earlier one and has not read this one, else None. What
        it wrote since, a reply or a `handled`, says nothing: it can be about the earlier message, and closing the task on it would leave
        this one unread for good, with nothing in `ftask unhandled`. Never for whom mark_seen writes nothing down: the human, a person at
        a terminal, the board and scripts."""
        who, session = _actor(actor), agent_session()
        first, last = cls._their_messages(c, task_id)
        if not last or who in ("founder", "cli") or who.startswith(NO_READERS):
            return None
        started = cls._started(c, task_id).get(session) if session else None
        chat, args = cls._in_chat(c, task_id, before=True)
        read = [started["upto"]] if started else []
        read += [json.loads(e["detail"] or "{}").get("upto") or e["seq"] for e in c.execute(
            # an answer or a `handled` counts only when they had written something by then
            f"SELECT seq, actor, session, detail FROM events e WHERE {chat} AND actor!='founder' AND (kind='seen' OR (kind IN ('reply','handled') AND seq>? AND seq<?))",
            (*args, first, last))
            if _same_agent(session, who, e["session"] or "", e["actor"])]
        d = cls._carried(c, task_id)
        if d:                                              # it read the task after the chat had moved: what moved is still to be read there, and nothing later is
            read += [min(json.loads(e["detail"] or "{}").get("upto") or e["seq"], d["end"]) for e in c.execute(
                "SELECT seq, actor, session, detail FROM events WHERE task_id=? AND actor!='founder' AND kind='seen' AND seq>?", (d["task"], d["end"]))
                if _same_agent(session, who, e["session"] or "", e["actor"])]
        return last if read and max(read) < last else None

    @classmethod
    def _to_mark(cls, c, task_id, who):
        """The detail of the `seen` event that this agent's reading makes now, or None: there is no message, or it has read the newest."""
        last = cls._their_messages(c, task_id)[1]
        if not last:
            return None
        session = agent_session()
        chat, args = cls._in_chat(c, task_id)
        read = [(e["seq"] > last, _same_agent(session, who, e["session"] or "", e["actor"]), bool(json.loads(e["detail"] or "{}").get("also")))
                for e in c.execute(f"SELECT seq, actor, session, detail FROM events e WHERE {chat} AND actor!='founder' AND kind IN "
                                   "('seen','reply','handled') AND NOT " + FORWARDED, args)]
        if any(since and mine for since, mine, _ in read) and not cls._wrote_since(c, task_id, who):
            return None
        passing = any(since for since, _, _ in read) and not any(mine and not also for _, mine, also in read)
        return {"upto": last, **({"also": True} if passing else {})}

    # ---- the Ask page (ftask/ask.py) ---------------

    def ask_set_line(self, ref, line, project, actor, how, only_if_empty=False) -> dict:
        """Put an ask under a product line (and its project), recording who chose it: an `asked-of` event {"line", "name",
        "how"}. With only_if_empty (the model's pick) a line the human set in the meantime is never overwritten.
        Returns {"task", "changed", "from": the line it had}."""
        line, project = normalize_line(line), _str("project", project, LIMITS["project"], required=True)
        c = self._conn()
        try:
            with _Tx(c):
                t = resolve(c, ref)
                if t["line"] == line or (only_if_empty and t["line"]):
                    return {"task": _task(c, t), "changed": False, "from": t["line"]}
                ts = now()
                # moved to another product: whoever held it no longer does
                c.execute("UPDATE tasks SET line=?, project=?, updated_at=?, claimed_by='', claim_until=NULL WHERE id=?",
                          (line, project, ts, t["id"]))
                c.execute("DELETE FROM owners WHERE task_id=?", (t["id"],))
                _event(c, t["id"], actor, "asked-of", {"line": line, "name": project, "how": how, "from": t["line"]}, ts)
                return {"task": _task(c, c.execute("SELECT * FROM tasks WHERE id=?", (t["id"],)).fetchone()),
                        "changed": True, "from": t["line"]}
        finally:
            c.close()

    @staticmethod
    def _goes_to(c, task_id):
        """The row of the ask that replies to this task go to, or None. Never one they have cancelled: nobody looks there."""
        m = _moved(c, task_id)
        return m and c.execute("SELECT * FROM tasks WHERE id=? AND status!='cancelled'", (m["ask"],)).fetchone()

    def move_chat(self, ref, ask, nonce, text="", upto=None, closer="board/ask", same_s=0, actor="founder", once=None) -> dict:
        """The chat on a task carries on in an ask made for it here, all in one transaction: the ask, the links between the two (see
        _threads), the end of the task, and `text` (what they had typed) as the ask's first message. `ask`: the fields of the ask.
        `nonce` stands for this one press: sent again, it finds the ask it made and changes nothing. `upto`: the last event of the chat
        that was on their screen; a later reply is unread in the ask. `same_s`: a `text` that they already sent as the last message, at most
        this long ago, is not sent twice. `once`: the mark `text` was sent with (add_message); with it only that decides whether `text` is in the
        chat already, never its words.
        The task is closed by the board, not by them: their own Done means "go ahead" to an agent, and here they approved and answered
        nothing. A task of the agents' own stays on their list, and a closed one stays as it is.
        Returns {"ask": its id, "task", "closed"}."""
        if text:
            _refuse_credential(text)
            text = _str("message", text, LIMITS["message"], required=True, multiline=True)
        fields = normalize_fields(ask)
        c = self._conn()
        try:
            with _Tx(c):
                t, ts = resolve(c, ref), now()
                moves = [{**json.loads(e["detail"]), "seq": e["seq"]} for e in
                         c.execute("SELECT seq, detail FROM events WHERE task_id=? AND kind='moved' ORDER BY seq", (t["id"],))]
                again = next((m for m in moves if m["nonce"] == nonce), None)
                if again:
                    return {"ask": again["ask"], "task": _task(c, t), "closed": False}
                if is_ask_key(t["key"]):
                    raise ValidationError("this is an ask already")
                if self._goes_to(c, t["id"]):
                    raise ChatMoved("this chat is carried on in Ask already")
                start = moves[-1]["seq"] if moves else 0
                said = _threads(c, [t["id"]], (start, 1 << 62)).get(t["id"], _NO_THREAD)["thread"]
                if not said and not text:
                    raise ValidationError("there are no messages to move" if not moves else "there is nothing new to move since the last time")
                last = said[-1] if said else None
                if once:
                    if any(m.get("once") == once and m["text"] == text for m in said):
                        text = ""
                elif last and last["kind"] == "message" and last["text"] == text and (datetime.now(timezone.utc) - _parse_at(last["at"])).total_seconds() < same_s:
                    text = ""
                mark = {"once": once} if once and text else {}
                a = self._create(c, fields, closer)["task"]["id"]
                close = t["status"] not in CLOSED and not is_agent_task(dict(t))
                end = _event(c, t["id"], closer, "moved", {"ask": a, "nonce": nonce, "closed": close, **mark}, ts)
                upto = end if upto is None else min(end, max(0, upto))
                _event(c, a, closer, "carried", {"task": t["id"], "title": t["title"], "start": start, "end": end, "upto": upto}, ts)
                c.execute("INSERT INTO owners(task_id, context, at) SELECT ?, context, at FROM owners WHERE task_id=?", (a, t["id"]))
                if close:
                    c.execute("UPDATE tasks SET status='done', waiting_on='', done_at=?, updated_at=?, claimed_by='', claim_until=NULL WHERE id=?",
                              (ts, ts, t["id"]))
                    _event(c, t["id"], closer, "done", {"from": t["status"], "waiting_on": "", "moved_to": a}, ts)
                if text:
                    _event(c, a, actor, "message", {"text": text, "upto": upto, **mark}, ts)
                return {"ask": a, "task": _task(c, resolve(c, t["id"])), "closed": close}
        finally:
            c.close()

    def ask_route(self, ref, how, actor, seat="", session="", pane="", upto=None) -> dict:
        """Where the push hook sent an ask, up to their message `upto`: a `routed` event (how: pushed, held, opening, opened, busy, responder). The agent
        window that has it becomes the task's owner, so the follow-up loop can remind it before it has answered anything."""
        c = self._conn()
        try:
            with _Tx(c):
                t = resolve(c, ref)
                ts = now()
                seq = _event(c, t["id"], actor, "routed", {"how": how, "seat": seat, "session": session, "pane": pane, **({"upto": int(upto)} if upto else {})}, ts)
                c.execute("DELETE FROM owners WHERE task_id=?", (t["id"],))
                if session and pane:
                    c.execute("INSERT INTO owners(task_id, context, at) VALUES(?,?,?)",
                              (t["id"], json.dumps({"session": session, "pane": pane}), ts))
                return {"seq": seq, "id": t["id"]}
        finally:
            c.close()

    def asks(self, prefix, limit=30) -> list:
        """The newest `limit` asks by last message or reply, newest first: task dicts plus `ask_events` (the asked-of, routed
        and handled events, oldest first)."""
        c = self._conn()
        try:
            rows = c.execute(
                "SELECT t.*, (SELECT MAX(seq) FROM events e WHERE e.task_id=t.id AND e.kind IN ('created','message','reply')) AS last "
                "FROM tasks t WHERE t.key >= ? AND t.key < ? AND t.status != 'cancelled' ORDER BY last DESC LIMIT ?",
                (prefix, prefix + "\U0010ffff", limit)).fetchall()
            out = []
            for t in _tasks(c, rows):
                t = _as_ask(c, t)
                t["ask_events"] = self._ask_events(c, t["id"])
                out.append(t)
            return out
        finally:
            c.close()

    @staticmethod
    def _ask_events(c, task_id) -> list:
        return [row_to_event(e) for e in c.execute(
            "SELECT * FROM events WHERE task_id=? AND kind IN ('asked-of','routed','handled') ORDER BY seq", (task_id,))]

    def ask(self, ref) -> dict:
        c = self._conn()
        try:
            t = _as_ask(c, _task(c, resolve(c, ref)))
            t["ask_events"] = self._ask_events(c, t["id"])
            return t
        finally:
            c.close()

    def asks_unread(self, prefix) -> int:
        """How many asks have an agent's reply they have not seen (the number on the Ask tab)."""
        c = self._conn()
        try:
            ids = [r[0] for r in c.execute("SELECT id FROM tasks WHERE key >= ? AND key < ? AND status != 'cancelled'",
                                           (prefix, prefix + "\U0010ffff"))]
            return sum(1 for n in range(0, len(ids), IDS_MAX) for e in _threads(c, ids[n:n + IDS_MAX]).values() if e["unread_replies"])
        finally:
            c.close()

    def line_samples(self, since, per_line=6) -> dict:
        """{line: {"project": its most used project name, "titles": [newest task titles]}} over tasks touched since
        `since`: what the product picker knows about each line. The agents' own tasks name no project."""
        c = self._conn()
        try:
            out = {}
            for r in c.execute("SELECT line, project, title, key FROM tasks WHERE line IS NOT NULL AND line != '' AND updated_at >= ? "
                               "ORDER BY updated_at DESC", (since,)):
                d = out.setdefault(r["line"], {"projects": {}, "titles": []})
                if not is_agent_task({"project": r["project"], "key": r["key"]}):
                    d["projects"][r["project"]] = d["projects"].get(r["project"], 0) + 1
                if len(d["titles"]) < per_line:
                    d["titles"].append(r["title"])
            return {k: {"project": max(v["projects"], key=v["projects"].get) if v["projects"] else "", "titles": v["titles"]}
                    for k, v in out.items()}
        finally:
            c.close()

    def add_reply(self, ref, text, actor="cli") -> dict:
        """An agent's reply in the task's chat. Never changes the task's status. When the human has moved the chat to an ask, the reply goes
        there, for an agent at work on the task may not know: the result's task is then the ask, and `moved_from` the task."""
        if _actor(actor) == "founder":
            raise ValidationError("the actor 'founder' (the human) is reserved for the web board; a reply is written by an agent")
        text = _str("reply", text, LIMITS["reply"], required=True, multiline=True)
        _refuse_credential(text, actor)
        c = self._conn()
        try:
            with _Tx(c):                 # where the chat is now is read in the same transaction: no move can come in between
                t = resolve(c, ref)
                to = self._goes_to(c, t["id"])
                seq = _event(c, (to or t)["id"], actor, "reply", {**({"for": t["id"]} if to else {}), "text": text})
                return {"task": _task(c, to or t), "seq": seq, **({"moved_from": t["id"]} if to else {})}
        finally:
            c.close()

    # ---- who does an ask (routing.py), and who has started on it

    def get_pref(self, name):
        """A setting the human made on the board, or None. One that cannot be read counts as none."""
        c = self._conn()
        try:
            r = c.execute("SELECT value FROM prefs WHERE name=?", (name,)).fetchone()
            return json.loads(r["value"]) if r else None
        except ValueError:
            return None
        finally:
            c.close()

    def set_pref(self, name, value) -> dict:
        c = self._conn()
        try:
            with _Tx(c):
                c.execute("INSERT INTO prefs(name, value, at) VALUES (?,?,?) ON CONFLICT(name) DO UPDATE SET value=excluded.value, at=excluded.at",
                          (name, json.dumps(value, ensure_ascii=False), now()))
            return value
        finally:
            c.close()

    def edit_pref(self, name, change):
        """Set a pref to change(what it is now, None when unset), in one transaction."""
        c = self._conn()
        try:
            with _Tx(c):
                r = c.execute("SELECT value FROM prefs WHERE name=?", (name,)).fetchone()
                try:
                    old = json.loads(r["value"]) if r else None
                except ValueError:
                    old = None
                value = change(old)
                c.execute("INSERT INTO prefs(name, value, at) VALUES (?,?,?) ON CONFLICT(name) DO UPDATE SET value=excluded.value, at=excluded.at",
                          (name, json.dumps(value, ensure_ascii=False), now()))
            return value
        finally:
            c.close()

    def rev_key(self) -> bytes:
        """This board's key for redact.step_rev, made once and kept, so a page on air still fits after a restart."""
        c = self._conn()
        read = lambda: c.execute("SELECT value FROM prefs WHERE name='rev_key'").fetchone()
        try:
            if not read():                                   # only then a write, which waits for other programs
                with _Tx(c):
                    c.execute("INSERT OR IGNORE INTO prefs(name, value, at) VALUES ('rev_key',?,?)", (json.dumps(secrets.token_hex(32)), now()))
            return str(read()["value"]).encode()
        finally:
            c.close()

    def set_wanted(self, ref, wanted, actor="founder") -> None:
        """The agent, model and effort the human chose for an ask: written by the signed-in board only."""
        if actor != "founder":
            raise ValidationError("who does an ask is chosen by the human on the board")
        c = self._conn()
        try:
            with _Tx(c):
                _event(c, resolve(c, ref)["id"], actor, "wanted", wanted)
        finally:
            c.close()

    def take(self, ref, step="", actor="cli") -> dict:
        """An agent says it starts on this task, or what it is doing on it now: a `taken` event {"step"}, shown to the human. Refused
        while another agent that took it has shown a sign of life on it in the last TAKEN_S, so two do not do the same work. Two sessions
        that go by one name are two agents (agent_session)."""
        who, step = _actor(actor), " ".join(_str("step", step or "", LIMITS["step_text"], multiline=True).split())
        if who == "founder" or str(who).startswith("board/"):
            raise ValidationError("only an agent takes a task")
        _refuse_credential(step, who)
        c = self._conn()
        try:
            with _Tx(c):
                t = resolve(c, ref)
                if t["status"] in CLOSED:
                    to = self._goes_to(c, t["id"])
                    raise ValidationError(f"the human carries this on in the ask {to['id']}: take that one" if to else f"this task is already {t['status']}")
                cur = _taken(c, t["id"])
                mine = cur and _same_agent(cur["session"], cur["by"], agent_session(), who)
                if cur and not mine and cur["age"] < TAKEN_S:
                    other = f"another session of {who}" if cur["by"] == who else cur["by"]
                    raise ValidationError(f"{other} is working on this (last sign of life {int(cur['age'] // 60)} min ago): leave it, or ask the human")
                _event(c, t["id"], who, "taken", {"step": step[:TAKEN_STEP]})
                return {"task": _task(c, t), "from": cur["by"] if cur and not mine else None}
        finally:
            c.close()

    def taken(self, ref) -> dict | None:
        """{"by", "step", "age", "replied"} of the agent that has started on this task and not finished, else None. age: seconds since its last
        sign of life on it; replied: it has written an answer since it last said what it was doing."""
        c = self._conn()
        try:
            t = resolve(c, ref)
            return None if t["status"] in CLOSED else _taken_out(_taken(c, t["id"]))
        finally:
            c.close()

    # ---- an agent that the board starts itself (starter.py)

    def start_claim(self, ref, seq, agent, by="started/agent", session="") -> bool:
        """May an agent be started for their message `seq`, and is it this caller that starts it? Looked at and written down in one
        transaction (a `starting` event), so one message starts one agent, whoever else is looking; and the ask is taken for that agent, named `by`
        in `session`, so no other takes it while the program starts (start_ended frees it). Yes when it is the newest message on an open ask
        and no agent has it: none has taken the ask, read or answered that message, got it from a hook, or been started for it.
        With `session` the caller holds the ask's lock (starter.py), as whoever starts an agent does until that agent has ended. So one started
        earlier that still seems to have the ask is gone: its starter was ended before it could say so (a restart of the service on Windows).
        And what such an agent only read is not in anybody's hands now, nor is a message it had not read when it answered an earlier one."""
        c = self._conn()
        try:
            with _Tx(c):
                t = resolve(c, ref)
                newest = c.execute("SELECT MAX(seq) FROM events WHERE task_id=? AND kind='message' AND actor='founder'", (t["id"],)).fetchone()[0]
                on = _taken(c, t["id"])
                ended = self._started(c, t["id"]) if session else {}
                if on and on["session"] in ended:
                    d = ended[on["session"]]
                    _event(c, t["id"], "board/start", "released", {"take": on["seq"]})
                    if not on["replied"]:
                        _event(c, t["id"], "board/start", "start-failed", {"text": "%s was started for this and was stopped without an answer." % d["agent"], "upto": d["upto"]})
                    on = None
                if t["status"] in CLOSED or not is_ask_key(t["key"]) or not seq or newest != seq or (on and on["age"] < TAKEN_S):
                    return False
                read = {s: d["upto"] for s, d in ended.items()}
                for e in c.execute("SELECT seq, kind, detail, session FROM events WHERE task_id=? AND actor!='founder' ORDER BY seq", (t["id"],)):
                    d = json.loads(e["detail"] or "{}")
                    if e["session"] in ended and e["kind"] == "seen":
                        read[e["session"]] = max(read[e["session"]], d["upto"])
                        continue
                    if d.get("also"):                       # it only looked at what another agent had: that one counts, or has ended
                        continue
                    if e["seq"] < seq or (e["kind"] == "reply" and read.get(e["session"], seq) < seq):
                        continue
                    got = (d.get("upto") or e["seq"]) >= seq
                    if (e["kind"] in ("reply", "handled") and not d.get("for")) or (got and (
                            e["kind"] in ("seen", "starting") or (e["kind"] in ("delivered", "routed") and d.get("how") in FINAL_HOWS))):
                        return False
                _event(c, t["id"], "board/start", "starting", {"upto": seq, "agent": agent})
                if session:
                    token = AGENT_SESSION.set(session)
                    try:
                        _event(c, t["id"], by, "taken", {"step": ""})
                    finally:
                        AGENT_SESSION.reset(token)
                return True
        finally:
            c.close()

    def start_ended(self, ref, seq, session, text="") -> None:
        """The agent started for their message `seq` has ended: what that session had taken is free again. `text`: why it gave no answer; a
        `start-failed` event, which is no reply: their messages stay unanswered."""
        c = self._conn()
        try:
            with _Tx(c):
                t = resolve(c, ref)
                cur = _taken(c, t["id"])
                if cur and session and cur["session"] == session:
                    _event(c, t["id"], "board/start", "released", {"take": cur["seq"]})
                if text:
                    _event(c, t["id"], "board/start", "start-failed", {"text": text, "upto": seq})
        finally:
            c.close()

    def answered(self, ref, seq) -> bool:
        """Has the ask been closed, or has an agent answered or confirmed their message `seq`?"""
        c = self._conn()
        try:
            t = resolve(c, ref)
            return t["status"] in CLOSED or c.execute("SELECT 1 FROM events e WHERE task_id=? AND seq>? AND actor!='founder' AND kind IN ('reply','handled') "
                                                      "AND NOT " + FORWARDED + " LIMIT 1", (t["id"], seq)).fetchone() is not None
        finally:
            c.close()

    def start_failed(self, ref) -> str:
        """Why the agent started for their newest message gave no answer, or "": nothing failed, or an agent or they have been on it since."""
        c = self._conn()
        try:
            t = resolve(c, ref)
            r = c.execute("SELECT seq, detail FROM events WHERE task_id=? AND kind='start-failed' ORDER BY seq DESC LIMIT 1", (t["id"],)).fetchone()
            d = json.loads(r["detail"]) if r else {}
            if not r or t["status"] in CLOSED or c.execute(
                    "SELECT 1 FROM events e WHERE task_id=? AND ((kind='message' AND actor='founder' AND seq>?) OR (kind IN ('reply','handled','taken') "
                    "AND actor!='founder' AND seq>? AND NOT " + FORWARDED + ")) LIMIT 1", (t["id"], d["upto"], r["seq"])).fetchone():
                return ""
            return d["text"]
        finally:
            c.close()

    def add_handled(self, ref, text, actor="cli") -> dict:
        """An agent confirms it acted on the human's latest close (done/cancelled) or message on this task, saying
        what it did. Never changes the task.
        Until this exists after their close, the task is listed by `ftask unhandled` and chased by the follow-up loop."""
        if _actor(actor) == "founder":
            raise ValidationError("the actor 'founder' (the human) is reserved for the web board; `handled` is written by an agent")
        text = _str("handled", text, LIMITS["reply"], required=True, multiline=True)
        _refuse_credential(text, actor)
        c = self._conn()
        try:
            with _Tx(c):
                t = resolve(c, ref)
                last = c.execute("SELECT MAX(seq) FROM events WHERE task_id=? AND actor='founder' AND kind IN "
                                 "('done','cancelled','message')", (t["id"],)).fetchone()[0]
                seq = _event(c, t["id"], actor, "handled", {"text": text, "founder_seq": last})
                return {"task": _task(c, c.execute("SELECT * FROM tasks WHERE id=?", (t["id"],)).fetchone()),
                        "seq": seq}
        finally:
            c.close()

    def unhandled(self, since=None, older_than_s=0) -> list:
        """Human actions no agent has confirmed acting on: per task, their latest close (done/cancelled, while the task
        is still closed) or chat message, with no agent `handled` event after it (for a message, an agent `reply`
        also counts). An ask (key under the Ask prefix) needs a reply AND an end: while it is open, a reply only counts for
        ASK_QUIET_S after the last thing an agent did on it, so "I am on it" from an agent that then died is chased too.
        `since`: only human actions after this ISO time. `older_than_s`: only those at least this old."""
        c = self._conn()
        try:
            q = ("SELECT e.task_id AS f_task, e.seq AS f_seq, e.kind AS f_kind, e.at AS f_at, t.*, "
                 "o.context AS f_owner, EXISTS(SELECT 1 FROM events a WHERE a.task_id=e.task_id AND a.seq>e.seq "
                 "AND a.actor!='founder' AND ((e.kind='message' AND a.kind IN ('handled','reply') AND NOT " + FORWARDED.replace("e.", "a.") + ") OR "
                 "(e.kind!='message' AND a.kind='handled'))) AS has_ack "
                 "FROM events e JOIN (SELECT task_id, MAX(seq) AS seq FROM events "
                 "WHERE actor='founder' AND kind IN ('done','cancelled','message') GROUP BY task_id) m "
                 "ON m.task_id=e.task_id AND m.seq=e.seq "
                 "JOIN tasks t ON t.id=e.task_id LEFT JOIN owners o ON o.task_id=e.task_id")
            args = []
            if since:
                q += " WHERE e.at > ?"
                args.append(since)
            cutoff = (datetime.now(timezone.utc) - timedelta(seconds=older_than_s)).isoformat(
                timespec="milliseconds").replace("+00:00", "Z")
            out = []

            def add(r):
                task = row_to_task(r)
                out.append({"id": task["id"], "key": task["key"], "project": task["project"], "title": task["title"],
                            "status": task["status"], "created_by": task["created_by"],
                            "founder_seq": r["f_seq"], "founder_kind": r["f_kind"], "founder_at": r["f_at"],
                            "owner": json.loads(r["f_owner"]) if r["f_owner"] else {},
                            "wanted": _as_ask(c, dict(task)).get("wanted"), "taken": _taken_out(_taken(c, task["id"])) if task["status"] not in CLOSED else None})
            for r in c.execute(q + " ORDER BY e.seq", args).fetchall():
                if r["f_at"] > cutoff:
                    continue
                if r["f_kind"] in CLOSED and r["status"] not in CLOSED:
                    continue  # reopened since: it is an open task again, not a missed close
                owed = self._owed_in_ask(c, r["f_task"], r["f_seq"], r["has_ack"]) if r["f_kind"] == "message" else None
                if owed is False:
                    continue
                if owed is None and r["has_ack"]:
                    if not self._ask_gone_quiet(c, r, {"kind": r["f_kind"], "seq": r["f_seq"]}):
                        continue
                add(r)
            # a question that went along to an ask, when the task it came from has gone on without it: owed in the ask, whatever became of the task
            for r in c.execute("SELECT t.*, o.context AS f_owner, k.detail AS carried FROM events k JOIN tasks t ON t.id=k.task_id LEFT JOIN owners o ON o.task_id=t.id "
                               "WHERE k.kind='carried' AND t.status!='cancelled' ORDER BY k.seq").fetchall():
                d = json.loads(r["carried"])
                f = c.execute("SELECT seq AS f_seq, kind AS f_kind, at AS f_at FROM events WHERE task_id=? AND seq>? AND seq<? AND actor='founder' AND kind='message' "
                              "ORDER BY seq DESC LIMIT 1", (d["task"], d["start"], d["end"])).fetchone()
                if not f or f["f_at"] > cutoff or (since and f["f_at"] <= since) or not self._next_act(c, d["task"], f["f_seq"]):
                    continue
                acked = c.execute("SELECT 1 FROM events e WHERE task_id=? AND seq>? AND seq<? AND actor!='founder' AND kind IN ('handled','reply') AND NOT " + FORWARDED +
                                  " LIMIT 1", (d["task"], f["f_seq"], d["end"])).fetchone()
                if self._owed_in_ask(c, d["task"], f["f_seq"], acked):
                    add({**dict(r), **dict(f)})
            return sorted(out, key=lambda x: x["founder_seq"])
        finally:
            c.close()

    @staticmethod
    def _next_act(c, task_id, seq):
        """The number of the next thing they wrote or closed on this task after `seq`, or None."""
        return c.execute("SELECT MIN(seq) FROM events WHERE task_id=? AND seq>? AND actor='founder' AND kind IN ('done','cancelled','message')", (task_id, seq)).fetchone()[0]

    @classmethod
    def _owed_in_ask(cls, c, task_id, seq, acked):
        """The chat with their message `seq` was moved to an ask: does an agent still owe them something there? By the rule for a message on an
        ask: a reply (`acked`: one came before the move) and an end, and no silence of ASK_QUIET_S in between. None: it was not moved, or that ask is gone."""
        m = c.execute("SELECT seq, at, detail FROM events WHERE task_id=? AND kind='moved' AND seq>? ORDER BY seq LIMIT 1", (task_id, seq)).fetchone()
        a = m and c.execute("SELECT id, status FROM tasks WHERE id=?", (json.loads(m["detail"])["ask"],)).fetchone()
        if not a:
            return None
        if a["status"] == "cancelled" or c.execute("SELECT 1 FROM events WHERE seq>? AND (task_id=? OR (task_id=? AND seq<?)) AND kind='handled' AND actor!='founder' LIMIT 1",
                                                   (seq, a["id"], task_id, cls._next_act(c, task_id, seq) or 1 << 62)).fetchone():
            return False
        said = c.execute("SELECT MAX(at) FROM events WHERE task_id=? AND kind IN ('reply','taken') AND actor!='founder'", (a["id"],)).fetchone()[0]
        if not acked and not c.execute("SELECT 1 FROM events WHERE task_id=? AND kind='reply' AND actor!='founder' LIMIT 1", (a["id"],)).fetchone():
            return True
        if a["status"] in CLOSED or c.execute("SELECT 1 FROM events WHERE task_id=? AND kind='message' AND actor='founder' LIMIT 1", (a["id"],)).fetchone():
            return False                                    # with a message of its own the ask itself is chased
        last = _parse_at(max(said or "", m["at"]))
        return last is not None and (datetime.now(timezone.utc) - last).total_seconds() >= ASK_QUIET_S

    @staticmethod
    def _ask_gone_quiet(c, t, act) -> bool:
        """Is this an open ask whose agent answered something and then went silent without closing or confirming it?"""
        if act["kind"] != "message" or t["status"] in CLOSED or not (t["key"] or "").startswith(settings.ask_prefix()):
            return False
        evs = c.execute("SELECT kind, at FROM events e WHERE task_id=? AND seq>? AND actor!='founder' AND kind NOT IN ('routed','asked-of','seen','delivered',"
                        "'starting','start-failed','released','kept') AND NOT " + FORWARDED + " ORDER BY seq", (t["id"], act["seq"])).fetchall()
        if not evs or any(e["kind"] == "handled" for e in evs):
            return False
        last = _parse_at(evs[-1]["at"])
        return last is not None and (datetime.now(timezone.utc) - last).total_seconds() >= ASK_QUIET_S

    def mark_read(self, ref, actor="founder", upto=None) -> dict:
        """The human has seen the replies on this task (clears the unread badge). No-op when nothing is unread. `upto`: only
        the replies up to this event number were on their screen; a later one stays unread."""
        c = self._conn()
        try:
            with _Tx(c):
                t = resolve(c, ref)
                if not _threads(c, [t["id"]]).get(t["id"], _NO_THREAD)["unread_replies"]:
                    return {"task": _task(c, t), "changed": False}
                _event(c, t["id"], actor, "read", {"upto": upto} if upto else {})
                return {"task": _task(c, c.execute("SELECT * FROM tasks WHERE id=?", (t["id"],)).fetchone()),
                        "changed": True}
        finally:
            c.close()

    def record_open(self, ref, actor="founder") -> dict:
        """The human opened this task's page: a `read` event with detail {"opened": true}, at most one per task per
        OPEN_MIN_GAP_S seconds. It exists so `time_spent` can see them looking at a task before they act on it. It does not
        mark replies as seen (see `_threads`), changes nothing on the task and wakes no hook."""
        c = self._conn()
        try:
            with _Tx(c):
                t = resolve(c, ref)
                last = c.execute("SELECT at FROM events WHERE task_id=? AND actor=? AND kind='read' "
                                 "AND detail LIKE '%\"opened\"%' ORDER BY seq DESC LIMIT 1", (t["id"], _actor(actor))).fetchone()
                if last is not None:
                    prev = _parse_at(last["at"])
                    if prev is not None and (datetime.now(timezone.utc) - prev).total_seconds() < OPEN_MIN_GAP_S:
                        return {"task": _task(c, t), "changed": False}
                _event(c, t["id"], actor, "read", {"opened": True})
                return {"task": _task(c, c.execute("SELECT * FROM tasks WHERE id=?", (t["id"],)).fetchone()),
                        "changed": True}
        finally:
            c.close()

    def measured_seconds(self, ref) -> int:
        """Estimated active seconds the human spent on one task (see `time_spent`)."""
        c = self._conn()
        try:
            t = resolve(c, ref)
            return time_spent(_founder_events(c, [t["id"]]).get(t["id"], []))
        finally:
            c.close()

    def budget_week(self, now=None):
        """This ISO week (Monday 00:00 to Sunday 24:00, in the board's zone) against the weekly hours budget, or None when no
        valid budget file is in use. Per bucket and in total: `budget_minutes`, `measured_minutes` (the human's own
        events inside the week, `time_spent`, grouped by the role of the task's line; an event belongs to the week it
        happened in, whenever the task was created), `open_tasks` and `asked_minutes` (tasks now open, not the agents'
        own), `left_minutes` (budget minus measured, never below 0; None for "other", which has no budget).
        `now` (a datetime or ISO string) picks the week; default now."""
        cfg = bg.load(self.path)
        if cfg is None:
            return None
        c = self._conn()
        try:
            return _budget_week(c, cfg, now)
        finally:
            c.close()

    def stats(self, since=None, by="line") -> dict:
        """Estimated versus measured minutes for the tasks the human closed (done or cancelled) since `since` (ISO,
        default: the last 7 days), grouped by `by` (line, kind, project or role). Tasks that are agents' own ("Claude does
        this", see `is_agent_task`) and tasks an agent closed from the CLI are left out. With `by="role"` and no lines
        file every task is "unassigned". Estimated = the sum of the tasks' `minutes`; measured = `time_spent`
        over the human's events on each task; ratio = measured / estimated (None when nothing was estimated)."""
        if by not in STATS_BY:
            raise ValidationError(f"--by must be one of {', '.join(STATS_BY)}")
        since = since or parse_since("7d")
        c = self._conn()
        try:
            rows = c.execute("SELECT * FROM tasks WHERE status IN ('done','cancelled') AND done_at >= ? "
                             "ORDER BY done_at", (since,)).fetchall()
            closer = {}  # who made the latest close of each task: only closes by the human count
            for r in c.execute("SELECT task_id, actor FROM events WHERE kind IN ('done','cancelled') ORDER BY seq"):
                closer[r["task_id"]] = r["actor"]
            tasks = [row_to_task(r) for r in rows]
            tasks = [t for t in tasks if closer.get(t["id"]) == "founder" and not is_agent_task(t)]
            spent = attribute_time(_founder_timeline(c))  # one timeline across all tasks (see attribute_time)
            lf = ln.load(c.db_path)
        finally:
            c.close()
        groups = {}
        for t in tasks:
            if by == "role":
                meta = (lf["lines"].get(t["line"] or "") if lf else None) or {}
                label = meta.get("role") or "unassigned"
            else:
                label = t.get({"line": "line", "kind": "kind", "project": "project"}[by]) or "unassigned"
            g = groups.setdefault(label, {"group": label, "tasks": 0, "estimated_minutes": 0, "measured_seconds": 0})
            g["tasks"] += 1
            g["estimated_minutes"] += t["minutes"] or 0
            g["measured_seconds"] += spent.get(t["id"], 0)
        out = sorted(groups.values(), key=lambda g: (-g["measured_seconds"], g["group"]))
        total = {"group": "total", "tasks": sum(g["tasks"] for g in out),
                 "estimated_minutes": sum(g["estimated_minutes"] for g in out),
                 "measured_seconds": sum(g["measured_seconds"] for g in out)}
        for g in out + [total]:
            g["measured_minutes"] = round(g["measured_seconds"] / 60.0, 1)
            g["ratio"] = round(g["measured_seconds"] / 60.0 / g["estimated_minutes"], 2) if g["estimated_minutes"] else None
        return {"since": since, "by": by, "lines_file": lf["path"] if lf else None, "groups": out, "total": total}

    def backfill_lines(self, mapping, dry_run=False, actor="backfill") -> dict:
        """Set `line` on tasks that have none. `mapping` = {"by_key_prefix": {prefix: line}, "by_project": {project: line}}.
        A task's key prefix is tried first (the longest matching prefix wins), then its project, spelled exactly.
        One `updated` event per changed task (actor `backfill`). Tasks that already have a line are never touched. With
        dry_run nothing is written. Returns counts and the unknown line ids (when a lines file is in use)."""
        if not isinstance(mapping, dict) or set(mapping) - {"by_key_prefix", "by_project"}:
            raise ValidationError('the map must be a JSON object with "by_key_prefix" and/or "by_project"')
        maps = {}
        for name in ("by_key_prefix", "by_project"):
            m = mapping.get(name)
            m = {} if m is None else m
            if not isinstance(m, dict):
                raise ValidationError(f"{name} must be an object of {{text: line id}}")
            maps[name] = {}
            for k, v in m.items():
                if not isinstance(k, str) or not k:
                    raise ValidationError(f"{name}: keys must be non-empty strings")
                v = normalize_line(v)
                if not v:
                    raise ValidationError(f"{name}[{k!r}]: a line id is required")
                maps[name][k] = v
        prefixes = sorted(maps["by_key_prefix"].items(), key=lambda kv: -len(kv[0]))
        c = self._conn()
        try:
            with _Tx(c):
                rows = c.execute("SELECT id, key, project FROM tasks WHERE line IS NULL OR line=''").fetchall()
                total = c.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]
                by_key = by_project = 0
                used = set()
                for r in rows:
                    line = how = None
                    for pre, lid in prefixes:
                        if r["key"] and r["key"].startswith(pre):
                            line, how = lid, "key_prefix"
                            break
                    if line is None and r["project"] in maps["by_project"]:
                        line, how = maps["by_project"][r["project"]], "project"
                    if line is None:
                        continue
                    by_key += how == "key_prefix"
                    by_project += how == "project"
                    used.add(line)
                    if not dry_run:
                        c.execute("UPDATE tasks SET line=? WHERE id=?", (line, r["id"]))
                        _event(c, r["id"], actor, "updated", {"fields": ["line"], "steps_reset": False,
                                                              "line": line, "matched_by": how})
                lf = ln.load(c.db_path)
                unknown = sorted(x for x in used if lf is not None and x not in lf["lines"])
        finally:
            c.close()
        return {"dry_run": bool(dry_run), "tasks": total, "already_had_line": total - len(rows),
                "set_by_key_prefix": by_key, "set_by_project": by_project, "changed": by_key + by_project,
                "left_without_line": len(rows) - by_key - by_project, "unknown_lines": unknown}

    def set_step(self, ref, index, done, actor="cli", seen=None) -> dict:
        """Tick or untick a step. `seen`: the step as the page showed it (_check_seen)."""
        if isinstance(index, bool) or not isinstance(index, int):
            raise ValidationError("step index must be an integer")
        if not isinstance(done, bool):
            raise ValidationError("done must be true or false")
        c = self._conn()
        try:
            with _Tx(c):
                t = resolve(c, ref)
                steps = json.loads(t["steps"])
                if seen is not None and not 0 <= index < len(steps):
                    raise StepChanged(f"the agent removed step {index + 1} after you opened it, so nothing was saved")
                if not 0 <= index < len(steps):
                    raise ValidationError(f"step index {index} out of range (task has {len(steps)} steps)")
                _check_seen(steps[index], seen, index)
                cur = json.loads(t["steps_done"])
                new = sorted(set(cur) | {index}) if done else [i for i in cur if i != index]
                if new == cur:
                    return {"task": _task(c, t), "changed": False}
                ts = now()
                c.execute("UPDATE tasks SET steps_done=?, updated_at=? WHERE id=?", (json.dumps(new), ts, t["id"]))
                _event(c, t["id"], actor, "step",
                       {"index": index, "step": index + 1, "done": done, "text": steps[index]["text"]}, ts)
                return {"task": _task(c, c.execute("SELECT * FROM tasks WHERE id=?", (t["id"],)).fetchone()),
                        "changed": True}
        finally:
            c.close()

    def set_answer(self, ref, index, chosen, other="", actor="cli", seen=None) -> dict:
        """Answer a question step: `chosen` is a list of its choices and `other` the human's own answer typed
        under it. One in total unless the step is multi. Stored as the chosen choices (in the step's order) followed
        by `other`, so an entry that is not one of the step's choices is the human's own answer.
        Nothing chosen and no `other` clears the answer. Answering ticks the step, clearing unticks it."""
        if isinstance(index, bool) or not isinstance(index, int):
            raise ValidationError("step index must be an integer")
        if isinstance(chosen, str):
            chosen = [chosen]
        if chosen is None:
            chosen = []
        if not isinstance(chosen, list) or not all(isinstance(x, str) for x in chosen):
            raise ValidationError("chosen must be a list of strings")
        other = _str("other", other, LIMITS["other"], multiline=True).strip() if other else ""
        c = self._conn()
        try:
            with _Tx(c):
                t = resolve(c, ref)
                steps = json.loads(t["steps"])
                step = shown_step(steps, index, seen, "choices")
                options = step.get("choices") or []
                if not options:
                    raise ValidationError(f"step {index + 1} is not a question (it has no choices)")
                if other in options:  # typed one of the choices: count it as that choice
                    chosen, other = chosen + [other], ""
                bad = [x for x in chosen if x not in options]
                if bad:
                    raise ValidationError(f"not a choice of step {index + 1}: {', '.join(map(repr, bad))}")
                chosen = [o for o in options if o in chosen]  # the step's order, no duplicates
                if len(chosen) + bool(other) > 1 and not step.get("multi"):
                    raise ValidationError(f"step {index + 1} takes one answer (a choice or your own)")
                picked = chosen + ([other] if other else [])
                answers = json.loads(t["answers"])
                if answers.get(str(index), []) == picked:
                    return {"task": _task(c, t), "changed": False}
                _refuse_credential(other)
                if picked:
                    answers[str(index)] = picked
                else:
                    answers.pop(str(index), None)
                done = json.loads(t["steps_done"])
                done = sorted(set(done) | {index}) if picked else [i for i in done if i != index]
                ts = now()
                c.execute("UPDATE tasks SET answers=?, steps_done=?, updated_at=? WHERE id=?",
                          (json.dumps(answers, ensure_ascii=False), json.dumps(done), ts, t["id"]))
                _event(c, t["id"], actor, "answer",
                       {"index": index, "step": index + 1, "question": step["text"], "chosen": picked,
                        "other": other}, ts)
                return {"task": _task(c, c.execute("SELECT * FROM tasks WHERE id=?", (t["id"],)).fetchone()),
                        "changed": True}
        finally:
            c.close()

    def set_approval(self, ref, index, decision, text=None, actor="founder", seen=None, files=None) -> dict:
        """The human's decision on an approve step (`files`: the ids of the agent's files that the page showed with it): `decision` is as_written (the agent's text, as it is), changed (their
        own edited `text`) or refused (do not send), or "clear" (undo: the step is open again). Stored with the answer:
        the decision, the approved text (the original or their edit, never overwriting the step's `value`), its SHA-256, the
        time and the seq of the `answer` event it wrote. Only the human decides: the board is the one caller (the CLI has
        no way to approve). Behaves like an answer to a question step: ticks the step, writes an `answer` event, runs the
        on-answer / on-any hooks and satisfies `ftask wait --for answer|any`."""
        if _actor(actor) != "founder":
            raise ValidationError("an approval is the human's decision, made on the web board; agents read it with `ftask approved`")
        if isinstance(index, bool) or not isinstance(index, int):
            raise ValidationError("step index must be an integer")
        if decision not in DECISIONS + ("clear",):
            raise ValidationError(f"decision must be one of {', '.join(DECISIONS)}, clear")
        c = self._conn()
        try:
            with _Tx(c):
                t = resolve(c, ref)
                if t["status"] in CLOSED:
                    raise ValidationError(f"the task is {t['status']}: reopen it before deciding on a step")
                steps = json.loads(t["steps"])
                step = shown_step(steps, index, seen if decision != "clear" else None, "approve")
                if not step.get("approve"):
                    raise ValidationError(f"step {index + 1} is not an approve step")
                if files is not None and decision != "clear" and set(files) != {
                        r[0] for r in c.execute("SELECT id FROM files WHERE task_id=? AND direction='agent'", (t["id"],))}:
                    raise ValidationError("the agent changed the files on this task after you opened it, so nothing was saved: look at them, then decide")
                answers = json.loads(t["answers"])
                done = json.loads(t["steps_done"])
                cur = answers.get(str(index))
                ts = now()
                if decision == "clear":
                    if cur is None or _with_words(cur):      # withdrawn meanwhile: there is nothing to undo, and their words stay
                        return {"task": _task(c, t), "changed": False}
                    answers.pop(str(index))
                    if is_approval(cur) and _with_words(cur.get("earlier")):
                        answers[str(index)] = cur["earlier"]
                    done = [i for i in done if i != index]
                    record, label = None, None
                else:
                    original = step["value"]
                    if decision == "changed":
                        if not isinstance(text, str):
                            raise ValidationError("the changed text is required")
                        text = text.replace("\r\n", "\n")
                        if _CTRL.search(text):
                            raise ValidationError("the text contains control characters")
                        if len(text) > LIMITS["step_value"]:
                            raise ValidationError("the text is too long")
                        if not text.strip():
                            raise ValidationError("the changed text is empty: use \"do not send\" to refuse it")
                        if text == original:
                            decision = "as_written"   # they changed nothing
                        elif not redact.looks_like_credential(original):
                            _refuse_credential(text)   # their own words are read by agents like a note; the agent's own text is not checked
                    if decision == "as_written":
                        text = original
                    if decision == "refused":
                        text = None
                    record = {"decision": decision, "text": text, "sha256": text_sha256(text) if text is not None else None, "at": ts}
                    if is_approval(cur) and all(cur.get(k) == record[k] for k in ("decision", "text", "sha256")):
                        return {"task": _task(c, t), "changed": False}
                    if is_approval(cur):                     # what they approved before that: Undo brings it back
                        earlier = cur if _with_words(cur) else cur.get("earlier")
                        if earlier:
                            record["earlier"] = earlier
                    done = sorted(set(done) | {index})
                    label = _approval_label(record, t["key"] or t["id"], index + 1)
                question = step["text"]
                detail = {"index": index, "step": index + 1, "question": question, "chosen": [label] if label else [],
                          "other": ""}
                if record:
                    detail["approval"] = {"decision": record["decision"], "sha256": record["sha256"], "of": _text_mark(step)}
                elif is_approval(cur):
                    detail["undone"] = _text_mark(step)
                seq = _event(c, t["id"], actor, "answer", detail, ts)
                if record:
                    record["seq"] = seq
                    answers[str(index)] = record
                c.execute("UPDATE tasks SET answers=?, steps_done=?, updated_at=? WHERE id=?",
                          (json.dumps(answers, ensure_ascii=False), json.dumps(done), ts, t["id"]))
                return {"task": _task(c, c.execute("SELECT * FROM tasks WHERE id=?", (t["id"],)).fetchone()), "changed": True}
        finally:
            c.close()

    @staticmethod
    def _sent(c, task_id, answers) -> set:
        """The indexes of the approved texts of this task that an agent has marked used since they approved them."""
        if not any(is_approval(a) for a in answers.values()):
            return set()
        used = Store._used_events(c, task_id).get(task_id, {})
        return {i for i, a in answers.items() if is_approval(a) and i in used and used[i]["seq"] > (a.get("seq") or 0)}

    @staticmethod
    def _used_events(c, task_id=None) -> dict:
        used = {}
        for r in c.execute("SELECT seq, task_id, at, actor, detail FROM events WHERE kind='used' " + ("AND task_id=? " if task_id else "") + "ORDER BY seq", (task_id,) if task_id else ()):
            d = json.loads(r["detail"])
            used.setdefault(r["task_id"], {})[d.get("index")] = {"seq": r["seq"], "at": r["at"], "actor": r["actor"], "note": d.get("note", "")}
        return used

    @staticmethod
    def _send_events(c, task_id=None) -> dict:
        """{task id: what happened to the sends agents took, oldest first}: `sending` (`claim` is the hash of the claim's code, `what` of what it
        was taken for, _what), `used` (`ended`: the claims it ended, None when written before it said so) and `updated` where a claim moved (_move_sends)."""
        out = {}
        for r in c.execute("SELECT seq, task_id, at, kind, actor, detail FROM events WHERE (kind IN ('sending', 'used') OR (kind='updated' AND detail LIKE '%\"sends_moved\"%')) "
                           + ("AND task_id=? " if task_id else "") + "ORDER BY seq", (task_id,) if task_id else ()):
            d = json.loads(r["detail"])
            out.setdefault(r["task_id"], []).append(
                {"kind": r["kind"], "seq": r["seq"], "at": r["at"], "by": r["actor"], "index": d.get("index"), "claim": d.get("claim"), "what": d.get("what"), "until": d.get("until"),
                 "released": bool(d.get("released")), "ended": d.get("ended"), "moved": d.get("sends_moved") or {}})
        return out

    def take_send(self, ref, index, claim="", release=False, minutes=SEND_MIN, actor="cli") -> dict:
        """One agent sends an approved text. Two can hear of the same approval, and both would send it, so an agent takes the send BEFORE it
        sends; any other call is refused while that claim is live. Whoever takes it gets a code (`claim`), and only with that code is it theirs:
        two agents can share a name, a key, even a session. With the code: `minutes` more, or with `release` (nothing went out) free for others.
        A claim holds when the human decides again meanwhile, and its holder gets the new words with the code.
        `mark_used` ends it. A claim nobody ended lapses, and the next one is told of it (approval["unfinished"]): it may have been sent.
        {"ok", "why" it is refused, "claim", "until", "approval" as it was when it was taken, "changed": the text, the recipient or the subject is another
        than when this claim was last taken}."""
        if _actor(actor) == "founder":
            raise ValidationError("the actor 'founder' (the human) is reserved for the web board; an agent takes a send")
        if isinstance(index, bool) or not isinstance(index, int):
            raise ValidationError("step index must be an integer")
        if isinstance(minutes, bool) or not isinstance(minutes, (int, float)) or not 0 < minutes <= 120:
            raise ValidationError("minutes must be more than 0 and at most 120")
        code = _str("claim", claim or "", 100).strip()
        if release and not code:
            raise ValidationError("give the claim's code to release it")
        c = self._conn()
        try:
            with _Tx(c):
                task = row_to_task(resolve(c, ref))
                if not 0 <= index < len(task["steps"]) or not task["steps"][index].get("approve"):
                    raise ValidationError(f"step {index + 1} is not an approve step")
                now_dt, used = _as_utc(None), self._used_events(c, task["id"]).get(task["id"], {})
                sends = self._send_events(c, task["id"]).get(task["id"], [])
                info = _approval_info(task, index, now_dt, used, sends)
                live, lapsed = _sends(task, index, sends, now_dt)
                sha = text_sha256(code) if code else ""
                mine = next((x for x in [*live, *lapsed] if x["claim"] == sha), None) if code else None
                why = send_refusal(info)
                if release:
                    why = "" if mine else "no claim with this code is open on this step"
                elif not why and live and live[0] is not mine:
                    why = (f"{live[0]['by']} took this send at {live[0]['at']} and holds it until {live[0]['until']}: do not send it. "
                           "If that was you, give that claim's code; if not, leave it to them")
                elif not why and code and not mine:
                    why = "no claim with this code is open on this step: call it without the code to take the send"
                if why:
                    return {"ok": False, "why": why, "claim": "", "until": None, "approval": info, "changed": False}
                code = code or secrets.token_hex(8)
                what = _what(task, index)
                until = None if release else max(_iso_utc(now_dt + timedelta(minutes=minutes)), mine["until"] if mine else "")       # never shorter than it was
                _event(c, task["id"], actor, "sending", {"index": index, "step": index + 1, "sha256": info["sha256"], "claim": text_sha256(code), "what": what,
                                                         **({"released": True} if release else {"until": until})})
                info["unfinished"] = _unfinished([x for x in [*lapsed, *live] if x is not mine], what)
                return {"ok": True, "why": "", "claim": "" if release else code, "until": until, "approval": info, "changed": bool(mine and mine["what"] != what)}
        finally:
            c.close()

    def approvals(self, ref=None, step=None, now=None) -> list:
        """The approve steps of one task (`ref`; `step` = a 0-based index to take only that one) or of every task, each
        with the human's decision (pending, as_written, changed, refused, or stale when the agent changed the text after
        they decided), the approved text and its sha256, not_before, whether it is `ready` (approved, not_before absent or
        passed, not yet marked used, no agent sending it, text intact), whether and by whom it was marked used, who is `sending` it
        now, and who took the send and never said how it ended (`unfinished`)."""
        now_dt = _as_utc(now)
        c = self._conn()
        try:
            if ref:
                rows = [resolve(c, ref)]
            else:
                rows = c.execute("SELECT * FROM tasks WHERE steps LIKE '%\"approve\"%' ORDER BY created_at, id").fetchall()
            used, sends = self._used_events(c), self._send_events(c)
            out = []
            for r in rows:
                t = row_to_task(r)
                for i, s_ in enumerate(t["steps"]):
                    if s_.get("approve") and (step is None or step == i):
                        out.append(_approval_info(t, i, now_dt, used.get(t["id"]), sends.get(t["id"], ())))
            if ref and step is not None and not out:
                raise ValidationError(f"step {step + 1} is not an approve step")
            return out
        finally:
            c.close()

    def mark_used(self, ref, index, note="", actor="cli", claim="") -> dict:
        """An agent records that it used the human's approved text (sent the email): an event of kind `used` by that agent
        (never the human, never a hook trigger), after which `ftask ready` stops listing the step. Refused when the step is
        not approved, or its not_before has not passed. Marking it again is a no-op. ftask sends nothing itself.
        `claim`: the code of take_send, which says for certain which words this agent took; without it only a live claim under its name can."""
        if _actor(actor) == "founder":
            raise ValidationError("the actor 'founder' (the human) is reserved for the web board; `used` is written by an agent")
        if isinstance(index, bool) or not isinstance(index, int):
            raise ValidationError("step index must be an integer")
        note = _str("note", note, LIMITS["other"], multiline=True)
        c = self._conn()
        try:
            with _Tx(c):
                t = resolve(c, ref)
                task = row_to_task(t)
                if not 0 <= index < len(task["steps"]) or not task["steps"][index].get("approve"):
                    raise ValidationError(f"step {index + 1} is not an approve step")
                used, sends, code = self._used_events(c, task["id"]).get(task["id"], {}), self._send_events(c, task["id"]).get(task["id"], []), _str("claim", claim or "", 100).strip()
                info = _approval_info(task, index, _as_utc(None), used, sends)
                if not info["approved"] or not info["intact"]:
                    raise ValidationError(f"step {index + 1} is not approved ({info['decision']}): nothing to mark as used")
                if task["status"] == "cancelled":
                    raise ValidationError("the task was cancelled: its approved text must not be used")
                if not info["not_before_passed"]:
                    raise ValidationError(f"step {index + 1} must not be used before {info['not_before']}")
                if info["used"]:
                    return {"approval": info, "changed": False}
                live, lapsed = _sends(task, index, sends, _as_utc(None))
                mine = next((x for x in [*live, *lapsed] if x["claim"] == text_sha256(code)) if code else (x for x in live if x["by"] == _actor(actor) and x["index"] == index), None)
                if code and not mine:
                    raise ValidationError("no claim with this code is open on this step")
                if mine and mine["what"] != _what(task, index):
                    raise ValidationError(f"step {index + 1}: the human approved something else after you took the send (the text, the recipient or the subject), so what you "
                                          "sent is not what is approved now. If the old one went out, tell them. If you sent the new one, take the send again with "
                                          "your claim and then mark it used")
                # of the others: those for these very words, here or at a step that has other words now; and at this step those that lapsed, unless their
                # words stand at another step. Not one that still runs for other words: that mail may be on its way
                at = {j: _what(task, j) for j, s in enumerate(task["steps"]) if s.get("approve")}
                here = lambda x: x["index"] == index or at.get(x["index"], x["what"]) != x["what"]
                ended = [x["claim"] for x in [*live, *lapsed] if x is mine or (here(x) if x["what"] == at[index] else
                                                                            x["index"] == index and x not in live and x["what"] not in at.values())]
                _event(c, task["id"], actor, "used", {"index": index, "step": index + 1, "sha256": info["sha256"], "note": note, "ended": ended})
                info = _approval_info(task, index, _as_utc(None), self._used_events(c, task["id"]).get(task["id"]))
                return {"approval": info, "changed": True}
        finally:
            c.close()

    def was_sent(self, ref, text, seen, seq=None, after=None) -> bool:
        """Did they approve these exact words for this very text (`seen`: the step as their page had it) and did an agent then mark it used?
        Only the decision `seq` or a later one, or one later than the event `after` (the newest their page had read when they wrote the words), counts: the
        same words sent earlier, or to somebody else, do not; nor do words whose approval they undid after that. From the history, so also when the step is gone. The board asks before it
        tells them that words they typed were not saved; False when in doubt."""
        number = lambda x: isinstance(x, int) and not isinstance(x, bool)
        if not number(seq) and not number(after):
            return False
        try:
            sha, mark = text_sha256(text.replace("\r\n", "\n")), _text_mark(seen)
        except (TypeError, ValueError):
            return False
        c = self._conn()
        try:
            t, live, sent = resolve(c, ref), {}, False
            for r in c.execute("SELECT seq, kind, detail FROM events WHERE task_id=? AND kind IN ('answer', 'used') ORDER BY seq", (t["id"],)):
                d = json.loads(r["detail"])
                a, i = d.get("approval") or {}, d.get("index")
                if r["kind"] == "answer":
                    if live.get(i) and d.get("undone") == mark:
                        sent = False
                    late = r["seq"] >= seq if number(seq) else r["seq"] > after
                    # no mark: decided before the board kept one; its number says which decision it was
                    live[i] = late and a.get("sha256") == sha and (a.get("of") == mark or (r["seq"] == seq and "of" not in a))
                elif d.get("sha256") == sha and live.get(i):
                    sent = True
            return sent
        finally:
            c.close()

    def files_root(self) -> Path:
        return fs.files_root(self.path)

    def list_files(self, ref=None, direction=None) -> list:
        """Of an ask that carries on a task's chat, also the files that came along: the human sees them there."""
        c = self._conn()
        try:
            root = _root(c)
            q = ("SELECT f.*, t.key AS task_key FROM files f LEFT JOIN tasks t ON t.id=f.task_id")
            where, args = [], []
            if ref is not None:
                t = resolve(c, ref)
                came = [f["id"] for f in (_as_ask(c, dict(t)).get("from_task") or {}).get("files", [])]
                where.append("(f.task_id=? OR f.id IN (%s))" % ",".join(str(int(i)) for i in came))
                args.append(t["id"])
            if direction:
                where.append("f.direction=?")
                args.append(direction)
            if where:
                q += " WHERE " + " AND ".join(where)
            q += " ORDER BY f.id"
            return [file_to_dict(r, root, r["task_key"]) for r in c.execute(q, args)]
        finally:
            c.close()

    def open_file(self, file_id):
        """-> (file dict, open binary file object, size) for streaming a download; refuses symlinks."""
        d = self.get_file(file_id)
        c = self._conn()
        try:
            rel = c.execute("SELECT stored_path FROM files WHERE id=?", (file_id,)).fetchone()["stored_path"]
        finally:
            c.close()
        try:
            f, size = fs.open_stored(fs.files_root(self.path), rel)
        except (OSError, PermissionError):
            raise NotFound(f"file #{file_id} is missing from the file store")
        return d, f, size

    def get_file(self, file_id) -> dict:
        c = self._conn()
        try:
            r = c.execute("SELECT f.*, t.key AS task_key FROM files f LEFT JOIN tasks t ON t.id=f.task_id "
                          "WHERE f.id=?", (file_id,)).fetchone()
            if not r:
                raise NotFound(f"no file with id {file_id}")
            return file_to_dict(r, _root(c), r["task_key"])
        finally:
            c.close()

    def _file_home(self, c, ref, direction, step_index):
        """-> (the row of the task a new file goes on, {"moved_from": the task they named} when that is an ask its chat was moved to)."""
        t = resolve(c, ref)
        to = self._goes_to(c, t["id"]) if direction == "agent" and step_index is None else None
        return to or t, {"moved_from": t["id"]} if to else {}

    @staticmethod
    def _ask_that_shows(c, f):
        """The id of the ask that carries on the chat in which this file of a task was attached, or None."""
        came = next((e["seq"] for e in c.execute("SELECT seq, detail FROM events WHERE task_id=? AND kind IN ('upload','attached') ORDER BY seq", (f["task_id"],))
                     if json.loads(e["detail"]).get("file_id") == f["id"]), None)
        m = came and c.execute("SELECT detail FROM events WHERE task_id=? AND kind='moved' AND seq>? ORDER BY seq LIMIT 1", (f["task_id"], came)).fetchone()
        return json.loads(m["detail"])["ask"] if m else None

    def _recorded(self, stored) -> bool:
        """Does a file record point at this place in the store? Yes when it cannot be read: a stray file is better than a lost one."""
        try:
            c = self._conn()
            try:
                return c.execute("SELECT 1 FROM files WHERE stored_path=?", (stored,)).fetchone() is not None
            finally:
                c.close()
        except (sqlite3.Error, FtaskError, OSError):
            return True

    @staticmethod
    def _put_back(c, old, new, aside, path) -> None:
        """A replacement by the bytes with the sha256 `new` was broken off: the bytes set aside go back to `path` when the record `old` still stands. It does not when the COMMIT
        had already happened (an interruption while the hooks ran), or when another process replaced the file since. When the database or
        the disk refuses even this, `aside` stays: the only copy is never deleted."""
        try:
            if c.in_transaction:                                  # a COMMIT that failed can leave it open
                c.execute("ROLLBACK")
            c.execute("BEGIN IMMEDIATE")                          # nobody else replaces it meanwhile
            try:
                # two processes can fail at once, and then one has set aside the other's new bytes: those never go over the bytes of the record.
                # Bytes that are not the record's (a file edited in the store) go back too, as long as our own new ones are in their place
                there = fs.sha256(path)
                if (there != old["sha256"] and (there in ("", new) or fs.sha256(aside) == old["sha256"])
                        and c.execute("SELECT 1 FROM files WHERE id=?", (old["id"],)).fetchone()):
                    osdep.replace(aside, path)
                if os.path.lexists(aside):
                    os.unlink(aside)
            finally:
                c.execute("ROLLBACK")
        except (sqlite3.Error, OSError):
            pass

    def ingest(self, ref, reader, *, name, size=None, step_index=None, step_mark="", label="", client_mime=None,
               by="cli", direction="agent", max_size=None, dedupe=False) -> dict:
        """Stream `reader` (anything with .read(n)) into the file store and record it on the task.

        Memory use is one chunk. `size`: exact number of bytes expected (HTTP uploads) or None to read to EOF.
        With dedupe=True (agent attachments) an identical file with the same name/step is a no-op and a changed
        file with the same name/step replaces the old one; an ask that shows the old one keeps it (_ask_that_shows).
        When the human has moved the chat to an ask, an agent's file goes there as its reply does (add_reply), unless it is for a step.
        `step_mark`: the step as the page showed it; the file goes to where that step is once all of it is here (marked_step, step_since), or
        StepChanged and nothing is kept. Looked at before the first byte too, so a big file is not sent for nothing.
        Returns {"file": dict, "action": "created"|"unchanged"|"moved"|"replaced"}, and then `moved_from`: the task.
        """
        if direction not in ("founder", "agent"):
            raise ValidationError("bad direction")
        label = _str("label", label, LIMITS["file_label"])
        name = fs.sanitize_name(name)
        c = self._conn()
        try:
            t, moved = self._file_home(c, ref, direction, step_index)
            steps = json.loads(t["steps"])
            nsteps = len(steps)
        finally:
            c.close()
        if step_mark:
            step_index = marked_step(steps, step_mark)
        if step_index is not None:
            if isinstance(step_index, bool) or not isinstance(step_index, int) or not 0 <= step_index < nsteps:
                raise ValidationError(f"step must be between 1 and {nsteps} (task has {nsteps} steps)"
                                      if nsteps else "this task has no steps")
        if size is not None and max_size is not None and size > max_size:
            raise TooLarge(f"file is too large ({fs.format_size(size)}; the limit is {fs.format_size(max_size)})")
        root = fs.files_root(self.path)
        try:
            if size is not None:
                need = size + fs.SPACE_RESERVE
                free = fs.free_space(root)
                if free < need:
                    raise StorageError(f"not enough disk space: the file needs {fs.format_size(size)} but only "
                                       f"{fs.format_size(max(0, free - fs.SPACE_RESERVE))} is free")
            tdir = fs.ensure_task_dir(root, t["id"])
        except PermissionError as e:
            raise StorageError(str(e))
        except OSError as e:
            raise StorageError(f"cannot create the file store at {root}: {e.strerror or e}")
        tmp = tdir / f".incoming-{secrets.token_hex(8)}"
        final = None
        try:
            try:
                fd = osdep.open_nofollow(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
                digest = hashlib.sha256()
                total = 0
                with os.fdopen(fd, "wb") as out:
                    while True:
                        want = fs.CHUNK if size is None else min(fs.CHUNK, size - total)
                        if want <= 0:
                            break
                        buf = reader.read(want)
                        if not buf:
                            break
                        total += len(buf)
                        if max_size is not None and total > max_size:
                            raise TooLarge(f"file is too large (the limit is {fs.format_size(max_size)})")
                        digest.update(buf)
                        out.write(buf)
                    if size is not None and total != size:
                        raise ValidationError(f"upload ended early ({total} of {size} bytes received)")
                    out.flush()
                    os.fsync(out.fileno())
            except OSError as e:
                if fs.is_enospc(e):
                    raise StorageError("the disk is full: the file could not be stored")
                raise
            sha = digest.hexdigest()
            mime = fs.guess_mime(name, client_mime)
            removed, back, reuse, aside = [], None, None, None
            c = self._conn()
            try:
                with _Tx(c):
                    was, (t, moved) = t["id"], self._file_home(c, ref, direction, step_index)
                    if t["id"] != was:
                        raise ChatMoved("the human moved this chat while the file was on its way: attach it again")
                    if step_mark:
                        step_index = step_since(steps, json.loads(t["steps"]), step_index)
                    if dedupe:
                        same = c.execute(
                            "SELECT * FROM files WHERE task_id=? AND direction=? AND name=? AND step_index IS ? "
                            "ORDER BY id", (t["id"], direction, name, step_index)).fetchall()
                        earlier = {json.loads(e["detail"])["file_id"] for e in c.execute("SELECT detail FROM events WHERE task_id=? AND kind='kept'", (t["id"],))}
                        same = [old for old in same if old["id"] not in earlier]
                        if not same and step_index is not None and direction == "agent":      # its step went, and this very file is under Files since (_move_files): it is taken up again, not put beside
                            stray = [f for f in c.execute(
                                "SELECT f.* FROM files f JOIN events e ON e.task_id=f.task_id AND e.kind='attached' AND json_extract(e.detail, '$.file_id')=f.id "
                                "WHERE f.task_id=? AND f.direction='agent' AND f.name=? AND f.sha256=? AND f.step_index IS NULL AND json_extract(e.detail, '$.step_index') IS NOT NULL "
                                "ORDER BY f.id DESC", (t["id"], name, sha)) if f["id"] not in earlier][:1]
                            for f in stray:
                                c.execute("UPDATE files SET step_index=? WHERE id=?", (step_index, f["id"]))
                                same = c.execute("SELECT * FROM files WHERE id=?", (f["id"],)).fetchall()
                                back = f["id"]
                        for old in same:
                            if old["sha256"] == sha and old["label"] == label:
                                if back is not None:          # an open board and `ftask show` go by the events
                                    ts = now()
                                    c.execute("UPDATE tasks SET updated_at=? WHERE id=?", (ts, t["id"]))
                                    _event(c, t["id"], by, "updated", {"fields": ["files"], "steps_reset": False, "files_moved": {str(back): step_index + 1}}, ts)
                                os.unlink(tmp)
                                return {"file": file_to_dict(old, _root(c), t["key"]), "action": "unchanged" if back is None else "moved", **moved}
                        removed = list(same)
                    # another version of a file of this name, also under another step: it is what they would take for the one they saw
                    shas = {r[0] for r in c.execute("SELECT sha256 FROM files WHERE task_id=? AND direction='agent' AND name=?", (t["id"], name))}
                    new_version = direction == "agent" and bool(shas) and (sha not in shas or any(old["sha256"] != sha for old in removed))
                    to_ask = {old["id"]: a for old in removed for a in [self._ask_that_shows(c, old)] if a}
                    reuse = None  # a replaced file keeps its path, so the name the human sees never changes; not when an ask keeps what lies there
                    if removed and removed[0]["id"] not in to_ask:
                        try:
                            cand = fs.resolve_stored(root, removed[0]["stored_path"])
                            if stat.S_ISREG(os.lstat(cand).st_mode):
                                reuse = cand
                        except (OSError, PermissionError):
                            reuse = None
                    if reuse is None:
                        try:
                            final = fs.reserve_name(tdir, name, tmp)
                        except OSError as e:
                            if fs.is_enospc(e):
                                raise StorageError("the disk is full: the file could not be stored")
                            raise
                    stored = f"{t['id']}/{(reuse or final).name}"
                    ts = now()
                    cur = c.execute(
                        "INSERT INTO files(task_id,step_index,direction,label,name,stored_path,size,sha256,mime,"
                        "uploaded_by,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                        (t["id"], step_index, direction, label, name, stored, total, sha, mime, _actor(by), ts))
                    fid = cur.lastrowid
                    for old in removed:
                        if old["id"] in to_ask:
                            c.execute("UPDATE files SET task_id=?, step_index=NULL WHERE id=?", (to_ask[old["id"]], old["id"]))
                            _event(c, to_ask[old["id"]], "board/ask", "kept", {"file_id": old["id"], "name": old["name"]}, ts)
                        else:
                            c.execute("DELETE FROM files WHERE id=?", (old["id"],))
                        _event(c, t["id"], by, "detached", {"file_id": old["id"], "name": old["name"],
                                                          "reason": "replaced"}, ts)
                    if new_version:
                        self._file_changed(c, t["id"], by, ts)
                    row = c.execute("SELECT * FROM files WHERE id=?", (fid,)).fetchone()
                    d = file_to_dict(row, _root(c), t["key"])
                    _event(c, t["id"], by, "upload" if direction == "founder" else "attached",
                           {"file_id": fid, "name": name, "size": total, "mime": mime, "step_index": step_index,
                            "direction": direction, "label": label, "path": d["path"]}, ts)
                    c.execute("UPDATE tasks SET updated_at=? WHERE id=?", (ts, t["id"]))
                    if reuse is not None:
                        try:
                            aside = tmp.with_name(tmp.name + ".old")
                            osdep.set_aside(reuse, aside)    # the old bytes, put back if the COMMIT fails
                            osdep.replace(tmp, reuse)        # last step before COMMIT
                        except OSError as e:
                            if fs.is_enospc(e):
                                raise StorageError("the disk is full: the file could not be stored")
                            if not isinstance(e, PermissionError):
                                raise
                            raise StorageError(f"{name} is open in another program, so it could not be replaced: close it and try again")
            except BaseException:
                if aside is not None:
                    self._put_back(c, removed[0], sha, aside, reuse)
                raise
            finally:
                c.close()
            if aside is not None:
                try:
                    os.unlink(aside)
                except OSError:
                    pass
            for old in removed:
                if old["stored_path"] != stored and old["id"] not in to_ask:
                    fs.delete_stored(root, old["stored_path"])
            return {"file": d, "action": "replaced" if removed else "created", **moved}
        except BaseException:
            if final is not None and self._recorded(f"{t['id']}/{final.name}"):      # interrupted after the COMMIT: the file is the task's now
                final = None
            for leftover in (tmp, final):
                if leftover is not None:
                    try:
                        os.unlink(leftover)
                    except OSError:
                        pass
            raise

    def attach_path(self, ref, path, step_index=None, label="", by="cli") -> dict:
        """Copy a local file into the store as an agent -> human attachment."""
        p = _abs_file(path, "path")
        try:
            f = open(p, "rb")
        except OSError as e:
            raise ValidationError(f"cannot read {path!r}: {e.strerror or e}")
        with f:
            size = os.fstat(f.fileno()).st_size
            try:
                free = fs.free_space(fs.files_root(self.path))
            except OSError:
                free = None
            if free is not None and free < size + fs.SPACE_RESERVE:
                raise StorageError(f"not enough disk space: {os.path.basename(p)} is {fs.format_size(size)} but "
                                   f"only {fs.format_size(max(0, free - fs.SPACE_RESERVE))} is free")
            return self.ingest(ref, f, name=os.path.basename(p), step_index=step_index, label=label, by=by,
                               direction="agent", dedupe=True)

    def remove_file(self, file_id, ref=None, actor="cli", only_direction=None) -> dict:
        try:
            file_id = int(file_id)
        except (TypeError, ValueError):
            raise ValidationError("file id must be a number (see `ftask files`)")
        c, held = self._conn(), None
        try:
            with _Tx(c):
                r = c.execute("SELECT * FROM files WHERE id=?", (file_id,)).fetchone()
                if r and ref is not None and r["task_id"] != resolve(c, ref)["id"]:
                    r = None
                if r is None:
                    raise NotFound(f"no file with id {file_id}" + (f" on task {ref!r}" if ref else ""))
                if only_direction and r["direction"] != only_direction:
                    raise ValidationError("this file was added by the other side, so it cannot be removed here")
                t = c.execute("SELECT key FROM tasks WHERE id=?", (r["task_id"],)).fetchone()
                d = file_to_dict(r, _root(c), t["key"] if t else None)
                c.execute("DELETE FROM files WHERE id=?", (file_id,))
                ts = now()
                _event(c, r["task_id"], actor, "detached",
                       {"file_id": file_id, "name": r["name"], "direction": r["direction"], "size": r["size"]}, ts)
                if r["direction"] == "agent":
                    self._file_changed(c, r["task_id"], actor, ts)
                c.execute("UPDATE tasks SET updated_at=? WHERE id=?", (ts, r["task_id"]))
                if osdep.WINDOWS:                     # there it can be refused, and then its record must stay
                    try:
                        held = fs.hold_stored(_root(c), r["stored_path"])
                    except OSError:
                        raise StorageError(f"{r['name']} is open in another program or read-only, so it could not be removed: close it and try again")
            if not osdep.WINDOWS:
                fs.delete_stored(_root(c), r["stored_path"])
            elif held:
                fs.finish_removal(_root(c), r["stored_path"], held)
            return d
        finally:
            if held:
                held.close()                              # not finished: the file stays as it was
            c.close()

    # ---- waiting / listening -------------------------------------------

    def register_waiter(self, task_id, key_prefix, for_kind) -> int:
        c = self._conn()
        try:
            with _Tx(c):
                self._prune_waiters(c)
                cur = c.execute("INSERT INTO waiters(pid,pidstart,task_id,key_prefix,for_kind,created_at) "
                                "VALUES (?,?,?,?,?,?)",
                                (os.getpid(), _pid_start(os.getpid()), task_id, key_prefix, for_kind, now()))
                return cur.lastrowid
        finally:
            c.close()

    def unregister_waiter(self, wid) -> None:
        c = self._conn()
        try:
            c.execute("DELETE FROM waiters WHERE id=?", (wid,))
        except sqlite3.Error:
            pass
        finally:
            c.close()

    @staticmethod
    def _prune_waiters(c):
        for w in c.execute("SELECT id,pid,pidstart FROM waiters").fetchall():
            if not _pid_alive(w["pid"], w["pidstart"]):
                c.execute("DELETE FROM waiters WHERE id=?", (w["id"],))

    def listeners(self, ref, kind) -> dict:
        """Who would hear a human event of this kind (done|note|upload) on this task right now?"""
        from . import hooks
        c = self._conn()
        try:
            t = resolve(c, ref)
            waiters = 0
            for w in c.execute("SELECT * FROM waiters").fetchall():
                if not _pid_alive(w["pid"], w["pidstart"]):
                    continue
                accepted = ("done", "any") if kind in ("done", "cancelled") else (kind, "any")
                if w["for_kind"] not in accepted:
                    continue
                if (w["task_id"] and w["task_id"] == t["id"]) or (
                        w["key_prefix"] and t["key"] and t["key"].startswith(w["key_prefix"])):
                    waiters += 1
            hook_names = [h.name for h in hooks.hook_files(self.path, kind)]
            notify = bool(t["notify_cmd"])
        finally:
            c.close()
        if hooks.notify_mode(self.path) == "close" and kind not in ("done", "cancelled", "message"):
            # agents only hear about the task once it is closed; per-task notify_cmd still runs
            waiters, hook_names = 0, []
        return {"waiters": waiters, "hooks": hook_names, "notify_cmd": notify,
                "any": bool(waiters or hook_names or notify)}

    def events_after(self, cursor, task_id=None, key_prefix=None, limit=1000) -> list:
        c = self._conn()
        try:
            return self._events_after(c, cursor, task_id, key_prefix, limit)
        finally:
            c.close()

    @staticmethod
    def _events_after(c, cursor, task_id=None, key_prefix=None, limit=1000):
        q = ("SELECT e.*, t.key AS task_key, t.title AS task_title, t.project AS task_project "
             "FROM events e LEFT JOIN tasks t ON t.id = e.task_id WHERE e.seq > ?")
        args = [int(cursor)]
        if task_id:
            q += " AND e.task_id = ?"
            args.append(task_id)
        if key_prefix:
            q += " AND t.key LIKE ? ESCAPE '\\'"
            args.append(key_prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%")
        q += " ORDER BY e.seq LIMIT ?"
        args.append(limit)
        return [row_to_event(r) for r in c.execute(q, args)]

    def backup_rotate(self, directory, keep=14) -> dict:
        """The nightly backup: a consistent copy as DIR/tasks-<UTC time>.db, checked with
        PRAGMA integrity_check (a bad copy is deleted and raises), then only the newest `keep` tasks-*.db files in DIR are
        kept. Only files this method names are ever deleted. Returns {"path", "removed"}."""
        if int(keep) < 1:
            raise ValidationError("--keep must be at least 1")
        d = Path(directory).expanduser()
        d.mkdir(parents=True, exist_ok=True)
        os.chmod(d, 0o700)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        dest = d / f"tasks-{stamp}.db"
        self.backup(dest)
        os.chmod(dest, 0o600)
        bad = _damage(dest)
        if bad:
            dest.unlink()
            raise FtaskError(f"the backup copy failed its integrity check ({bad}); nothing kept")
        copies = sorted(p for p in d.glob("tasks-*.db") if re.fullmatch(r"tasks-\d{8}T\d{6}Z\.db", p.name))
        removed = []
        for old in copies[:-int(keep)]:
            old.unlink()
            removed.append(str(old))
        return {"path": str(dest), "removed": removed}

    def _stage_parent(self):
        """Where a backup is put together: beside the database, or in the system's temporary folder (None) when others can
        write beside the database, since they could swap the private folder itself. Also clears what a killed backup left."""
        parent = self.path.parent
        if not osdep.only_ours(parent):
            return None
        for old in parent.glob(STAGE_PREFIX + "*"):
            try:
                if old.lstat().st_mtime < time.time() - 86400:
                    shutil.rmtree(old, ignore_errors=True)
            except OSError:
                pass
        return parent

    def backup(self, dest) -> str:
        """A consistent copy of the database as `dest`, a new file only this user can read. SQLite writes it in a private
        folder of its own (never by name in the destination's folder, where somebody else may be able to swap the
        file), and the finished copy goes through the one open file made here."""
        dest = Path(dest)
        if dest.exists():
            raise ValidationError(f"{dest} already exists")
        dest.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=STAGE_PREFIX, dir=self._stage_parent()) as stage:
            copy = Path(stage) / "copy.db"
            src = self._conn()
            try:
                out = sqlite3.connect(str(copy))
                try:
                    src.backup(out)
                finally:
                    out.close()
            finally:
                src.close()
            bad = _damage(copy)        # before anything is made at `dest`: a copy of a damaged database is not a backup
            if bad:
                raise FtaskError(f"the database is damaged: its copy failed the integrity check ({bad}); nothing kept")
            try:       # private from the first byte, whatever the umask and folder; O_EXCL also refuses a link somebody put there
                fd = osdep.open_nofollow(dest, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                raise ValidationError(f"{dest} already exists") from None
            with open(fd, "wb") as f:
                made = os.fstat(fd)

                def still_ours():
                    try:
                        return os.path.samestat(os.lstat(dest), made)
                    except OSError:
                        return False
                try:
                    with open(copy, "rb") as whole:
                        shutil.copyfileobj(whole, f, 1 << 20)
                    f.flush()
                    os.fsync(fd)
                except BaseException:
                    if osdep.WINDOWS:
                        f.close()                 # an open file cannot be deleted there
                    if still_ours():
                        dest.unlink()             # not a whole copy
                    raise
                if not still_ours():
                    raise FtaskError(f"{dest} was replaced while the backup was written: use a folder only you can write to")
        return str(dest)
