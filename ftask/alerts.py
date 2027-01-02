"""Alerts on the human's phone. Two ways, and the file says which ("via"):

* "push": what the phone's own browser has built in (Web Push, push.py), with no app to install. The phone opens a small page (PAGE,
  or the file's "phone_page") from a code the board shows, and allows alerts there; the page hands the address the browser was given to
  the board, which fetches it from there (Phone.collect) and from then on sends to it by itself. The page's server holds the address
  until the board has fetched it, half an hour at most, and can do nothing with it: a message goes only when signed with the board's key.
* ntfy (https://ntfy.sh), as before the board could do the first: a free app that shows what a server is sent under a name the phone
  follows. No "via" in the file means this way.

One file says whether and how: alerts.json in the config folder (or the file FTASK_ALERTS names), and only ever for the real database.

    {"via": "push", "what": "all", "on": true, "turn": "5f0c...", "since": 1234,      # all written by the board, as below
     "push": {"key": "<this board's signing key: keep it to yourself>",
              "phones": [{"id": "1a2b3c4d", "endpoint": "https://<the browser maker's alert service>/...", "kind": "android", "at": 1766800000}]},
     "phone_page": "https://ftask.dev"}      # optional: where the page for the phone is, for whoever serves it themselves

and the ntfy way:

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

What is sent the first way: nothing but the signed request; the phone itself shows one fixed sentence (the page's worker). What is sent
through ntfy: one fixed sentence (NEWS: one for everything, one for only what is urgent; TEST for a test; TEXT the old way), and with news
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

from . import __version__, osdep, paths, push

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover
    ZoneInfo = None

TEXT = "An urgent task needs you on the board."
NEWS = {"all": "There is something for you on your board.", "urgent": "Something urgent is waiting for you on your board."}
TEST = "This is a test from your ftask board. Alerts on this phone work."
PAGE = "https://ftask.dev"   # where the page is that a phone opens to allow alerts without an app, and where it leaves its address for the board
DEFAULTS = {"server": "https://ntfy.sh", "max_priority": 10, "quiet": "22:00-07:00", "board_url": "", "min_gap_s": 120, "phone_page": PAGE}
WHAT = ("all", "urgent")
PHONES = 4                  # phones and tablets told the first way; no more than MOST, so one alert's requests can all be out at once
KINDS = ("android", "iphone", "ipad", "computer")      # what the page may say the device is; anything else is not kept
PAIR_FOR = 1800             # seconds a code for the phone is good for: an iPhone's human has to put the page on the Home Screen first
PAIR_EVERY = 2.0            # seconds between two looks for the phone while a code is out
PAIR_LATER = 5              # seconds before the next try when the first alert to a new phone could not go (no network, a busy service)
PAIR_AGAIN = (3, 5, 8, 12, 20)      # seconds before each next try when the service says no to it: an address just made is not always known
PAIR_TRIES = len(PAIR_AGAIN) + 1    # there yet (seen: taken at a second try 23 seconds after the first). So often it is tried, then refused
NEW_FOR = 600               # seconds a phone counts as just connected: "gone" is not believed yet then (seen: a first alert taken, the next one 410, then taken again)
PAIR_ROUNDS = 5             # so many refusals end a code: the phone may try again, but not for ever
LOOPBACK = ("localhost", "127.0.0.1", "::1")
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


def _address(server) -> bool:
    """Whether this is the address of a server and no more: the code the phone scans has no place for a path (through ntfy it would
    follow another name than is told)."""
    try:
        u = urlsplit(server) if isinstance(server, str) and re.fullmatch(r"[!-~]+", server) else None
        return (bool(u) and u.scheme in ("http", "https") and bool(u.hostname) and not (u.query or u.fragment) and (u.port is None or u.port > 0)
                and u.path in ("", "/"))
    except ValueError:      # "https://[x", a port that is no number
        return False


def _page_address(base) -> bool:
    """Whether the phone's page may be there: a server's address and no more (_address), and a secure one, as the phone's browser allows
    alerts on no other and the board sends the code's secret there. This computer itself needs none (the tests of the page)."""
    if not _address(base):
        return False
    u = urlsplit(base)
    return u.scheme == "https" or u.hostname in LOOPBACK


