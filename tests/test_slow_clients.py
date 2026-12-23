"""Clients that send or read too slowly: a connection limit, and a deadline for everyone who is not signed in."""
import http.client
import socket
import threading
import time
import unittest

from helpers import TempDbCase, eventually
from ftask import auth, server


class SlowClientTests(TempDbCase):
    """Connections that say nothing, or too little, are ended; the board stays open to everyone else."""

    def setUp(self):
        super().setUp()
        saved = server.MAX_CONNECTIONS, server.REQUEST_WAIT
        self.addCleanup(lambda: [setattr(server, k, v) for k, v in zip(("MAX_CONNECTIONS", "REQUEST_WAIT"), saved)])

    def start(self, conns=128, wait=60.0):
        server.MAX_CONNECTIONS, server.REQUEST_WAIT = conns, wait
        self.srv = server.make_server(self.db, "127.0.0.1", 0)
        self.srv.quiet = True
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (self.srv.shutdown(), self.srv.server_close()))

    def dial(self, text=b""):
        s = socket.create_connection(("127.0.0.1", self.port), timeout=8)
        self.addCleanup(s.close)
        s.sendall(text)
        return s

    def version(self):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=8)
        c.request("GET", "/api/version")
        r = c.getresponse()
        r.read()
        c.close()
        return r.status

    def test_a_half_sent_request_is_cut_off_also_when_it_drips(self):
        self.start(wait=1.0)
        s = self.dial(b"POST /api/login HTTP/1.1\r\nHost: localhost:%d\r\nX: " % self.port)
        t0 = time.monotonic()
        with self.assertRaises(OSError):
            while time.monotonic() - t0 < 6:
                s.sendall(b"a")
                time.sleep(0.1)
            self.fail("still open after 6 s")
        body = self.dial(b"POST /api/login HTTP/1.1\r\nHost: localhost:%d\r\nContent-Type: application/json\r\nX-CSRF-Token: %s\r\nContent-Length: 500\r\n\r\n{"
                         % (self.port, self.srv.app.token.encode()))
        self.assertEqual(body.recv(1000), b"")                   # a body that never comes
        eventually(lambda: not self.srv.live)

    def test_full_house_drops_the_idle_ones_first(self):
        self.start(conns=4)
        idle = [self.dial(b"GET /api/version HTTP/1.1\r\nHost: localhost:%d\r\n\r\n" % self.port) for _ in range(4)]
        for s in idle:
            self.assertIn(b"200", s.recv(4000))
        eventually(lambda: all(c["waiting"] for c in self.srv.live.values()))
        self.assertEqual(self.version(), 200)
        self.assertLessEqual(len(self.srv.live), 4)

    def test_strangers_who_never_read_the_answer_cannot_keep_the_human_out(self):
        self.start(conns=6, wait=2.0)
        tok = self.srv.app.sessions.create()
        gets = [self.dial(b"GET / HTTP/1.1\r\nHost: localhost:%d\r\n\r\n" % self.port * 40) for _ in range(3)]
        posts = [self.dial(b"POST /api/login HTTP/1.1\r\nHost: localhost:%d\r\nContent-Length: 9\r\n" % self.port) for _ in range(3)]
        time.sleep(0.3)
        self.assertEqual(len(self.srv.live), 6)
        for _ in range(8):
            c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=8)
            c.request("GET", "/api/tasks", headers={"X-Ftask-Session": tok})
            self.assertEqual(c.getresponse().status, 200)
            c.close()
        eventually(lambda: not self.srv.live, timeout=8)         # and none of them stays past its time
        del gets, posts

    def test_the_cookie_alone_cannot_fill_the_board(self):
        self.start(conns=6, wait=1.0)
        tok = self.srv.app.sessions.create()
        for _ in range(6):
            self.dial(("POST /x/ask/send HTTP/1.1\r\nHost: localhost:%d\r\nOrigin: http://localhost:%d\r\nCookie: ftask_session=%s\r\nContent-Type: application/x-www-form-urlencoded\r\n"
                       "Content-Length: 900\r\n\r\na" % (self.port, self.port, self.srv.app.sessions.cookie_for(tok))).encode())
        time.sleep(1.5)
        self.assertEqual(len(self.srv.live), 6)                  # no deadline: a form or a download over a slow line may take its time ...
        for _ in range(3):                                        # ... but the signed-in page always gets in
            c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=8)
            c.request("GET", "/api/tasks", headers={"X-Ftask-Session": tok})
            self.assertEqual(c.getresponse().status, 200)
            c.close()

    def test_the_poll_of_an_open_tab_does_not_keep_the_session_alive(self):
        now = [0.0]
        s = auth.Sessions(ttl=10, clock=lambda: now[0])
        t = s.create()
        now[0] = 9
        self.assertTrue(s.known(t) and s.known("", s._cookie_of[t]))
        self.assertFalse(s.known("") or s.known("x", "y"))
        now[0] = 11
        self.assertFalse(s.known(t) or s.valid(t))

    def test_a_port_in_use_is_said_plainly(self):
        self.start()
        with self.assertRaises(OSError):
            server.make_server(self.db, "127.0.0.1", self.port)

    def test_a_signed_in_upload_over_a_slow_line_is_left_alone(self):
        self.start(wait=1.0)
        t = self.srv.app.store.upsert({"project": "Studio", "title": "Send the file", "key": "k", "upload": True}, actor="agent")["task"]
        tok = self.srv.app.sessions.create()
        s = self.dial(("POST /api/tasks/%s/upload?name=a.txt HTTP/1.1\r\nHost: localhost:%d\r\nContent-Type: application/octet-stream\r\n"
                       "X-CSRF-Token: %s\r\nX-Ftask-Session: %s\r\nContent-Length: 30\r\n\r\n" % (t["id"], self.port, self.srv.app.token, tok)).encode())
        for _ in range(30):
            s.sendall(b"x")
            time.sleep(0.1)
        self.assertIn(b"200 OK", s.recv(4000))

    def test_a_refused_post_is_answered_without_reading_its_big_body(self):
        self.start()
        s = self.dial(b"POST /api/login HTTP/1.1\r\nHost: localhost:%d\r\nContent-Type: text/plain\r\nContent-Length: 67108864\r\n\r\n" % self.port)
        self.assertIn(b"415", s.recv(4000))
        eventually(lambda: not self.srv.live)


if __name__ == "__main__":
    unittest.main()
