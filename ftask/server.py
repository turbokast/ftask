"""Web UI + JSON API (http.server, standard library only).

Security model (it listens on localhost):
  * binds 127.0.0.1 by default, and ::1 on the same port (other_side): `localhost` is both, and a browser tries both
  * Host header must be a loopback name (or the bind host / --allow-host): blocks DNS rebinding. On a wildcard bind
    (--host 0.0.0.0) an IP address or this machine's own name is accepted too, never any other name
  * every POST needs: JSON content-type, a CSRF token header, and a same-origin Origin
    (when the browser sends one) / Sec-Fetch-Site
  * every POST except /api/login also needs a human session (header X-Ftask-Session): the human signs in with the passphrase they set with
    `ftask passphrase` (ftask/auth.py), and only a signed-in request is recorded as the actor `founder` (the stored name for the human)
  * there is no session cookie (browsers send localhost cookies to every port, so another local server could replay it). What a
    browser opens as a link (files, /x/ pages, a step's link) is signed in by the header X-Ftask-Link, a separate read-only token
    that the board's service worker holds and adds (ftask/links.py). The task list, tasks and events need the session header
  * at most MAX_CONNECTIONS at once, and a client that is not signed in has REQUEST_WAIT seconds for a whole request
  * plugin form posts (/x/<mount>/...): Host, a positive same-origin Origin/Referer, a per-session form token (which is also the sign-in),
    form content type and a body limit (plugins.MAX_FORM_BYTES). The form token is an HMAC with a server secret that is
    never served; pages carry an empty field and the board's one small script (FORM_JS) puts the token in what is sent, never
    in the page. It gets it from /api/form-token, which answers only to the session HEADER (from the browser's localStorage),
    never to the link token
  * the Ask page (/x/ask, ftask/ask.py): the same gates as a plugin form post; its own script and FORM_JS are allowed by one nonce
  * strict CSP, no CORS headers, no external resources
  * chat messages, agents' replies, task notes and own answers are refused when they look like a credential (store.py, redact.looks_like_credential)
  * file uploads are POSTs too: same Host / Origin / CSRF-token checks, body must be application/octet-stream
    (a custom header + non-simple content type can never be sent cross-origin without a CORS preflight, which
    this server never approves); the body is streamed to disk, never held in memory
"""
from __future__ import annotations

import errno
import gzip
import hmac
import ipaddress
import json
import os
import re
import secrets
import socket
import socketserver
import sqlite3
import sys
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from . import alerts
from . import ask
from . import auth
from . import files as fs
from . import frame as frame_mod
from . import links
from . import multipart as mp
from . import osdep
from . import paths
from . import plugins as pl
from . import redact
from . import routing
from . import settings
from . import store as st
from . import yours

UI_PATH = Path(__file__).with_name("ui.html")
THEME_PATH = Path(__file__).with_name("theme.css")   # fonts and design tokens: the board page and every framed plugin page


def load_ui() -> str:
    return UI_PATH.read_text(encoding="utf-8").replace("/*__THEME__*/", THEME_PATH.read_text(encoding="utf-8"), 1).replace("/*__LINK_JS__*/", links.LINK_JS, 1)
# The board's own typefaces (SIL Open Font License, licences beside them): served to anyone, they carry no task text.
FONTS_DIR = Path(__file__).with_name("fonts")
FONT_RE = re.compile(r"/fonts/([a-z0-9-]{1,40}\.woff2)")
MAX_BODY = 1_000_000
# An answer or a decision carries the step as the page showed it, and "Approve my changes" the edited text as well: two texts of
# the longest allowed size, at most 6 bytes a character in JSON, and room for the step's short fields.
MAX_DECISION_BODY = 2 * 6 * st.LIMITS["step_value"] + 200_000
DEFAULT_MAX_UPLOAD = 10 * 1024 ** 3  # 10 GiB; override with FTASK_MAX_UPLOAD_BYTES or `ftask serve --max-upload`
DRAIN_LIMIT = 64 * 1024 * 1024      # of a refused request, read and dropped so the browser still sees the reason: signed in ...
DRAIN_STRANGER = 1024 * 1024        # ... and not signed in
MAX_CONNECTIONS = 128               # at once; each one is a thread
FORM_WAIT = 300.0                   # for the body of a plain form post (512 KB at most): its token, which says who is asking, is inside
REQUEST_WAIT = 60.0                 # seconds from the last reply (or the start) until the next request has fully arrived, and for the
                                    # whole of a request that is not signed in; the page asks every 5 s, so a live tab never gets there
LOOPBACK = {"localhost", "127.0.0.1", "::1", "[::1]"}
ACTOR = auth.FOUNDER
PLUGIN_ROUTE = re.compile(r"/x/([a-z][a-z0-9-]{0,30})(/[A-Za-z0-9/_.-]*)?")
PLUGIN_HEADERS = {"Content-Security-Policy": pl.CSP, "Referrer-Policy": "same-origin"}  # same-origin: a form POST still names its Origin
SESSION_HEADER = "X-Ftask-Session"
AWAY_HEADER = "X-Ftask-Away"      # "1": read by a tab nobody is looking at
LINK_HEADER = "X-Ftask-Link"      # the session's separate READ-ONLY token, added by the board's service worker (links.py) to reads a page
                                  # cannot add a header to (downloads, /x/ pages)
OLD_COOKIE = "ftask_session"      # what carried it up to 0.7: never read, cleared when a browser still sends it
# Reads anyone may make.
# The page shell carries no task text; version is a number; session, csrf and config hold nothing about the work.
OPEN_READS = frozenset({"/", "/index.html", "/api/version", "/api/session", "/api/csrf", "/favicon.ico", "/sw.js"})


FORM_REFUSED = ("The form was too old or not from this board. Open the board in this tab (sign in if it asks), "
                "then open this page again and retry.")
