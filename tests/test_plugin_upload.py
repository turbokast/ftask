"""Pictures in plugin form posts (ftask/multipart.py + plugins.py + server.py _plugin_post): the same gates as every
plugin post, firm limits, only real pictures by their own first bytes, and a plugin that does not ask is unchanged."""
import http.client
import io
import json
import os
import re
import threading
import unittest

from ftask import multipart as mp
from ftask import plugins

from helpers import TempDbCase

JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00" + b"x" * 40
PNG = b"\x89PNG\r\n\x1a\n" + b"x" * 40
WEBP = b"RIFF\x20\x00\x00\x00WEBPVP8 " + b"x" * 40
GIF = b"GIF89a" + b"x" * 40
BOUNDARY = "----ftestBoundary7MA4YWxkTrZu0gW"

UPLOAD_PLUGIN = '''
import json
SEEN = []
FILE_POSTS = ("/save",)

def board_page(sub, query):
    return 200, ('<!doctype html><form method="post" action="/x/updemo/save" enctype="multipart/form-data">'
                 '<input type="hidden" name="_ftoken" value="__FTASK_FORM_TOKEN__"><input name="a"><input type="file" name="pics" multiple></form>')

def board_post(sub, form, files=None):
    if sub == "/boom":
        raise ValueError("secret detail /home/x")
    SEEN.append((sub, form, files))
    got = [(f.field, f.kind, len(f.data), sorted(vars(f))) for f in (files or [])]
    return 200, "<!doctype html><p>got %s %s</p>" % (sub, json.dumps([form, got], sort_keys=True))

def board_file(sub, query):
    if sub == "/pic.png":
        return 200, "image/png", b"\\x89PNG\\r\\n\\x1a\\nDATA", "my pic (1).png"
    if sub == "/evil":
        return 200, "application/javascript", b"alert(1)", "x.js"
    if sub == "/page.html":
        return 200, "text/html", b"<link rel=stylesheet href=/x/updemo/s.css><script>alert(1)</script><p>built page</p>", "index.html"
    if sub == "/s.css":
        return 200, "text/css", b"p{color:red}", "s.css"
    if sub == "/boom-file":
        raise ValueError("secret detail /home/x")
    return None
'''
PLAIN_PLUGIN = '''
SEEN = []
def board_page(sub, query):
    return 200, '<!doctype html><form><input type="hidden" name="_ftoken" value="__FTASK_FORM_TOKEN__"></form>'
def board_post(sub, form):
    SEEN.append(form)
    return 200, "<!doctype html><p>plain post</p>"
'''


def multipart(parts, boundary=BOUNDARY, closing=True):
    """parts: [(name, value)] or [(name, (filename, bytes, content type))]"""
    out = io.BytesIO()
    for name, v in parts:
        out.write(b"--" + boundary.encode() + b"\r\n")
        if isinstance(v, tuple):
            fn, data, ct = v
            out.write(f'Content-Disposition: form-data; name="{name}"; filename="{fn}"\r\nContent-Type: {ct}\r\n\r\n'.encode())
            out.write(data)
        else:
            out.write(f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode())
            out.write(v.encode() if isinstance(v, str) else v)
        out.write(b"\r\n")
    if closing:
        out.write(b"--" + boundary.encode() + b"--\r\n")
    return out.getvalue()


