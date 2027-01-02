"""Form tokens in a real headless Chrome: the human signs in on the board, opens
the Ask page in the same tab and sends an ask; the page never carries a token, the board's script fetches it with the
tab's session and puts it in what is sent. A browser with only the read-only link token can read the page but cannot send.
Skipped without Chrome."""
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import helpers  # noqa: F401
from ftask import ask, auth, server
from chromecase import CHROME, ChromeCase

PASSPHRASE = "correct horse battery staple"
GOT_TOKEN = "performance.getEntriesByType('resource').some(r => r.name.includes('/api/form-token') && r.responseStatus === 200)"
PLUGIN = """
import time
SEEN = []
def board_page(sub, query):
    if sub == "/list":
        return 200, "<!doctype html><html><body><p>secret customer list</p></body></html>"
    return 200, ('<!doctype html><html><body><form method="post" action="/x/shop/save"><input type="hidden" name="_ftoken" value="__FTASK_FORM_TOKEN__">'
                 '<input name="a"><button name="b" value="no">No</button><button name="b" value="yes" id="yes">Yes</button></form></body></html>')
def board_post(sub, form):
    SEEN.append(form)
    time.sleep(3 if form.get('a') == ['slow'] else 1)
    return 200, "<!doctype html><html><body><p>saved</p></body></html>"
"""