# On every framed /x/ page: Sign out in another tab leaves a mark (ui.html, OUT_KEY), and nothing of theirs stays on this page or in
# this tab, at once or when it wakes. It reads and removes what the browser holds and asks the board nothing. A plugin's link with a
# `download` attribute would go past the link worker, not signed in (links.py): it opens in a tab of its own instead, which a file leaves at once.
OUT_JS = r"""(() => {
  try { sessionStorage.removeItem('ftask_went'); } catch (e) {}      // the page opened: no going round in circles (ui.html, openWanted)
  const mark = () => { try { return localStorage.getItem('ftask_out') || ''; } catch (e) { return ''; } }, seen = mark();
  const left = () => { if (mark() === seen) return; for (const f of document.forms) f.reset(); document.body.hidden = true;
    try { for (const k of ['ftask_drafts', 'ftask_put_by', 'ftask_words_back', 'ftask_last_own']) sessionStorage.removeItem(k); } catch (e) {} location.replace('/'); };
  for (const e of ['storage', 'pageshow', 'focus']) addEventListener(e, left);
  document.addEventListener('visibilitychange', left);
  for (const a of document.querySelectorAll('a[download], area[download]')) if (a.origin === location.origin) { a.removeAttribute('download'); a.target = a.target || '_blank'; }
})();"""
# On Ask pages and plugin pages with a form: puts this session's form token in every form as it is sent, never in the page's own
# elements (a hidden field's value is an attribute, there for a saved page or a style rule to read). The token comes from /api/form-token,
# which answers only to the session token this browser keeps in localStorage (ui.html, SESSION_KEY), never to the link token.
FORM_JS = r"""(() => {
  let tok = '', out = false, fresh = false, busy = false;
  const sent = new WeakMap();                             // a form that was sent, and with which button: until they change it or come back to it
  const note = f => { const p = f.querySelector('.pf-form-err') || document.createElement('p');
    p.className = 'err pf-form-err'; p.setAttribute('role', 'alert');
    p.textContent = out ? 'You are not signed in, so this cannot be sent. Sign in on the board, in this tab or another one, then send it again.'
      : 'The board did not answer, so this was not sent. Try again in a moment.'; f.prepend(p); };
  const get = async () => {
    let s = ''; try { s = localStorage.getItem('ftask_session') || ''; } catch (e) {}
    if (!s) { tok = ''; out = true; }
    else try { const r = await fetch('/api/form-token', { cache: 'no-store', credentials: 'same-origin', headers: { 'X-Ftask-Session': s } });
      out = r.status === 401; if (r.ok) tok = (await r.json()).token || ''; else if (out) tok = ''; } catch (e) { out = false; }   // no answer: the one we have may still do
    document.dispatchEvent(new CustomEvent('ftokenready', { detail: tok })); return tok;      // the Ask page's own script reports what was read (ask.py)
  };
  get();
  document.addEventListener('visibilitychange', () => { if (!document.hidden) get(); });
  // words typed in a plugin's form: Sign out in another tab asks before it drops them (ui.html, TYPED); the Ask page keeps its own
  let words = false;
  const typed = on => { try { let id = sessionStorage.getItem('ftask_tab'); if (!id) sessionStorage.setItem('ftask_tab', id = Date.now() + '-' + Math.random());
    on ? localStorage.setItem('ftask-typed-' + id + ':form', Date.now()) : localStorage.removeItem('ftask-typed-' + id + ':form'); } catch (e) {} };
  for (const n of ['input', 'change']) document.addEventListener(n, e => { const f = e.target.form; if (!f) return; sent.delete(f);
    if (!f.dataset.draft && f.querySelector('input[name=_ftoken]')) typed(words = true); });
  addEventListener('pagehide', () => typed(false));
  addEventListener('pageshow', e => { if (e.persisted && words) typed(true); if (e.persisted) for (const f of document.forms) sent.delete(f); });
  document.addEventListener('submit', e => {
    const f = e.target, i = f.querySelector && f.querySelector('input[name=_ftoken]');
    if (!i) return;
    if (fresh) return;                                    // ours, on its way: formdata below adds the token
    e.preventDefault(); e.stopPropagation();              // a new token for every send: the board may have restarted since the page was opened
    const by = e.submitter, was = sent.get(f);
    if (busy || (was && was.by === by && (Date.now() - was.at < 2000 ||       // a double press; later they may mean it
      !window.confirm('This was sent already, and the answer may still be on its way. Send it again?')))) return;
    busy = true;
    get().then(t => { busy = false; if (!t) return note(f); fresh = true;
      try { f.requestSubmit ? f.requestSubmit(by) : f.submit(); } finally { fresh = false; } });
  }, true);
  document.addEventListener('formdata', e => { if (fresh && e.formData.has('_ftoken')) e.formData.set('_ftoken', tok); });
  document.addEventListener('submit', e => { if (!e.defaultPrevented) sent.set(e.target, { by: e.submitter, at: Date.now() }); });   // it really goes
})();"""


_FTOKEN_FIELD = re.compile(r"""name\s*=\s*["']?_ftoken\b""", re.I)


def _once(data):
    """The mark the page sends with their words, and again with them when the answer was lost."""
    once = data.get("once")
    if once is not None and not (isinstance(once, str) and re.fullmatch(r"[0-9a-f]{32}", once)):
        raise st.ValidationError("once must be 32 hexadecimal characters")
    return once


def _with_form_js(body: str, nonce: str, own_script: bool = False):
    """Every framed page gets OUT_JS, and one with a form token field FORM_JS too (allowed by the nonce); returns the page and its CSP.
    own_script: the page has its own script with this nonce (the Ask page), so the CSP allows the nonce either way."""
    has_form = bool(_FTOKEN_FIELD.search(body))
    tag = '<script nonce="%s">%s</script>' % (nonce, OUT_JS + (links.LINK_JS + FORM_JS if has_form else ""))
    i = body.lower().rfind("</body>")
    body = body[:i] + tag + body[i:] if i >= 0 else body + tag
    return body, pl.CSP + (f"; script-src 'nonce-{nonce}'" + ("; connect-src 'self'; worker-src 'self'" if has_form or own_script else ""))


class _SessionEnded(Exception):
    """The human's session ended before the body of their change had arrived."""


class App:
    def __init__(self, db_path, host="127.0.0.1", allow_hosts=(), max_upload=None, sessions_file=None):
        self.store = st.Store(db_path)
        redact._REV_KEY = self.store.rev_key()
        if max_upload is None:
            try:
                max_upload = int(os.environ.get("FTASK_MAX_UPLOAD_BYTES", DEFAULT_MAX_UPLOAD))
            except ValueError:
                max_upload = DEFAULT_MAX_UPLOAD
        self.max_upload = max_upload
        self.token = secrets.token_urlsafe(32)          # the CSRF token: public (/api/csrf), so it proves nothing alone
        self.form_secret = secrets.token_bytes(32)      # keys the form tokens; never served
        self.sessions = auth.Sessions(generation=auth.generation, path=sessions_file)
        self.ui = load_ui()
        try:                                            # not ftask's usual file: the page says so where it connects an agent
            self.other_db = Path(self.store.path).resolve() != paths.real_db_path().resolve()
        except OSError:
            self.other_db = True
        self.plugins = pl.Plugins()  # optional read-only pages from other local tools (ftask/plugins.py)
        self.phone = alerts.Phone(self.store)       # alerts on the human's phone, when they switched them on (ftask/alerts.py)
        for err in self.plugins.errors:
            print(f"plugins: {err}", file=sys.stderr, flush=True)
        self.wildcard = host in ("0.0.0.0", "::", "")
        self.allowed = {h.lower() for h in LOOPBACK} | {h.lower() for h in allow_hosts}
        if host and not self.wildcard:
            self.allowed.add(host.lower().strip("[]"))
        if self.wildcard:   # reached on any address: its IP addresses (checked per request) and this machine's own names
            self._allow_name(socket.gethostname())
            # its full name comes from the network, which took 40 seconds on a Mac: the board does not wait for it
            threading.Thread(target=lambda: self._allow_name(socket.getfqdn()), daemon=True).start()

    def _allow_name(self, name: str) -> None:
        if name and name != ".":
            self.allowed = self.allowed | {name.lower().rstrip(".")}


def _ip_literal(name: str) -> bool:
    """An IP address written out: DNS rebinding needs a name the attacker controls, so an address is safe to accept."""
    try:
        ipaddress.ip_address(name)
        return True
    except ValueError:
        return False


def _host_name(hostport: str) -> str:
    h = hostport.strip().lower()
    if h.startswith("["):  # [::1]:4747
        return h.split("]")[0].lstrip("[")
    return h.rsplit(":", 1)[0] if h.count(":") == 1 else h


class _CountedReader:
    """Wraps rfile so the handler always knows how much of the request body is still unread."""

    def __init__(self, handler):
        self.h = handler

    def read(self, n):
        data = self.h.rfile.read(n)
        self.h._unread = max(0, self.h._unread - len(data))
        if self.h._signed and not self.h.app.sessions.known(self.h._session_token()):
            raise _SessionEnded()               # it ended while the file was on its way: ingest drops what it has
        return data


