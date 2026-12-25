"""Plugin pages (ftask/plugins.py): read-only HTML from another local tool, inside the board."""
import http.client
import json
import os
import threading
from pathlib import Path

from ftask import plugins, server

from helpers import TempDbCase

PLUGIN = '''
def board_page(sub, query):
    if sub == "/boom":
        raise ValueError("secret detail /home/x")
    q = query.get("q", [""])[0]
    return 200, "<!doctype html><title>Demo</title><p>demo page sub=%s q=%s</p>" % (sub, q)
'''


class PluginPageTests(TempDbCase):
    def setUp(self):
        super().setUp()
        pdir = self.tmp / "plugpkg"
        pdir.mkdir()
        (pdir / "ftdemo_plugin_x.py").write_text(PLUGIN)
        cfg = self.tmp / "plugins.json"
        cfg.write_text(json.dumps([
            {"mount": "calls", "label": "Calls <&>", "module": "ftdemo_plugin_x", "path": str(pdir)},
            {"mount": "Bad Mount", "label": "x", "module": "m"},
            {"mount": "gone", "label": "Gone", "module": "no_such_module_ftx", "path": str(pdir)},
        ]))
        old = os.environ.get("FTASK_PLUGINS_FILE")
        os.environ["FTASK_PLUGINS_FILE"] = str(cfg)
        self.addCleanup(lambda: os.environ.pop("FTASK_PLUGINS_FILE") if old is None else os.environ.__setitem__("FTASK_PLUGINS_FILE", old))
        self.srv = server.make_server(self.db, "127.0.0.1", 0)
        self.srv.quiet = True
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (self.srv.shutdown(), self.srv.server_close()))
        self.sign_in()  # reading the board needs the human's sign-in

    def get(self, path, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        h = {"Host": f"localhost:{self.port}"}
        h.update(headers or {})
        c.request("GET", path, headers=h)
        r = c.getresponse()
        body = r.read().decode()
        hdrs = dict(r.getheaders())
        c.close()
        return r.status, body, hdrs

    def test_page_is_served_with_a_no_script_csp(self):
        st, body, h = self.get("/x/calls/today?q=hi")
        self.assertEqual(st, 200)
        self.assertIn("demo page sub=/today q=hi", body)
        csp = h["Content-Security-Policy"]
        self.assertIn("default-src 'none'", csp)
        self.assertRegex(csp, r"script-src 'nonce-[^' ]+'$")          # the board's sign-out script, never the plugin's own
        self.assertEqual(h["X-Frame-Options"], "DENY")

    def test_streaming_mode_hides_it(self):
        for hdrs, path in (({"Cookie": "ftask_stream=1"}, "/x/calls"), ({}, "/x/calls?stream=1")):
            st, body, _ = self.get(path, hdrs)
            self.assertEqual(st, 403)
            self.assertNotIn("demo page", body)
            self.assertIn("streaming", body)

    def test_unknown_bad_and_broken_plugins(self):
        self.assertEqual(self.get("/x/nope")[0], 404)
        self.assertEqual(self.get("/x/Bad")[0], 404)       # never matched: the route only takes [a-z0-9-] mounts
        st, body, _ = self.get("/x/gone")
        self.assertEqual(st, 502)
        self.assertNotIn("Traceback", body)
        st, body, _ = self.get("/x/calls/boom")
        self.assertEqual(st, 502)
        self.assertNotIn("secret detail", body)
        self.assertEqual(self.get("/")[0], 200)              # the board itself is fine

    def test_nav_link_is_escaped_and_bad_entries_are_reported(self):
        body = self.get("/")[1]
        self.assertIn('<a href="/x/calls" class="plugin-link" id="tab-x-calls">Calls &lt;&amp;&gt;</a>', body)
        self.assertNotIn("__PLUGINS__", body)
        self.assertTrue(any("needs mount" in e for e in self.srv.app.plugins.errors))

    def test_no_config_means_no_links_and_no_pages(self):
        p = plugins.Plugins(Path(self.tmp / "missing.json"))
        self.assertEqual(p.nav_html(), "")
        self.assertEqual(p.page("calls", "", {})[0], 404)


class PluginReloadTests(TempDbCase):
    def test_a_changed_file_in_the_plugin_package_is_picked_up_without_a_restart(self):
        root = self.tmp / "plugroot"
        pkg = root / "ftdemo_pkg_y"
        pkg.mkdir(parents=True)
        (pkg / "__init__.py").write_text("")
        (pkg / "helper.py").write_text("WORD = 'first'\n")
        (pkg / "view.py").write_text("from . import helper\n\ndef board_page(sub, query):\n    return 200, 'word=' + helper.WORD\n")
        cfg = self.tmp / "plugins-reload.json"
        cfg.write_text(json.dumps([{"mount": "demo", "label": "Demo", "module": "ftdemo_pkg_y.view", "path": str(root)}]))
        p = plugins.Plugins(cfg)
        self.addCleanup(lambda: [plugins.sys.modules.pop(n) for n in list(plugins.sys.modules) if n.startswith("ftdemo_pkg_y")])
        self.assertEqual(p.page("demo", "", {}), (200, "word=first"))
        self.assertEqual(p.page("demo", "", {}), (200, "word=first"))
        # a dependency (not the entry module) changes on disk
        (pkg / "helper.py").write_text("WORD = 'second'\n")
        st = (pkg / "helper.py").stat()
        os.utime(pkg / "helper.py", ns=(st.st_atime_ns, st.st_mtime_ns + 2_000_000_000))
        self.assertEqual(p.page("demo", "", {}), (200, "word=second"))

    def test_a_path_is_counted_from_the_file_and_may_start_at_home(self):
        (self.tmp / "addons").mkdir()
        cfg = self.tmp / "own.json"
        cfg.write_text(json.dumps([{"mount": "a", "label": "A", "module": "m", "path": "addons"}, {"mount": "b", "label": "B", "module": "m", "path": "~"},
                                   {"mount": "c", "label": "C", "module": "m", "path": "gone"}, {"mount": "ask", "label": "Q", "module": "m"}]))
        p = plugins.Plugins(cfg)
        self.assertEqual({k: Path(v["path"]) for k, v in p.items.items()}, {"a": self.tmp / "addons", "b": Path.home()})
        self.assertEqual(len(p.errors), 2)          # no such folder; and "ask" is the board's own page

    def test_a_page_that_runs_ftask_reads_the_board_named_with_db(self):
        from unittest import mock
        from ftask import cli
        other = str(self.tmp / "other" / "tasks.db")
        with mock.patch.dict(os.environ), mock.patch.object(server, "serve", lambda path, *a, **k: 0):
            cli.main(["--db", other, "serve"])
            self.assertEqual(os.environ["FTASK_DB"], other)
