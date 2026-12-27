"""Alerts on the human's phone, through ntfy (https://ntfy.sh): a free app that shows what a server is sent under a name the phone follows.

One file says whether and how: alerts.json in the config folder (or the file FTASK_ALERTS names), and only ever for the real database.

    {"ntfy_topic": "<the name the phone follows: long and random, it is all that keeps others out>",
     "what": "all",                          # written by the board: "all", or "urgent" for tasks of max_priority or more urgent only
     "on": true,                             # written by the board: false keeps the name for the next time
     "turn": "5f0c...", "since": 1234,       # written by the board when it is switched on: which switching-on this is, and the newest
                                             # event of the board then. What came later is news; whoever tells the phone starts there
     "server": "https://ntfy.sh",            # optional
     "max_priority": 10,                     # optional: priority 10 or lower is "urgent" (agents' rule: 10 urgent)
     "quiet": "22:00-07:00",                 # optional, in the board's zone (settings timezone); "" for none
     "board_url": "https://board.example.ts.net/",   # optional: tapping the alert opens the board here
     "min_gap_s": 120}                       # optional: at most one alert in this many seconds

Switched on on the board (*Alerts on my phone*), the file has "what", and the board itself tells the phone (Phone, below, a thread of
`ftask serve`): of news since it last told. News is a new task for the human, one that came back or asks again, or an agent's reply. A task
they have opened or answered before the alert went is not news, nor a reply they have read. Nothing is told in the quiet hours: what is still
news at their end is told then.

Written by hand without "what", it is as it was before the board had the switch: one alert when an agent adds an urgent task, sent by the
program that adds it, and in the quiet hours the server is asked to hold it until they end.

What is sent: one fixed sentence (NEWS: one for everything, one for only what is urgent; TEST for a test; TEXT the old way), and with news
board_url when the file has one: as it is written there when the board tells, with the task's short id after it the old way. Never the
title, project, steps or any name of a task: the default server is a public relay. A failure is written down and never stops a task being added. A notice does not alert
(an agent's reply on it does, when the board tells), and the agents' own tasks only when the board tells and one asks the human something.
"""
from __future__ import annotations

import hashlib
import http.client
import json
import os
import re
import secrets
import socket
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

from . import __version__, osdep, paths

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None

TEXT = "An urgent task needs you on the board."
NEWS = {"all": "There is something for you on your board.", "urgent": "Something urgent is waiting for you on your board."}
TEST = "This is a test from your ftask board. Alerts on this phone work."
DEFAULTS = {"server": "https://ntfy.sh", "max_priority": 10, "quiet": "22:00-07:00", "board_url": "", "min_gap_s": 120}
WHAT = ("all", "urgent")
LETTERS = "abcdefghijkmnpqrstuvwxyz23456789"        # none that look alike: an iPhone's human types the name
EVERY = 5.0                 # seconds between two looks
SLOWEST = 600               # after failures the waits double, up to this: a laptop that was offline is told soon after it is back
TEST_GAP = 5                # seconds between two test alerts
STATE = "phone_alerts"      # in the database (prefs): how far the phone has been told
TAKEN = 60                  # seconds an alert that is on its way is one board's alone: longer than the server is given to answer
DEADLINE = 10               # seconds the server is given for one alert, all in all
MOST = 4                    # alerts whose time was up and that are still not back (a name that is never found): no more are begun then
OWN = ("founder", "board/ask")      # the human in the events: themselves (auth.FOUNDER), and the Ask page they type into (ask.ACTOR)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **kw):      # the name must go nowhere but to the server in the file
        return None


class _Gate:
    """The last word on whether an alert still leaves. The connection asks when the server is reached, before a byte goes to it
    (leave); when the alert's time is up it is shut (cut): what is not yet said is never said, and what is half said stops there."""

    def __init__(self):
        self._lock, self.shut, self.sock = threading.Lock(), False, None

    def leave(self, sock=None) -> None:
        with self._lock:
            if self.shut:
                raise TimeoutError("too late for this alert")
            self.sock = sock

    def cut(self) -> None:
        with self._lock:
            self.shut, sock = True, self.sock
        if sock is not None:
            try:
                socket.socket.shutdown(sock, socket.SHUT_RDWR)      # the socket itself, also under TLS: no goodbye is written
            except OSError:
                pass