def _pushed(raw) -> bool:
    return raw.get("via") == "push"


def _phones(raw) -> list:
    """The phones of the file that the board can tell without an app: a signing key, and for each an id and an address at one of the
    browser makers' alert services. Nothing else in the file is ever sent anything."""
    held = raw.get("push")
    if not isinstance(held, dict) or not push.sound(held.get("key")) or not isinstance(held.get("phones"), list):
        return []
    out = []
    for x in held["phones"]:
        if (isinstance(x, dict) and isinstance(x.get("id"), str) and re.fullmatch(r"[0-9a-f]{8}", x["id"]) and push.service(x.get("endpoint"))
                and not any(x["id"] == y["id"] or x["endpoint"] == y["endpoint"] for y in out)):
            out.append(x)
    return out[:PHONES]


def _usable(raw) -> bool:
    """Whether the board can tell a phone with this file. Without an app: a phone it can tell (_phones). Through ntfy: a name as ntfy
    takes them, and a server that is a web address."""
    if _pushed(raw):
        return bool(_phones(raw))
    topic = raw.get("ntfy_topic")
    return _address(raw.get("server", DEFAULTS["server"])) and isinstance(topic, str) and bool(re.fullmatch(r"[-_A-Za-z0-9]{12,64}", topic))


def load(db_path=None):
    """The config dict, or None (alerts off). Off for any database but the real one unless FTASK_ALERTS is set."""
    if not allowed(db_path):
        return None
    try:
        raw = read_file()
    except ValueError:
        return None
    if not raw or raw.get("on") is False:
        return None
    if _pushed(raw):                # only ever switched on on the board
        return {**DEFAULTS, **raw, "what": raw["what"] if raw.get("what") in WHAT else "all"} if _usable(raw) else None
    if not isinstance(raw.get("ntfy_topic"), str) or len(raw["ntfy_topic"]) < 12:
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


def _ask(req, opener=None, timeout=6, gate=None) -> str:
    """One request to a server. "" when it took it, else why not: an HTTP status or the kind of failure. With a gate, the connection
    asks it before the first byte goes (req.gate: an opener of the tests asks it the same way). Its answer is read only when the
    request says how much of it is wanted (req.want, for the page's server): it is then in req.got."""
    req.gate = gate
    try:
        with (opener or urllib.request.build_opener(*(h() for h in _HANDLERS)).open)(req, timeout=timeout) as r:
            if getattr(req, "want", 0):
                req.got = r.read(req.want)
            return ""               # it took it; otherwise its body is of no use, and could come one byte at a time
    except urllib.error.HTTPError as e:
        try:
            e.close()
        except Exception:  # noqa: BLE001 - one made without a body has nothing to close (Python 3.9 says so with an error)
            pass
        return str(e.code)
    except Exception as e:  # noqa: BLE001 - an alert must never stop anything else
        return type(e).__name__


def _post(cfg, text, headers=None, opener=None, timeout=6, gate=None) -> str:
    """Hand the ntfy server one sentence for the phone (_ask)."""
    return _ask(_ntfy(cfg, text, headers), opener, timeout, gate)


def _ntfy(cfg, text, headers=None) -> urllib.request.Request:
    return urllib.request.Request(cfg["server"].rstrip("/") + "/" + cfg["ntfy_topic"], data=text.encode("utf-8"), method="POST",
                                  headers={"Title": "ftask", "Priority": "high", "Tags": "bell", "User-Agent": "ftask/" + __version__, **(headers or {})})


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
    whose = "push\n" + push.public(cfg["push"]["key"]) if _pushed(cfg) else cfg["server"] + "\n" + cfg["ntfy_topic"]
    return hashlib.sha256((whose + ("\n" + turn if isinstance(turn, str) and turn else "")).encode("utf-8")).hexdigest()[:16]