class Handler(BaseHTTPRequestHandler):
    server_version = "ftask"
    sys_version = ""
    protocol_version = "HTTP/1.1"
    _signed = False  # true for a change whose session header was live when it began
    _form_key = ""     # the session a form post's token belongs to, once read
    timeout = 120  # seconds of silence on the socket before a stalled client is dropped
    _unread = 0
    stream = True  # fail safe: until a request has been looked at, treat it as on air

    # ---- plumbing ------------------------------------------------------

    @property
    def app(self) -> App:
        return self.server.app  # type: ignore[attr-defined]

    def log_message(self, fmt, *args):
        if getattr(self.server, "quiet", False):
            return
        if self.path.startswith("/api/version") and self.command == "GET":
            return  # the 5s poll would drown the journal
        sys.stderr.write("%s %s\n" % (self.address_string(), fmt % args))

    def _send(self, status, body: bytes, ctype, extra=None, cache="no-store"):
        # gzip big pages and JSON (the 2 MB task list is ~0.5 MB gzipped): the phone reaches the board over Tailscale
        gz = (len(body) > 2048 and ctype.startswith(("application/json", "text/html"))
              and "gzip" in (self.headers.get("Accept-Encoding") or "").lower())
        if gz:
            body = gzip.compress(body, 5)
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        if gz:
            self.send_header("Content-Encoding", "gzip")
        self.send_header("Vary", "Accept-Encoding")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        if "Referrer-Policy" not in (extra or {}):
            self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        if f"{OLD_COOKIE}=" in (self.headers.get("Cookie") or ""):
            self.send_header("Set-Cookie", f"{OLD_COOKIE}=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0")
        if self.close_connection:
            self.send_header("Connection", "close")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status, obj, mask=True, extra_headers=None):
        """Every JSON reply goes through here, so streaming mode has one choke point: while `self.stream` is set
        nothing leaves the server unredacted (CSRF tokens and config numbers opt out with mask=False)."""
        if mask and self.stream:
            obj = redact.mask_payload(obj)
        self._send(status, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8",
                   extra_headers)

    def _error(self, status, msg, code=None):
        if self.command == "POST":
            self._drain()
            self.close_connection = True  # request body may be unread
        try:
            self._json(status, {"error": msg, "code": code or "error"})
        except (ConnectionError, TimeoutError):
            self.close_connection = True  # the client already went away

    def _drain(self):
        """Swallow a modest unread request body so the browser can still read our error reply."""
        n = self._unread
        if 0 < n <= (DRAIN_LIMIT if self._known() else DRAIN_STRANGER):
            try:
                while n > 0:
                    chunk = self.rfile.read(min(n, fs.CHUNK))
                    if not chunk:
                        break
                    n -= len(chunk)
            except OSError:
                pass
        self._unread = 0

    def _host_ok(self) -> bool:
        host = self.headers.get("Host", "")
        if not host:
            return False
        name = _host_name(host)
        return name in self.app.allowed or (self.app.wildcard and _ip_literal(name))

    def _origin_ok(self) -> bool:
        origin = self.headers.get("Origin")
        if origin is not None:
            parsed = urlsplit(origin)
            if parsed.scheme not in ("http", "https") or not parsed.netloc:
                return False
            if parsed.netloc.lower() != self.headers.get("Host", "").lower():
                return False
        sfs = self.headers.get("Sec-Fetch-Site")
        if sfs is not None and sfs not in ("same-origin", "none"):
            return False
        return True

    def _origin_strict(self) -> bool:
        """For routes that handle secrets: the request must POSITIVELY say it comes from this page. Origin (or, failing
        that, Referer) has to be present and name this very host, and Sec-Fetch-Site, when sent, has to be same-origin."""
        host = self.headers.get("Host", "").lower()
        ref = self.headers.get("Origin") or self.headers.get("Referer")
        if not ref or not host:
            return False
        try:
            parsed = urlsplit(ref)
        except ValueError:
            return False
        if parsed.scheme not in ("http", "https") or parsed.netloc.lower() != host:
            return False
        return self.headers.get("Sec-Fetch-Site") in (None, "same-origin")

    def _stream_requested(self, query, path) -> bool:
        """Streaming mode for this request: the page sends X-Ftask-Stream: 1 (or 0 for an explicit off), a
        ?stream=1 query or the ftask_stream cookie also switch it on. 0 only counts when it is explicit."""
        header = (self.headers.get("X-Ftask-Stream") or "").strip()
        param = (query.get("stream", [""])[0] or "").strip()
        if header == "1" or param == "1":
            return True
        if header == "0" or param == "0":
            return False
        for part in (self.headers.get("Cookie") or "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == "ftask_stream" and v.strip() in ("1", "guess"):      # guess: the page could not read its own setting (ui.html, streamCookie)
                return True
        return False

    # ---- slow clients (Server._reap closes a connection whose deadline has passed) ---------------

    def _track(self, **what):
        c = self.server.live.get(self.connection)
        if c is not None:
            c.update(what)

    def _known(self) -> bool:
        """Signed in, by the page's own header, by the link worker's or by the token of the form being read."""
        return self.app.sessions.known(self._session_token(), self._link_token(), self._form_key)

    def handle_one_request(self):
        self._track(until=time.monotonic() + REQUEST_WAIT, waiting=True)
        super().handle_one_request()

    # ---- routing -------------------------------------------------------

    def do_GET(self):
        self._dispatch("GET")

    def do_HEAD(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def _dispatch(self, method):
        self._form_key = ""
        # a signed-in browser may take its time (a big file, a slow line); a stranger has REQUEST_WAIT in all. With the link
        # token alone there is no deadline but it gives way when the board is full. A form post is a stranger until its token is read.
        self._track(waiting=False, known=self.app.sessions.known(self._session_token()),
                    until=None if self._known() else time.monotonic() + REQUEST_WAIT)
        try:
            if not self._host_ok():
                return self._error(403, "bad Host header", "host")
            u = urlsplit(self.path)
            path = u.path
            query = parse_qs(u.query)
            self.stream = True
            self.stream = self._stream_requested(query, path)
            self._signed = False
            if method == "POST":
                try:
                    self._unread = max(0, int(self.headers.get("Content-Length", "0")))
                except ValueError:
                    self._unread = 0
                if not self._origin_ok():
                    return self._error(403, "cross-origin request refused", "origin")
                plug = PLUGIN_ROUTE.fullmatch(path)
                if plug:
                    return self._plugin_post(plug.group(1), plug.group(2) or "")
                upload = re.fullmatch(r"/api/tasks/([^/]+)/upload", path)
                ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
                if ctype != ("application/octet-stream" if upload else "application/json"):
                    return self._error(415, "Content-Type must be " + (
                        "application/octet-stream" if upload else "application/json"), "content-type")
                token = self.headers.get("X-CSRF-Token", "")
                if not hmac.compare_digest(token.encode(), self.app.token.encode()):
                    return self._error(403, "missing or invalid CSRF token", "csrf")
                if path == "/api/login":
                    return self._login()
                if path == "/api/logout":
                    return self._logout()
                if not self.app.sessions.valid(self._session_token()):
                    return self._error(401, "sign in as the human first", "login")
                self._signed = True
                reset = st.VIA.set("ui-session")
                try:
                    if upload:
                        return self._upload(upload.group(1), query)
                    return self._post(path)
                finally:
                    st.VIA.reset(reset)
            return self._get(path, query)
        except _SessionEnded:
            self._error(401, "sign in as the human first", "login")
        except st.FtaskError as e:
            status = {st.ValidationError: 400, st.NotFound: 404, st.Ambiguous: 409, st.StepChanged: 409, st.ChatMoved: 409, st.DatabaseBusy: 503,
                      st.StorageError: 507, st.TooLarge: 413}.get(type(e), 400)
            self._error(status, str(e), type(e).__name__)
        except sqlite3.OperationalError as e:
            self._error(503, f"database error: {e}", "db")
        except sqlite3.DatabaseError as e:
            if type(e) is sqlite3.DatabaseError:        # e.g. "database disk image is malformed"
                return self._error(500, f"the database is damaged: {e}", "damaged")
            traceback.print_exc()                       # a broken rule is a fault of ours, not damage
            self._error(500, "internal error", "internal")
        except (ConnectionError, TimeoutError):
            self.close_connection = True
        except Exception:
            traceback.print_exc()
            try:
                self._error(500, "internal error", "internal")
            except Exception:
                pass

    def _get(self, path, query):
        s = self.app.store
        fm = FONT_RE.fullmatch(path)
        if fm:  # before the read gate: the sign-in dialog itself is drawn in these fonts
            f = FONTS_DIR / fm.group(1)
            if not f.is_file():
                return self._error(404, "not found", "NotFound")
            return self._send(200, f.read_bytes(), "font/woff2", cache="public, max-age=31536000, immutable")
        if path == "/api/form-token":
            # only for the session HEADER: the link token, which only reads, never gets a form token
            key = self.app.sessions.key_for(self._session_token())
            if not key:
                return self._error(401, "sign in as the human first", "login")
            return self._json(200, {"token": self._form_token(key)}, mask=False)
        link = path.startswith(("/x/", "/api/files/")) or re.fullmatch(r"/api/tasks/[^/]+/go/\d+", path)
        # the link token opens links only; the lists, tasks and events the page fetches itself need its session header
        # a tab in the background looks for news by itself: nobody uses the board then, so it does not lengthen the sign-in
        away = not link and self.headers.get(AWAY_HEADER) == "1"
        if path not in OPEN_READS and not (self.app.sessions.known(self._session_token()) if away else
                                           (link or self.app.sessions.valid(self._session_token())) and self._read_ok()):
            if link:
                return self._gate_page()                                           # a link opened in the browser
            return self._error(401, "sign in as the human first", "login")
        if path == "/sw.js":
            return self._send(200, links.SW_JS.encode("utf-8"), "text/javascript; charset=utf-8", {"Content-Security-Policy": links.SW_CSP})
        if path in ("/", "/index.html"):
            nonce = secrets.token_urlsafe(16)
            html = self.app.ui.replace("__CSRF__", self.app.token).replace("__NONCE__", nonce)
            html = html.replace("__CRED__", redact.CREDENTIAL_SHAPES_JSON.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026"))  # before any task text is in the page
            # streaming mode known to the server (?stream=1 or the cookie): the page starts on air, and fetches its (masked) list
            # itself. The list is never in the page: this address answers to anybody.
            html = html.replace("__SECURE__", "")
            html = html.replace("__AGENTCFG__", json.dumps({**settings.public(), "other_db": self.app.other_db, "open_on": routing.defaults(self.app.store)["open_on"]}).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026"))
            html = html.replace("__STREAM__", ' data-stream="1"' if self.stream else "")
            html = html.replace("__PLUGINS__", self.app.plugins.nav_html())
            csp = (
                "default-src 'none'; script-src 'nonce-%s'; style-src 'nonce-%s'; connect-src 'self'; "
                "img-src data: 'self'; media-src 'self'; font-src 'self'; worker-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'" % (nonce, nonce)
            )
            return self._send(200, html.encode("utf-8"), "text/html; charset=utf-8", {"Content-Security-Policy": csp})
        if path == "/api/version":
            return self._json(200, {"version": s.version(), "yours": yours.rev(s)})
        if path == "/api/session":
            link = self.app.sessions.link_for(self._session_token())      # for the page to hand to the link worker (links.LINK_JS)
            return self._json(200, {"signed_in": bool(link), "passphrase_set": auth.configured(), **({"link": link} if link else {})}, mask=False)
        if path == "/api/csrf":
            return self._json(200, {"token": self.app.token}, mask=False)
        if path == "/api/tasks":
            since = query.get("since", [None])[0]
            # streaming mode masks ids, so a delta could not be matched to the cards: on air it is always the whole list
            return self._json(200, redact.with_marks(s.snapshot(since=None if self.stream else since)))
        if path == "/api/yours":        # how this board looks and opens, its lists, and an agent's proposal (yours.py)
            return self._json(200, yours.page(s, self.stream), mask=False)
        if path == "/api/events":
            since = query.get("since", [None])[0]
            after = query.get("after", [None])[0]
            if after and not re.fullmatch(r"[0-9]{1,18}", after):
                raise st.ValidationError("after must be a whole number")
            return self._json(200, {"events": s.events(
                since=st.parse_since(since) if since else None,
                after_seq=int(after) if after else None, limit=500)})
        m = re.fullmatch(r"/api/tasks/([^/]+)/go/(\d+)", path)
        if m:  # streaming mode: a link whose href is this path, so the real URL never appears in the page
            link = s.link_of(m.group(1), int(m.group(2)))
            if not link:
                return self._error(404, "not found", "NotFound")
            return self._send(302, b"", "text/plain", {"Location": link})
        m = re.fullmatch(r"/api/tasks/([^/]+)/activity", path)
        if m:  # is an agent working on it now (Store.take); on air only that one is, never which or on what
            a = ask.act_of(s, s.get(m.group(1)))
            if self.stream and a:
                a["text"] = "An agent is working on it" if a["kind"] == "working" else "An agent started on this, but has gone quiet"
            return self._json(200, {"kind": a.get("kind", ""), "text": a.get("text", "")})
        m = re.fullmatch(r"/api/tasks/(.+)", path)            # an id or a key; most keys have a slash in them
        if m:
            t = s.get(unquote(m.group(1)))
            t["events"] = s.task_events(t["id"])
            return self._json(200, t)
        if path == "/api/phone":        # alerts on the phone: whether they are on, and what the phone scans (nothing of it on air)
            return self._json(200, self.app.phone.page(self.stream), mask=False)
        if path == "/api/budget":
            # the weekly hours budget against measured time; {"active": false} without a budget file. Never sent while
            # streaming mode is on (how they spend their week is not for the stream): the page then shows no strip.
            if self.stream:
                return self._json(200, {"active": False, "hidden": "stream"}, mask=False)
            week = s.budget_week()
            return self._json(200, week if week is not None else {"active": False})
        if path == "/api/config":
            try:
                free = fs.free_space(fs.files_root(s.path))
            except OSError:
                free = None
            return self._json(200, {"max_upload": self.app.max_upload, "free_bytes": free,
                                    "reserve_bytes": fs.SPACE_RESERVE}, mask=False)
        m = re.fullmatch(r"/api/files/(\d+)/download", path)
        if m:
            return self._download(int(m.group(1)))
        m = re.fullmatch(r"/api/files/(\d+)/view", path)
        if m:
            return self._download(int(m.group(1)), inline=True)
        if path == "/favicon.ico":
            return self._send(204, b"", "image/x-icon")
        m = PLUGIN_ROUTE.fullmatch(path)
        if m:  # a plugin page: plain HTML, no script of its own (only the board's FORM_JS); never shown in streaming mode (it lists other people)
            if self.stream:
                return self._send(403, pl.STREAM_PAGE.encode("utf-8"), "text/html; charset=utf-8", PLUGIN_HEADERS)
            if m.group(1) == ask.MOUNT["mount"]:
                return self._ask_get(m.group(2) or "", query)
            got = self.app.plugins.file(m.group(1), m.group(2) or "", query)
            if got is not None:
                return self._plugin_file(*got, inline=(query.get("inline", [""])[0] == "1"))
            status, body = self.app.plugins.page(m.group(1), m.group(2) or "", query)
            return self._plugin_reply(status, body)
        return self._error(404, "not found", "NotFound")

    def _gate_page(self):
        """A link that came without a live token: a small page that signs it in from this browser's session (links.GATE_JS)."""
        nonce = secrets.token_urlsafe(16)
        page = pl.error_page(links.GATE_TITLE, "").replace("<h1>%s</h1><p></p>" % links.GATE_TITLE,
                                                          links.GATE_BODY + '<script nonce="%s">%s%s</script>' % (nonce, links.LINK_JS, links.GATE_JS))
        return self._send(401, page.encode("utf-8"), "text/html; charset=utf-8", {
            "Content-Security-Policy": pl.CSP + f"; script-src 'nonce-{nonce}'; connect-src 'self'; worker-src 'self'"})

    def _form_owner(self, sent: str) -> str:
        """The key of the live session this form token was made for ('' for none). The token is the form's whole sign-in: it is
        keyed with a secret of this server run and handed out only to a session header, so nothing else can make one. Remembered for
        this request, which from here on may take its time like any signed-in one."""
        for key in self.app.sessions.keys():
            if hmac.compare_digest(sent.encode("utf-8", "surrogatepass"), self._form_token(key).encode()):
                self._form_key = key
                self._track(known=True, until=None)
                return key
        return ""

    def _form_token(self, key: str) -> str:
        """The hidden-field token of a plugin or Ask form: bound to the session (its key, auth.key_for) and keyed with a secret of
        this server run that is never served, so nothing can work it out. Handed out only by /api/form-token (session
        header); pages carry an empty field, and FORM_JS sends the token in its place. Never stored."""
        return hmac.new(self.app.form_secret, b"plugin-form:" + key.encode(), "sha256").hexdigest()

    # ---- the Ask page (ftask/ask.py) ---------------------------

    ASK_ROUTE = re.compile(r"/([A-Za-z0-9]{1,32})(?:/(send|move|read|live))?")

    def _ask_get(self, sub, query):
        """/x/ask, /x/ask/<task id>, and /live of each (JSON for the page's own refresh)."""
        s, token = self.app.store, ""          # pages never carry the form token: FORM_JS sends it
        sub = sub.rstrip("/")
        if sub == "/live":
            return self._json(200, ask.live(s, "", token))
        if sub == "/defaults":
            return self._ask_page(200, ask.defaults_page(s, token, saved=query.get("saved", [""])[0] == "1"))
        if sub.endswith(("/send", "/move")):      # a reload of a page that came back from a refused form
            return self._send(303, b"", "text/html; charset=utf-8", {**PLUGIN_HEADERS, "Location": "/x/ask" + sub.rsplit("/", 1)[0]})
        m = self.ASK_ROUTE.fullmatch(sub)
        if sub and (not m or m.group(2) not in (None, "live")):
            return self._ask_page(404, pl.error_page("Not found", "No such page on this board."))
        try:
            if m and m.group(2):
                return self._json(200, ask.live(s, m.group(1), token))
            nonce = secrets.token_urlsafe(16)
            return self._ask_page(200, ask.thread(s, m.group(1), token, nonce, sent=query.get("sent", [""])[0][:32]) if m
                                  else ask.home(s, token, nonce), nonce)
        except (st.NotFound, st.Ambiguous):
            return self._ask_page(404, pl.error_page("Not found", "That ask is not on the board any more."))

    def _ask_page(self, status, body, nonce=""):
        mounts = [ask.MOUNT, *self.app.plugins.items.values()]
        body = frame_mod.frame(body, "ask", mounts, self.path or "", {"ask": self.app.store.asks_unread(ask.key_prefix())}, yours.page(self.app.store, True)["css"])
        body, csp = _with_form_js(body, nonce or secrets.token_urlsafe(16), own_script=bool(nonce))
        return self._send(status, body.encode("utf-8"), "text/html; charset=utf-8", {**PLUGIN_HEADERS, "Content-Security-Policy": csp})

    def _ask_post(self, sub, form, files):
        """Send an ask, send another message on one, move one to another product, or note that they have read the replies. Every gate of a
        plugin form has passed. A refusal shows the page again with their words still in the box."""
        s, one = self.app.store, lambda k: (form.get(k) or [""])[0]
        m = self.ASK_ROUTE.fullmatch(sub)
        ref, action = ("", "new") if sub == "/send" else ("", "defaults") if sub == "/defaults" else m.groups() if m else ("", None)
        want = {k: one(k) for k in ("who", "model", "effort")}
        go = lambda where: self._send(303, b"", "text/html; charset=utf-8", {**PLUGIN_HEADERS, "Location": where})  # noqa: E731
        nonce = secrets.token_urlsafe(16)
        try:
            if action == "defaults":
                try:
                    ask.save_defaults(s, one)
                except st.ValidationError as e:
                    return self._ask_page(400, ask.defaults_page(s, "", one, str(e)))
                return go("/x/ask/defaults?saved=1")
            if action == "new":
                t = ask.create(s, one("text"), one("line"), files or (), one("nonce"), want)
                return go(f"/x/ask/{t['id']}?sent=new")
            if action in ("send", "move", "read"):
                ask.get(s, ref)        # an ask, not any other task
                if action == "read":
                    s.mark_read(ref, actor=ACTOR, upto=int(one("upto")) if re.fullmatch(r"[0-9]{1,15}", one("upto")) else None)
                    return self._json(200, {"ok": True})
                if action == "move":
                    ask.move(s, ref, one("line"))
                    return go(f"/x/ask/{ref}")
                ask.follow_up(s, ref, one("text"), files or ())
                return go(f"/x/ask/{ref}?sent={ref}")
        except (st.NotFound, st.Ambiguous):
            return self._ask_page(404, pl.error_page("Not found", "That ask is not on the board any more."))
        except st.FtaskError as e:
            msg = str(e) + (" Add your files again before you send it." if files else "")
            token = ""
            page = (ask.home(s, token, nonce, one("text"), one("line"), msg, one("nonce"), want) if action == "new"
                    else ask.thread(s, ref, token, nonce, one("text"), msg))
            return self._ask_page(400, page, nonce)
        return self._ask_page(404, pl.error_page("Not found", "No such page on this board."))

    def _plugin_reply(self, status, body):
        """Send a plugin's answer: empty the form-token placeholder (FORM_JS sends the token from the signed-in tab), or follow a
        303 to a page of the same plugin."""
        if 300 <= status < 400:
            target = str(body)
            # a page of the same site only; it may name a place in that page (#preview), which never leaves the browser
            if not re.fullmatch(r"/x/[a-z][a-z0-9-]{0,30}(/[A-Za-z0-9/_.?=&%-]*)?(#[A-Za-z][A-Za-z0-9_-]{0,40})?", target):
                return self._send(502, pl.error_page("Plugin", "The plugin sent the browser somewhere it may not go.").encode("utf-8"),
                                  "text/html; charset=utf-8", PLUGIN_HEADERS)
            return self._send(status, b"", "text/html; charset=utf-8", {**PLUGIN_HEADERS, "Location": target})
        body = str(body).replace(pl.FORM_TOKEN_PLACEHOLDER, "")      # FORM_JS sends the token from the signed-in tab
        m = re.match(r"/x/([a-z][a-z0-9-]{0,30})", self.path or "")
        # the board's own shell around the plugin's page: same theme, same navigation
        body = frame_mod.frame(body, m.group(1) if m else "", [ask.MOUNT, *self.app.plugins.items.values()], self.path or "",
                               {"ask": self.app.store.asks_unread(ask.key_prefix())}, yours.page(self.app.store, True)["css"])
        body, csp = _with_form_js(body, secrets.token_urlsafe(16))
        return self._send(status, body.encode("utf-8"), "text/html; charset=utf-8", {**PLUGIN_HEADERS, "Content-Security-Policy": csp})

    def _plugin_file(self, status, ctype, data, name, inline=False):
        """A file from a plugin (board_file): only to the signed-in session (the read gate came first), never in streaming mode,
        nosniff and no-store. Pictures download unless shown inside one of the plugin's own pages; a built HTML page is served
        with a CSP that allows no script."""
        if status == 502 and ctype == "text/html" and not name:        # the plugin failed: a plain error page
            return self._send(status, data if isinstance(data, bytes) else str(data).encode("utf-8"), "text/html; charset=utf-8", PLUGIN_HEADERS)
        safe = re.sub(r"[^A-Za-z0-9._-]", "_", name)[:80] or "file"
        if ctype == "text/html":
            return self._send(status, data, "text/html; charset=utf-8", {"Content-Security-Policy": pl.FILE_HTML_CSP, "Referrer-Policy": "same-origin",
                                                                          "X-Robots-Tag": "noindex, nofollow"})
        inline = inline or ctype in ("text/css", "font/woff2")
        disp = ("inline" if inline else "attachment") + '; filename="%s"' % safe
        return self._send(status, data, ctype, {"Content-Disposition": disp, "Content-Security-Policy": "default-src 'none'; sandbox",
                                                "X-Robots-Tag": "noindex, nofollow"})

    def _plugin_post(self, mount, sub):
        """A plugin form POST. Same Host and Origin gates as every POST, but the browser form cannot carry the board's
        JSON headers, so the gates here are: a same-origin Origin or Referer that is positively present, and a per-session
        token in the form, which says who is signed in (_form_owner). Body is size-limited and parsed by us."""
        def refuse(status, msg):
            self._drain()
            self.close_connection = True
            return self._send(status, pl.error_page("Not done", msg).encode("utf-8"), "text/html; charset=utf-8", PLUGIN_HEADERS)

        if self.stream:
            return refuse(403, "This page is hidden while streaming mode is on.")
        if not self._origin_strict():
            return refuse(403, "This request did not come from a page of this board, so it was refused.")
        ctype_full = self.headers.get("Content-Type") or ""
        ctype = ctype_full.split(";")[0].strip().lower()
        files = refused = None
        is_ask = mount == ask.MOUNT["mount"]
        lim = mp.Limits(ask.MAX_FILES, ask.MAX_FILE_BYTES, ask.MAX_TOTAL_BYTES, pictures_only=False, keep_name=True) if is_ask else mp.Limits()
        if not is_ask:
            lim.file_bytes, lim.total_bytes = self.app.plugins.file_limits(mount)
        if ctype == "multipart/form-data" and (sub.endswith("/send") if is_ask else self.app.plugins.takes_files(mount, sub)):
            boundary = mp.boundary_of(ctype_full)
            if not boundary:
                return refuse(400, "The form could not be read.")
            try:
                n = int(self.headers.get("Content-Length", ""))
            except ValueError:
                return refuse(411, "Content-Length is required.")
            if "chunked" in (self.headers.get("Transfer-Encoding") or "").lower():
                return refuse(411, "Content-Length is required.")
            # a plugin that asks for it (FILE_REFUSALS) is told about a refused picture and still gets the text they typed
            refused = [] if not is_ask and self.app.plugins.wants_refusals(mount) else None
            if n < 0:
                return refuse(400, "The form could not be read.")
            too_big = n > (mp.lenient_body(lim) if refused is not None else lim.body)

            def check(value):       # the first field: who is asking comes before anything else about the form, its size included
                if not self._form_owner(value):
                    return False
                if too_big:
                    raise mp.UploadRefused(413, "That is too large for one form (at most %d %ss, %d MB in all)." % (lim.files, lim.noun, lim.total_bytes // (1024 * 1024)))
                return True
            reader = _CountedReader(self)
            try:
                form, files, left = mp.parse(reader.read, n, boundary, check, lim, refused, sized=True)
            except mp.UploadRefused as e:
                return refuse(e.status, e.message)
            self._unread = left
            self._drain()
        else:
            if ctype != "application/x-www-form-urlencoded":
                return refuse(415, "Content-Type must be application/x-www-form-urlencoded.")
            try:
                n = int(self.headers.get("Content-Length", ""))
            except ValueError:
                return refuse(411, "Content-Length is required.")
            if n < 0 or n > pl.MAX_FORM_BYTES:
                return refuse(413, "That is too large for one form (the limit is %d KB)." % (pl.MAX_FORM_BYTES // 1024))
            self._track(until=time.monotonic() + FORM_WAIT)      # still a stranger: gives way when the board is full
            raw = self.rfile.read(n)
            self._unread = 0
            if len(raw) != n:                   # the line dropped: half of what they wrote is not what they sent
                return refuse(400, "The form did not arrive whole, so nothing was done.")
            try:
                form = parse_qs(raw.decode("utf-8"), keep_blank_values=True, max_num_fields=200)
            except (ValueError, UnicodeDecodeError):
                return refuse(400, "The form could not be read.")
            if not self._form_owner(form.pop("_ftoken", [""])[0] or ""):
                return refuse(403, FORM_REFUSED)
        if not self.app.sessions.known("", key=self._form_key):      # it ended while the form was on its way
            return refuse(401, "Sign in on the board first, then try again.")
        reset = st.VIA.set("ui-session")
        try:
            if is_ask:
                return self._ask_post(sub, form, files)
            status, body = self.app.plugins.post(mount, sub, form, files, refused)
        finally:
            st.VIA.reset(reset)
        return self._plugin_reply(status, body)

    def _session_token(self) -> str:
        return (self.headers.get(SESSION_HEADER) or "").strip()

    def _link_token(self) -> str:
        return (self.headers.get(LINK_HEADER) or "").strip()

    def _read_ok(self) -> bool:
        """May this request read the board? A valid session in the header (the page) or its read-only token (the link worker)."""
        head = self._session_token()
        return bool(head) and self.app.sessions.valid(head) or self.app.sessions.valid_link(self._link_token())

    def _login(self):
        data = self._body()
        passphrase = data.get("passphrase")
        if not isinstance(passphrase, str) or not passphrase:
            raise st.ValidationError("passphrase is required")
        if not auth.configured():
            return self._error(503, "no human passphrase is set: run `ftask passphrase` in your own terminal", "no-passphrase")
        addr = str(self.client_address[0]) if self.client_address else ""
        addr = "127.0.0.1" if addr == "::1" else addr      # both are this computer: one count of wrong tries
        if not self.app.sessions.begin_attempt(addr):
            return self._error(429, "too many passphrase attempts from here; try again later (each lock is longer, up to an hour)", "locked")
        under = auth.generation()               # before the check: a passphrase changed meanwhile ends this session at once
        if not auth.verify(passphrase):
            return self._error(401, "Wrong passphrase. Try again, or set a new one in your own terminal: ftask passphrase", "login")
        token = self.app.sessions.create(addr, under)
        self._json(200, {"signed_in": True, "session": token}, mask=False)

    def _logout(self):
        self._body()
        self.app.sessions.revoke(self._session_token())   # ends its link token too; the link token alone signs nobody out
        self._json(200, {"signed_in": False}, mask=False)

    def _body(self, limit=MAX_BODY) -> dict:
        try:
            n = int(self.headers.get("Content-Length", ""))
        except ValueError:
            raise st.ValidationError("Content-Length required") from None
        if n < 0 or n > limit:
            raise st.ValidationError("request body too large")
        raw = self.rfile.read(n)
        self._unread = 0
        if self._signed and not self.app.sessions.known(self._session_token()):
            raise _SessionEnded()               # it ended while the body was on its way (a new passphrase, a sign-out)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise st.ValidationError("body is not valid JSON")
        if not isinstance(data, dict):
            raise st.ValidationError("body must be a JSON object")
        return data

    def _post(self, path):
        m = re.fullmatch(r"/api/files/(\d+)/remove", path)
        if m:
            self._body()
            f = self.app.store.remove_file(int(m.group(1)), actor=ACTOR, only_direction="founder")
            return self._json(200, {"removed": f, "version": self.app.store.version()})
        if path == "/api/yours":
            data = self._body()
            if self.stream:
                return self._error(403, "hidden on stream: switch streaming mode off to change your board", "streaming")
            return self._json(200, yours.act(self.app.store, data.get("do"), data.get("id"), data.get("set"), actor=ACTOR), mask=False)
        if path == "/api/phone":
            data = self._body()
            if self.stream:
                return self._error(403, "hidden on stream: switch streaming mode off to change your alerts", "streaming")
            return self._json(200, self.app.phone.act(data.get("do"), data), mask=False)
        m = re.fullmatch(r"/api/tasks/([^/]+)/(step|answer|approve|note|status|copy|message|read|to-ask|was-sent)", path)
        if not m:
            self._body()  # drain
            return self._error(404, "not found", "NotFound")
        ref, action = m.groups()
        data = self._body(MAX_DECISION_BODY if action in ("answer", "approve", "was-sent") else MAX_BODY)
        s = self.app.store
        if action == "copy":
            return self._copy(ref, data)
        if (action in ("step", "answer") or (action == "status" and data.get("status") != "cancelled")) and (s.get(ref)["key"] or "").startswith(yours.KEY):
            # a change to the board is decided where it is shown (/api/yours): an answer here would change nothing and tell the agent it did
            raise st.ValidationError("use the buttons on the change itself" + (": switch streaming mode off first" if self.stream else ". Reload the board if you do not see them"))
        if action == "step":
            if data.get("seen") is None:        # the step as the page showed it: without it a tick could land on another one
                raise st.ValidationError("this page is from before an update: reload the board, read the step again, then tick it")
            r = s.set_step(ref, data.get("index"), data.get("done"), actor=ACTOR, seen=data.get("seen"))
        elif action == "answer":
            if data.get("seen") is None:        # the question as the page showed it (on air: its rev)
                raise st.ValidationError("this page is from before an update: reload the board, read the question again, then answer")
            other = data.get("other") or ""
            if not isinstance(other, str):
                raise st.ValidationError("other must be a string")
            chosen = data.get("chosen")
            idx = data.get("index")
            if "chosen_idx" in data or data.get("keep_other"):
                # streaming mode: the page only ever sees masked choice text, so it answers by position and can ask
                # to keep the human's own answer exactly as stored
                t = s.get(ref)
                steps = t["steps"]
                if isinstance(idx, bool) or not isinstance(idx, int):
                    raise st.ValidationError("step index out of range")
                st.shown_step(steps, idx, data["seen"], "choices")     # before positions are read as choices of another step
                options = steps[idx].get("choices") or []
                if "chosen_idx" in data:
                    pos = data["chosen_idx"]
                    if not isinstance(pos, list) or not all(isinstance(x, int) and not isinstance(x, bool)
                                                           and 0 <= x < len(options) for x in pos):
                        raise st.ValidationError("chosen_idx must be a list of choice positions")
                    chosen = [options[x] for x in pos]
                if data.get("keep_other"):
                    other = " ".join(x for x in t["answers"].get(idx, []) if x not in options)
            r = s.set_answer(ref, idx, chosen, other, actor=ACTOR, seen=data["seen"])
        elif action == "approve":
            # the human's decision on an exact text: as_written | changed (with their text) | refused | clear (undo). Never on air:
            # the page only holds a masked copy of the text then, so they could not be seen to approve what they read.
            if self.stream:
                return self._error(403, "hidden on stream: switch streaming mode off to read and approve a text", "streaming")
            text = data.get("text")
            if text is not None and not isinstance(text, str):
                raise st.ValidationError("text must be a string")
            seen = data.get("seen")
            if seen is None and data.get("decision") != "clear":
                raise st.ValidationError("this page is from before an update: reload the board, read the text again, then decide")
            files = data.get("files")
            if files is not None and not (isinstance(files, list) and all(isinstance(x, int) for x in files)):
                raise st.ValidationError("files must be a list of file ids")
            if files is None and data.get("decision") != "clear":
                if any(f["direction"] == "agent" for f in s.get(ref)["files"]):
                    raise st.ValidationError("this page is from before an update: reload the board, look at the files again, then decide")
                files = []                                 # and one that comes in this moment is refused too
            r = s.set_approval(ref, data.get("index"), data.get("decision"), text, actor=ACTOR, seen=seen, files=files)
        elif action == "was-sent":        # were these words of theirs approved for that step and then used by an agent? Changes nothing
            if self.stream:
                return self._error(403, "hidden on stream", "streaming")
            text, seen, since = data.get("text"), data.get("seen"), data.get("since")
            if not isinstance(text, str) or not isinstance(seen, dict) or not isinstance(since, dict):
                raise st.ValidationError("text must be a string, seen and since must be objects")
            return self._json(200, {"sent": s.was_sent(ref, text, seen, seq=since.get("seq"), after=since.get("after"))})
        elif action == "message":
            text = data.get("text")
            if not isinstance(text, str):
                raise st.ValidationError("text must be a string")
            r = s.add_message(ref, text, actor=ACTOR, once=_once(data))
            heard = s.listeners(ref, "message")  # a message is always pushed, whatever notify-on says
            r["notified"] = heard["any"]
            r["listeners"] = heard
        elif action == "to-ask":          # the chat has outgrown its task: it carries on in an ask, and the task is done
            text = data.get("text") or ""
            if not isinstance(text, str):
                raise st.ValidationError("text must be a string")
            upto = data.get("upto")
            if upto is not None and (isinstance(upto, bool) or not isinstance(upto, int)):
                raise st.ValidationError("upto must be an event number")
            r = ask.from_task(s, ref, data.get("nonce"), text, upto, _once(data))
        elif action == "read":
            # {"opened": true}: they opened the task's page (one event per task per minute, for the time measure);
            # otherwise: they have seen the agent's replies
            upto = data.get("upto")   # the newest reply their page showed (a number from our own list; anything else is ignored)
            upto = upto if type(upto) is int and 0 < upto < 2 ** 53 else None
            r = s.record_open(ref, actor=ACTOR) if data.get("opened") is True else s.mark_read(ref, actor=ACTOR, upto=upto)
        elif action == "note":
            note = data.get("note")
            if not isinstance(note, str):
                raise st.ValidationError("note must be a string")
            once, over = _once(data), data.get("over") or []
            if not (isinstance(over, list) and len(over) <= 50):
                raise st.ValidationError("over must be a list of marks")
            over = [_once({"once": x}) for x in over]
            if data.get("append"):
                # streaming mode: the page never gets the saved note, so new text is added to it, never replaces it
                instead = data.get("instead")
                if instead is not None and not isinstance(instead, str):
                    raise st.ValidationError("instead must be a string")
                r = s.set_note(ref, note, actor=ACTOR, append=True, once=once, instead=instead, over=over)
            else:
                base = data.get("base")
                if base is not None and not isinstance(base, str):
                    raise st.ValidationError("base must be a string")
                sent = data.get("sent") or []
                if not (isinstance(sent, list) and all(isinstance(x, str) for x in sent)):
                    raise st.ValidationError("sent must be a list of strings")
                r = s.set_note(ref, note, actor=ACTOR, base=base, sent=sent, once=once, over=over)
        else:
            status = data.get("status")
            heard = s.listeners(ref, "done" if status == "done" else status) if status in ("done", "cancelled") else None
            r = s.set_status(ref, status, actor=ACTOR, waiting_on=data.get("waiting_on"))
            if heard is not None:
                # only claim the agent was told when something is actually listening for this event
                r["notified"] = bool(r["changed"] and heard["any"])
                r["listeners"] = heard
        r["version"] = s.version()
        self._json(200, r)

    def _copy(self, ref, data):
        """The Copy buttons in streaming mode: returns the real text so the page can put it on the clipboard
        without ever displaying it. Not masked on purpose; same CSRF / Origin / Host checks as every POST."""
        s = self.app.store
        what = data.get("what")
        t = s.get(ref)
        if what in ("value", "link"):
            i = data.get("index")
            if isinstance(i, bool) or not isinstance(i, int) or not 0 <= i < len(t["steps"]):
                raise st.ValidationError("step index out of range")
            text = t["steps"][i].get(what)
            if not text:
                raise st.NotFound(f"step {i + 1} has no {what}")
            return self._json(200, {"text": text}, mask=False)
        if what == "path":
            fid = data.get("file")
            f = next((f for f in t["files"] if f["id"] == fid), None)
            if f is None:
                raise st.NotFound("no such file on this task")
            return self._json(200, {"text": f["path"]}, mask=False)
        raise st.ValidationError("what must be value, link or path")

    def _upload(self, ref, query):
        s = self.app.store
        raw_len = self.headers.get("Content-Length")
        if raw_len is None or not raw_len.isdigit():
            raise st.ValidationError("Content-Length required (chunked uploads are not supported)")
        n = int(raw_len)
        if "chunked" in (self.headers.get("Transfer-Encoding") or "").lower():
            raise st.ValidationError("chunked uploads are not supported")
        name = (query.get("name", [""])[0] or "").strip()
        if not name:
            raise st.ValidationError("name is required")
        step = query.get("step", [None])[0]
        if step not in (None, ""):
            if not step.lstrip("-").isdigit():
                raise st.ValidationError("step must be a number")
            step = int(step)
        else:
            step = None
        label = query.get("label", [""])[0]
        mark = query.get("mark", [""])[0]
        if mark and (step is None or not re.fullmatch(r"[0-9a-f]{16}(?:[0-9a-f]{16})?\.[0-9]{1,3}\.[0-9]{1,3}(?:\.[0-9a-f]{16})?", mark)):
            raise st.ValidationError("mark must be the mark of the step, as the page got it")
        if not mark and step is not None and step in st.twins(s.get(ref)["steps"]):      # a page from before the marks: its number can be another's by now
            raise st.StepChanged(st.STEP_GONE + st.RELOAD)
        r = s.ingest(ref, _CountedReader(self), name=name, size=n, step_index=step, step_mark=mark, label=label,
                     client_mime=query.get("type", [None])[0], by=ACTOR, direction="founder",
                     max_size=self.app.max_upload)
        self._unread = 0
        self._json(200, {"file": r["file"], "version": s.version()})

    def _download(self, fid, inline=False):
        d, f, size = self.app.store.open_file(fid)
        with f:
            # inline playback/preview only for media types that cannot run script (no SVG, no HTML)
            inline = inline and fs.inline_ok(d["mime"])
            start, end = 0, size - 1
            rng = self.headers.get("Range") if inline else None
            m = re.fullmatch(r"bytes=(\d*)-(\d*)", (rng or "").strip())
            if m and size and (m.group(1) or m.group(2)):
                if m.group(1):
                    start = int(m.group(1)); end = min(int(m.group(2)), size - 1) if m.group(2) else size - 1
                else:
                    start = max(0, size - int(m.group(2)))
                if start > end or start >= size:
                    self.send_response(416)
                    self.send_header("Content-Range", "bytes */%d" % size)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self.send_response(206)
                self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
                f.seek(start)
            else:
                self.send_response(200)
            size = end - start + 1
            self.send_header("Content-Type", d["mime"])
            self.send_header("Content-Length", str(size))
            self.send_header("Content-Disposition", fs.content_disposition(d["name"], inline=inline))
            if inline:
                self.send_header("Accept-Ranges", "bytes")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Cross-Origin-Resource-Policy", "same-origin")
            self.send_header("Content-Security-Policy", "sandbox; default-src 'none'")
            self.end_headers()
            if self.command == "HEAD":
                return
            left = size
            while left > 0:
                chunk = f.read(min(fs.CHUNK, left))
                if not chunk:
                    self.close_connection = True  # file shrank under us: cut the connection, do not pad
                    break
                self.wfile.write(chunk)
                left -= len(chunk)


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = not osdep.WINDOWS      # there it would let two boards share one port
    request_queue_size = 64

    def __init__(self, *args, **kw):
        self.live = {}                          # open connection -> {"since", "until": deadline or None, "waiting": between requests, "known": signed in}
        self._live_lock = threading.Lock()
        self._closing = threading.Event()
        self._reaper = None
        super().__init__(*args, **kw)

    def server_bind(self):
        if osdep.WINDOWS:       # and without this another program could take the port over, passphrase and all
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        socketserver.TCPServer.server_bind(self)        # not http.server's, which asks the network for the name of the address and can be made to wait
        self.server_name, self.server_port = self.server_address[:2]

    def process_request(self, request, client_address):
        """At most MAX_CONNECTIONS threads. When full, one gives way to the new one: strangers before signed-in browsers, idle before
        busy, oldest first. A signed-in browser in the middle of something never does; with nothing else, the new one is refused."""
        with self._live_lock:
            full = len(self.live) >= MAX_CONNECTIONS
            if full:
                can_go = [(c["known"], not c["waiting"], c["since"], r) for r, c in self.live.items() if c["waiting"] or not c["known"]]
                if can_go:
                    self._cut(min(can_go, key=lambda x: x[:3])[3])
                    full = False
            if not full:
                now = time.monotonic()
                self.live[request] = {"since": now, "until": now + REQUEST_WAIT, "waiting": False, "known": False}
            if self._reaper is None:
                self._reaper = threading.Thread(target=self._reap, daemon=True)
                self._reaper.start()
        if full:
            try:
                request.settimeout(1)
                request.sendall(b"HTTP/1.1 503 Service Unavailable\r\nRetry-After: 5\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            except OSError:
                pass
            return self.shutdown_request(request)
        super().process_request(request, client_address)

    def _cut(self, request):
        """End a connection from outside its thread (call with _live_lock held): the thread's read returns and it cleans up."""
        self.live.pop(request, None)
        try:
            request.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def _reap(self):
        while not self._closing.wait(min(5.0, REQUEST_WAIT / 4)):
            now = time.monotonic()
            with self._live_lock:
                for r in [r for r, c in self.live.items() if c["until"] is not None and c["until"] < now]:
                    self._cut(r)

    def shutdown_request(self, request):
        with self._live_lock:
            self.live.pop(request, None)
        super().shutdown_request(request)

    def handle_error(self, request, client_address):
        if not isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError)):       # a browser that went away is no fault
            super().handle_error(request, client_address)

    def server_close(self):
        self._closing.set()
        super().server_close()


class Server6(Server):
    address_family = socket.AF_INET6

    def server_bind(self):
        if self.server_address[0] == "::":          # every address, IPv4 too, also where that is not the default (Windows)
            self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        super().server_bind()


def make_server(db_path, host="127.0.0.1", port=4747, allow_hosts=(), max_upload=None, sessions_file=None) -> Server:
    srv = (Server6 if ":" in host else Server)((host, port), Handler)
    srv.app = App(db_path, host, allow_hosts, max_upload, sessions_file)  # type: ignore[attr-defined]
    return srv


OTHER_LOCALHOST = {"127.0.0.1": "::1", "localhost": "::1", "0.0.0.0": "::1", "": "::1", "::1": "127.0.0.1"}


def other_side(srv: Server, host: str) -> Server | None:
    """The same board on the other address of `localhost`. A browser that opens http://localhost:PORT may use 127.0.0.1 or ::1, so a
    port left free on one of them is an open door: any other user of the computer could listen there, and an open page would send that
    program its sign-in while the board runs. Raises OSError when somebody has it already; None when this computer has no such address
    (then nobody can listen on it) or when the board is not on localhost."""
    other = OTHER_LOCALHOST.get(host)
    if other is None:
        return None
    try:
        twin = (Server6 if ":" in other else Server)((other, srv.server_address[1]), Handler)
    except OSError as e:
        if e.errno in (errno.EADDRNOTAVAIL, errno.EAFNOSUPPORT, errno.EPROTONOSUPPORT):
            return None
        raise
    twin.app = srv.app  # type: ignore[attr-defined]
    twin.quiet = getattr(srv, "quiet", False)  # type: ignore[attr-defined]
    return twin


def serve(db_path, host="127.0.0.1", port=4747, allow_hosts=(), max_upload=None) -> int:
    if auth.no_scrypt():                # nobody could sign in
        print(f"ftask: {auth.no_scrypt()}", file=sys.stderr)
        return 1
    srv = None
    try:
        srv = make_server(db_path, host, port, allow_hosts, max_upload, auth.sessions_path(db_path, port, host))
        twin = other_side(srv, host)
    except OSError as e:
        if srv is not None:
            srv.server_close()
            print(f"ftask: another program listens on port {srv.server_address[1]} of this computer's other localhost address, so your browser "
                  f"could reach it in place of the board, with your sign-in: {e}\n"
                  f"ftask: stop that program, or choose another port with --port; do not open http://localhost:{srv.server_address[1]} meanwhile", file=sys.stderr)
            return 1
        print(f"ftask: cannot listen on {host}:{port}: {e}", file=sys.stderr)
        if e.errno == errno.EADDRINUSE or (osdep.WINDOWS and e.errno == errno.EACCES):
            print(f"ftask: is your own board already running there? If you are not sure, do not open http://localhost:{port}: choose another port: ftask serve --port {port + 1 if port < 65535 else port - 1}", file=sys.stderr)
        return 1
    if host not in ("127.0.0.1", "localhost", "::1"):
        print(f"ftask: WARNING listening on {host}; anyone who can reach it can read and (with the passphrase) edit tasks",
              file=sys.stderr)
    if not auth.configured():
        print("ftask: no human passphrase is set, so the board cannot record your answers yet: run `ftask passphrase` "
              "in your own terminal", file=sys.stderr)
    print(f"ftask listening on http://{host}:{srv.server_address[1]}  db={db_path}", flush=True)
    if twin is not None:
        threading.Thread(target=twin.serve_forever, daemon=True).start()
    srv.app.phone.start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.app.phone.stop()
        srv.server_close()
        if twin is not None:
            twin.shutdown()
            twin.server_close()
    return 0