def _gated(base):
    class Gated(base):
        gate = None

        def connect(self):
            super().connect()           # the name is looked up and the server (or the proxy) reached: the part that may take any time
            if self.gate is not None:
                self.gate.leave(self.sock)
    return Gated


def _asked(conn, req):
    def make(host, **kw):
        h = conn(host, **kw)
        h.gate = getattr(req, "gate", None)
        return h
    return make


class _OverHTTP(urllib.request.HTTPHandler):
    def http_open(self, req):
        return self.do_open(_asked(_gated(http.client.HTTPConnection), req), req)


_HANDLERS = [_NoRedirect, _OverHTTP]
if hasattr(http.client, "HTTPSConnection") and hasattr(urllib.request, "HTTPSHandler"):      # a Python built without TLS has neither
    class _OverHTTPS(urllib.request.HTTPSHandler):
        def https_open(self, req):
            return self.do_open(_asked(_gated(http.client.HTTPSConnection), req), req, context=self._context)
    _HANDLERS.append(_OverHTTPS)

_late, _late_lock = [], threading.Lock()        # the threads of alerts that were given up (_send)


def config_path() -> Path:
    env = (os.environ.get("FTASK_ALERTS") or "").strip()
    if env:
        return Path(env).expanduser()
    return paths.config_dir() / "alerts.json"


def allowed(db_path=None) -> bool:
    """Alerts are for the real database only, unless FTASK_ALERTS names a file (a test board must not reach anybody's phone)."""
    from . import lines as ln
    return bool((os.environ.get("FTASK_ALERTS") or "").strip()) or ln._real_db(db_path)


def read_file():
    """What the file holds: a dict, None when there is none, or ValueError when it is not what this program can read."""
    try:
        raw = json.loads(osdep.read_text(config_path()))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as e:
        raise ValueError("alerts.json cannot be read") from e
    if not isinstance(raw, dict):
        raise ValueError("alerts.json does not hold a list of settings")
    return raw


def _usable(raw) -> bool:
    """Whether the board can tell a phone with this file: a name as ntfy takes them, and a server that is a web address."""
    topic, server = raw.get("ntfy_topic"), raw.get("server", DEFAULTS["server"])
    try:
        u = urlsplit(server) if isinstance(server, str) and re.fullmatch(r"[!-~]+", server) else None
        there = (bool(u) and u.scheme in ("http", "https") and bool(u.hostname) and not (u.query or u.fragment) and (u.port is None or u.port > 0)
                 and u.path in ("", "/"))           # the code the phone scans has no place for a path: it would follow another name than is told
    except ValueError:      # "https://[x", a port that is no number
        there = False
    return there and isinstance(topic, str) and bool(re.fullmatch(r"[-_A-Za-z0-9]{12,64}", topic))


def load(db_path=None):
    """The config dict, or None (alerts off). Off for any database but the real one unless FTASK_ALERTS is set."""
    if not allowed(db_path):
        return None
    try:
        raw = read_file()
    except ValueError:
        return None
    if not raw or raw.get("on") is False or not isinstance(raw.get("ntfy_topic"), str) or len(raw["ntfy_topic"]) < 12:
        return None
    cfg = {**DEFAULTS, **raw}
    return None if by_board(cfg) and not _usable(raw) else cfg      # a file written by hand, without "what", is taken as it always was


def by_board(cfg) -> bool:
    """Whether the board tells the phone (it was switched on there), not the program that adds a task."""
    return cfg.get("what") in WHAT


def wants_alert(task: dict, cfg: dict) -> bool:
    from . import store as st
    return (task.get("status") == "open" and task.get("kind") != "notice"
            and int(task.get("priority", 100)) <= int(cfg["max_priority"]) and not st.is_agent_task(task))


def deliver_at(now: datetime, quiet: str):
    """None to send now, or the UTC unix time of the end of the quiet hours (the board's zone) when `now` falls inside them."""
    if not quiet or not isinstance(quiet, str) or ZoneInfo is None:
        return None
    try:
        a, b = [tuple(int(x) for x in part.split(":")) for part in quiet.split("-")]
        from . import settings
        local = now.astimezone(settings.tz())
        start = local.replace(hour=a[0], minute=a[1], second=0, microsecond=0)
        end = local.replace(hour=b[0], minute=b[1], second=0, microsecond=0)
    except (ValueError, IndexError):
        return None
    if start <= end:
        inside = start <= local < end
    else:   # over midnight, e.g. 22:00-07:00
        inside = local >= start or local < end
        if local >= start:
            end += timedelta(days=1)
    return int(end.timestamp()) if inside else None