def _first(cfg, newest) -> int:
    """The event to count from for a phone not told of anything yet: the newest when it was switched on (the file says), else the newest now."""
    since = cfg.get("since")
    return min(since, newest) if type(since) is int and since >= 0 else newest


def _why(host, why) -> str:
    if "@" in why:                  # without an app: which of the alert services it was is kept with it
        why, host = why.split("@", 1)
    if why == "429":
        return f"{host} has had too many alerts from this network for now; try again in a few minutes"
    if why == "new":                # Phone._tried
        return f"{host} does not know this phone. If you have just connected it, that can take a few minutes. If you turned the alerts off there, press Forget"
    if why.isdigit():
        return f"{host} answered with error {why}"
    return f"this computer could not reach {host}; check that it is online"


def _in_time(reqs, opener=None) -> list:
    """These requests, each on its own and all with one end to them: a name that is not found or an answer that trickles in may take
    any time, and the switch waits for this. Says for each what _ask said. When the time is up, what has not answered is cut off
    (_Gate): once this has answered, nothing more of it goes to the server. Whether the server had it by then, nobody knows: it counts
    as not sent, and is told again. A thread that is still looking up the name cannot be stopped, only kept from sending; with MOST
    of them about, no more are begun."""
    with _late_lock:
        _late[:] = [t for t in _late if t.is_alive()]
        if len(_late) >= MOST:
            return ["TimeoutError"] * len(reqs)
    gates, said = [_Gate() for _ in reqs], [[] for _ in reqs]
    threads = [threading.Thread(target=lambda i=i: said[i].append(_ask(reqs[i], opener, gate=gates[i])), daemon=True) for i in range(len(reqs))]
    for t in threads:
        t.start()
    end = time.monotonic() + DEADLINE
    for t in threads:
        t.join(max(0.0, end - time.monotonic()))
    for t, gate, s in zip(threads, gates, said):
        if not s:
            gate.cut()
            if t.is_alive():
                with _late_lock:
                    _late.append(t)
    return [s[0] if s else "TimeoutError" for s in said]


