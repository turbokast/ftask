"""Plugin pages in the board's frame: the board's theme and navigation around every plugin page."""
import http.client
import json
import threading

from helpers import TempDbCase
from ftask import frame, server

PAGE = ('<!doctype html><html><head><title>Money - Calls</title><style>table{min-width:560px}</style></head>'
        '<body><main><div class="top"><a href="/">&larr; Board</a></div><h1>Money</h1>'
        '<table><tr><th>Source</th><th>Amount</th></tr><tr><td>Studio</td><td class="n">£249</td></tr></table></main></body></html>')
PLUGINS = [{"mount": "calls", "label": "Calls"}, {"mount": "clients", "label": "Clients"}]


class FrameTests(TempDbCase):
    def test_the_page_is_put_in_the_boards_shell_with_its_tab_current(self):
        out = frame.frame(PAGE, "calls", PLUGINS, "/x/calls/money")
        self.assertIn('<header class="pf-side">', out)
        self.assertIn('<a href="/x/calls" aria-current="page" class="pf-plugin">', out)
        self.assertIn('<a href="/x/clients" class="pf-plugin">', out)
        self.assertIn('href="/#view=todo"', out)
        self.assertIn("<title>Money - Calls</title>", out)
        self.assertIn("table{min-width:560px}", out)                     # the plugin's own CSS is kept
        self.assertLess(out.index("table{min-width:560px}"), out.index(".pf-main table"))   # and the board's comes after it
        self.assertIn("--paper:", out)                                    # the shared theme
        self.assertNotIn("<script", out)                                  # plugin pages run no script

    def test_table_cells_carry_their_column_name_for_the_phone(self):
        out = frame.frame(PAGE, "calls", PLUGINS)
        self.assertIn('<table class="pf-cards"', out)
        self.assertIn('<td data-label="Source">Studio</td>', out)
        self.assertIn('<td data-label="Amount" class="n">£249</td>', out)

    def test_a_fragment_is_left_alone(self):
        self.assertEqual(frame.frame("<p>no body</p>", "calls", PLUGINS), "<p>no body</p>")

    def test_labels_are_escaped(self):
        out = frame.label_cells('<table><tr><th>A "q" &amp; <b>b</b></th></tr><tr><td>x</td></tr></table>')
        self.assertIn('data-label="A &quot;q&quot; &amp; b"', out)

    def test_the_board_page_and_frame_share_one_theme(self):
        ui = server.load_ui()
        self.assertNotIn("/*__THEME__*/", ui)
        self.assertIn(frame.THEME_PATH.read_text(encoding="utf-8").splitlines()[3], ui)

    def test_served_plugin_pages_come_framed(self):
        cfg = self.tmp / "plugins.json"
        mod = self.tmp / "fakeplug"
        mod.mkdir()
        (mod / "__init__.py").write_text("")
        (mod / "view.py").write_text("def board_page(sub, query):\n    return 200, " + repr(PAGE) + "\n")
        cfg.write_text(json.dumps([{"mount": "calls", "label": "Calls", "module": "fakeplug.view", "path": str(self.tmp)}]))
        import os
        os.environ["FTASK_PLUGINS_FILE"] = str(cfg)
        self.addCleanup(os.environ.pop, "FTASK_PLUGINS_FILE", None)
        srv = server.make_server(self.db, "127.0.0.1", 0)
        srv.quiet = True
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (srv.shutdown(), srv.server_close()))
        self.srv = srv
        self.sign_in()
        c = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=10)
        c.request("GET", "/x/calls/money", headers={"Host": f"localhost:{srv.server_address[1]}"})
        r = c.getresponse(); body = r.read().decode(); c.close()
        self.assertEqual(r.status, 200, body[:300])
        self.assertIn('class="pf-side"', body)
        self.assertIn('aria-current="page"', body)