def _state_path(db_path) -> Path:
    return Path(db_path).parent / "alerts-state.json"


def _post(cfg, text, headers=None, opener=None, timeout=6, gate=None) -> str:
    """Hand the server one sentence for the phone. "" when it took it, else why not: an HTTP status or the kind of failure. With a
    gate, the connection asks it before the first byte goes (req.gate: an opener of the tests asks it the same way)."""
    req = urllib.request.Request(cfg["server"].rstrip("/") + "/" + cfg["ntfy_topic"], data=text.encode("utf-8"), method="POST",
                                 headers={"Title": "ftask", "Priority": "high", "Tags": "bell", "User-Agent": "ftask/" + __version__, **(headers or {})})
    req.gate = gate
    try:
        with (opener or urllib.request.build_opener(*(h() for h in _HANDLERS)).open)(req, timeout=timeout):
            return ""               # it took it; its body is of no use, and could come one byte at a time
    except urllib.error.HTTPError as e:
        try:
            e.close()
        except Exception:  # noqa: BLE001 - one made without a body has nothing to close (Python 3.9 says so with an error)
            pass
        return str(e.code)
    except Exception as e:  # noqa: BLE001 - an alert must never stop anything else
        return type(e).__name__


def send(task: dict, db_path, cfg=None, now=None, opener=None) -> str:
    """The alert of a file written by hand, for this new task if it wants one. Returns what happened ("off", "board", "skip", "gap", "sent",
    "error: ...")."""
    cfg = cfg if cfg is not None else load(db_path)
    if not cfg:
        return "off"
    if by_board(cfg):
        return "board"
    if not wants_alert(task, cfg):
        return "skip"
    now = now or datetime.now().astimezone()
    state = _state_path(db_path)
    try:
        last = json.loads(state.read_text()).get("last", 0)
    except (OSError, ValueError, AttributeError):
        last = 0
    if now.timestamp() - last < int(cfg["min_gap_s"]):
        return "gap"
    headers = {}
    if cfg.get("board_url"):
        headers["Click"] = cfg["board_url"].rstrip("/") + "/#task=" + task["id"]
    at = deliver_at(now, cfg.get("quiet", ""))
    if at:
        headers["At"] = str(at)
    why = _post(cfg, TEXT, headers, opener, timeout=4)
    if why:
        return f"error: {why}"
    try:
        state.write_text(json.dumps({"last": now.timestamp()}))
    except OSError:
        pass
    return "sent" + (" (after quiet hours)" if at else "")


# ---------------------------------------------------------------- switched on on the board

def new_topic() -> str:
    return "ftask-" + "".join(secrets.choice(LETTERS) for _ in range(16))       # 80 bits


def _write(path: Path, data: dict) -> None:
    """The whole file or the old one, and for its human only: the name in it is all that keeps others from their alerts."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".alerts-")      # 0600
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=1)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        osdep.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _asks(t) -> bool:
    """A task of the agents' own that asks the human something all the same (needsHuman in ui.html)."""
    steps = t.get("steps")
    try:
        steps = json.loads(steps) if isinstance(steps, str) else steps or []
    except ValueError:
        steps = []
    return bool(t.get("upload")) or any(isinstance(s, dict) and (s.get("upload") or s.get("choices") or s.get("approve")) for s in steps)


def _number(cfg, key) -> int:
    try:
        return max(0, int(cfg[key]))
    except (TypeError, ValueError, OverflowError):      # a file written by hand
        return DEFAULTS[key]


def _mark(cfg) -> str:
    """Which phone this is and which switching-on, without keeping its name in a second file."""
    turn = cfg.get("turn")
    return hashlib.sha256((cfg["server"] + "\n" + cfg["ntfy_topic"] + ("\n" + turn if isinstance(turn, str) and turn else "")).encode("utf-8")).hexdigest()[:16]


def _first(cfg, newest) -> int:
    """The event to count from for a phone not told of anything yet: the newest when it was switched on (the file says), else the newest now."""
    since = cfg.get("since")
    return min(since, newest) if type(since) is int and since >= 0 else newest