class ParserTests(unittest.TestCase):
    def run_parse(self, body, token="T", boundary=BOUNDARY, **kw):
        pos = [0]
        reads = []

        def read(n):
            reads.append(n)
            chunk = body[pos[0]:pos[0] + n]
            pos[0] += len(chunk)
            return chunk
        out = mp.parse(read, len(body), boundary, lambda v: v == token)
        self.assertLessEqual(pos[0], len(body))
        self.assertLessEqual(max(reads or [0]), mp.CHUNK)
        return out

    def test_text_and_files_in_order(self):
        body = multipart([("_ftoken", "T"), ("a", "one"), ("a", "téxt — two"), ("pics", ("a.jpg", JPEG, "image/jpeg")),
                          ("pics", ("b.png", PNG, "image/png")), ("pics", ("", b"", "application/octet-stream"))])
        form, files, left = self.run_parse(body)
        self.assertEqual(form, {"a": ["one", "téxt — two"]})
        self.assertEqual([(f.field, f.kind, f.data) for f in files], [("pics", "jpeg", JPEG), ("pics", "png", PNG)])
        self.assertEqual(left, 0)

    def test_all_four_picture_types_and_nothing_else(self):
        for data, kind in ((JPEG, "jpeg"), (PNG, "png"), (WEBP, "webp"), (GIF, "gif")):
            self.assertEqual(mp.sniff_image(data), kind)
        for bad in (b"<svg xmlns='http://www.w3.org/2000/svg'/>", b"<html>", b"%PDF-1.4", b"RIFF\x00\x00\x00\x00WAVEfmt ", b"GIF8", b"", b"MZ\x90\x00", b"\x89PNG\r\n"):
            self.assertIsNone(mp.sniff_image(bad))
            body = multipart([("_ftoken", "T"), ("pics", ("evil.jpg", bad + b"x" * 20, "image/jpeg"))])
            with self.assertRaises(mp.UploadRefused) as cm:
                self.run_parse(body)
            self.assertEqual(cm.exception.status, 415)
            self.assertIn("JPEG, PNG, WebP or GIF", cm.exception.message)

    def test_the_token_must_be_first_and_right_before_anything_else_is_read(self):
        for parts in ([("a", "x"), ("_ftoken", "T")], [("_ftoken", "WRONG"), ("a", "x")], [("pics", ("a.jpg", JPEG, "image/jpeg")), ("_ftoken", "T")],
                      [("_ftoken", ("t.txt", b"T", "text/plain"))]):
            with self.assertRaises(mp.UploadRefused) as cm:
                self.run_parse(multipart(parts))
            self.assertEqual(cm.exception.status, 403, parts)
        # a wrong token stops the reading at once: the big file after it is never read
        body = multipart([("_ftoken", "WRONG"), ("pics", ("a.jpg", JPEG + b"y" * 6_000_000, "image/jpeg"))])
        pos = [0]

        def read(n):
            c = body[pos[0]:pos[0] + n]
            pos[0] += len(c)
            return c
        with self.assertRaises(mp.UploadRefused):
            mp.parse(read, len(body), BOUNDARY, lambda v: v == "T")
        self.assertLess(pos[0], 200_000)
        with self.assertRaises(mp.UploadRefused) as cm:      # no token at all
            self.run_parse(multipart([]))
        self.assertEqual(cm.exception.status, 403)

    def test_limits(self):
        def one(n):
            return multipart([("_ftoken", "T"), ("pics", ("a.jpg", JPEG + b"y" * (n - len(JPEG)), "image/jpeg"))])
        self.assertEqual(len(self.run_parse(one(mp.MAX_FILE_BYTES))[1]), 1)             # exactly 8 MB is fine
        with self.assertRaises(mp.UploadRefused) as cm:
            self.run_parse(one(mp.MAX_FILE_BYTES + 1))
        self.assertEqual(cm.exception.status, 413)
        six = [("_ftoken", "T")] + [("pics", (f"{i}.png", PNG, "image/png")) for i in range(6)]
        self.assertEqual(len(self.run_parse(multipart(six))[1]), 6)
        with self.assertRaises(mp.UploadRefused) as cm:
            self.run_parse(multipart(six + [("pics", ("7.png", PNG, "image/png"))]))
        self.assertEqual((cm.exception.status, "At most 6"), (413, cm.exception.message[:9]))
        big = [("_ftoken", "T")] + [("pics", (f"{i}.jpg", JPEG + b"y" * 6_400_000, "image/jpeg")) for i in range(4)]
        with self.assertRaises(mp.UploadRefused) as cm:
            self.run_parse(multipart(big))
        self.assertIn("24 MB", cm.exception.message)
        with self.assertRaises(mp.UploadRefused) as cm:
            self.run_parse(multipart([("_ftoken", "T"), ("a", "x" * (mp.MAX_TEXT_BYTES + 1))]))
        self.assertEqual(cm.exception.status, 413)
        with self.assertRaises(mp.UploadRefused) as cm:
            mp.parse(lambda n: b"", mp.MAX_TEXT_BYTES + mp.MAX_TOTAL_BYTES + mp.MAX_PART_HEADER_OVERHEAD + 1, BOUNDARY, lambda v: True)
        self.assertEqual(cm.exception.status, 413)

    def test_malformed_bodies_are_refused_not_crashed(self):
        good = multipart([("_ftoken", "T"), ("a", "x")])
        cases = [good[:-30], good.replace(b"--\r\n", b""), b"", b"no boundary here at all" * 10,
                 multipart([("_ftoken", "T"), ("a", "x")], closing=False),
                 good.replace(b"Content-Disposition: form-data", b"Content-Disposition: attachment"),
                 good.replace(b'name="a"', b'name=""'), good.replace(b"\r\n\r\n", b"\r\nX\r\n\r\n", 1),
                 b"--" + BOUNDARY.encode() + b"\r\n" + b"X-Long: " + b"y" * 20000 + b"\r\n\r\n",
                 good.replace(b'name="a"', b'name="a"\r\nContent-Transfer-Encoding: base64'),
                 b"x" * 20000 + good,
                 multipart([("_ftoken", "T"), ("a", b"\xff\xfe\xfa")])]
        for i, body in enumerate(cases):
            with self.assertRaises(mp.UploadRefused, msg=i) as cm:
                self.run_parse(body)
            self.assertIn(cm.exception.status, (400, 403, 413), i)

    def test_boundary_header(self):
        self.assertEqual(mp.boundary_of('multipart/form-data; boundary=----abc123'), "----abc123")
        self.assertEqual(mp.boundary_of('multipart/form-data; boundary="a b"'), "a b")
        for bad in ("multipart/form-data", "multipart/form-data; boundary=", 'multipart/form-data; boundary="' + "a" * 71 + '"'):
            self.assertIsNone(mp.boundary_of(bad))

    def test_a_boundary_inside_the_data_does_not_end_a_part_unless_it_is_the_whole_delimiter(self):
        tricky = JPEG + b"\r\n--" + BOUNDARY.encode()[:10] + b"zz" + b"\r\n--" + b"\r\n"
        form, files, _ = self.run_parse(multipart([("_ftoken", "T"), ("pics", ("a.jpg", tricky, "image/jpeg"))]))
        self.assertEqual(files[0].data, tricky)

    def test_split_reads_find_a_delimiter_across_chunks(self):
        body = multipart([("_ftoken", "T"), ("pics", ("a.png", PNG + b"z" * 200_000, "image/png")), ("a", "after")])
        for chunk in (1, 7, 100, 4096):
            pos = [0]

            def read(n, chunk=chunk):
                c = body[pos[0]:pos[0] + min(n, chunk)]
                pos[0] += len(c)
                return c
            form, files, left = mp.parse(read, len(body), BOUNDARY, lambda v: v == "T") if chunk > 1 else (None, None, None)
            if chunk > 1:
                self.assertEqual((form, len(files[0].data)), ({"a": ["after"]}, 200_048))


