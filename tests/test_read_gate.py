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

    def test_only_the_whole_id_opens_a_link(self):
        """The link cookie alone cannot find tasks by trying letters; the command line keeps its short ids."""
        tid = self.t["id"]
        for n in range(40):
            self.store.upsert({"project": "P", "title": "t", "key": f"n/{n}"}, actor="agent")
        h = {"X-Ftask-Session": self.srv.app.sessions.create()}
        s, r, _ = self.req("GET", f"/api/tasks/{tid}/go/0", h)
        self.assertEqual((s, r.getheader("Location")), (302, "https://example.com/x"))
        for ref in [tid[:n] for n in range(1, 6)] + ["k", "%25", "_", tid + "x"]:
            with self.subTest(ref=ref):
                s, r, raw = self.req("GET", f"/api/tasks/{ref}/go/0", h)
                self.assertEqual((s, r.getheader("Location")), (404, None))
                self.assertNotIn(tid.encode(), raw)
        self.assertEqual(self.store.get(tid[:5])["id"], tid)

    def test_open_reads_still_answer(self):
        for p in ("/", "/api/version", "/api/session", "/api/csrf"):
            with self.subTest(path=p):
                s, _, raw = self.req("GET", p)
                self.assertEqual(s, 200)
                self.assertNotIn(b"Secret client plan", raw)

    def test_header_session_reads_and_its_link_token_opens_links_only(self):
        tok = self.srv.app.sessions.create()
        s, r, raw = self.req("GET", "/api/tasks", {"X-Ftask-Session": tok})
        self.assertEqual(s, 200)
        self.assertIn("Secret client plan", raw.decode())
        self.assertIsNone(r.getheader("Set-Cookie"))        # browsers send a localhost cookie to every port: there is none
        s, r, raw = self.req("GET", "/api/session", {"X-Ftask-Session": tok})
        link = json.loads(raw)["link"]
        self.assertEqual(link, self.srv.app.sessions.link_for(tok))
        self.assertNotEqual(link, tok)
        self.assertNotIn("link", json.loads(self.req("GET", "/api/session", {"X-Ftask-Link": link})[2]))      # only for the session itself
        h = {"X-Ftask-Link": link}
        self.assertEqual(self.req("GET", "/x/ask", h)[0], 200)
        self.assertEqual(self.req("GET", "/api/files/999/download", h)[0], 404)
        self.assertEqual(self.req("GET", f"/api/tasks/{self.t['id']}/go/0", h)[0], 302)
        for p in ("/api/tasks", f"/api/tasks/{self.t['id']}", "/api/events", "/api/budget", "/api/config", "/api/form-token"):
            s, _, raw = self.req("GET", p, h)
            self.assertEqual(s, 401, p)
            self.assertNotIn(b"Secret client plan", raw)
        for wrong in ({"X-Ftask-Link": tok}, {"Cookie": f"ftask_session={link}"}, {"Cookie": f"ftask_session={tok}"}):
            self.assertEqual(self.req("GET", "/x/ask", wrong)[0], 401)

    def test_a_link_without_a_sign_in_gets_the_gate_and_nothing_of_the_board(self):
        for p in ("/x/ask", "/api/files/1/view", f"/api/tasks/{self.t['id']}/go/0", '/x/shop/list?a=1&b="><script>x</script>'.replace(" ", "")):
            with self.subTest(p):
                s, r, raw = self.req("GET", p)
                self.assertEqual(s, 401)
                self.assertIn(b"Sign in first", raw)
                self.assertNotIn(b"example.com", raw)
                self.assertNotIn(b"<script>x", raw)
                nonce = r.getheader("Content-Security-Policy").split("'nonce-")[1].split("'")[0]
                self.assertEqual(raw.count(b"<script"), 1)
                self.assertIn(f'<script nonce="{nonce}">'.encode(), raw)

    def test_the_worker_is_served_to_anybody_and_carries_nothing(self):
        tok = self.srv.app.sessions.create()
        a, b = self.req("GET", "/sw.js"), self.req("GET", "/sw.js", {"X-Ftask-Session": tok})
        self.assertEqual((a[0], a[2]), (200, b[2]))
        self.assertTrue(a[1].getheader("Content-Type").startswith("text/javascript"))
        self.assertEqual(a[1].getheader("Cache-Control"), "no-store")

    def test_files_need_the_session(self):
        self.assertEqual(self.req("GET", "/api/files/1/download")[0], 401)
        self.assertEqual(self.req("GET", "/api/files/1/view")[0], 401)

    def test_a_wrong_or_expired_session_is_refused(self):
        for h in ({"X-Ftask-Session": "nope"}, {"Cookie": "ftask_session=nope"}, {"Cookie": "other=1"}):
            with self.subTest(h=h):
                self.assertEqual(self.req("GET", "/api/tasks", h)[0], 401)

    def test_logout_ends_the_link_token_too(self):
        tok = self.srv.app.sessions.create()
        link = self.srv.app.sessions.link_for(tok)
        s, r, _ = self.req("POST", "/api/logout", {"X-Ftask-Session": tok, "Content-Type": "application/json", "X-CSRF-Token": self.srv.app.token,
                                                   "Origin": f"http://localhost:{self.port}"}, body="{}")
        self.assertEqual(s, 200)
        self.assertEqual(self.req("GET", "/x/ask", {"X-Ftask-Link": link})[0], 401)

    def test_the_link_token_neither_signs_out_nor_keeps_the_session_alive(self):
        tok = self.srv.app.sessions.create()
        link = self.srv.app.sessions.link_for(tok)
        s, r, _ = self.req("POST", "/api/logout", {"X-Ftask-Link": link, "Content-Type": "application/json",
                                                   "X-CSRF-Token": self.srv.app.token, "Origin": f"http://localhost:{self.port}"}, body="{}")
        self.assertEqual(s, 200)
        self.assertTrue(self.srv.app.sessions.valid(tok))
        now = [0.0]
        sess = auth.Sessions(ttl=10, clock=lambda: now[0])
        l2 = sess.link_for(sess.create())
        for at in (6, 12):
            now[0] = at
            sess.valid_link(l2)
        self.assertFalse(sess.valid_link(l2))                    # reads by link did not extend it past 10 s

    def test_the_page_itself_never_holds_the_list(self):
        tok = self.srv.app.sessions.create()
        link = self.srv.app.sessions.link_for(tok)
        for path, h in (("/?stream=1", {}), ("/?stream=1", {"X-Ftask-Link": link}), ("/", {"X-Ftask-Link": link, "Cookie": "ftask_stream=1"}),
                        ("/", {"X-Ftask-Link": link})):
            s, _, raw = self.req("GET", path, h)
            self.assertEqual(s, 200)
            for text in (self.t["id"], self.t["title"]):
                self.assertNotIn(text, raw.decode(), (path, h))
