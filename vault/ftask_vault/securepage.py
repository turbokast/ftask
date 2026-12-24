"""The human's secure page, served by the broker's own account on 127.0.0.1 (default port 747).

Why it is not part of the board: the board runs as the human's user, so anything running as that user can replace or
patch it and then read what the human types into it. This page is served by code and from an account the human's user
cannot write to, and it asks for the human's own passphrase (which only the broker can check) with every change. Agents can
fetch the page and read the list; they cannot save, replace, delete, undo or unlock anything.

Plain HTML forms, no script. Nothing here shows a value, and the passphrase and the value are never logged or echoed.
"""
from __future__ import annotations

import html
import os
import secrets
import socket
import struct
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import logins as lg
from . import vault
from .broker import Broker, BrokerError

MAX_BODY = 64 * 1024
REQUEST_DEADLINE = 15.0  # seconds for a whole request to arrive
CSS = """
body{font:16px/1.5 system-ui,sans-serif;max-width:46rem;margin:2rem auto;padding:0 1rem;color:#e8e8ee;background:#14141a}
h1{font-size:1.4rem} h2{font-size:1.1rem;margin-top:2rem} .box h2{margin-top:0} a{color:#8ab4ff}
.box{border:2px solid #6c8cff;border-radius:12px;padding:.8rem 1rem;margin:1rem 0}
.warn{color:#ff8a80;font-weight:600} .ok{color:#7ddc9a;font-weight:600} small,.meta{color:#a0a0b0}
label{display:block;margin:.6rem 0 .2rem;font-weight:600}
input[type=text],input[type=password]{width:100%;box-sizing:border-box;padding:.5rem;font:inherit;background:#1e1e28;color:inherit;border:1px solid #555;border-radius:8px}
.mask{-webkit-text-security:disc;text-security:disc}
.nomask{display:none;color:#ff8a80;font-weight:600}
@supports not (-webkit-text-security:disc){.nomask{display:block}}
button{font:inherit;padding:.45rem .9rem;border-radius:8px;border:1px solid #6c8cff;background:#26304f;color:inherit;cursor:pointer;margin:.4rem .4rem 0 0}
li{margin:.8rem 0;list-style:none} ul{padding:0}
"""


def esc(s) -> str:
    return html.escape(str(s), quote=True)


def _uid_from_table(client: tuple, server: tuple, table: str = "/proc/net/tcp") -> int | None:
    """The slow way: read the kernel's whole table of connections. Only an ESTABLISHED row counts: once a program closes its end, the row says uid 0."""
    def hexed(a):
        return f"{int.from_bytes(socket.inet_aton(a[0]), sys.byteorder):08X}:{a[1]:04X}"
    try:
        want = (hexed(client), hexed(server), "01")
        with open(table, encoding="ascii") as f:
            for line in f:
                w = line.split()
                if len(w) > 7 and (w[1], w[2], w[3]) == want:
                    return int(w[7])
    except (OSError, ValueError):
        pass
    return None


def _uid_from_kernel(client: tuple, server: tuple) -> int | None:
    """Ask the kernel about this one connection (sock_diag): the time does not grow with the number of connections, so another account cannot
    slow the page down by opening many. None when there is no such ESTABLISHED connection; OSError when the kernel cannot be asked."""
    ports = struct.pack("!HH", client[1], server[1])
    ident = ports + socket.inet_aton(client[0]) + bytes(12) + socket.inet_aton(server[0]) + bytes(12) + struct.pack("=I", 0) + b"\xff" * 8
    body = struct.pack("=BBBBI", socket.AF_INET, socket.IPPROTO_TCP, 0, 0, 1 << 1) + ident
    with socket.socket(socket.AF_NETLINK, socket.SOCK_RAW, 4) as s:  # NETLINK_SOCK_DIAG
        s.settimeout(2)
        s.sendto(struct.pack("=IHHII", 16 + len(body), 20, 1, 1, 0) + body, (0, 0))  # SOCK_DIAG_BY_FAMILY, NLM_F_REQUEST
        data = s.recv(8192)
    kind = struct.unpack_from("=IH", data)[1]
    if kind != 20 or len(data) < 16 + 72 or data[17] != 1 or data[20:24] != ports:  # an error answer (no such connection), or not ESTABLISHED
        return None
    return struct.unpack_from("=I", data, 16 + 64)[0]


