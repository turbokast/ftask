"""Reading the board needs the human's sign-in. Before this, every read route answered
anyone who could reach the server (the whole tailnet): the task list, the event log, files. Changes already needed it."""
import http.client
import json
import threading

from helpers import TempDbCase
from ftask import auth, server


class ReadGateTests(TempDbCase):
    def setUp(self):
        super().setUp()
        self.srv = server.make_server(self.db, "127.0.0.1", 0)
        self.srv.quiet = True
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (self.srv.shutdown(), self.srv.server_close()))
        self.store = self.srv.app.store
        self.t = self.store.upsert({"project": "Shop", "title": "Secret client plan", "key": "k",
                                    "steps": [{"text": "a", "link": "https://example.com/x"}]}, actor="agent")["task"]

    def req(self, method, path, headers=None, host=None, body=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        h = {"Host": host or f"localhost:{self.port}"}
        h.update(headers or {})
        c.request(method, path, body=body, headers=h)
        r = c.getresponse()
        raw = r.read()
        c.close()
        return r.status, r, raw

    GATED = ["/api/config", "/api/tasks", "/api/tasks?since=0", "/api/events", "/api/budget", "/api/tasks/{id}", "/api/tasks/{id}/go/0"]

    def test_reads_without_a_session_are_refused(self):
        for p in self.GATED:
            with self.subTest(path=p):
                s, _, raw = self.req("GET", p.format(id=self.t["id"]))
                self.assertEqual(s, 401)
                self.assertNotIn(b"Secret client plan", raw)
        s, r, raw = self.req("GET", "/x/calls")
        self.assertEqual(s, 401)
        self.assertIn(b"Sign in", raw)
        self.assertTrue(r.getheader("Content-Type").startswith("text/html"))

    def test_a_bad_cursor_is_a_plain_error(self):
        tok = self.srv.app.sessions.create()
        for bad in ("abc", "1x", "-1", "9" * 30):
            self.assertEqual(self.req("GET", f"/api/events?after={bad}", {"X-Ftask-Session": tok})[0], 400, bad)

    def test_open_reads_still_answer(self):
        for p in ("/", "/api/version", "/api/session", "/api/csrf"):
            with self.subTest(path=p):
                s, _, raw = self.req("GET", p)
                self.assertEqual(s, 200)
                self.assertNotIn(b"Secret client plan", raw)

    def test_header_session_reads_and_gets_the_cookie(self):
        tok = self.srv.app.sessions.create()
        s, r, raw = self.req("GET", "/api/tasks", {"X-Ftask-Session": tok})
        self.assertEqual(s, 200)
        self.assertIn("Secret client plan", raw.decode())
        cookie = r.getheader("Set-Cookie")
        ck = self.srv.app.sessions.cookie_for(tok)
        self.assertIn(f"ftask_session={ck}", cookie)
        self.assertNotIn(tok, cookie)          # the cookie carries its own read-only token, never the session token
        for attr in ("HttpOnly", "SameSite=Strict", "Path=/"):
            self.assertIn(attr, cookie)
        self.assertNotIn("Secure", cookie)   # plain http on localhost
        # the cookie alone opens links (a /x/ page, a download) and is not re-sent ...
        s, r, _ = self.req("GET", "/x/ask", {"Cookie": f"ftask_session={ck}"})
        self.assertEqual(s, 200)
        self.assertIsNone(r.getheader("Set-Cookie"))
        self.assertEqual(self.req("GET", "/api/files/999/download", {"Cookie": f"ftask_session={ck}"})[0], 404)
        # ... but never the lists and tasks: another local server receives this cookie (browsers send it to every port)
        for p in ("/api/tasks", f"/api/tasks/{self.t['id']}", "/api/events", "/api/budget", "/api/config"):
            s, _, raw = self.req("GET", p, {"Cookie": f"ftask_session={ck}"})
            self.assertEqual(s, 401, p)
            self.assertNotIn(b"Secret client plan", raw)
        # the session token as a cookie is not a cookie token
        self.assertEqual(self.req("GET", "/api/tasks", {"Cookie": f"ftask_session={tok}"})[0], 401)

    def test_cookie_is_secure_when_reached_by_name(self):
        srv2 = server.make_server(self.db, "127.0.0.1", 0, allow_hosts=["board-host.example.ts.net"])
        srv2.quiet = True
        threading.Thread(target=srv2.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (srv2.shutdown(), srv2.server_close()))
        tok = srv2.app.sessions.create()
        c = http.client.HTTPConnection("127.0.0.1", srv2.server_address[1], timeout=10)
        c.request("GET", "/api/tasks", headers={"Host": "board-host.example.ts.net", "X-Ftask-Session": tok})
        r = c.getresponse()
        r.read()
        c.close()
        self.assertEqual(r.status, 200)
        self.assertIn("; Secure", r.getheader("Set-Cookie"))

    def test_files_need_the_session(self):
        self.assertEqual(self.req("GET", "/api/files/1/download")[0], 401)
        self.assertEqual(self.req("GET", "/api/files/1/view")[0], 401)

    def test_a_wrong_or_expired_session_is_refused(self):
        for h in ({"X-Ftask-Session": "nope"}, {"Cookie": "ftask_session=nope"}, {"Cookie": "other=1"}):
            with self.subTest(h=h):
                self.assertEqual(self.req("GET", "/api/tasks", h)[0], 401)

    def test_logout_ends_the_cookie_too(self):
        tok = self.srv.app.sessions.create()
        ck = self.srv.app.sessions.cookie_for(tok)
        s, r, _ = self.req("POST", "/api/logout", {"X-Ftask-Session": tok, "Cookie": f"ftask_session={ck}",
                                                   "Content-Type": "application/json", "X-CSRF-Token": self.srv.app.token,
                                                   "Origin": f"http://localhost:{self.port}"}, body="{}")
        self.assertEqual(s, 200)
        self.assertIn("Max-Age=0", r.getheader("Set-Cookie"))
        self.assertEqual(self.req("GET", "/api/tasks", {"Cookie": f"ftask_session={ck}"})[0], 401)

    def test_the_cookie_alone_neither_signs_out_nor_keeps_the_session_alive(self):
        tok = self.srv.app.sessions.create()
        ck = self.srv.app.sessions.cookie_for(tok)
        s, r, _ = self.req("POST", "/api/logout", {"Cookie": f"ftask_session={ck}", "Content-Type": "application/json",
                                                   "X-CSRF-Token": self.srv.app.token, "Origin": f"http://localhost:{self.port}"}, body="{}")
        self.assertEqual(s, 200)
        self.assertIn("Max-Age=0", r.getheader("Set-Cookie"))     # that browser's cookie is cleared ...
        self.assertTrue(self.srv.app.sessions.valid(tok))          # ... but the human's session goes on
        now = [0.0]
        sess = auth.Sessions(ttl=10, clock=lambda: now[0])
        t2 = sess.create()
        c2 = sess.cookie_for(t2)
        for at in (6, 12):
            now[0] = at
            sess.valid_cookie(c2)
        self.assertFalse(sess.valid_cookie(c2))                    # cookie reads did not extend it past 10 s

    def test_the_page_itself_never_holds_the_list(self):
        tok = self.srv.app.sessions.create()
        ck = self.srv.app.sessions.cookie_for(tok)
        for path, h in (("/?stream=1", {}), ("/?stream=1", {"Cookie": f"ftask_session={ck}"}), ("/", {"Cookie": f"ftask_session={ck}; ftask_stream=1"}),
                        ("/", {"Cookie": f"ftask_session={ck}"})):
            s, _, raw = self.req("GET", path, h)
            self.assertEqual(s, 200)
            for text in (self.t["id"], self.t["title"]):
                self.assertNotIn(text, raw.decode(), (path, h))