def _why(host, why) -> str:
    if why == "429":
        return f"{host} has had too many alerts from this network for now; try again in a few minutes"
    if why.isdigit():
        return f"{host} answered with error {why}"
    return f"this computer could not reach {host}; check that it is online"


def _send(cfg, text, headers=None, opener=None) -> str:
    """_post with an end to it: a name that is not found or an answer that trickles in may take any time, and the switch waits for this.
    When the time is up the alert is cut off (_Gate): once this has answered, nothing more of it goes to the server. Whether the
    server had it by then, nobody knows: it counts as not sent, and is told again. A thread that is still looking up the name cannot
    be stopped, only kept from sending; with MOST of them about, no more are begun."""
    with _late_lock:
        _late[:] = [t for t in _late if t.is_alive()]
        if len(_late) >= MOST:
            return "TimeoutError"
    gate, said = _Gate(), []
    t = threading.Thread(target=lambda: said.append(_post(cfg, text, headers, opener, gate=gate)), daemon=True)
    t.start()
    t.join(DEADLINE)
    if not said:
        gate.cut()
        if t.is_alive():
            with _late_lock:
                _late.append(t)
    return said[0] if said else "TimeoutError"


def _detail(text) -> dict:
    try:
        d = json.loads(text or "{}")
        return d if isinstance(d, dict) else {}
    except ValueError:
        return {}


def _sound(s, newest, now):
    """How far the phone has been told, as this program can use it, or None: nothing kept yet, or it is not of this database (a copy
    put back has fewer events than the mark says) or not what this program wrote."""
    if not isinstance(s, dict) or type(s.get("seq")) is not int or not 0 <= s["seq"] <= newest or not isinstance(s.get("mark"), str):
        return None
    failed, last, why, taken = s.get("failed"), s.get("last"), s.get("why"), s.get("taken")
    last = float(last) if type(last) in (int, float) and last == last and 0 <= last < float("inf") else 0.0     # nonsense: as if never told
    return {"seq": s["seq"], "mark": s["mark"], "failed": failed if type(failed) is int and failed > 0 else 0,
            "last": min(last, now), "late": last > now,         # the clock was put back: the gap counts from now, and that is written down
            "why": why if isinstance(why, str) else "",
            "taken": type(taken) in (int, float) and 0 < taken - now <= TAKEN}          # a board is telling the phone of what comes after seq now


def _since(what) -> str:
    """The question for what agents did between two events that may be news, by task: its last reply, the last other thing, and for who
    wants only urgent ones the last change of priority."""
    asks = "kind = 'updated' AND (detail LIKE '%\"approvals_cleared\"%' OR detail LIKE '%\"asks\"%')"
    rose = "kind = 'updated' AND detail LIKE '%\"priority_was\"%'" if what == "urgent" else "0"
    # NOT INDEXED: only the events since, by their number; with the index by task the whole history is read at every look
    return ("SELECT task_id, MAX(CASE WHEN kind = 'reply' THEN seq END) AS reply, MAX(CASE WHEN kind IN ('created', 'reopened') OR (" + asks + ") THEN seq END) AS came, "
            "MAX(CASE WHEN " + rose + " THEN seq END) AS rose FROM events NOT INDEXED WHERE seq > ? AND seq <= ? AND actor NOT IN (" + ", ".join("?" * len(OWN)) + ") "
            "AND (kind IN ('created', 'reopened', 'reply') OR (" + asks + ") OR (" + rose + ")) GROUP BY task_id")