def _send(cfg, text, headers=None, opener=None) -> str:
    """One sentence for the phone through ntfy, with an end to it (_in_time)."""
    return _in_time([_ntfy(cfg, text, headers)], opener)[0]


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
    failed, last, why, taken, told = s.get("failed"), s.get("last"), s.get("why"), s.get("taken"), s.get("told")
    last = float(last) if type(last) in (int, float) and last == last and 0 <= last < float("inf") else 0.0     # nonsense: as if never told
    if not (isinstance(told, dict) and type(told.get("upto")) is int and s["seq"] <= told["upto"] <= newest and isinstance(told.get("ids"), list)
            and all(isinstance(i, str) for i in told["ids"])):
        told = None
    return {"seq": s["seq"], "mark": s["mark"], "failed": failed if type(failed) is int and failed > 0 else 0,
            "last": min(last, now), "late": last > now,         # the clock was put back: the gap counts from now, and that is written down
            "why": why if isinstance(why, str) else "",
            "told": {"upto": told["upto"], "ids": told["ids"][:PHONES]} if told else None,      # the phones that have the news up to there already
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
    ordinary task that came in that moment. Both need two presses on two boards within the same instant.

    Without an app (push.py) there can be several phones, and each has its own address at its browser maker's alert service. An alert
    goes to all of them at once. When some took it and some did not, "told" keeps which ones have the news up to which event: the next
    try goes to the others only, unless there is news since. A phone whose service says it is gone (its human turned the alerts off
    there, or the browser was reset) is taken out of the file. A code for a new phone (pair) lives in this board's memory only, for
    PAIR_FOR seconds: until then collect() asks the page's server for the address the phone left there, sends the phone its first
    alert, and only when the service took that writes the phone into the file."""

    def __init__(self, store, clock=time.time, opener=None):
        self.store, self.clock, self.opener = store, clock, opener
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._tested = 0.0
        self._owed = None                       # what became of an alert, when the database was too busy to be told
        self._pair, self._pair_lock = None, threading.Lock()        # the code that is out for a phone; never held while anything is asked
        self._signed = {}                       # alert service -> (what says this board sends, when it was signed, with which key)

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
        """What *Alerts on my phone* shows. On air nothing of it: the name, or the code that is out for a phone, is all that keeps others out."""
        if not allowed(self.store.path):
            return {"can": False}
        if stream:
            return {"can": True, "hidden": "stream"}
        try:
            raw = read_file() or {}
        except ValueError as e:
            return {"can": True, "on": False, "broken": str(e)}
        out = self._by_push(raw) if _pushed(raw) else self._by_ntfy(raw)
        if not _pushed(raw) and len(_phones(raw)) >= PHONES:        # kept from before ntfy, and no room for another: they can forget one here
            out["phones"] = self._listed(raw)
        code = self._code()
        if code:
            out["pairing"] = code
        return out

    def _code(self):
        """The code that is out for a phone, as the page shows it, or None."""
        with self._pair_lock:
            pair, now = self._pair, self.clock()
            if not pair or now >= pair["until"]:
                return None
            return {"link": pair["link"], "qr": pair["qr"], "host": pair["host"], "left": int(pair["until"] - now), "error": pair["error"],
                    "seen": bool(pair["seen"])}

    @staticmethod
    def _listed(raw) -> list:
        return [{"id": x["id"], "kind": x["kind"] if x.get("kind") in KINDS else "", "at": x["at"] if type(x.get("at")) is int else 0} for x in _phones(raw)]

    def _by_push(self, raw) -> dict:
        phones = self._listed(raw)
        if not phones:                          # "lost": they were on, and the last phone turned them off itself or its browser was reset
            return {"can": True, "on": False, "kept": False, "via": "push", **({"lost": True} if raw.get("on") is not False else {})}
        if raw.get("on") is False:
            return {"can": True, "on": False, "kept": True, "via": "push"}
        n = raw["push"].get("dropped")          # phones found gone and taken off the list since they last changed anything here (_lose)
        dropped = {"dropped": n} if type(n) is int and n > 0 else {}
        cfg = {**DEFAULTS, **raw}
        s = self.store.get_pref(STATE)
        s = s if isinstance(s, dict) else {}
        return {"can": True, "on": True, "via": "push", "what": cfg["what"] if cfg.get("what") in WHAT else "all", "by_hand": False,
                "quiet": cfg["quiet"] if _range(cfg["quiet"]) else "", "phones": phones, **dropped,
                "trouble": _why("", str(s.get("why"))) if type(s.get("failed")) is int and s["failed"] > 0 and s.get("mark") == _mark(cfg) else ""}

    def _by_ntfy(self, raw) -> dict:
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
        out = {"can": True, "on": True, "via": "ntfy", "what": cfg["what"] if by_board(cfg) else "urgent", "by_hand": not by_board(cfg), "quiet": quiet,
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
        if do == "pair":
            return self._new_code()
        if do == "unpair":
            with self._pair_lock:               # before a phone is connected with it, or after (collect)
                self._pair = None
            return self.page()
        with self._lock:
            raw = self._file()
            self._seen_dropped(raw)
            was = load(self.store.path)
            by_hand = not _pushed(raw) and _usable(raw) and "what" not in raw       # written by hand, as before the board had the switch: it stays so until they choose here
            upto = self._upto()                 # before the file changes: what comes after this event is told
            if do == "forget":
                self._without(raw, [data.get("id")], by_them=True)
            elif do == "on" and _pushed(raw) and data.get("via") != "ntfy":
                if not _usable(raw):
                    raise st.ValidationError("connect a phone first")
                raw["on"] = True
                if not (was and by_board(was)):                 # "on" while it is on changes nothing
                    raw["turn"], raw["since"] = secrets.token_hex(8), upto
            elif do in ("on", "new"):
                if _pushed(raw) and do == "new":
                    raise st.ValidationError("a new code is for the ntfy app; to connect a phone without it, press Connect a phone")
                other = bool(raw.pop("via", None))      # from the phones without an app to ntfy: another switching-on, whatever was on
                again = do == "new" or other or not (was and by_board(was))     # "on" while it is on changes nothing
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
                with self._pair_lock:           # a phone that scans the code after this would switch them on again
                    self._pair = None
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
            if _pushed(raw):
                phones = _phones(raw)
                whys = self._tried(raw["push"]["key"], phones, now)
                gone = [x["id"] for x, w in zip(phones, whys) if w == "gone"]
                if gone:
                    self._lose(gone)            # out of the file as it is now
                if len(gone) == len(phones):
                    raise st.ValidationError("Your phone no longer takes alerts from this board: they were turned off there, or its browser was reset. Connect it again.")
                bad = [(push.service(x["endpoint"]), w) for x, w in zip(phones, whys) if w and w != "gone"]
                if "" in whys:                  # "sent" of "of" phones took it; "gone" were taken off the list; "why": what stopped the first of the others
                    return {"ok": True, "sent": whys.count(""), "of": len(phones), "gone": len(gone), "why": _why(*bad[0]) if bad else ""}
                host, why = bad[0]
            else:
                host, why = urlsplit(cfg["server"]).netloc, _send(cfg, TEST, opener=self.opener)
        if why:
            raise st.ValidationError("The test alert could not be sent: " + _why(host, why) + ".")
        return {"ok": True}

    # ---- phones without an app

    @staticmethod
    def _without(raw, ids, by_them=False) -> bool:
        """Take these phones out of what the file holds; says whether any was there. by_them: their own choice, so with the last one gone
        the alerts are off, not lost."""
        held = raw.get("push") if isinstance(raw.get("push"), dict) else {}
        phones = held.get("phones") if isinstance(held.get("phones"), list) else []
        keep = [x for x in phones if not (isinstance(x, dict) and x.get("id") in ids)]
        if len(keep) == len(phones):
            return False
        held["phones"] = keep
        if by_them and _pushed(raw) and not _phones(raw):
            raw["on"] = False
        return True

    @staticmethod
    def _seen_dropped(raw) -> bool:
        """They have used the box, which said how many phones were taken off the list: it need not say so again. Says whether it did."""
        return isinstance(raw.get("push"), dict) and raw["push"].pop("dropped", None) is not None

    def _lose(self, ids) -> None:
        """Phones whose alert service says they are gone leave the file, and the file says how many ("dropped"), so that the box can,
        on every board and after a restart. A file that cannot be read or written now: they are found gone again at the next alert."""
        from . import store as st
        try:
            raw = self._file()
            n = len(_phones(raw))
            if self._without(raw, ids):
                was = raw["push"].get("dropped")
                raw["push"]["dropped"] = (was if type(was) is int and was > 0 else 0) + n - len(_phones(raw))
                _write(config_path(), raw)
        except (OSError, st.ValidationError):
            pass

    def _new_code(self) -> dict:
        """A code for a phone: the address of the page, with a name only this board can fetch from and the public half of its key."""
        from . import qr
        from . import store as st
        with self._lock:
            raw = self._file()
            held = raw.get("push") if isinstance(raw.get("push"), dict) else {}
            if not push.sound(held.get("key")):         # the first time: a key of this board's own. (Phones of a key that is gone could not be told any more.)
                held = raw["push"] = {"key": push.new_key(), "phones": []}
                _write(config_path(), raw)
            elif self._seen_dropped(raw):
                _write(config_path(), raw)
            if len(_phones(raw)) >= PHONES:
                raise st.ValidationError(f"alerts are on for {PHONES} phones already; forget one first")
            base = raw.get("phone_page", PAGE)
            if not _page_address(base):
                raise st.ValidationError("the phone_page in alerts.json is not an address this board can use (https, and no path); correct or remove that line")
            base, secret = base.rstrip("/"), secrets.token_urlsafe(32)
            token = push.b64(hashlib.sha256(secret.encode("ascii")).digest())[:32]     # the page's server lets only who knows the secret fetch
            link = f"{base}/phone/{token}.{push.public(held['key'])}/"
            try:
                code = qr.svg(link)
            except ValueError:
                raise st.ValidationError("the phone_page in alerts.json is too long an address for a code; shorten or remove that line") from None
            with self._pair_lock:
                self._pair = {"token": token, "secret": secret, "key": held["key"], "until": self.clock() + PAIR_FOR, "base": base,
                              "host": urlsplit(base).netloc, "link": link, "qr": code, "error": "", "again": 0, "refused": set(), "tries": {}, "rounds": 0, "seen": False,
                              "switch": self._switch(raw), "took": ""}
        return self.page()

    @staticmethod
    def _switch(raw) -> tuple:
        """Where the switch stands in the file: on or off, which way, and with which name. Not "turn": choosing what to be told writes that too."""
        return raw.get("on") is not False, raw.get("via"), raw.get("ntfy_topic")

    def _switched(self, pair, raw) -> bool:
        """Was the switch used on another board since this code was made, so that a phone connected now would undo it: turned off, or over
        to ntfy? Then the code is over. (Phones connected from another board meanwhile are no reason: this one joins them.)"""
        return self._switch(raw) != pair["switch"] and not (_pushed(raw) and raw.get("on") is True)

    def _asked(self, pair, method="GET"):
        """One request to the page's server about this code, in time (_in_time). Says why it did not answer, and what it answered."""
        req = urllib.request.Request(f"{pair['base']}/api/phone/{pair['token']}", method=method,
                                     headers={"Authorization": "Bearer " + pair["secret"], "User-Agent": "ftask/" + __version__})
        req.want = 4097
        why = _in_time([req], self.opener)[0]
        return why, b"" if why else getattr(req, "got", b"")

    def _push(self, key, endpoints, now) -> list:
        """Tell these phones' alert services, each in its own request and all in time (_in_time). For each: "" when the service took it,
        "gone" when the phone is no longer there (its human turned the alerts off there, or the browser was reset), else why not."""
        reqs = []
        for e in endpoints:
            host = push.service(e)
            got = self._signed.get(host)
            if not got or got[2] != key or not 0 <= now - got[1] < push.SIGN_AGAIN:
                got = self._signed[host] = (push.authorization(key, host, now), now, key)
            reqs.append(push.request(e, got[0]))
        return ["gone" if why in ("404", "410") else why for why in _in_time(reqs, self.opener)]

    def _tried(self, key, phones, now) -> list:
        """_push to phones on the list. A service may not know an address yet that its browser was given a moment ago, also when it has
        taken an alert for it already: "gone" from a phone just connected is an alert that did not go, and the phone stays."""
        whys = self._push(key, [x["endpoint"] for x in phones], now)
        return ["new" if why == "gone" and type(x.get("at")) is int and 0 <= now - x["at"] < NEW_FOR else why for x, why in zip(phones, whys)]

    def collect(self) -> str:
        """One look for the phone that scanned the code. Says what it found, for the tests: "none" (no code is out), "over" (its time is
        up), "waiting", "connected", "refused" (the phone's address is not one the board sends to, or its alert service did not take the
        first alert: the phone can try again) or "failed" (the first alert is tried again soon).

        The file is read just before it is written, with nothing asked of any server in between: what another board, or a hand, wrote
        while the first alert was on its way is kept. And a code that was taken back, or whose time ran out, meanwhile connects nothing,
        nor does one when the alerts were turned off, or over to ntfy, on another board since it was made (_switched).

        What was refused is known by all that the page's server answered, which has a new "n" each time the phone leaves its address:
        pressing the button there again is a new try, also when the old answer could not be taken away."""
        from . import store as st
        now = self.clock()
        with self._pair_lock:
            pair = self._pair
            if pair and now >= pair["until"]:
                self._pair = None
                return "over"
        if not pair:
            return "none"
        if now < pair["again"]:
            return "waiting"
        why, body = self._asked(pair)
        if why:                                 # 404: no phone has been there yet
            pair["error"] = "" if why == "404" else f"This computer cannot reach {pair['host']} just now. It keeps trying."
            return "waiting"
        try:
            got = json.loads(body.decode("utf-8")) if len(body) <= 4096 else None
        except ValueError:
            got = None
        endpoint = got.get("endpoint") if isinstance(got, dict) else None
        if not isinstance(endpoint, str) or not endpoint or body in pair["refused"]:     # whatever the page's server answers, nothing here breaks
            return "waiting"
        host = push.service(endpoint)

        def refuse(text):
            pair["error"], pair["seen"] = text, False
            pair["tries"].pop(endpoint, None)
            pair["refused"].add(body)           # not looked at again, should it stay there; what the phone leaves next is a new try
            self._asked(pair, "DELETE")
            pair["rounds"] += 1
            if pair["rounds"] >= PAIR_ROUNDS:   # not for ever: a new code starts afresh
                with self._pair_lock:
                    if self._pair is pair:
                        self._pair = None
            return "refused"
        full = f"Alerts are on for {PHONES} phones already. Forget one first."
        room = True
        if not host:
            return refuse("This phone's browser uses an alert service this board does not send to. Try Chrome, Safari, Firefox or Edge on the phone.")
        with self._lock:                        # as any alert; and the file is not changed under a switch that is being used
            with self._pair_lock:
                if self._pair is not pair:      # the code was taken back, or a new one made, while the page's server answered
                    return "none"
            try:
                raw = self._file()
            except st.ValidationError as e:
                pair["error"] = str(e)
                return "waiting"
            held = raw.get("push") if isinstance(raw.get("push"), dict) else {}
            if held.get("key") != pair["key"] or self._switched(pair, raw):     # the file lost the key the phone was shown: what the phone holds is for nothing
                with self._pair_lock:
                    if self._pair is pair:
                        self._pair = None
                return "over"
            phones = _phones(raw)
            if not any(x["endpoint"] == endpoint for x in phones) and len(phones) >= PHONES:
                return refuse(full)
            pair["seen"], pair["error"] = True, ""
            # the first alert: the phone shows that it works (the page's worker). Once, also when the phone cannot be written down yet
            why = "" if pair["took"] == endpoint else self._push(pair["key"], [endpoint], now)[0]
            if why == "gone" or (why.isdigit() and why[0] == "4" and why != "429"):
                tried = pair["tries"][endpoint] = pair["tries"].get(endpoint, 0) + 1
                if tried < PAIR_TRIES:
                    pair["again"] = now + PAIR_AGAIN[tried - 1]
                    return "failed"
                return refuse(f"The alert service of this phone's browser did not take the first alert ({why}). Press the button on the phone again; "
                              "if it stays so, use another browser there.")
            if why:
                pair["again"], pair["error"] = now + PAIR_LATER, f"The first alert could not be sent: {_why(host, why)}. It is tried again."
                return "failed"
            pair["took"] = endpoint
            with self._pair_lock:               # held to the end: taking the code back comes before all of this, or after it
                if self._pair is not pair:      # taken back while the first alert was on its way: nothing is connected
                    return "none"
                if self.clock() >= pair["until"]:
                    self._pair = None
                    return "over"
                try:
                    raw = self._file()          # as it is now
                except st.ValidationError as e:
                    pair["again"], pair["error"] = now + PAIR_LATER, str(e)
                    return "waiting"
                held = raw.get("push") if isinstance(raw.get("push"), dict) else {}
                if held.get("key") != pair["key"] or self._switched(pair, raw):
                    self._pair = None
                    return "over"
                phones = _phones(raw)
                if not any(x["endpoint"] == endpoint for x in phones):
                    room = len(phones) < PHONES         # another board may have connected the last one meanwhile
                    if room:
                        kind = got.get("kind")
                        held["phones"] = phones + [{"id": secrets.token_hex(4), "endpoint": endpoint, "kind": kind if kind in KINDS else "", "at": int(now)}]
                if room:
                    try:
                        was = load(self.store.path)
                        if not (was and by_board(was) and _pushed(was)):    # switched on by this: what comes from now on is told
                            raw["turn"], raw["since"] = secrets.token_hex(8), self._upto()
                        raw["via"], raw["on"] = "push", True
                        if raw.get("what") not in WHAT:
                            raw["what"] = "all"
                        self._seen_dropped(raw)
                        _write(config_path(), raw)
                    except (OSError, st.DatabaseBusy):      # a full disk, a file held open on Windows: the phone is kept waiting, and not alerted again
                        pair["again"] = now + PAIR_LATER
                        pair["error"] = "Your phone answered, but this computer could not save it. Check that the disk is not full. It keeps trying."
                        return "failed"
                    self._from_here({**DEFAULTS, **raw})
                    self._pair = None
            if not room:
                return refuse(full)
        if self._asked(pair, "DELETE")[0]:      # the page's server forgets the address now, not only when its time is up
            self._asked(pair, "DELETE")
        return "connected"

    def _tell(self, cfg, keep, mark, newest, now):
        """Tell the phones that do not have this news yet ("told" in keep: an earlier try reached some of them). Says why it did not
        reach every one ("" when it did), and what to keep now: all told, or which phones have it, so that only the others are tried again."""
        phones = _phones(cfg)
        have = set(keep["told"]["ids"]) if keep.get("told") else set()
        todo = [x for x in phones if x["id"] not in have]
        whys = self._tried(cfg["push"]["key"], todo, now) if todo else []
        gone = [x["id"] for x, w in zip(todo, whys) if w == "gone"]
        if gone:
            self._lose(gone)
        bad = [(x, w) for x, w in zip(todo, whys) if w and w != "gone"]
        if not bad:
            return "", {"seq": newest, "mark": mark, "failed": 0, "last": now}
        why = bad[0][1] + "@" + push.service(bad[0][0]["endpoint"])
        got = sorted(have | {x["id"] for x, w in zip(todo, whys) if not w})
        return why, {**{k: v for k, v in keep.items() if k != "told"}, "failed": keep["failed"] + 1, "last": now, "why": why,
                     **({"told": {"upto": newest, "ids": got}} if got else {})}

    # ---- telling

    @staticmethod
    def _acted(c, task_id, came) -> bool:
        """Have they done anything on this task since? Opening it counts; a mark that they read replies older than that does not."""
        for e in c.execute("SELECT kind, detail FROM events WHERE task_id=? AND seq>? AND actor=? AND kind!='note-same'", (task_id, came, OWN[0])).fetchall():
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
        keep = {"seq": s["seq"], "mark": mark, "failed": s["failed"], "last": s["last"], **({"why": s["why"]} if s["why"] else {}),
                **({"told": s["told"]} if s["told"] else {})}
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
        if s["told"] and s["told"]["upto"] < newest and self._news(c, s["told"]["upto"], newest, cfg["what"], _number(cfg, "max_priority")):
            del keep["told"]                    # there is news since some phones were told: it is for every phone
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
                if _pushed(cfg):
                    why, after = self._tell(cfg, keep, mark, newest, now)
                else:
                    why = _send(cfg, NEWS[cfg["what"]], _click(cfg), self.opener)
                    after = {**keep, "failed": keep["failed"] + 1, "last": now, "why": why} if why else {"seq": newest, "mark": mark, "failed": 0, "last": now}
                self._settle(c, mine, after)
            finally:
                c.close()
        if not why:
            return "sent"
        if why != keep.get("why"):
            said, where = why.split("@", 1) if "@" in why else (why, urlsplit(cfg["server"]).netloc)
            print(f"alerts: the phone was not told ({where}: {said}); trying again", file=sys.stderr, flush=True)
        return "failed"

    # ---- its own thread

    def start(self) -> None:
        if allowed(self.store.path):
            threading.Thread(target=self._run, daemon=True).start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self):
        said = ""
        while not self._stop.wait(PAIR_EVERY if self._pair else EVERY):
            now = ""
            for step in (self.collect, self.look):      # each by itself: whatever goes wrong with a code, the phones are still told
                try:
                    step()
                except Exception as e:  # noqa: BLE001 - a full disk or a busy database now; it looks again
                    now = now or type(e).__name__
            if now and now != said:
                print(f"alerts: {now}", file=sys.stderr, flush=True)
            said = now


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
