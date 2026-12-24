"""The human's secure page, served by the broker's account: the checks every request passes (Host, Origin, CSRF, content type,
size), the passphrase on every change, the return redirect, and that nothing a form carries is echoed or logged."""
import http.client
import io
import os
import re
import socket
import threading
import time
import unittest
import urllib.parse
from contextlib import redirect_stderr
from unittest import mock

import helpers  # noqa: F401
from ftask_vault import broker as bk
from ftask_vault import securepage as fp
from ftask_vault import logins as lg
from ftask_vault import vault
from wallhelp import PASSPHRASE, WallCase

NAME = "acme/fly-root-token"
VALUE = "fo1_PAGE-MARKER-8d41-VALUE"
OTHER = "typed-over-8841-VALUE"


class PageCase(WallCase):
    def setUp(self):
        super().setUp()
        self.page = fp.make_server(self.broker)
        self.port = self.page.server_address[1]
        threading.Thread(target=self.page.serve_forever, daemon=True).start()

        def stop():
            self.page.shutdown()
            self.page.server_close()
        self.addCleanup(stop)

    def req(self, method, path, form=None, headers=None, raw=None, host=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        h = {"Host": host or f"127.0.0.1:{self.port}"}
        body = None
        if method == "POST":
            h.update({"Origin": f"http://127.0.0.1:{self.port}", "Content-Type": "application/x-www-form-urlencoded"})
            body = raw if raw is not None else urllib.parse.urlencode(form or {})
        h.update(headers or {})
        h = {k: v for k, v in h.items() if v is not None}
        c.request(method, path, body=body, headers=h)
        r = c.getresponse()
        data = r.read().decode("utf-8", "replace")
        out = (r.status, data, dict(r.getheaders()))
        c.close()
        return out

    def token(self):
        return re.search(r'name="csrf" value="([^"]+)"', self.req("GET", "/")[1]).group(1)

    def post(self, path, **form):
        form.setdefault("csrf", self.token())
        form.setdefault("passphrase", PASSPHRASE)
        return self.req("POST", path, form)


class RequestChecksTest(PageCase):
    def test_get_shows_the_page_without_any_value(self):
        self.human_saves(NAME, VALUE, "flyctl token")
        s, body, h = self.req("GET", "/")
        self.assertEqual(s, 200)
        self.assertIn(NAME, body)
        self.assertNotIn(VALUE, body)
        self.assertIn("form-action 'self';", h["Content-Security-Policy"])
        self.assertEqual(h["Referrer-Policy"], "same-origin")  # no-referrer would make a browser send Origin: null on this page's own form posts
        self.assertEqual(h["Cache-Control"], "no-store")
        self.assertNotIn("<script", body.lower())

    def test_other_host_names_are_refused_against_dns_rebinding(self):
        self.assertEqual(self.req("GET", "/", host="evil.example")[0], 400)
        self.assertEqual(self.req("GET", "/", host=f"evil.example:{self.port}")[0], 400)

    def test_a_post_needs_this_origin_and_a_form_content_type_and_the_csrf_token(self):
        tok = self.token()
        good = {"csrf": tok, "passphrase": PASSPHRASE, "name": "acme/new-key", "value": OTHER}
        for hdrs in ({"Origin": "http://evil.example"}, {"Origin": None}, {"Sec-Fetch-Site": "cross-site"}):
            self.assertEqual(self.req("POST", "/save", good, hdrs)[0], 403, hdrs)
        self.assertEqual(self.req("POST", "/save", good, {"Content-Type": "application/json"})[0], 415)
        self.assertEqual(self.req("POST", "/save", dict(good, csrf="stale"))[0], 403)
        self.assertEqual(self.req("POST", "/save", raw="x" * 70000)[0], 413)
        self.assertFalse(vault.exists("acme/new-key"))

    def test_the_form_keeps_the_value_out_of_the_url_and_the_log(self):
        s, body, _ = self.req("GET", "/?name=acme/new-key&note=hello")
        self.assertIn('method=post action=/save', body)
        buf = io.StringIO()
        with redirect_stderr(buf):
            self.post("/save", name="acme/new-key", value=OTHER)
        self.assertNotIn(OTHER, buf.getvalue())


class ChangeTest(PageCase):
    def test_save_needs_the_passphrase_and_stores_it_as_the_humans(self):
        s, body, _ = self.post("/save", name="acme/new-key", value=OTHER, passphrase="wrong passphrase 12")
        self.assertEqual(s, 403)
        self.assertIn("wrong passphrase", body)
        self.assertNotIn(OTHER, body)
        self.assertFalse(vault.exists("acme/new-key"))
        s, body, _ = self.post("/save", name="acme/new-key", value=OTHER)
        self.assertEqual(s, 200)
        self.assertNotIn(OTHER, body)
        self.assertEqual(vault._load_value("acme/new-key"), OTHER)
        self.assertEqual(vault.meta("acme/new-key")["origin"], "human")

    def test_replace_needs_the_name_typed_and_the_box_ticked(self):
        self.human_saves(NAME, VALUE)
        s, body, _ = self.post("/save", name=NAME, value=OTHER)
        self.assertEqual(s, 400)
        self.assertEqual(vault._load_value(NAME), VALUE)
        s, body, _ = self.post("/save", name=NAME, value=OTHER, replace="1")
        self.assertIn("type its name", body)
        self.assertEqual(vault._load_value(NAME), VALUE)
        self.post("/save", name=NAME, value=OTHER, replace="1", confirm=NAME)
        self.assertEqual(vault._load_value(NAME), OTHER)

    def test_a_page_link_prefills_but_says_the_agent_wrote_it(self):
        s, body, _ = self.req("GET", "/?name=acme/fly-root-token&note=flyctl+token&task=abc&step=0")
        self.assertIn('value="acme/fly-root-token"', body)
        self.assertIn("an agent may have written them", body)

    def test_a_save_never_redirects_anywhere(self):
        s, _, h = self.post("/save", name="acme/new-key", value=OTHER, **{"return": "http://127.0.0.1:4747/"})
        self.assertEqual(s, 200)
        self.assertNotIn("Location", h)

    def test_delete_and_undo_need_the_passphrase(self):
        self.human_saves(NAME, VALUE)
        self.human_saves(NAME, OTHER, replace=True, confirm=NAME)
        self.assertEqual(self.post("/delete", name=NAME, passphrase="wrong passphrase 12")[0], 403)
        self.assertTrue(vault.exists(NAME))
        self.broker.human.fails = 0
        self.assertEqual(self.post("/restore", name=NAME)[0], 200)
        self.assertEqual(vault._load_value(NAME), VALUE)
        self.assertEqual(self.post("/delete", name=NAME)[0], 200)
        self.assertFalse(vault.exists(NAME))

    def test_a_locked_store_shows_the_unlock_form_and_unlocks_with_the_passphrase(self):
        lg._key_cache.clear()
        self.assertIn("Locked", self.req("GET", "/")[1])
        with mock.patch("ftask_vault.broker.tpmauth.unseal", return_value=b"k" * 32):
            s, body, _ = self.post("/unlock")
        self.assertIn("Unlocked", body)
        self.assertTrue(self.broker.unlocked())

    def test_the_page_lists_the_brokers_alarms_and_the_lockout_so_the_boards_user_cannot_hide_them(self):
        self.broker.notify("exec-alarm", name=NAME, count=21, minutes=10)
        self.broker.notify("event", text="secret saved", name=NAME, actor="human")
        body = self.req("GET", "/")[1]
        self.assertIn("Alarms", body)
        self.assertIn("exec-alarm", body)
        self.assertNotIn("secret saved", body)
        for _ in range(bk.HUMAN_FAILS):
            self.post("/delete", name=NAME, passphrase="wrong passphrase 12")
        body = self.req("GET", "/")[1]
        self.assertIn("guess-alarm", body)
        self.assertIn("nothing is checked for another", body)

    def test_a_malformed_query_or_form_is_a_400_not_a_traceback(self):
        self.assertEqual(self.req("GET", "/?" + "&".join(f"a{i}=1" for i in range(40)))[0], 400)
        s, _, _ = self.req("POST", "/save", raw="&".join(f"a{i}=1" for i in range(40)), form=None)
        self.assertIn(s, (400, 403))

    def test_the_page_html_escapes_names_and_notes(self):
        self.human_saves("acme/xss-key", "xss-value-123456", note="<b>x</b>")
        self.assertNotIn("<b>x</b>", self.req("GET", "/")[1])


class LocalUserTest(PageCase):
    """The page is on a port every account of the machine can reach; the broker asks the kernel whose connection it is."""

    def test_another_account_sees_no_names_and_cannot_try_a_passphrase(self):
        self.human_saves(NAME, VALUE)
        with mock.patch.object(fp, "client_uid", return_value=os.getuid() + 1):
            for method, path in (("GET", "/"), ("POST", "/unlock")):
                try:
                    body = self.req(method, path, {"passphrase": "a wrong guess"})[1]
                except (BrokenPipeError, ConnectionResetError):  # refused before the form was even read
                    continue
                self.assertNotIn(NAME, str(body))
                self.assertIn("may not use", str(body))
        self.assertEqual(self.broker.human.fails, 0)   # the message itself is checked in test_another_account_never_takes_a_slot

    def test_the_kernels_table_says_who_is_connected(self):
        a = socket.create_connection(("127.0.0.1", self.port))
        self.addCleanup(a.close)
        self.assertEqual(fp.client_uid(a.getsockname(), a.getpeername()), os.getuid())
        self.assertIsNone(fp.client_uid(("127.0.0.1", 1), a.getpeername()))
        self.assertEqual(fp._uid_from_table(a.getsockname(), a.getpeername()), os.getuid())
        self.assertIsNone(fp._uid_from_table(a.getsockname(), a.getpeername(), "/nonexistent"))
        self.assertTrue(self.page.fast_lookup)   # one question to the kernel, not the whole table for every connection

    def test_a_closed_connection_has_no_owner_and_a_kernel_that_cannot_answer_uses_the_table(self):
        with socket.create_server(("127.0.0.1", 0)) as srv:
            a = socket.create_connection(srv.getsockname())
            pair = a.getsockname(), a.getpeername()
            self.assertEqual(fp.client_uid(*pair), os.getuid())
            a.close()
            self.assertIsNone(fp.client_uid(*pair))
        with mock.patch.object(fp, "_uid_from_kernel", side_effect=OSError):
            self.assertFalse(fp.kernel_lookup_works())
        self.page.fast_lookup = False
        self.assertEqual(self.req("GET", "/")[0], 200)

    def test_a_connection_its_owner_has_closed_does_not_count(self):
        row = "  sl local rem st tx rx tr tm retr uid\n   0: 0100007F:0050 0100007F:02EB %s 0:0 0:0 0 %d 0 1\n"
        t = self.tmp / "tcp"
        for state, uid, want in (("01", 1000, 1000), ("05", 0, None), ("06", 0, None)):
            t.write_text(row % (state, uid))
            self.assertEqual(fp._uid_from_table(("127.0.0.1", 80), ("127.0.0.1", 747), str(t)), want)


class SlowAndOddRequestsTest(PageCase):
    def test_another_account_never_takes_a_slot(self):
        """One byte every few seconds from another account must not keep the owner from the page."""
        with mock.patch.object(fp, "client_uid", return_value=os.getuid() + 1):
            socks = [socket.create_connection(("127.0.0.1", self.port)) for _ in range(40)]
            for s in socks:
                self.addCleanup(s.close)
                self.assertIn(b"may not use", s.recv(500))
        self.assertEqual(self.req("GET", "/")[0], 200)

    def test_a_request_that_never_finishes_is_cut_off(self):
        with mock.patch.object(fp, "REQUEST_DEADLINE", 0.5):
            s = socket.create_connection(("127.0.0.1", self.port), timeout=10)
            self.addCleanup(s.close)
            s.sendall(b"GET / HTTP/1.0\r\nX: ")
            self.assertEqual(s.recv(100), b"")

    def test_a_form_that_is_cut_off_is_not_a_wrong_passphrase(self):
        s = socket.create_connection(("127.0.0.1", self.port), timeout=10)
        self.addCleanup(s.close)
        o = f"127.0.0.1:{self.port}"
        s.sendall(f"POST /unlock HTTP/1.0\r\nHost: {o}\r\nOrigin: http://{o}\r\nContent-Type: application/x-www-form-urlencoded\r\n"
                  f"Content-Length: 500\r\n\r\ncsrf={self.page.csrf}&passphrase=correct+hor".encode())
        time.sleep(0.5)  # the page has asked the kernel whose connection this is
        s.shutdown(socket.SHUT_WR)
        self.assertIn(b"400", s.recv(100))
        self.assertEqual(self.broker.human.fails, 0)

    def test_an_odd_form_token_is_refused_like_any_other(self):
        self.assertEqual(self.req("POST", "/unlock", {"csrf": "\u00e9\u4e2d", "passphrase": "x"})[0], 403)


if __name__ == "__main__":
    unittest.main()
