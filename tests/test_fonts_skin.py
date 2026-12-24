"""The board's own typefaces and the shared look of plugin pages.

Fonts are served from ftask/fonts to anyone (they hold no task text, and the sign-in dialog is drawn in them),
cached for a year, and only for plain file names in that folder. Plugin pages get the board's colours and fonts added
just before </head>; their CSP allows fonts from the board itself."""
import http.client
import threading

from helpers import TempDbCase
from ftask import plugins as pl
from ftask import server


class FontTests(TempDbCase):
    def setUp(self):
        super().setUp()
        self.srv = server.make_server(self.db, "127.0.0.1", 0)
        self.srv.quiet = True
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (self.srv.shutdown(), self.srv.server_close()))

    def get(self, path):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        c.request("GET", path, headers={"Host": f"localhost:{self.port}"})
        r = c.getresponse()
        raw = r.read()
        c.close()
        return r, raw

    def test_every_font_the_page_names_is_served_without_a_session_and_cached(self):
        page = server.UI_PATH.read_text(encoding="utf-8") + pl.SKIN
        names = sorted(set(__import__("re").findall(r"/fonts/([a-z0-9-]+\.woff2)", page)))
        self.assertGreaterEqual(len(names), 4)
        for n in names:
            with self.subTest(font=n):
                r, raw = self.get("/fonts/" + n)
                self.assertEqual(r.status, 200)
                self.assertEqual(r.getheader("Content-Type"), "font/woff2")
                self.assertIn("max-age=31536000", r.getheader("Cache-Control"))
                self.assertEqual(raw[:4], b"wOF2")

    def test_unknown_or_crafted_font_paths_are_refused(self):
        for p in ("/fonts/nope.woff2", "/fonts/../ui.html", "/fonts/%2e%2e%2fui.html", "/fonts/OFL-mona-sans.txt", "/fonts/"):
            with self.subTest(path=p):
                r, raw = self.get(p)
                self.assertIn(r.status, (401, 404))
                self.assertNotIn(b"<script", raw)

    def test_the_page_allows_its_own_fonts_and_nothing_else(self):
        r, _ = self.get("/")
        csp = r.getheader("Content-Security-Policy")
        self.assertIn("font-src 'self'", csp)
        self.assertIn("default-src 'none'", csp)

    def test_licences_sit_beside_the_fonts(self):
        d = server.FONTS_DIR
        for lic in ("OFL-instrument-sans.txt", "OFL-mona-sans.txt", "OFL-atkinson.txt"):
            self.assertIn("SIL Open Font License", (d / lic).read_text(encoding="utf-8"), lic)


class SkinTests(TempDbCase):
    def test_skin_goes_just_before_the_head_closes_and_leaves_a_headless_page_alone(self):
        page = "<html><head><style>a{}</style></head><body>x</body></html>"
        out = pl.skin(page)
        self.assertLess(out.index("a{}"), out.index("Instrument Sans"))
        self.assertTrue(out.endswith("</head><body>x</body></html>"))
        self.assertEqual(pl.skin("<p>no head</p>"), "<p>no head</p>")

    def test_plugin_pages_may_load_the_boards_fonts(self):
        self.assertIn("font-src 'self'", pl.CSP)

    def test_error_and_sign_in_pages_carry_the_look(self):
        self.assertIn("Instrument Sans", pl.error_page("T", "x"))
        self.assertIn(b"Instrument Sans", server.sign_in_page("/x/ask"))
        self.assertIn(b"Sign in", server.sign_in_page("/x/ask"))
