"""Default and proceed in a real headless Chrome: a notice shows "Done for you" and an
Undo button that sends the agent a message; a do task shows what the agent tried. Skipped without Chrome."""
import json
import threading
import unittest

import helpers  # noqa: F401
from ftask import server
from chromecase import CHROME, ChromeCase


@unittest.skipUnless(CHROME, "Chrome is not installed")
class NoticeUiTests(ChromeCase):
    def setUp(self):
        super().setUp()
        self.srv = server.make_server(self.db, "127.0.0.1", 0)
        self.srv.quiet = True
        self.bport = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (self.srv.shutdown(), self.srv.server_close()))
        self.store = self.srv.app.store
        self.notice = self.store.upsert({"project": "Shop", "title": "Done for you: picked the blue icon", "key": "n",
                                         "kind": "notice", "why": "Reversible, no spend."}, actor="shop/claude")["task"]
        self.store.upsert({"project": "Shop", "title": "Click Publish in the console", "key": "d", "kind": "console",
                           "tried": "The API has no publish call for this app"}, actor="shop/claude")

    def open_board(self, hash_):
        self.tab = self.new_tab("about:blank")
        self.tab.call("Page.enable")
        self.tab.call("Page.addScriptToEvaluateOnNewDocument",
                      source=f"sessionStorage.setItem('ftask_session', {json.dumps(self.srv.app.sessions.create())});")
        self.tab.call("Page.navigate", url=f"http://localhost:{self.bport}/{hash_}")
        self.until(self.tab, "document.readyState==='complete' && document.querySelectorAll('#detail-body article.card').length >= 1")

    def test_tried_is_shown_on_the_card(self):
        self.open_board("#task=d")
        self.assertIn("What the agent tried: The API has no publish call",
                      self.ev(self.tab, "document.querySelector('article.card p.tried').textContent"))

    def test_notice_undo_sends_a_message(self):
        self.open_board("#view=done&task=n")
        self.assertIn("Done for you.", self.ev(self.tab, "document.querySelector('article.card').textContent"))
        self.ev(self.tab, "[...document.querySelectorAll('article.card button')].find(b => b.textContent === 'Undo this').click(); true")
        self.until(self.tab, "true")
        from helpers import eventually
        eventually(lambda: any(e["kind"] == "message" for e in self.store.task_events(self.notice["id"])))
        msg = [e for e in self.store.task_events(self.notice["id"]) if e["kind"] == "message"][0]
        self.assertEqual((msg["actor"], msg["detail"]["text"]), ("founder", "Undo this, please."))

    def test_the_done_message_does_not_cover_mark_done(self):
        self.store.upsert({"project": "Shop", "title": "A long one", "key": "long", "kind": "read",
                           "steps": [f"Step {i}" for i in range(30)]}, actor="shop/claude")   # long, so the button bar is stuck to the bottom
        self.open_board("#task=long")
        for w, h in ((390, 844), (844, 390), (820, 1180), (1280, 800)):
            self.tab.call("Emulation.setDeviceMetricsOverride", width=w, height=h, deviceScaleFactor=1, mobile=False)
            gap = self.ev(self.tab, """(async () => {
                const m = document.getElementById('toast'); m.hidden = false;
                m.textContent = 'Marked done. The agent has been told. Here is the next one.';
                await new Promise(r => setTimeout(r, 600));
                const b = [...document.querySelectorAll('article.card .actions button')].find(b => b.textContent === 'Mark done');
                return b.getBoundingClientRect().top - m.getBoundingClientRect().bottom; })()""")
            self.assertGreaterEqual(gap, 0, f"{w}x{h}: the message covers Mark done")