class UploadHttpTests(TempDbCase):
    def setUp(self):
        super().setUp()
        pdir = self.tmp / "plugup"
        pdir.mkdir()
        (pdir / "ftdemo_up_plugin.py").write_text(UPLOAD_PLUGIN)
        (pdir / "ftdemo_plain_plugin.py").write_text(PLAIN_PLUGIN)
        cfg = self.tmp / "plugins.json"
        cfg.write_text(json.dumps([{"mount": "updemo", "label": "Up", "module": "ftdemo_up_plugin", "path": str(pdir)},
                                   {"mount": "plain", "label": "Plain", "module": "ftdemo_plain_plugin", "path": str(pdir)}]))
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
        self.cookie = self.srv.app.sessions.cookie_for(self.session)
        self.addCleanup(lambda: [plugins.sys.modules.pop(n, None) for n in ("ftdemo_up_plugin", "ftdemo_plain_plugin")])

    def req(self, method, path, body=None, headers=None, cookie=True):
        h = {"Host": f"localhost:{self.port}"}
        if cookie:
            h["Cookie"] = f"ftask_session={self.cookie}"
        h.update(headers or {})
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        c.request(method, path, body=body, headers=h)
        r = c.getresponse()
        data = r.read()
        out = (r.status, data, dict(r.getheaders()))
        c.close()
        return out

    def token(self, mount="updemo", session=None):
        st, body, _ = self.req("GET", "/api/form-token", headers={"X-Ftask-Session": session or self.session}, cookie=False)
        self.assertEqual(st, 200, body)
        return json.loads(body)["token"]

    def up(self, parts=None, token=True, origin=True, path="/x/updemo/save", extra=None, cookie=True, body=None, ctype=None):
        parts = list(parts if parts is not None else [("a", "hi")])
        if token is True:
            parts = [("_ftoken", self.token())] + parts
        elif token:
            parts = [("_ftoken", token)] + parts
        h = {"Content-Type": ctype or f"multipart/form-data; boundary={BOUNDARY}"}
        if origin:
            h["Origin"] = f"http://localhost:{self.port}"
        h.update(extra or {})
        st, data, hdr = self.req("POST", path, body if body is not None else multipart(parts), h, cookie=cookie)
        return st, data.decode("utf-8", "replace"), hdr

    def plugin(self):
        return __import__("ftdemo_up_plugin")

    def test_a_planted_cookie_of_the_same_name_does_not_block_a_form_with_files(self):
        planted = {"Cookie": f"ftask_session=junk; ftask_session={self.cookie}"}
        self.assertEqual(self.up([("pics", ("a.jpg", JPEG, "image/jpeg"))], cookie=False, extra=planted)[0], 200)
        self.assertEqual(self.up(token="WRONG", cookie=False, extra=planted)[0], 403)

    def test_a_good_upload_reaches_the_plugin_with_its_files(self):
        st, body, hdr = self.up([("a", "hello é"), ("pics", ("../../etc/passwd.jpg", JPEG, "image/jpeg")), ("pics", ("b.webp", WEBP, "image/webp"))])
        self.assertEqual(st, 200, body)
        sub, form, files = self.plugin().SEEN[-1]
        self.assertEqual(form, {"a": ["hello é"]})
        self.assertNotIn("_ftoken", form)
        self.assertEqual([(f.field, f.kind, len(f.data)) for f in files], [("pics", "jpeg", len(JPEG)), ("pics", "webp", len(WEBP))])
        self.assertNotIn("filename", body)                       # the browser's file name is not passed on
        self.assertNotIn("passwd", body)
        self.assertRegex(hdr["Content-Security-Policy"], r"script-src 'nonce-[^' ]+'$")          # the board's sign-out script, never the plugin's own
        self.assertEqual(hdr["Cache-Control"], "no-store")

    def test_no_files_is_an_ordinary_post_to_a_file_sub_path(self):
        st, body, _ = self.up([("a", "x"), ("pics", ("", b"", "application/octet-stream"))])
        self.assertEqual(st, 200)
        self.assertEqual(self.plugin().SEEN[-1][2], [])

    def test_every_safety_gate_applies_to_a_multipart_post(self):
        tok = self.token()
        pic = [("pics", ("a.jpg", JPEG, "image/jpeg"))]
        self.assertEqual(self.up(pic, token=False)[0], 403)                                    # no token at all
        self.assertEqual(self.up(pic, token="0" * 64)[0], 403)
        self.assertEqual(self.up(pic, token=tok, origin=False)[0], 403)                         # no Origin, no Referer
        self.assertEqual(self.up(pic, token=tok, extra={"Origin": "https://evil.example"})[0], 403)
        self.assertEqual(self.up(pic, token=tok, extra={"Origin": "null"})[0], 403)
        self.assertEqual(self.up(pic, token=tok, extra={"Sec-Fetch-Site": "cross-site"})[0], 403)
        self.assertEqual(self.up(pic, token=tok, extra={"Host": "evil.example"})[0], 403)
        self.assertEqual(self.up(pic, token=tok, cookie=False)[0], 401)
        self.assertEqual(self.up(pic, token=tok, cookie=False, extra={"X-Ftask-Session": self.session})[0], 401)
        self.assertEqual(self.up(pic, token=tok, extra={"Cookie": f"ftask_session={self.cookie}; ftask_stream=1"})[0], 403)
        other = self.srv.app.sessions.create()
        foreign = self.token(session=other)
        self.assertEqual(self.up(pic, token=foreign)[0], 403)                                   # another session's token
        self.assertEqual(self.up(pic, token=tok, origin=False, extra={"Referer": f"http://localhost:{self.port}/x/updemo"})[0], 200)
        self.assertEqual(len(self.plugin().SEEN), 1)                                            # only the one good request got through

    def test_token_not_first_is_refused_before_the_files(self):
        body = multipart([("pics", ("a.jpg", JPEG, "image/jpeg")), ("_ftoken", self.token())])
        st, text, _ = self.up(body=body)
        self.assertEqual(st, 403)
        self.assertEqual(self.plugin().SEEN, [])

    def test_limits_and_types_are_refused_with_a_plain_message_and_the_board_lives(self):
        def pics(n, size=len(JPEG)):
            return [("pics", (f"{i}.jpg", JPEG + b"y" * (size - len(JPEG)), "image/jpeg")) for i in range(n)]
        st, text, _ = self.up(pics(7))
        self.assertEqual((st, "At most 6 pictures" in text), (413, True))
        st, text, _ = self.up(pics(1, 8 * 1024 * 1024 + 1))
        self.assertEqual((st, "8 MB" in text), (413, True))
        st, text, _ = self.up(pics(4, int(6.1 * 1024 * 1024)))
        self.assertEqual((st, "24 MB" in text), (413, True))
        st, text, _ = self.up([("pics", ("a.jpg", b"<html><script>alert(1)</script>", "image/jpeg"))])
        self.assertEqual((st, "JPEG, PNG, WebP or GIF" in text), (415, True))
        st, text, _ = self.up([("pics", ("a.svg", b"<svg onload=alert(1)/>", "image/svg+xml"))])
        self.assertEqual(st, 415)
        st, text, _ = self.up(body=b"x" * (mp.MAX_TEXT_BYTES + mp.MAX_TOTAL_BYTES + mp.MAX_PART_HEADER_OVERHEAD + 10))
        self.assertEqual(st, 413)
        self.assertEqual(self.plugin().SEEN, [])
        self.assertEqual(self.req("GET", "/")[0], 200)
        self.assertEqual(self.up(pics(6))[0], 200)

    def test_malformed_multipart_is_a_clean_refusal(self):
        for body in (b"junk", multipart([("a", "x")], closing=False), multipart([("_ftoken", self.token())])[:-10]):
            st, text, _ = self.up(body=body)
            self.assertIn(st, (400, 403), text)
            self.assertNotIn("Traceback", text)
        st, _, _ = self.up(ctype="multipart/form-data")                                          # no boundary
        self.assertEqual(st, 400)
        self.assertEqual(self.req("GET", "/")[0], 200)

    def test_a_plugin_that_did_not_ask_for_files_still_refuses_multipart(self):
        self.assertEqual(self.up(path="/x/plain/save")[0], 415)
        self.assertEqual(self.up(path="/x/updemo/other")[0], 415)                                 # a sub-path not in FILE_POSTS
        self.assertEqual(self.up(path="/x/nope/save")[0], 415)
        # and its ordinary form post is untouched (two-argument board_post)
        tok = self.token("plain")
        from urllib.parse import urlencode
        st, text, _ = self.req("POST", "/x/plain/save", urlencode({"_ftoken": tok, "a": "b"}), {
            "Content-Type": "application/x-www-form-urlencoded", "Origin": f"http://localhost:{self.port}"})
        self.assertEqual(st, 200)
        # and an ordinary form post to the file plugin works with an empty file list
        st, text, _ = self.req("POST", "/x/updemo/save", urlencode({"_ftoken": self.token(), "a": "b"}), {
            "Content-Type": "application/x-www-form-urlencoded", "Origin": f"http://localhost:{self.port}"})
        self.assertEqual(st, 200)
        self.assertIsNone(self.plugin().SEEN[-1][2])

    def test_a_failing_plugin_gives_a_short_page(self):
        st, text, _ = self.up(path="/x/updemo/boom")
        self.assertEqual(st, 415)                                                                # not a FILE_POSTS path
        mod = self.plugin()
        mod.FILE_POSTS = ("/save", "/boom")
        st, text, _ = self.up(path="/x/updemo/boom", parts=[("pics", ("a.jpg", JPEG, "image/jpeg"))])
        self.assertEqual(st, 502)
        self.assertNotIn("secret detail", text)
        self.assertEqual(self.req("GET", "/")[0], 200)

    def test_a_plugin_picture_is_served_to_the_signed_in_session_only(self):
        st, data, hdr = self.req("GET", "/x/updemo/pic.png")
        self.assertEqual(st, 200)
        self.assertEqual(data, b"\x89PNG\r\n\x1a\nDATA")
        self.assertEqual(hdr["Content-Type"], "image/png")
        self.assertIn("attachment", hdr["Content-Disposition"])
        self.assertIn('filename="my_pic__1_.png"', hdr["Content-Disposition"])
        self.assertEqual(hdr["X-Content-Type-Options"], "nosniff")
        self.assertEqual(hdr["Cache-Control"], "no-store")
        self.assertIn("sandbox", hdr["Content-Security-Policy"])
        st, data, hdr = self.req("GET", "/x/updemo/pic.png?inline=1")
        self.assertTrue(hdr["Content-Disposition"].startswith("inline"))
        self.assertEqual(self.req("GET", "/x/updemo/pic.png", cookie=False)[0], 401)
        self.assertEqual(self.req("GET", "/x/updemo/pic.png", headers={"Cookie": f"ftask_session={self.cookie}; ftask_stream=1"})[0], 403)
        st, data, hdr = self.req("GET", "/x/updemo/evil")                                         # a plugin may not hand out script as a file
        self.assertEqual(st, 502)
        self.assertNotIn(b"alert(1)", data)
        st, data, hdr = self.req("GET", "/x/updemo/page.html")                                    # a built page: its own styles, never a script
        self.assertEqual(st, 200)
        self.assertTrue(hdr["Content-Type"].startswith("text/html"))
        self.assertEqual(hdr["Content-Security-Policy"], plugins.FILE_HTML_CSP)
        self.assertNotIn("script-src", hdr["Content-Security-Policy"])
        self.assertIn("default-src 'none'", hdr["Content-Security-Policy"])
        self.assertIn("noindex", hdr["X-Robots-Tag"])
        self.assertEqual(hdr["Cache-Control"], "no-store")
        self.assertNotIn("Content-Disposition", hdr)
        self.assertEqual(self.req("GET", "/x/updemo/page.html", cookie=False)[0], 401)
        self.assertEqual(self.req("GET", "/x/updemo/page.html", headers={"Cookie": f"ftask_session={self.cookie}; ftask_stream=1"})[0], 403)
        st, data, hdr = self.req("GET", "/x/updemo/s.css")
        self.assertEqual((st, hdr["Content-Type"]), (200, "text/css"))
        self.assertTrue(hdr["Content-Disposition"].startswith("inline"))
        st, data, _ = self.req("GET", "/x/updemo/boom-file")
        self.assertEqual(st, 502)
        self.assertNotIn(b"secret detail", data)
        self.assertEqual(self.req("GET", "/x/updemo")[0], 200)                                    # pages are unaffected
        self.assertEqual(self.req("GET", "/x/plain")[0], 200)


if __name__ == "__main__":
    unittest.main()
