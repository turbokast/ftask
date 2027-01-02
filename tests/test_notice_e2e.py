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
                      source=f"localStorage.setItem('ftask_session', {json.dumps(self.srv.app.sessions.create())});")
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
                const r = m.getBoundingClientRect(), side = document.querySelector('article.card').getBoundingClientRect().left;
                return Math.max(b.getBoundingClientRect().top - r.bottom, r.left >= 0 && side - r.right); })()""")      # above it, or over the list beside the card
            self.assertGreaterEqual(gap, 0, f"{w}x{h}: the message covers Mark done")

    def titles(self):
        return self.ev(self.tab, "document.querySelector('article.card h3').textContent")

    def key(self, k, code):
        for kind in ("keyDown", "keyUp"):
            self.tab.call("Input.dispatchKeyEvent", type=kind, key=k, windowsVirtualKeyCode=code)

    def test_next_goes_on_from_a_done_for_you_card(self):
        """Found in real use: opening it marked it as seen, it went to the end of the list, and Next found nothing after it."""
        self.store.upsert({"project": "Shop", "title": "Done for you: moved the order", "key": "n2", "kind": "notice", "why": "Closed on Friday."}, actor="shop/claude")
        self.open_board("#task=n")
        self.assertEqual(self.titles(), "Done for you: picked the blue icon")
        self.assertIn("1 of 3", self.ev(self.tab, "document.querySelector('.pager').textContent"))
        self.key("j", 74)
        self.until(self.tab, "document.querySelector('article.card h3').textContent === 'Done for you: moved the order'")
        self.ev(self.tab, "document.getElementById('pg-next').click(); true")
        self.until(self.tab, "document.querySelector('article.card h3').textContent === 'Click Publish in the console'")

    def search(self, words):
        self.ev(self.tab, f"(() => {{ const q = document.getElementById('q'); q.value = {json.dumps(words)}; q.dispatchEvent(new Event('input')); return true; }})()")

    def test_a_search_without_a_match_says_so_and_where_it_is(self):
        """Found in real use: beside 'No matches' stood 'All clear. Nothing needs you right now', with tasks open."""
        self.store.upsert({"project": "Shop", "title": "The floor size", "key": "w", "waiting_on": "the hall"}, actor="shop/claude")
        self.open_board("#task=d")
        self.ev(self.tab, "location.hash = 'view=todo'; true")
        big = "document.getElementById('de-big').textContent"
        self.search("zebra")
        self.until(self.tab, big + " === 'No matches' && document.getElementById('empty').textContent.includes('matches \u201czebra\u201d.')")
        self.assertTrue(self.ev(self.tab, "document.getElementById('notice-hidden').hidden"))      # none of the cards it speaks of is in the list
        self.assertNotIn("See ", self.ev(self.tab, "document.getElementById('empty').textContent"))
        self.ev(self.tab, "document.querySelector('#list, #empty') && (location.hash = 'view=todo&task=d'); true")
        self.search("")
        self.until(self.tab, "document.querySelectorAll('#detail-body article.card').length === 1 && !document.getElementById('q').value")
        self.search("zebra")                                      # with a task open too: it is not 'the last one in To do'
        self.until(self.tab, "!document.querySelector('#detail-body article.card') && " + big + " === 'No matches'")
        self.assertNotIn("last one", self.ev(self.tab, "document.getElementById('toast').hidden ? '' : document.getElementById('toast').textContent"))
        self.search("publish")
        self.until(self.tab, big + " === '1 match'")
        self.search("floor")
        self.until(self.tab, "document.getElementById('empty').textContent.includes('matches \u201cfloor\u201d, but 1 task in Waiting does.')")
        self.ev(self.tab, "[...document.querySelectorAll('#empty button')].find(b => b.textContent === 'See it in Waiting').click(); true")
        self.until(self.tab, "location.hash.includes('waiting') && document.getElementById('list').textContent.includes('The floor size')")

    def test_nothing_is_listening_goes_when_the_agent_has_answered(self):
        self.open_board("#task=d")
        said = "document.querySelector('.chat .save-state').textContent"
        for answer in (lambda: self.store.add_reply("d", "Yes.", actor="shop/claude"), lambda: self.store.add_handled("d", "Done it", actor="shop/claude")):
            self.ev(self.tab, "(() => { const c = document.querySelector('.chat textarea'); c.focus(); c.value = 'Is it the blue one?'; c.dispatchEvent(new Event('input', { bubbles: true }));"
                              " document.querySelector('.chat .chat-row button').click(); return true; })()")
            self.until(self.tab, said + ".startsWith('Saved. Nothing is listening yet')")
            answer()
            self.until(self.tab, said + " === ''")
