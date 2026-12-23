"""Form tokens in a real headless Chrome: the human signs in on the board, opens
the Ask page in the same tab and sends an ask; the page carries no token, the board's script fetches it with the tab's
session. A tab with only the cookie (what another local server could replay) can read the page but cannot send.
Skipped without Chrome."""
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path

import helpers  # noqa: F401
from ftask import ask, auth, server
from chromecase import CHROME, ChromeCase

PASSPHRASE = "correct horse battery staple"


@unittest.skipUnless(CHROME, "Chrome is not installed")
class FormTokenUiTests(ChromeCase):
    def setUp(self):
        super().setUp()
        auth_dir = Path(tempfile.mkdtemp(dir=self.tmp))
        auth.PATH_OVERRIDE = auth_dir / "founder-auth.json"
        self.addCleanup(lambda: setattr(auth, "PATH_OVERRIDE", None))
        auth.store_passphrase(PASSPHRASE)
        self.srv = server.make_server(self.db, "127.0.0.1", 0)
        self.srv.quiet = True
        self.bport = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (self.srv.shutdown(), self.srv.server_close()))
        self.store = self.srv.app.store
        self.base = f"http://localhost:{self.bport}"

    def sign_in(self, tab):
        tab.call("Page.enable")
        tab.call("Page.navigate", url=self.base + "/")
        self.until(tab, "document.getElementById('signin') && document.getElementById('signin').open")
        self.ev(tab, "document.getElementById('signin-pass').value = %s; document.getElementById('signin-form').requestSubmit(); true"
                % json.dumps(PASSPHRASE))
        self.until(tab, "!!sessionStorage.getItem('ftask_session') && !document.getElementById('signin').open")

    def go(self, tab, path, ready):
        tab.call("Page.navigate", url=self.base + path)
        self.until(tab, "document.readyState === 'complete' && " + ready)

    def test_signed_in_tab_sends_an_ask_through_the_form(self):
        tab = self.new_tab("about:blank")
        self.sign_in(tab)
        self.go(tab, "/x/ask", "!!document.querySelector('textarea[name=text]')")
        # the page as served carries no token (fetched with the cookie only); the script puts this session's token in the field
        served = self.ev(tab, "fetch('/x/ask', {credentials: 'same-origin'}).then(r => r.text())")
        self.assertIn('name="_ftoken" value=""', served)
        self.until(tab, "/^[0-9a-f]{64}$/.test(document.querySelector('input[name=_ftoken]').value)")
        self.ev(tab, "document.querySelector('textarea[name=text]').value = 'Is the release notes page ready?';"
                     "document.querySelector('form[data-draft=new]').requestSubmit(); true")
        self.until(tab, "/^\\/x\\/ask\\/[A-Za-z0-9]+$/.test(location.pathname)")   # the thread of the new ask
        asks = self.store.asks(ask.key_prefix())
        self.assertEqual(len(asks), 1)
        self.assertIn("release notes page", json.dumps(asks[0]))
        # a second message on the thread page goes through its own form the same way
        self.until(tab, "!!document.querySelector('form.reply-form textarea[name=text]')")
        self.ev(tab, "document.querySelector('form.reply-form textarea[name=text]').value = 'And the screenshots too.';"
                     "document.querySelector('form.reply-form').requestSubmit(); true")
        from helpers import eventually
        eventually(lambda: "screenshots too" in json.dumps(self.store.task_events(asks[0]["id"])))

    def test_opening_a_thread_marks_a_new_reply_read(self):
        tab = self.new_tab("about:blank")
        self.sign_in(tab)
        t = ask.create(self.store, "Has the parcel come?", "")
        self.store.add_reply(t["id"], "It came this morning.", actor="work/agent")
        self.assertEqual(self.store.asks_unread(ask.key_prefix()), 1)
        self.go(tab, "/x/ask/" + t["id"], "!!document.querySelector('.is-new')")
        from helpers import eventually
        eventually(lambda: self.store.asks_unread(ask.key_prefix()) == 0)   # read() waited for the form token

    def test_a_second_tab_gets_the_session_from_the_open_one_and_a_lone_tab_asks(self):
        """The cookie no longer reads the list, so without the hand-over the human would type the passphrase in every new tab."""
        self.store.upsert({"project": "P", "title": "Water the lemon tree", "key": "lemon"}, actor="agent")
        first = self.new_tab("about:blank")
        self.sign_in(first)
        self.until(first, "document.body.innerText.includes('Water the lemon tree')")
        second = self.new_tab("about:blank")
        second.call("Page.enable")
        self.go(second, "/", "document.body.innerText.includes('Water the lemon tree')")
        self.assertFalse(self.ev(second, "document.getElementById('signin').open"))
        self.go(second, "/?stream=1", "document.body.innerText.includes('Water the lemon tree')")      # on air: the list comes by fetch
        # a page on another port of localhost, with a channel of the same name, hears nothing and gets nothing
        other = server.make_server(self.db, "127.0.0.1", 0)
        other.quiet = True
        threading.Thread(target=other.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (other.shutdown(), other.server_close()))
        third = self.new_tab("about:blank")
        third.call("Page.enable")
        third.call("Page.navigate", url=f"http://localhost:{other.server_address[1]}/")
        self.until(third, "document.getElementById('signin') && document.getElementById('signin').open")
        self.assertEqual(self.ev(third, "sessionStorage.getItem('ftask_session')"), None)
        # nobody left to ask: the sign-in
        for t in (first, second):
            t.call("Page.navigate", url="about:blank")
        lone = self.new_tab("about:blank")
        lone.call("Page.enable")
        self.go(lone, "/", "document.getElementById('signin') && document.getElementById('signin').open")
        self.assertNotIn("lemon tree", self.ev(lone, "document.body.innerText"))

    def test_signing_out_does_not_take_another_tabs_session(self):
        first, other = self.new_tab("about:blank"), self.new_tab("about:blank")
        self.sign_in(other)
        self.sign_in_again = self.srv.app.sessions.create()
        first.call("Page.enable")
        self.go(first, "/", "!!sessionStorage.getItem('ftask_session')")
        self.ev(other, "sessionStorage.setItem('ftask_session', %s); true" % json.dumps(self.sign_in_again))
        self.ev(first, "window.confirm = () => true; document.getElementById('sign-out').click(); true")
        self.until(first, "document.readyState === 'complete' && document.getElementById('signin') && document.getElementById('signin').open")
        time.sleep(1)
        self.assertEqual(self.ev(first, "sessionStorage.getItem('ftask_session')"), None)

    def test_after_a_restart_one_sign_in_serves_every_tab_and_dead_tabs_offer_nothing(self):
        """An old tab holds a dead session after a restart: offering it sent a new tab round in circles."""
        self.store.upsert({"project": "P", "title": "Water the lemon tree", "key": "lemon"}, actor="agent")
        dialog = "document.getElementById('signin') && document.getElementById('signin').open"
        old = self.new_tab("about:blank")
        self.sign_in(old)
        self.until(old, "document.body.innerText.includes('Water the lemon tree')")
        self.srv.app.sessions = auth.Sessions(generation=auth.generation)      # what a restart does
        asked = []
        plain = server.Handler._get

        def counting(h, path, query):
            asked.append(path) if path == "/api/session" else None
            return plain(h, path, query)
        server.Handler._get = counting
        self.addCleanup(lambda: setattr(server.Handler, "_get", plain))
        new = self.new_tab("about:blank")
        new.call("Page.enable")
        new.call("Page.navigate", url=self.base + "/")
        self.until(new, dialog)
        time.sleep(1)
        self.assertLess(len(asked), 8)
        waiting = self.new_tab("about:blank")
        waiting.call("Page.enable")
        waiting.call("Page.navigate", url=self.base + "/")
        self.until(waiting, dialog)
        self.ev(new, "document.getElementById('signin-pass').value = %s; document.getElementById('signin-form').requestSubmit(); true"
                % json.dumps(PASSPHRASE))
        self.until(new, "!document.getElementById('signin').open && document.body.innerText.includes('Water the lemon tree')")
        self.until(waiting, "!document.getElementById('signin').open && document.body.innerText.includes('Water the lemon tree')")

    def test_a_tab_with_only_the_cookie_cannot_send(self):
        first = self.new_tab("about:blank")
        self.sign_in(first)                      # the browser now holds the cookie
        tab = self.new_tab("about:blank")        # a fresh tab: no sessionStorage, the cookie only
        tab.call("Page.enable")
        self.go(tab, "/x/ask", "!!document.querySelector('textarea[name=text]')")
        self.assertEqual(self.ev(tab, "sessionStorage.getItem('ftask_session')"), None)
        self.ev(tab, "document.querySelector('textarea[name=text]').value = 'Should not be sent';"
                     "document.querySelector('form[data-draft=new]').requestSubmit(); true")
        msg = self.until(tab, "(document.querySelector('.pf-form-err') || {}).textContent")
        self.assertIn("not signed in", msg)
        self.assertEqual(self.store.asks(ask.key_prefix()), [])
        self.assertEqual(self.ev(tab, "location.pathname"), "/x/ask")


if __name__ == "__main__":
    unittest.main()