class Phone:
    """The board's side: the switch and its page (page, act), and the thread that tells the phone (look).

    How far the phone has been told is kept in the database (prefs, STATE): {"seq": the last event looked at, "mark": which phone,
    "last": when it was last told, "failed": tries in a row that failed, "why"}. Before an alert goes it is taken there, in one write
    ("taken": until when, "by": whom): a second board on the same database leaves it alone for that long. When it has gone, "seq" moves
    on; when it could not go, it is tried again later. A board that stops in between leaves it taken, and after TAKEN seconds it is
    told by whichever board looks next. An alert the server was too slow to answer, or one whose board stopped, may so reach the
    phone more than once; none is left out.

    One lock (_lock) is held from reading alerts.json until the server has answered or the alert was cut off (_send): after "Turn
    off" or "Use a new code" has answered on this board, nothing more goes to the old name from it. A second board on the same files
    does not share the lock: it reads the file once more just before it sends, and may still send what it had begun in that very
    moment.

    The switch writes only the file, in one piece: on or off, and with "on" which switching-on it is ("turn") and the newest event
    then ("since"). "mark" is made of both, so what is kept for an earlier switching-on, or was written by a board that had read
    the file a moment before, never counts for this one: whoever looks next starts at "since" again. Losing or overwriting what is
    kept can so repeat an alert for what is still unread, and never leaves one out, whichever board or process did it and whenever
    it stopped. (A file written by hand has no "since": it counts from the first look that finds it.)

    Known, with two boards on the same files, and left so: the file is read, changed and written back without a lock between
    them, so a choice saved on one board in the very moment the other is switched off or given a new code can put the old
    file back; and a board that read "only what is urgent" a moment before the other was set to everything can pass over an
    ordinary task that came in that moment. Both need two presses on two boards within the same instant."""

    def __init__(self, store, clock=time.time, opener=None):
        self.store, self.clock, self.opener = store, clock, opener
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._tested = 0.0
        self._owed = None                       # what became of an alert, when the database was too busy to be told

    # ---- how far the phone has been told

    @staticmethod
    def _read(c):
        r = c.execute("SELECT value FROM prefs WHERE name=?", (STATE,)).fetchone()
        try:
            return json.loads(r["value"]) if r else None
        except ValueError:
            return None

    @staticmethod
    def _put(c, s) -> None:
        from . import store as st
        if s is None:
            c.execute("DELETE FROM prefs WHERE name=?", (STATE,))
        else:
            c.execute("INSERT INTO prefs(name, value, at) VALUES (?,?,?) ON CONFLICT(name) DO UPDATE SET value=excluded.value, at=excluded.at",
                      (STATE, json.dumps(s), st.now()))

    @staticmethod
    def _newest(c) -> int:
        return c.execute("SELECT COALESCE(MAX(seq), 0) FROM events").fetchone()[0]

    def _settle(self, c, mine, after) -> None:
        """What became of the alert this board took, unless the switch was used or another board took it over meanwhile."""
        from . import store as st
        self._owed = (mine, after)
        with st._Tx(c):
            if self._read(c) == mine:
                self._put(c, after)
        self._owed = None

    def _upto(self) -> int:
        c = self.store._conn()
        try:
            return self._newest(c)
        finally:
            c.close()

    def _from_here(self, cfg) -> None:
        """After the switch was used and the file says so: what is kept is brought in line at once, so the page and the next look
        find it. Nothing depends on it: look() does the same from the file, and does it when the database was too busy here."""
        from . import store as st
        c = self.store._conn()
        try:
            with st._Tx(c):
                if not cfg or not by_board(cfg):
                    return self._put(c, None)
                newest, mark = self._newest(c), _mark(cfg)
                s = _sound(self._read(c), newest, self.clock())
                if not (s and s["mark"] == mark):
                    self._put(c, {"seq": _first(cfg, newest), "mark": mark, "failed": 0, "last": 0})
        except st.DatabaseBusy:
            pass
        finally:
            c.close()

    # ---- what the page asks for

    def page(self, stream=False) -> dict:
        """What *Alerts on my phone* shows. On air nothing of it: the name is all that keeps others out."""
        if not allowed(self.store.path):
            return {"can": False}
        if stream:
            return {"can": True, "hidden": "stream"}
        try:
            raw = read_file() or {}
        except ValueError as e:
            return {"can": True, "on": False, "broken": str(e)}
        cfg = {**DEFAULTS, **raw}
        if not _usable(raw):                    # "odd": the file has a name, but not one (or not a server) this board can show or use
            return {"can": True, "on": False, "kept": False, **({"odd": True} if raw.get("ntfy_topic") and raw.get("on") is not False else {})}
        if raw.get("on") is False:
            return {"can": True, "on": False, "kept": True}
        from . import qr
        u = urlsplit(cfg["server"])
        link = f"ntfy://{u.netloc}/{cfg['ntfy_topic']}?display=ftask" + ("&secure=false" if u.scheme == "http" else "")
        quiet = cfg["quiet"] if _range(cfg["quiet"]) else ""
        s = self.store.get_pref(STATE)
        s = s if isinstance(s, dict) else {}
        out = {"can": True, "on": True, "what": cfg["what"] if by_board(cfg) else "urgent", "by_hand": not by_board(cfg), "quiet": quiet,
               "topic": cfg["ntfy_topic"], "server": u.netloc, "own_server": cfg["server"].rstrip("/") != DEFAULTS["server"],
               "address": cfg["server"].rstrip("/"), "link": link,
               "trouble": _why(u.netloc, str(s.get("why"))) if by_board(cfg) and type(s.get("failed")) is int and s["failed"] > 0 and s.get("mark") == _mark(cfg) else ""}
        try:
            out["qr"] = qr.svg(link)
        except ValueError:      # a server name too long for the code: the name is typed in
            out["qr"] = ""
        return out

    def act(self, do, data) -> dict:
        from . import store as st
        if not allowed(self.store.path):
            raise st.ValidationError("alerts are for your real board only")
        if do == "test":
            return self._test()
        with self._lock:
            raw = self._file()
            was = load(self.store.path)
            by_hand = _usable(raw) and "what" not in raw        # written by hand, as before the board had the switch: it stays so until they choose here
            upto = self._upto()                 # before the file changes: what comes after this event is told
            if do in ("on", "new"):
                again = do == "new" or not (was and by_board(was))      # "on" while it is on changes nothing
                if do == "new" or not _usable(raw):
                    raw["ntfy_topic"] = new_topic()
                    if not _usable(raw):        # a server in the file that is no address
                        raise st.ValidationError("the server in alerts.json is not an address this board can use; correct or remove that line")
                raw["on"] = True
                if not by_hand and raw.get("what") not in WHAT:
                    raw["what"] = "all"
                if again and not by_hand:
                    raw["turn"], raw["since"] = secrets.token_hex(8), upto
            elif do == "set":
                if not _usable(raw) or raw.get("on") is False:
                    raise st.ValidationError("switch the alerts on first")
                if data.get("what") not in WHAT:
                    raise st.ValidationError("choose which alerts you want")
                raw["what"] = data["what"]
                if by_hand:                     # the board takes over here: from now on. (A file it told from already stays as it is, also one without "turn".)
                    raw["turn"], raw["since"] = secrets.token_hex(8), upto
                if not data.get("quiet"):
                    raw["quiet"] = ""
                elif not _range(raw.get("quiet", DEFAULTS["quiet"])):
                    raw["quiet"] = DEFAULTS["quiet"]
            elif do == "off":
                if raw:
                    raw["on"] = False
            else:
                raise st.ValidationError("unknown action")
            if raw:
                _write(config_path(), raw)
            self._from_here({**DEFAULTS, **raw} if _usable(raw) and raw.get("on") is not False else None)
        return self.page()

    def _file(self) -> dict:
        from . import store as st
        try:
            return read_file() or {}
        except ValueError as e:
            raise st.ValidationError(f"{e}: put the file right or remove it, then try again ({config_path()})") from None

    def _test(self) -> dict:
        from . import store as st
        with self._lock:                        # as any alert: none goes to a name after it was switched off here
            raw = self._file()
            if not _usable(raw) or raw.get("on") is False:
                raise st.ValidationError("switch the alerts on first")
            now = self.clock()
            if 0 <= now - self._tested < TEST_GAP:
                raise st.ValidationError("a test went a moment ago; wait a few seconds")
            self._tested = now
            cfg = {**DEFAULTS, **raw}
            why = _send(cfg, TEST, opener=self.opener)
        if why:
            raise st.ValidationError("The test alert could not be sent: " + _why(urlsplit(cfg["server"]).netloc, why) + ".")
        return {"ok": True}

    # ---- telling

    @staticmethod
    def _acted(c, task_id, came) -> bool:
        """Have they done anything on this task since? Opening it counts; a mark that they read replies older than that does not."""
        for e in c.execute("SELECT kind, detail FROM events WHERE task_id=? AND seq>? AND actor=?", (task_id, came, OWN[0])).fetchall():
            upto = _detail(e["detail"]).get("upto")
            if not (e["kind"] == "read" and type(upto) is int and 0 < upto < came):
                return True
        return False

    def _read_it(self, c, task_id, reply, deep=0) -> bool:
        """Have they read this reply? As the board counts unread replies (Store._threads): a read mark or a message of theirs that had
        it on screen; opening the card is not that. A chat moved to an ask is read there, from where they had read up to."""
        for e in c.execute("SELECT seq, actor, kind, detail FROM events WHERE task_id=? AND seq>? AND kind IN ('read', 'message', 'moved', 'carried') "
                           "ORDER BY seq", (task_id, reply)).fetchall():
            d = _detail(e["detail"])
            upto = d["upto"] if type(d.get("upto")) is int and d["upto"] > 0 else None
            if e["kind"] == "moved":
                return deep > 3 or not isinstance(d.get("ask"), str) or self._read_it(c, d["ask"], reply, deep + 1)
            if e["kind"] == "carried":
                if (upto or 0) >= reply:
                    return True
            elif (upto or e["seq"]) >= reply and ((e["kind"] == "read" and not d.get("opened")) or (e["kind"] == "message" and e["actor"] == OWN[0])):
                return True
        return False

    def _news(self, c, after, upto, what, urgent) -> bool:
        """Is there anything an agent put before the human in these events that they have not seen yet? A new task, one that came back, one
        that asks something it did not ask before, an approved text that was changed (they are asked again), a reply, and for who wants only
        urgent ones a task that became so. What they made themselves, on the board or its Ask page, is not news."""
        from . import store as st

        def theirs(task_id):
            """The task, when it is one they are told of at all: not one of the agents' own that asks nothing, nor one that is not urgent
            for who wants only those."""
            t = c.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
            t = dict(t) if t else None
            return None if not t or (what == "urgent" and t["priority"] > urgent) or (st.is_agent_task(t) and not _asks(t)) else t

        for r in c.execute(_since(what), (after, upto, *OWN)).fetchall():
            came, reply = r["came"], r["reply"]
            replies = [reply] if reply else []              # the last one says it for those before it, unless the chat was moved meanwhile:
            for m in c.execute("SELECT seq FROM events WHERE task_id=? AND seq>? AND kind='moved' ORDER BY seq", (r["task_id"], after)).fetchall() if reply else ():
                last = c.execute("SELECT MAX(seq) FROM events WHERE task_id=? AND seq>? AND seq<? AND seq<=? AND kind='reply' AND actor NOT IN ("
                                 + ", ".join("?" * len(OWN)) + ")", (r["task_id"], after, m["seq"], upto, *OWN)).fetchone()[0]
                if last and last not in replies:            # then the last one before each move says it for that stretch
                    replies.append(last)
            if any(theirs(self._home(c, r["task_id"], q)) and not self._read_it(c, r["task_id"], q) for q in replies):
                return True                                 # a reply counts where its chat is now: the task, or the ask it was moved to
            t = theirs(r["task_id"])
            if not t:
                continue
            if r["rose"]:                                   # the last time it became urgent: it was not before
                rose = [e["seq"] for e in c.execute(
                    "SELECT seq, detail FROM events WHERE task_id=? AND seq>? AND seq<=? AND kind='updated' AND actor NOT IN (" + ", ".join("?" * len(OWN)) + ") "
                    "AND detail LIKE '%\"priority_was\"%' ORDER BY seq", (t["id"], after, upto, *OWN)).fetchall()
                        if type(_detail(e["detail"]).get("priority_was")) is int and _detail(e["detail"])["priority_was"] > urgent]
                if rose and rose[-1] > (came or 0):
                    came = rose[-1]
            if t["status"] != "open" or (t.get("kind") or "") == "notice" or (came and self._acted(c, t["id"], came)):
                came = None
            if came:
                return True
        return False

    def _home(self, c, task_id, reply, deep=0):
        """Where a reply is read now: on its task, or on the ask its chat was moved to after it came (_read_it follows the same way)."""
        r = c.execute("SELECT detail FROM events WHERE task_id=? AND seq>? AND kind='moved' ORDER BY seq LIMIT 1", (task_id, reply)).fetchone()
        ask = _detail(r["detail"]).get("ask") if r else None
        return self._home(c, ask, reply, deep + 1) if isinstance(ask, str) and deep < 3 else task_id

    def _weigh(self, c, cfg, mark, now):
        """What this round comes to, from one view of the board and with no write open: (what to say, what was kept, what to keep now
        or None for no change, the newest event). "send": what to keep is the alert, taken."""
        held, newest = self._read(c), self._newest(c)
        s = _sound(held, newest, now)
        if not s or s["mark"] != mark:
            return "start", held, {"seq": _first(cfg, newest), "mark": mark, "failed": 0, "last": 0}, newest      # what was there when it was switched on is not news
        keep = {"seq": s["seq"], "mark": mark, "failed": s["failed"], "last": s["last"], **({"why": s["why"]} if s["why"] else {})}
        if s["late"]:
            return "wait", held, keep, newest
        if newest <= s["seq"]:
            return "none", held, None, newest
        gap = _number(cfg, "min_gap_s")
        if s["taken"] or now - s["last"] < (min(SLOWEST, max(gap, 30) * 2 ** min(s["failed"], 20)) if s["failed"] else gap):
            return "wait", held, None, newest
        if deliver_at(datetime.fromtimestamp(now, timezone.utc), cfg.get("quiet", "")):
            return "quiet", held, None, newest
        if not self._news(c, s["seq"], newest, cfg["what"], _number(cfg, "max_priority")):
            return "seen", held, {"seq": newest, "mark": mark, "failed": 0, "last": s["last"]}, newest
        return "send", held, {**keep, "taken": now + TAKEN, "by": secrets.token_hex(8)}, newest

    def look(self) -> str:
        """One round. Says what it did, for the tests: "off", "start", "none", "wait", "quiet", "seen", "sent" or "failed"."""
        from . import store as st
        with self._lock:
            cfg = load(self.store.path)
            now = self.clock()
            c = self.store._conn()
            try:
                if self._owed:
                    self._settle(c, *self._owed)
                if not cfg or not by_board(cfg):
                    if self._read(c) is not None:           # switched off: what is kept is of no use (were it on again by now: the file says since when)
                        with st._Tx(c):
                            self._put(c, None)
                    return "off"
                mark = _mark(cfg)
                c.execute("BEGIN")                          # one view for all the questions; it keeps nobody from writing, however long the list
                try:
                    said, held, keep, newest = self._weigh(c, cfg, mark, now)
                finally:
                    c.execute("ROLLBACK")
                if keep is None:
                    return said
                with st._Tx(c):                             # short: only to write down what was found, if it still holds
                    if self._read(c) != held:
                        return "wait"                       # another board, or the switch, was quicker: at the next look
                    self._put(c, keep)
                if said != "send":
                    return said
                mine, keep = keep, {k: v for k, v in keep.items() if k not in ("taken", "by")}
                again = load(self.store.path)               # a second board may have switched it off or given it a new name meanwhile
                if not again or not by_board(again) or _mark(again) != mark:
                    self._settle(c, mine, keep)
                    return "off"
                why = _send(cfg, NEWS[cfg["what"]], _click(cfg), self.opener)
                self._settle(c, mine, {**keep, "failed": keep["failed"] + 1, "last": now, "why": why} if why
                             else {"seq": newest, "mark": mark, "failed": 0, "last": now})
            finally:
                c.close()
        if not why:
            return "sent"
        if why != keep.get("why"):
            print(f"alerts: the phone was not told ({urlsplit(cfg['server']).netloc}: {why}); trying again", file=sys.stderr, flush=True)
        return "failed"

    # ---- its own thread

    def start(self) -> None:
        if allowed(self.store.path):
            threading.Thread(target=self._run, daemon=True).start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self):
        said = ""
        while not self._stop.wait(EVERY):
            try:
                self.look()
                said = ""
            except Exception as e:  # noqa: BLE001 - a full disk or a busy database now; it looks again
                if said != type(e).__name__:
                    said = type(e).__name__
                    print(f"alerts: {said}", file=sys.stderr, flush=True)


def _click(cfg):
    """Where a tap on the alert goes, when the file says: the board's address, as it is written there, and nothing of any task."""
    url = cfg.get("board_url")
    try:
        ok = isinstance(url, str) and bool(re.fullmatch(r"[!-~]{1,500}", url)) and urlsplit(url).scheme in ("http", "https") and bool(urlsplit(url).hostname)
    except ValueError:
        ok = False
    return {"Click": url} if ok else None


def _range(quiet) -> bool:
    """Whether these are quiet hours this program can read: "22:00-07:00"."""
    if not isinstance(quiet, str):
        return False
    try:
        a, b = [tuple(int(x) for x in part.split(":")) for part in quiet.split("-")]
        return all(len(x) == 2 and 0 <= x[0] < 24 and 0 <= x[1] < 60 for x in (a, b)) and a != b
    except ValueError:
        return False