def kernel_lookup_works() -> bool:
    """Tried once on a connection of our own: a kernel without sock_diag gives the same answer as "no such connection"."""
    try:
        with socket.create_server(("127.0.0.1", 0)) as srv, socket.create_connection(srv.getsockname(), timeout=2) as c:
            return _uid_from_kernel(c.getsockname(), c.getpeername()) == os.getuid()
    except OSError:
        return False


def client_uid(client: tuple, server: tuple, fast: bool = True) -> int | None:
    """The uid that owns the other end of a connection on this machine; None when it cannot be told."""
    if not fast:
        return _uid_from_table(client, server)
    try:
        return _uid_from_kernel(client, server)
    except OSError:
        return None


class Handler(BaseHTTPRequestHandler):
    server_version = "ftask-vault"
    sys_version = ""
    protocol_version = "HTTP/1.0"
    timeout = 10

    @property
    def broker(self) -> Broker:
        return self.server.broker  # type: ignore[attr-defined]

    def log_message(self, *a):
        pass  # no request line (which can carry a name) goes to the journal

    # ---- plumbing ---------------------------------------------------------

    def setup(self):
        super().setup()
        # `timeout` is per read; this is for the whole request, so one byte every few seconds cannot hold a slot
        self.deadline = threading.Timer(REQUEST_DEADLINE, self._too_slow)
        self.deadline.daemon = True
        self.deadline.start()

    def _too_slow(self):
        try:
            self.connection.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def finish(self):
        self.deadline.cancel()
        try:
            super().finish()
        except OSError:  # cut off by the deadline
            pass

    def _host_ok(self) -> bool:
        host = (self.headers.get("Host") or "").lower()
        port = self.server.server_address[1]
        return host in (f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}")

    def _send(self, status: int, body: str, extra: dict | None = None) -> None:
        data = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "same-origin")  # "no-referrer" makes a browser send Origin: null on this page's own form posts
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.deadline.cancel()
        if not self._host_ok():
            return self._send(400, "bad host")
        parts = urllib.parse.urlsplit(self.path)
        if parts.path != "/":
            return self._send(404, "not found")
        try:
            query = urllib.parse.parse_qs(parts.query, max_num_fields=20)
        except ValueError:
            return self._send(400, "bad query")
        self._page(query)

    def do_POST(self):
        if not self._host_ok():
            return self._send(400, "bad host")
        host = self.headers.get("Host", "").lower()
        origin = self.headers.get("Origin") or ""
        if origin != f"http://{host}" or self.headers.get("Sec-Fetch-Site") not in (None, "same-origin"):
            return self._send(403, "cross-origin or unlabelled request refused")
        if (self.headers.get("Content-Type") or "").split(";")[0].strip() != "application/x-www-form-urlencoded":
            return self._send(415, "form posts only")
        try:
            n = int(self.headers.get("Content-Length", ""))
        except ValueError:
            return self._send(411, "length required")
        if not 0 <= n <= MAX_BODY:
            return self._send(413, "too large")
        raw = self.rfile.read(n)
        self.deadline.cancel()
        if len(raw) < n:  # cut off: half a form must not count as a wrong passphrase
            return self._send(400, "unfinished request")
        raw = raw.decode("utf-8", "replace")
        try:
            form = {k: v[0] for k, v in urllib.parse.parse_qs(raw, keep_blank_values=True, max_num_fields=30).items()}
        except ValueError:
            return self._send(400, "bad form")
        raw = None
        if not secrets.compare_digest(form.get("csrf", "").encode("utf-8", "replace"), self.server.csrf.encode()):  # type: ignore[attr-defined]
            return self._send(403, "stale form: reload the page")
        action = self.path.split("?")[0]
        try:
            if action == "/save":
                return self._save(form)
            if action == "/delete":
                m = self.broker.human_delete(form.get("passphrase"), form.get("name"))
                return self._page({}, ("ok", "Deleted." if m else "Nothing to delete."))
            if action == "/restore":
                self.broker.human_restore(form.get("passphrase"), form.get("name"))
                return self._page({}, ("ok", "Restored the previous version."))
            if action == "/unlock":
                self.broker.unlock(form.get("passphrase"))
                return self._page({}, ("ok", "Unlocked. Agents can use secrets again."))
        except (BrokerError, lg.LoginError) as e:
            return self._page({k: [v] for k, v in form.items() if k in ("name", "note")}, ("warn", str(e)), 403 if isinstance(e, BrokerError) else 400)
        except Exception as e:
            sys.stderr.write(f"ftask-vault page: internal error ({type(e).__name__})\n")
            return self._page({}, ("warn", "Something went wrong; nothing was changed."), 500)
        self._send(404, "not found")

    def _save(self, form: dict) -> None:
        name = form.get("name", "")
        m = self.broker.human_save(form.get("passphrase"), name, form.get("value"), form.get("note") or None,
                                     form.get("replace") == "1", form.get("confirm"))
        self._page({}, ("ok", f"Saved {m['name']}. Agents can use it with: ftask-vault exec {m['name']} -- COMMAND (once your policy allows a command)."))

    # ---- the page ------------------------------------------------------------

    def _page(self, query: dict, flash=None, status: int = 200) -> None:
        q = lambda k: (query.get(k) or [""])[0]
        b = self.broker
        csrf = self.server.csrf  # type: ignore[attr-defined]
        hidden = f'<input type="hidden" name="csrf" value="{esc(csrf)}">'
        out = [f"<!doctype html><html lang=en><meta charset=utf-8><meta name=viewport content='width=device-width'><title>Secrets (secure page)</title><style>{CSS}</style><body>",
               "<h1>Secrets: secure page</h1>",
               "<p class=meta>Served by the secrets broker, not by the board. Only you can save, replace, delete, undo or unlock here, "
               "and each of those asks for your secrets passphrase. Never type it anywhere else. Not for anything that moves money.</p>"]
        out.append('<p class=nomask>This browser cannot hide what you type in the boxes below: do not type a passphrase or a value while anyone can see the screen.</p>')
        if flash:
            out.append(f'<p class="{flash[0]}" role=alert>{esc(flash[1])}</p>')
        wait = b.human.locked_for()
        if wait:
            out.append(f'<p class=warn role=alert>Too many wrong passphrases: nothing is checked for another {wait // 60 + 1} minute(s).</p>')
        alarms = b.recent_alarms()
        if alarms:
            out.append('<div class=box><h2>Alarms</h2><p class=meta>Raised by the broker; the board shows them as tasks too, but this list cannot be hidden from you.</p><ul>')
            for a in reversed(alarms):
                out.append(f'<li><span class=warn>{esc(a["kind"])}</span> {esc(time.strftime("%Y-%m-%d %H:%M", time.localtime(a.get("ts", 0))))} '
                           f'<small>{esc(a.get("name", ""))} {esc(a.get("count", ""))}</small></li>')
            out.append('</ul></div>')
        if not b.human.configured():
            out.append('<p class=warn>Your passphrase has not been set up: the setup script has not finished.</p></body></html>')
            return self._send(status, "".join(out))
        if not b.unlocked():
            out.append(f'<div class=box><h2>Locked</h2><p>The store is locked after a boot. Agents cannot use any secret until you unlock it.</p>'
                       f'<form method=post action=/unlock autocomplete=off>{hidden}<label for=pu>Secrets passphrase</label>'
                       f'<input id=pu class=mask type=text name=passphrase autocomplete=off data-1p-ignore data-lpignore=true autofocus>'
                       f'<button type=submit>Unlock</button></form></div>')
        name = q("name")
        stored = next((m for m in b.human_view() if m["name"] == name), None) if name else None
        out.append('<div class=box><h2>Save a secret</h2><form method=post action=/save autocomplete=off>' + hidden)
        if name:
            out.append(f'<p class=meta>The name and note below came from a link (an agent may have written them): check them. </p>')
        out.append(f'<label for=v>Value</label><input id=v class=mask type=text name=value autocomplete=off autocapitalize=off spellcheck=false data-1p-ignore data-lpignore=true data-form-type=other {"autofocus" if name else ""}>'
                   f'<label for=n>Name (lower-case words, optionally project/name)</label><input id=n type=text name=name value="{esc(name)}" autocomplete=off>'
                   f'<label for=no>Note (agents read this; say what the secret is for, never the secret)</label><input id=no type=text name=note value="{esc(q("note"))}" autocomplete=off>')
        if stored:
            who = "made by an agent" if stored.get("origin") == "generated" else "typed by you"
            out.append(f'<p class=warn>A secret called {esc(name)} is already stored ({who}, {esc(stored.get("saved", "?"))}). Saving replaces it.</p>'
                       f'<label><input type=checkbox name=replace value=1 checked> Replace it</label>'
                       f'<label for=c>To replace something you typed yourself, type its name</label><input id=c type=text name=confirm autocomplete=off>')
        else:
            out.append('<label><input type=checkbox name=replace value=1> Replace if this name is already stored</label>')
        out.append('<label for=p>Secrets passphrase</label><input id=p class=mask type=text name=passphrase autocomplete=off data-1p-ignore data-lpignore=true>'
                   '<button type=submit>Save secret</button></form></div>')
        out.append("<h2>Stored secrets</h2><ul>")
        for m in b.human_view():
            if "problem" in m:
                out.append(f'<li><b>{esc(m["name"])}</b> <span class=warn>{esc(m["problem"])}</span></li>')
                continue
            who = "generated by an agent" if m["origin"] == "generated" else "typed by you"
            out.append(f'<li><b>{esc(m["name"])}</b><br><small>{who}{"" if m.get("verified") else " (not verified: locked)"} · saved {esc(m["saved"])} · '
                       f'used {m.get("exec_count", 0)} times{" · <span class=warn>unusual use</span>" if m.get("alarm") else ""}</small>')
            if m.get("note"):
                out.append(f"<br><small>Note: {esc(m['note'])}</small>")
            out.append("<br><small>Allowed: " + (esc("; ".join(m.get("allowed") or [])) or '<span class=warn>no command is allowed yet (edit the policy)</span>') + "</small>")
            for act, label in (("delete", "Delete"),) + ((("restore", "Undo last replace"),) if m.get("prev") and not m["prev"].get("problem") else ()):
                out.append(f'<form method=post action=/{act} autocomplete=off>{hidden}<input type=hidden name=name value="{esc(m["name"])}">'
                           f'<input class=mask type=text name=passphrase autocomplete=off data-1p-ignore data-lpignore=true placeholder="passphrase" aria-label="Secrets passphrase for {act} {esc(m["name"])}">'
                           f'<button type=submit>{label}</button></form>')
            out.append("</li>")
        out.append("</ul></body></html>")
        self._send(status, "".join(out))


class PageServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def verify_request(self, request, client_address):
        """Only the users the broker serves may open the page, and the kernel says whose connection it is. Checked before the request is read or
        takes a slot: another account on this machine sees no names, cannot use up the passphrase tries and cannot keep the owner out."""
        try:
            if client_uid(client_address, request.getsockname(), self.fast_lookup) in self.broker.cfg.allowed_uids:
                return True
            request.settimeout(1)
            request.sendall(b"HTTP/1.0 403 Forbidden\r\nContent-Type: text/plain\r\nConnection: close\r\n\r\nthis user may not use the secrets broker\n")
        except OSError:
            pass
        return False

    def handle_error(self, request, client_address):
        pass  # no traceback in the journal: a dropped connection is not news

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            return self.shutdown_request(request)
        super().process_request(request, client_address)

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    def __init__(self, broker: Broker, sock: socket.socket | None = None):
        self.broker = broker
        self.slots = threading.BoundedSemaphore(32)
        self.fast_lookup = kernel_lookup_works()
        self.csrf = secrets.token_urlsafe(32)
        if sock is not None:
            super().__init__(sock.getsockname(), Handler, bind_and_activate=False)
            self.socket.close()
            self.socket = sock
            self.server_address = sock.getsockname()
        else:
            super().__init__((broker.cfg.page_host, broker.cfg.page_port), Handler)


def make_server(broker: Broker, sock: socket.socket | None = None) -> PageServer:
    return PageServer(broker, sock)