@unittest.skipUnless(CHROME, "Chrome is not installed")
class FormTokenUiTests(ChromeCase):
    def setUp(self):
        super().setUp()
        auth_dir = Path(tempfile.mkdtemp(dir=self.tmp))
        auth.PATH_OVERRIDE = auth_dir / "founder-auth.json"
        self.addCleanup(lambda: setattr(auth, "PATH_OVERRIDE", None))
        auth.store_passphrase(PASSPHRASE)
        (self.tmp / "ftdemo_shop_plugin.py").write_text(PLUGIN)
        (self.tmp / "plugins.json").write_text(json.dumps([{"mount": "shop", "label": "Shop", "module": "ftdemo_shop_plugin", "path": str(self.tmp)}]))
        with mock.patch.dict(os.environ, {"FTASK_PLUGINS_FILE": str(self.tmp / "plugins.json")}):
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
        self.until(tab, "!!localStorage.getItem('ftask_session') && !document.getElementById('signin').open")

    def sign_in_here(self, tab):
        self.ev(tab, "document.getElementById('signin-pass').value = %s; document.getElementById('signin-form').requestSubmit(); true" % json.dumps(PASSPHRASE))
        self.until(tab, "!!localStorage.getItem('ftask_session') && !document.getElementById('signin').open")

    def go(self, tab, path, ready):
        tab.call("Page.navigate", url=self.base + path)
        self.until(tab, "document.readyState === 'complete' && " + ready)

    def watch_for_tokens(self, tab):
        """Notes in sessionStorage any form token that shows up from now on in the value or any attribute of any element."""
        self.ev(tab, "(() => { const is = v => /^[0-9a-f]{64}$/.test(v); const look = () => { for (const el of document.querySelectorAll('*'))"
                     " if (is(el.value) || [...el.attributes].some(a => is(a.value))) sessionStorage.setItem('seen_token', el.localName); };"
                     " look(); new MutationObserver(look).observe(document, {subtree: true, childList: true, attributes: true});"
                     " addEventListener('pagehide', look); })(); true")

    def test_a_planted_cookie_of_the_old_name_does_not_stop_a_form(self):
        """What another server on this computer can do: set a cookie of the same name for a longer path, or over the real one."""
        tab = self.new_tab("about:blank")
        self.sign_in(tab)
        tab.call("Network.enable")
        for n, path in enumerate(("/x", "/")):
            self.go(tab, "/x/ask", "!!document.querySelector('textarea[name=text]') && " + GOT_TOKEN)
            tab.call("Network.setCookie", name="ftask_session", value="junk", domain="localhost", path=path, httpOnly=True)
            self.ev(tab, "document.querySelector('textarea[name=text]').value = 'Planted %d';"
                         "document.querySelector('form[data-draft=new]').requestSubmit(); true" % n)
            self.until(tab, "/^\\/x\\/ask\\/[A-Za-z0-9]+$/.test(location.pathname) && (document.body || {innerText: ''}).innerText.includes('Planted %d')" % n)
            self.assertEqual(len(self.store.asks(ask.key_prefix())), n + 1)

    NO_STORE = ("const get = Storage.prototype.getItem; let n = 0; Storage.prototype.getItem = function (k) {"
                " if (k === 'ftask.stream' && n++ < %s) throw new Error('no'); return get.call(this, k); };")

    def go_without_store(self, tab, path, times):
        """Open path in a page whose first `times` looks at the stored mode fail; the next page can read it again."""
        broken = tab.call("Page.addScriptToEvaluateOnNewDocument", source=self.NO_STORE % times)
        self.go(tab, path, "!!document.getElementById('stream-label') && document.readyState === 'complete'")
        tab.call("Page.removeScriptToEvaluateOnNewDocument", identifier=broken["identifier"])

    def test_a_store_that_cannot_be_read_once_does_not_leave_streaming_mode_on(self):
        """In doubt the board hides, and so do the pages beside it; the next load that can read the store shows everything again."""
        tab = self.new_tab("about:blank")
        self.sign_in(tab)
        self.go_without_store(tab, "/?a=1", "Infinity")
        self.assertTrue(self.ev(tab, "document.documentElement.hasAttribute('data-stream')"))
        self.assertNotIn("textarea", self.ev(tab, "fetch('/x/ask').then(r => r.text())"))
        self.assertNotIn("name=\"a\"", self.ev(tab, "fetch('/x/shop').then(r => r.text())"))
        self.go(tab, "/?a=2", "!document.documentElement.hasAttribute('data-stream')")
        self.assertNotIn("ftask_stream", self.ev(tab, "document.cookie"))
        self.assertIn("textarea", self.ev(tab, "fetch('/x/ask').then(r => r.text())"))

    def test_only_the_first_look_at_the_store_fails(self):
        """They had switched the mode off once, so '0' is stored: a guess must not be written over it."""
        tab = self.new_tab("about:blank")
        self.sign_in(tab)
        self.ev(tab, "localStorage.setItem('ftask.stream', '0'); true")
        self.go_without_store(tab, "/?a=3", 1)
        self.assertEqual(self.ev(tab, "localStorage.getItem('ftask.stream')"), "0")
        self.go(tab, "/?a=4", "!document.documentElement.hasAttribute('data-stream')")
        self.assertNotIn("ftask_stream", self.ev(tab, "document.cookie"))

    def test_streaming_mode_switched_on_by_the_person_outlasts_a_store_that_cannot_be_read(self):
        tab = self.new_tab("about:blank")
        self.sign_in(tab)
        self.go(tab, "/?stream=1", "document.cookie.includes('ftask_stream=1')")
        self.go_without_store(tab, "/?a=5", "Infinity")
        self.assertIn("ftask_stream=1", self.ev(tab, "document.cookie"))
        self.go(tab, "/?a=6", "document.documentElement.hasAttribute('data-stream')")
        self.assertIn("ftask_stream=1", self.ev(tab, "document.cookie"))

    BROKEN = ("window.R = %s; for (const m of ['getItem', 'setItem']) { const o = Storage.prototype[m]; Storage.prototype[m] = function (k, ...a) {"
              " if (k === 'ftask.stream' && (window.R || m === 'setItem')) throw new Error('no'); return o.call(this, k, ...a); }; } window.confirm = () => true;"
              " window.press = () => document.getElementById('stream-toggle').click(); window.look = () => dispatchEvent(new StorageEvent('storage', { key: 'ftask.stream' }));")
    ON_AIR = "document.documentElement.hasAttribute('data-stream')"

    def test_switched_on_stays_on_when_the_store_cannot_be_written(self):
        """Off, then on again: the next look at the store must not take the mode off by itself."""
        for reads_fail in ("true", "false"):
            with self.subTest(reads_fail=reads_fail):
                tab = self.new_tab("about:blank")
                self.sign_in(tab) if reads_fail == "true" else tab.call("Page.enable")
                tab.call("Page.addScriptToEvaluateOnNewDocument", source=self.BROKEN % reads_fail)
                self.go(tab, "/?stream=1", self.ON_AIR)
                self.ev(tab, "press(); true")
                self.until(tab, "!" + self.ON_AIR)
                self.ev(tab, "look(); true")
                self.assertFalse(self.ev(tab, self.ON_AIR))             # off stays off too
                self.ev(tab, "press(); look(); true")
                self.assertTrue(self.ev(tab, self.ON_AIR))
                self.assertIn("ftask_stream=1", self.ev(tab, "document.cookie"))

    def test_a_cookie_cleared_by_another_board_does_not_take_a_tab_off_air_that_could_not_save_it(self):
        """Boards on other ports of this computer share the cookie. Here the store can be read, never written."""
        tab = self.new_tab("about:blank")
        self.sign_in(tab)
        # the page's own sessionStorage works: only localStorage refuses
        tab.call("Page.addScriptToEvaluateOnNewDocument", source="const set = Storage.prototype.setItem; Storage.prototype.setItem = function (k, v) {"
                 " if (k === 'ftask.stream' && this === localStorage) throw new Error('no'); return set.call(this, k, v); }; window.confirm = () => true;"
                 " window.press = () => document.getElementById('stream-toggle').click(); window.look = () => dispatchEvent(new StorageEvent('storage', { key: 'ftask.stream' }));")
        self.go(tab, "/?a=1", "!!document.getElementById('stream-label')")
        clear = "document.cookie = 'ftask_stream=; path=/; max-age=0'; "
        self.ev(tab, "press(); true")
        self.ev(tab, clear + "look(); true")
        self.assertTrue(self.ev(tab, self.ON_AIR))
        self.ev(tab, clear + "true")
        self.go(tab, "/?a=2", self.ON_AIR + " && !!document.getElementById('stream-label')")      # a reload too, and the pages beside the board hide again
        self.assertIn("ftask_stream=1", self.ev(tab, "document.cookie"))
        self.ev(tab, "press(); look(); true")                          # they can still switch it off, and it stays off
        self.assertFalse(self.ev(tab, self.ON_AIR))
        self.go(tab, "/?a=3", "!!document.getElementById('stream-label')")
        self.assertFalse(self.ev(tab, self.ON_AIR))

    def test_on_in_another_tab_reaches_a_tab_switched_off_without_a_store(self):
        tab = self.new_tab("about:blank")
        self.sign_in(tab)
        tab.call("Page.addScriptToEvaluateOnNewDocument", source=self.BROKEN % "true")
        self.go(tab, "/?a=1", self.ON_AIR)
        self.ev(tab, "press(); look(); true")
        self.assertFalse(self.ev(tab, self.ON_AIR))
        other = self.new_tab("about:blank")
        other.call("Page.enable")
        self.go(other, "/?stream=1", self.ON_AIR)
        self.ev(tab, "look(); true")
        self.assertTrue(self.ev(tab, self.ON_AIR))

    def test_another_tab_does_not_end_the_guess_or_put_a_cookie_back(self):
        tab = self.new_tab("about:blank")
        self.sign_in(tab)
        tab.call("Page.addScriptToEvaluateOnNewDocument", source=self.BROKEN % "true")
        self.go(tab, "/?a=1", self.ON_AIR)
        other = self.new_tab("about:blank")
        other.call("Page.enable")
        other.call("Page.addScriptToEvaluateOnNewDocument", source="window.look = () => dispatchEvent(new StorageEvent('storage', { key: 'ftask.stream' }));")
        self.go(other, "/?a=2", "!!document.getElementById('stream-label')")      # opens, reads the store, takes the guess away
        self.ev(tab, "look(); true")                                         # the next poll of the guessing tab
        for _ in range(3):
            self.ev(other, "look(); true")
            self.assertIn("ftask_stream=guess", self.ev(tab, "document.cookie"))
        # really on: a poll never puts the cookie back (another board on this computer shares it and may have been switched off)
        self.go(other, "/?stream=1", self.ON_AIR)
        self.ev(other, "document.cookie = 'ftask_stream=; path=/; max-age=0'; look(); true")
        self.assertNotIn("ftask_stream=1", self.ev(other, "document.cookie"))
        self.assertTrue(self.ev(other, self.ON_AIR))

    def test_a_send_stopped_by_an_emptied_box_does_not_spoil_the_next(self):
        tab = self.new_tab("about:blank")
        self.sign_in(tab)
        self.go(tab, "/x/ask", "!!document.querySelector('textarea[name=text]') && " + GOT_TOKEN)
        self.ev(tab, "window.f = document.querySelector('form[data-draft=new]'); window.t = f.querySelector('textarea[name=text]'); t.required = true;"
                     "t.value = 'First'; f.requestSubmit(); t.value = ''; true")       # emptied while the token is on its way
        self.until(tab, "performance.getEntriesByType('resource').filter(r => r.name.includes('/api/form-token') && r.responseStatus === 200).length > 1")
        time.sleep(.2)
        self.assertEqual(self.store.asks(ask.key_prefix()), [])
        self.ev(tab, "t.value = 'Second'; f.requestSubmit(); true")
        self.until(tab, "/^\\/x\\/ask\\/[A-Za-z0-9]+$/.test(location.pathname)")
        self.assertEqual(len(self.store.asks(ask.key_prefix())), 1)

    def test_the_board_puts_a_lost_streaming_cookie_back(self):
        tab = self.new_tab("about:blank")
        self.sign_in(tab)
        tab.call("Network.enable")
        self.go(tab, "/?stream=1", "document.cookie.includes('ftask_stream=1')")
        tab.call("Network.setCookie", name="ftask_stream", value="0", domain="localhost", path="/")
        self.go(tab, "/#view=todo", "document.documentElement.hasAttribute('data-stream')")
        tab.call("Page.reload")
        self.until(tab, "document.readyState === 'complete' && document.cookie.includes('ftask_stream=1')")
        self.assertNotIn("textarea", self.ev(tab, "fetch('/x/ask').then(r => r.text())"))

    def test_signed_in_tab_sends_an_ask_through_the_form(self):
        tab = self.new_tab("about:blank")
        self.sign_in(tab)
        self.go(tab, "/x/ask", "!!document.querySelector('textarea[name=text]')")
        # the page as served carries no token (fetched through the link worker); the script puts this session's token in what is sent
        served = self.ev(tab, "fetch('/x/ask', {credentials: 'same-origin'}).then(r => r.text())")
        self.assertIn('name="_ftoken" value=""', served)
        self.until(tab, GOT_TOKEN)
        self.watch_for_tokens(tab)
        self.ev(tab, "document.querySelector('textarea[name=text]').value = 'Is the release notes page ready?';"
                     "document.querySelector('form[data-draft=new]').requestSubmit(); true")
        self.until(tab, "/^\\/x\\/ask\\/[A-Za-z0-9]+$/.test(location.pathname)")   # the thread of the new ask
        self.assertEqual(self.ev(tab, "sessionStorage.getItem('seen_token')"), None)     # never in the page, also not while it was sent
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
        self.watch_for_tokens(tab)                                          # and got it without it being put in the page
        self.assertEqual(self.ev(tab, "sessionStorage.getItem('seen_token')"), None)

    def test_one_sign_in_serves_every_tab_also_a_later_one_and_no_other_port(self):
        self.store.upsert({"project": "P", "title": "Water the lemon tree", "key": "lemon"}, actor="agent")
        first = self.new_tab("about:blank")
        self.sign_in(first)
        self.until(first, "document.body.innerText.includes('Water the lemon tree')")
        second = self.new_tab("about:blank")
        second.call("Page.enable")
        self.go(second, "/", "document.body.innerText.includes('Water the lemon tree')")
        self.assertFalse(self.ev(second, "document.getElementById('signin').open"))
        self.go(second, "/?stream=1", "document.body.innerText.includes('Water the lemon tree')")      # on air: the list comes by fetch
        # a page on another port of localhost, gets nothing
        other = server.make_server(self.db, "127.0.0.1", 0)
        other.quiet = True
        threading.Thread(target=other.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (other.shutdown(), other.server_close()))
        third = self.new_tab("about:blank")
        third.call("Page.enable")
        third.call("Page.navigate", url=f"http://localhost:{other.server_address[1]}/")
        self.until(third, "document.getElementById('signin') && document.getElementById('signin').open")
        self.assertEqual(self.ev(third, "localStorage.getItem('ftask_session')"), None)
        # no tab left open: a new one is still signed in
        for t in (first, second):
            t.call("Page.navigate", url="about:blank")
        later = self.new_tab("about:blank")
        later.call("Page.enable")
        self.go(later, "/", "document.body.innerText.includes('Water the lemon tree')")
        # ended (a new passphrase, a day without use): the sign-in
        self.srv.app.sessions.revoke(self.ev(later, "localStorage.getItem('ftask_session')"))
        later.call("Page.navigate", url="about:blank")
        lone = self.new_tab("about:blank")
        lone.call("Page.enable")
        self.go(lone, "/", "document.getElementById('signin') && document.getElementById('signin').open")
        self.assertNotIn("lemon tree", self.ev(lone, "document.body.innerText"))

    def test_sign_out_clears_every_tab_and_asks_when_another_one_has_words(self):
        self.store.upsert({"project": "P", "title": "Water the lemon tree", "key": "lemon"}, actor="agent")
        first, other, asking = (self.new_tab("about:blank") for _ in range(3))
        self.sign_in(first)
        other.call("Page.enable")
        self.go(other, "/", "document.body.innerText.includes('Water the lemon tree')")
        session = self.ev(other, "localStorage.getItem('ftask_session')")
        self.ev(other, "location.hash = '#task=lemon'; true")
        self.until(other, "!!document.querySelector('.chat textarea')")
        self.ev(other, "(() => { const t = document.querySelector('.chat textarea'); t.value = 'Half a message'; t.dispatchEvent(new Event('input')); })(); true")
        self.until(other, "(sessionStorage.getItem('ftask_drafts') || '').includes('Half a message')")
        asking.call("Page.enable")
        self.go(asking, "/x/ask", "!!document.querySelector('textarea[name=text]')")
        self.ev(first, "window.confirm = () => { window.asked = 1; return false; }; document.getElementById('sign-out').click(); true")
        self.until(first, "window.asked === 1")
        self.assertTrue(self.srv.app.sessions.known(session))      # they thought better of it
        self.ev(first, "window.confirm = () => true; document.getElementById('sign-out').click(); true")
        for tab in (first, other, asking):
            self.until(tab, "document.readyState === 'complete' && document.getElementById('signin') && document.getElementById('signin').open")
            self.assertNotIn("lemon tree", self.ev(tab, "document.body.innerText"))
            self.assertEqual(self.ev(tab, "[localStorage.getItem('ftask_session'), sessionStorage.getItem('ftask_drafts')]"), [None, None])
        self.assertFalse(self.srv.app.sessions.known(session))

    SIGNED_OUT = "document.readyState === 'complete' && document.getElementById('signin') && document.getElementById('signin').open"

    def sign_out(self, tab, asks):
        self.ev(tab, "window.asked = 0; window.confirm = () => { window.asked++; return false; }; document.getElementById('sign-out').click(); true")
        time.sleep(.3)
        self.assertEqual(self.ev(tab, "window.asked || 0"), int(asks))       # not asked: the page has gone already
        if asks:
            self.ev(tab, "window.confirm = () => true; document.getElementById('sign-out').click(); true")
        self.until(tab, self.SIGNED_OUT)

    def test_words_left_on_a_task_in_a_tab_that_went_elsewhere_are_asked_about_and_gone(self):
        self.store.upsert({"project": "P", "title": "Water the lemon tree", "key": "lemon"}, actor="agent")
        for where, ready in (("/x/ask", "!!document.querySelector('textarea[name=text]')"), (None, None)):
            first, other = self.new_tab("about:blank"), self.new_tab("about:blank")
            self.sign_in(first)
            other.call("Page.enable")
            self.go(other, "/#task=lemon", "!!document.querySelector('.chat textarea')")
            self.ev(other, "(() => { const t = document.querySelector('.chat textarea'); t.value = 'Half a message'; t.dispatchEvent(new Event('input')); sessionStorage.setItem('ftask_last_own', '{}'); })(); true")
            if where:
                self.go(other, where, ready)
            else:
                other.call("Page.navigate", url="about:blank")
            self.sign_out(first, asks=True)
            if not where:
                other.call("Page.navigate", url=self.base + "/")
            self.until(other, self.SIGNED_OUT)
            self.assertEqual(self.ev(other, "[sessionStorage.getItem('ftask_drafts'), sessionStorage.getItem('ftask_last_own')]"), [None, None])
            self.sign_in_here(first)
            self.sign_out(first, asks=False)                      # and nothing is left that would make it ask again

    def test_plugin_pages_clear_too_and_words_in_their_forms_are_asked_about(self):
        first, page, form = (self.new_tab("about:blank") for _ in range(3))
        self.sign_in(first)
        for t in (page, form):
            t.call("Page.enable")
            t.call("Emulation.setDeviceMetricsOverride", width=1300, height=800, deviceScaleFactor=1, mobile=False)
        self.go(page, "/x/shop/list", "document.body.innerText.includes('secret customer list')")
        self.assertEqual(self.ev(page, "document.body.hidden = true; const d = getComputedStyle(document.body).display; document.body.hidden = false; d"), "none")
        self.go(form, "/x/shop", "!!document.querySelector('input[name=a]')")
        self.ev(form, "const a = document.querySelector('input[name=a]'); a.value = 'x'; a.dispatchEvent(new Event('input', { bubbles: true })); true")
        self.sign_out(first, asks=True)
        for t in (page, form):
            self.until(t, self.SIGNED_OUT)

    def test_a_plugin_form_goes_once_with_the_pressed_button_however_often_it_is_pressed(self):
        tab = self.new_tab("about:blank")
        self.sign_in(tab)
        self.go(tab, "/x/shop", "!!document.getElementById('yes')")
        import ftdemo_shop_plugin                 # the board has loaded it by now
        ftdemo_shop_plugin.SEEN.clear()
        self.ev(tab, "const y = document.getElementById('yes'); y.click(); y.click(); for (const ms of [40, 200, 700]) setTimeout(() => y.click(), ms); true")
        self.until(tab, "document.body && document.body.innerText.includes('saved')")
        time.sleep(.5)
        self.assertEqual([f["b"] for f in ftdemo_shop_plugin.SEEN], [["yes"]])

    def test_a_later_press_asks_and_another_button_goes(self):
        for button, asked, sent in (("yes", 1, ["yes"]), ("no", 0, ["yes", "no"])):
            tab = self.new_tab("about:blank")
            tab.call("Page.enable")
            if button == "yes":
                self.sign_in(tab)
            self.go(tab, "/x/shop", "!!document.getElementById('yes')")
            import ftdemo_shop_plugin             # the board has loaded it by now
            ftdemo_shop_plugin.SEEN.clear()
            self.ev(tab, "window.confirm = () => { localStorage.setItem('asked', 1); return false; }; localStorage.removeItem('asked');"
                         "document.querySelector('input[name=a]').value = 'slow'; document.getElementById('yes').click();"
                         "setTimeout(() => document.querySelector('button[value=%s]').click(), 2300); true" % button)
            self.until(tab, "document.body && document.body.innerText.includes('saved')")
            self.assertEqual(self.ev(tab, "+localStorage.getItem('asked')"), asked)
            self.assertEqual([f["b"][0] for f in ftdemo_shop_plugin.SEEN], sent)

    def test_a_copy_of_a_tab_that_is_done_does_not_take_the_others_flag_away(self):
        self.store.upsert({"project": "P", "title": "Water the lemon tree", "key": "lemon"}, actor="agent")
        first, copy = self.new_tab("about:blank"), self.new_tab("about:blank")
        self.sign_in(first)
        self.ev(first, "location.hash = '#task=lemon'; true")
        self.until(first, "!!document.querySelector('.chat textarea')")
        type_ = "(() => { const t = document.querySelector('.chat textarea'); t.value = %s; t.dispatchEvent(new Event('input')); })(); true"
        self.ev(first, type_ % "'Half a message'")
        copy.call("Page.enable")
        self.go(copy, "/api/version", "true")
        held = self.ev(first, "JSON.stringify([sessionStorage.getItem('ftask_tab'), sessionStorage.getItem('ftask_drafts')])")
        self.ev(copy, "(([a, b]) => { sessionStorage.setItem('ftask_tab', a); sessionStorage.setItem('ftask_drafts', b); })(%s); true" % held)
        self.go(copy, "/#task=lemon", "(document.querySelector('.chat textarea') || {}).value === 'Half a message'")
        self.ev(copy, type_ % "''")
        self.until(first, "Object.keys(localStorage).some(k => k.startsWith('ftask-typed-'))")
        time.sleep(.3)
        self.sign_out(copy, asks=True)
        self.until(first, self.SIGNED_OUT)
        self.assertEqual(self.ev(first, "Object.keys(localStorage).filter(k => k.startsWith('ftask-typed-')).length"), 0)

    def test_words_in_a_plugin_form_count_again_after_going_back(self):
        tab = self.new_tab("about:blank")
        self.sign_in(tab)
        self.go(tab, "/x/shop", "!!document.getElementById('yes')")
        flags = "Object.keys(localStorage).filter(k => k.endsWith(':form')).length"
        self.ev(tab, "const a = document.querySelector('input[name=a]'); a.value = 'x'; a.dispatchEvent(new Event('input', { bubbles: true })); true")
        self.assertEqual(self.ev(tab, flags), 1)
        self.ev(tab, "dispatchEvent(new PageTransitionEvent('pagehide', { persisted: true })); true")
        self.assertEqual(self.ev(tab, flags), 0)
        self.ev(tab, "dispatchEvent(new PageTransitionEvent('pageshow', { persisted: true })); true")
        self.assertEqual(self.ev(tab, flags), 1)

    def test_a_board_that_fails_is_not_called_a_missing_sign_in(self):
        tab = self.new_tab("about:blank")
        self.sign_in(tab)
        with mock.patch.object(server.Handler, "_form_token", side_effect=RuntimeError("down")), mock.patch("traceback.print_exc"):
            self.go(tab, "/x/ask", "!!document.querySelector('textarea[name=text]')")
            self.ev(tab, "document.querySelector('textarea[name=text]').value = 'Hello there'; document.querySelector('form[data-draft=new]').requestSubmit(); true")
            self.assertIn("did not answer", self.until(tab, "(document.querySelector('.pf-form-err') || {}).textContent"))
        self.ev(tab, "document.querySelector('form[data-draft=new]').requestSubmit(); true")
        self.until(tab, "/^\\/x\\/ask\\/[A-Za-z0-9]+$/.test(location.pathname)")

    def test_a_sign_in_that_ran_out_keeps_what_was_typed(self):
        self.store.upsert({"project": "P", "title": "Water the lemon tree", "key": "lemon"}, actor="agent")
        tab = self.new_tab("about:blank")
        self.sign_in(tab)
        self.ev(tab, "location.hash = '#task=lemon'; true")
        self.until(tab, "!!document.querySelector('.chat textarea')")
        self.ev(tab, "(() => { const t = document.querySelector('.chat textarea'); t.value = 'Half a message'; t.dispatchEvent(new Event('input')); })(); true")
        self.srv.app.sessions = auth.Sessions(generation=auth.generation)
        tab.call("Page.reload")
        self.until(tab, "document.readyState === 'complete' && document.getElementById('signin') && document.getElementById('signin').open")
        self.ev(tab, "document.getElementById('signin-pass').value = %s; document.getElementById('signin-form').requestSubmit(); true" % json.dumps(PASSPHRASE))
        self.until(tab, "(document.querySelector('.chat textarea') || {}).value === 'Half a message'")

    def test_an_ask_open_over_a_restart_is_sent_once(self):
        tab = self.new_tab("about:blank")
        self.sign_in(tab)
        self.go(tab, "/x/ask", "!!document.querySelector('textarea[name=text]')")
        self.until(tab, GOT_TOKEN)
        self.srv.app.form_secret = b"another secret after the restart"
        self.ev(tab, "document.querySelector('textarea[name=text]').value = 'Is the release notes page ready?';"
                     "const f = document.querySelector('form[data-draft=new]'); f.requestSubmit(); f.requestSubmit(); true")
        self.until(tab, "/^\\/x\\/ask\\/[A-Za-z0-9]+$/.test(location.pathname)")
        self.assertEqual(len(self.store.asks(ask.key_prefix())), 1)

    def test_after_a_restart_one_sign_in_serves_every_tab_and_dead_tabs_offer_nothing(self):
        """The sign-ins are gone (a new passphrase, a lost file) and tabs still hold the old one."""
        self.store.upsert({"project": "P", "title": "Water the lemon tree", "key": "lemon"}, actor="agent")
        dialog = "document.getElementById('signin') && document.getElementById('signin').open"
        old = self.new_tab("about:blank")
        self.sign_in(old)
        self.until(old, "document.body.innerText.includes('Water the lemon tree')")
        self.srv.app.sessions = auth.Sessions(generation=auth.generation)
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

    def test_a_tab_whose_session_is_gone_can_read_but_not_send(self):
        first = self.new_tab("about:blank")
        self.sign_in(first)                      # the link worker now holds the read-only token
        self.ev(first, "localStorage.removeItem('ftask_session'); true")   # a browser that kept the worker and lost the rest
        tab = self.new_tab("about:blank")
        tab.call("Page.enable")
        self.go(tab, "/x/ask", "!!document.querySelector('textarea[name=text]')")
        self.assertEqual(self.ev(tab, "localStorage.getItem('ftask_session')"), None)
        self.ev(tab, "document.querySelector('textarea[name=text]').value = 'Should not be sent';"
                     "document.querySelector('form[data-draft=new]').requestSubmit(); true")
        msg = self.until(tab, "(document.querySelector('.pf-form-err') || {}).textContent")
        self.assertIn("not signed in", msg)
        self.assertEqual(self.store.asks(ask.key_prefix()), [])
        self.assertEqual(self.ev(tab, "location.pathname"), "/x/ask")


if __name__ == "__main__":
    unittest.main()
