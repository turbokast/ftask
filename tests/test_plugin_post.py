"""Form POSTs to plugin pages (ftask/plugins.py board_post): the same sign-in as the board, a same-origin
Origin or Referer, a per-session form token, a body limit, and a plugin without board_post unchanged."""
import http.client
import json
import os
import re
import threading
from urllib.parse import urlencode

from ftask import plugins

from helpers import TempDbCase

FORM_PLUGIN = '''
import json
SEEN = []

def board_page(sub, query):
    return 200, ('<!doctype html><form method="post" action="/x/formdemo/save">'
                 '<input type="hidden" name="_ftoken" value="__FTASK_FORM_TOKEN__"><input name="a"></form>')

def board_post(sub, form):
    if sub == "/boom":
        raise ValueError("secret detail /home/x")
    if sub == "/go":
        return 303, "/x/formdemo/done?ok=1"
    if sub == "/evil":
        return 303, "https://example.com/"
    SEEN.append((sub, form))
    return 200, "<!doctype html><p>got %s %s</p>" % (sub, json.dumps(form, sort_keys=True))
'''
READONLY_PLUGIN = '''
def board_page(sub, query):
    return 200, "<!doctype html><p>read only</p>"
'''


class PluginPostTests(TempDbCase):
    def setUp(self):
        super().setUp()
        pdir = self.tmp / "plugpost"
        pdir.mkdir()
        (pdir / "ftdemo_form_plugin.py").write_text(FORM_PLUGIN)
        (pdir / "ftdemo_ro_plugin.py").write_text(READONLY_PLUGIN)
        cfg = self.tmp / "plugins.json"
        cfg.write_text(json.dumps([
            {"mount": "formdemo", "label": "Form", "module": "ftdemo_form_plugin", "path": str(pdir)},
            {"mount": "readonly", "label": "RO", "module": "ftdemo_ro_plugin", "path": str(pdir)},
        ]))
        old = os.environ.get("FTASK_PLUGINS_FILE")
        os.environ["FTASK_PLUGINS_FILE"] = str(cfg)
        self.addCleanup(lambda: os.environ.pop("FTASK_PLUGINS_FILE") if old is None else os.environ.__setitem__("FTASK_PLUGINS_FILE", old))
        from ftask import server
        self.srv = server.make_server(self.db, "127.0.0.1", 0)
        self.srv.quiet = True
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (self.srv.shutdown(), self.srv.server_close()))
        self.session = self.srv.app.sessions.create()
        self.link = self.srv.app.sessions.link_for(self.session)
        self.addCleanup(lambda: [plugins.sys.modules.pop(n, None) for n in ("ftdemo_form_plugin", "ftdemo_ro_plugin")])

    def req(self, method, path, body=None, headers=None, link=True):
        h = {"Host": f"localhost:{self.port}"}
        if link:
            h["X-Ftask-Link"] = self.link
        h.update(headers or {})
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        c.request(method, path, body=body, headers=h)
        r = c.getresponse()
        data = r.read().decode()
        out = (r.status, data, dict(r.getheaders()))
        c.close()
        return out

    def form_token_for(self, session):
        """What FORM_JS gets: /api/form-token answers only to the session header."""
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        c.request("GET", "/api/form-token", headers={"Host": f"localhost:{self.port}", "X-Ftask-Session": session})
        r = c.getresponse()
        data = json.loads(r.read().decode())
        c.close()
        self.assertEqual(r.status, 200, data)
        return data["token"]

    def token(self):
        return self.form_token_for(self.session)

    def post(self, path="/x/formdemo/save", fields=None, token=True, origin=True, extra=None, link=False, ctype=None):
        fields = dict(fields or {"a": "hello"})
        if token is True:
            fields["_ftoken"] = self.token()
        elif token:
            fields["_ftoken"] = token
        h = {"Content-Type": ctype or "application/x-www-form-urlencoded"}
        if origin:
            h["Origin"] = f"http://localhost:{self.port}"
        h.update(extra or {})
        return self.req("POST", path, urlencode(fields), h, link=link)

    def test_a_signed_in_same_origin_form_with_its_token_reaches_the_plugin(self):
        st, body, hdr = self.post(fields={"a": "one", "b": "two words"})
        self.assertEqual(st, 200)
        self.assertIn('"a": ["one"]', body)
        self.assertIn('"b": ["two words"]', body)
        self.assertNotIn("_ftoken", body)           # the plugin never sees the token field
        self.assertNotIn("connect-src", hdr["Content-Security-Policy"])   # a page with no form gets only the sign-out script, which may ask nothing
        self.assertNotIn("form-token", body)
        self.assertEqual(hdr["Referrer-Policy"], "same-origin")   # so the browser still names its Origin on a form post
        self.assertEqual(hdr["Cache-Control"], "no-store")

    def test_token_per_session_never_in_the_page_and_the_placeholder_is_gone(self):
        t1 = self.token()
        self.assertEqual(t1, self.token())
        other = self.srv.app.sessions.create()
        self.assertNotEqual(t1, self.form_token_for(other))
        st, body, hdr = self.req("GET", "/x/formdemo")
        self.assertEqual(st, 200)
        self.assertNotIn(t1, body)
        self.assertIn('name="_ftoken" value=""', body)            # FORM_JS sends the token from the signed-in tab
        self.assertNotIn("__FTASK_FORM_TOKEN__", body)
        nonce = re.search(r"script-src 'nonce-([^']+)'", hdr["Content-Security-Policy"]).group(1)
        self.assertIn(f'<script nonce="{nonce}">', body)
        self.assertIn("/api/form-token", body)

    def test_the_link_token_reads_but_cannot_get_a_form_token_or_post(self):
        # the read-only token the link worker holds opens pages ...
        st, body, _ = self.req("GET", "/x/formdemo")
        self.assertEqual(st, 200)
        self.assertNotRegex(body, r'value="[0-9a-f]{64}"')
        # ... but the form-token route answers only to the session header, never to the link token, also not in its place
        for h in ({"X-Ftask-Link": self.link}, {"X-Ftask-Session": self.link}, {}):
            with self.subTest(h=h):
                self.assertEqual(self.req("GET", "/api/form-token", headers=h, link=False)[0], 401)
        self.assertEqual(self.post(token=False)[0], 403)
        self.assertEqual(self.post(token="")[0], 403)
        # and it never works where the session header is needed
        st, _, _ = self.req("POST", "/api/tasks/x/note", json.dumps({"text": "hi"}), headers={
            "Content-Type": "application/json", "X-CSRF-Token": self.srv.app.token, "X-Ftask-Session": self.link,
            "Origin": f"http://localhost:{self.port}"})
        self.assertEqual(st, 401)

    def test_missing_or_wrong_token_is_refused(self):
        self.assertEqual(self.post(token=False)[0], 403)
        self.assertEqual(self.post(token="0" * 64)[0], 403)
        # a token made for a session that has ended
        other = self.srv.app.sessions.create()
        foreign = self.form_token_for(other)
        self.srv.app.sessions.revoke(other)
        self.assertEqual(self.post(token=foreign)[0], 403)

    def test_cross_site_and_unlabelled_requests_are_refused(self):
        tok = self.token()
        self.assertEqual(self.post(token=tok, origin=False)[0], 403)                                    # no Origin, no Referer
        self.assertEqual(self.post(token=tok, extra={"Origin": "https://evil.example"})[0], 403)
        self.assertEqual(self.post(token=tok, extra={"Origin": "null"})[0], 403)
        self.assertEqual(self.post(token=tok, extra={"Sec-Fetch-Site": "cross-site"})[0], 403)
        self.assertEqual(self.post(token=tok, extra={"Sec-Fetch-Site": "same-site"})[0], 403)
        self.assertEqual(self.post(token=tok, extra={"Host": "evil.example"})[0], 403)                  # DNS rebinding
        self.assertEqual(self.post(token=tok, origin=False, extra={"Referer": f"http://localhost:{self.port}/x/formdemo"})[0], 200)
        mod = __import__("ftdemo_form_plugin")
        self.assertEqual(len(mod.SEEN), 1)       # only the one good request got through

    def test_signed_out_is_refused_and_only_the_token_signs_a_form_in(self):
        tok = self.token()
        everything = {"X-Ftask-Session": self.session, "X-Ftask-Link": self.link, "Cookie": f"ftask_session={self.link}"}
        self.assertEqual(self.post(token=False, extra=everything)[0], 403)
        self.assertEqual(self.post(token=tok)[0], 200)                  # as a browser sends it: nothing but the form
        self.srv.app.sessions.revoke(self.session)
        self.assertEqual(self.post(token=tok, extra=everything)[0], 403)

    def test_half_a_form_is_not_done(self):
        """The line dropped, or its time ran out, after the token had arrived."""
        import socket
        body = urlencode({"_ftoken": self.token(), "a": "half of it"}).encode()
        s = socket.create_connection(("127.0.0.1", self.port), timeout=10)
        self.addCleanup(s.close)
        s.sendall((f"POST /x/formdemo/save HTTP/1.1\r\nHost: localhost:{self.port}\r\nOrigin: http://localhost:{self.port}\r\n"
                   f"Content-Type: application/x-www-form-urlencoded\r\nContent-Length: {len(body) + 50}\r\n\r\n").encode() + body)
        s.shutdown(socket.SHUT_WR)
        self.assertIn(b" 400 ", s.recv(4096).split(b"\r\n")[0])
        self.assertEqual(getattr(plugins.sys.modules.get("ftdemo_form_plugin"), "SEEN", []), [])

    def test_a_cookie_of_the_old_name_is_nothing(self):
        """Other programs on this computer can plant one. It neither helps nor hinders, and the board clears it."""
        for planted in ("ftask_session=junk", "ftask_session=\xe9", f"ftask_session={self.link}"):
            with self.subTest(planted[:20]):
                self.assertEqual(self.req("GET", "/x/formdemo", headers={"Cookie": planted}, link=False)[0], 401)
                st, _, hdr = self.req("GET", "/x/formdemo", headers={"Cookie": planted})
                self.assertEqual(st, 200)
                self.assertIn("Max-Age=0", hdr["Set-Cookie"])
                self.assertEqual(self.post(token=self.token(), extra={"Cookie": planted})[0], 200)
        self.assertNotIn("Set-Cookie", self.req("GET", "/x/formdemo", headers={"Cookie": "other=1"})[2])

    def test_content_type_and_body_size(self):
        self.assertEqual(self.post(ctype="application/json")[0], 415)
        self.assertEqual(self.post(ctype="multipart/form-data; boundary=x")[0], 415)
        big = {"a": "x" * (plugins.MAX_FORM_BYTES + 10)}
        self.assertEqual(self.post(fields=big)[0], 413)
        ok = {"a": "y" * 200_000}
        self.assertEqual(self.post(fields=ok)[0], 200)
        self.assertEqual(self.req("GET", "/")[0], 200)    # the board is fine afterwards

    def test_redirects_stay_inside_the_plugin_and_streaming_mode_blocks_posts(self):
        st, body, hdr = self.post("/x/formdemo/go")
        self.assertEqual((st, body, hdr["Location"]), (303, "", "/x/formdemo/done?ok=1"))
        st, body, hdr = self.post("/x/formdemo/evil")
        self.assertEqual(st, 502)
        self.assertNotIn("Location", hdr)
        st, body, _ = self.post(extra={"Cookie": "ftask_stream=1"})
        self.assertEqual(st, 403)
        mod = __import__("ftdemo_form_plugin")
        self.assertEqual(mod.SEEN, [])

    def test_a_plugin_without_board_post_and_a_broken_one_do_not_hurt_the_board(self):
        st, body, _ = self.post("/x/readonly/save")
        self.assertEqual(st, 405)
        self.assertEqual(self.req("GET", "/x/readonly")[1].count("read only"), 1)    # reads work exactly as before
        st, body, _ = self.post("/x/formdemo/boom")
        self.assertEqual(st, 502)
        self.assertNotIn("secret detail", body)
        self.assertNotIn("Traceback", body)
        self.assertEqual(self.post("/x/nope/save")[0], 404)
        self.assertEqual(self.req("GET", "/")[0], 200)

    def test_json_posts_to_plugin_paths_still_need_the_csrf_header(self):
        st, body, _ = self.req("POST", "/x/formdemo/save", "{}", {"Content-Type": "application/json", "Origin": f"http://localhost:{self.port}"})
        self.assertEqual(st, 415)       # a plugin takes form posts only
