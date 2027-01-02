"""What a hurried or interrupted person must not lose, in a real headless Chrome: a second press of Mark done, a press with no
connection, a sign-in they closed, an answer changed on a finished task."""
import time

import helpers
from ftask import auth
from test_board_page_e2e import CardCase

TITLE = "(document.querySelector('.card h3') || {}).textContent"
NEXT = TITLE + ".includes('The next one')"
TOAST = "(t => t.hidden ? '' : t.textContent)(document.getElementById('toast'))"
CONN = "document.getElementById('conn').textContent"
DIALOG = "!!document.getElementById('signin') && document.getElementById('signin').open"
OFF = "window.__f = window.fetch; window.fetch = () => Promise.reject(new TypeError('Failed to fetch')); true"


class HurriedTests(CardCase):
    def two(self, steps=()):
        self.make(priority=10)
        self.make(steps, key="t/next", title="The next one", priority=200)

    def status(self, key):
        return self.store.get(key)["status"]

    def test_a_second_press_does_not_close_the_next_task(self):
        self.two()
        self.open(self.KEY, size=(390, 844))
        self.press(self.button("Mark done"))
        self.until(self.tab, TITLE + ".includes('The next one')")
        self.press(self.button("Mark done"))
        time.sleep(1)
        self.assertEqual([self.status(self.KEY), self.status("t/next")], ["done", "open"])
        self.press(self.button("Mark done"))                 # a press they mean works
        helpers.eventually(lambda: self.status("t/next") == "done")

    def at(self, el):
        return self.js("(() => { const e = %s; e.scrollIntoView({block: 'nearest'}); const r = e.getBoundingClientRect(); "
                       "return [r.left + r.width / 2, r.top + r.height / 2]; })()" % el)

    def click_twice(self, el, gap):
        """Both presses at the same place on the screen, whatever is there by the second one."""
        x, y = self.at(el)
        for wait in (gap, 1):
            for kind in ("mousePressed", "mouseReleased"):
                self.tab.call("Input.dispatchMouseEvent", type=kind, x=x, y=y, button="left", clickCount=1)
            time.sleep(wait)

    def test_a_double_click_closes_one_task(self):
        self.two()
        self.make(key="t/third", title="The third one", priority=300)
        for size in ((1280, 900), (390, 844)):
            for gap in (0.1, 0.2, 0.3):
                with self.subTest(size=size, gap=gap):
                    self.open(self.KEY, size=size)
                    self.click_twice(self.button("Mark done"), gap)
                    self.assertEqual([self.status(k) for k in (self.KEY, "t/next", "t/third")], ["done", "open", "open"])
                    self.store.set_status(self.KEY, "open", actor="founder")

    def test_nor_does_it_approve_a_text_or_pick_an_answer_on_the_next_one(self):
        """Whatever button of the next card is under their finger: here the second press goes straight to it."""
        self.two([{"text": "Approve this email", "value": "Hello Sam", "approve": True}, {"text": "When?", "choices": ["Friday", "Monday"]}])
        for words in ("Approve as written", "Friday"):
            with self.subTest(words):
                self.open(self.KEY)
                self.press(self.button("Mark done"))
                self.until(self.tab, NEXT)
                self.press(self.button(words))
                time.sleep(1)
                self.assertFalse(self.store.get("t/next")["answers"])
                self.store.set_status(self.KEY, "open", actor="founder")
        self.press(self.button("Friday"))                    # a press they mean works
        helpers.eventually(lambda: self.store.get("t/next")["answers"])

    def test_nor_does_a_second_press_of_reopen_or_move_to_to_do_bring_the_next_one_back(self):
        self.two()
        for view, words, status, more in (("done", "Reopen", "done", {}), ("waiting", "Move to To do", "waiting", {"waiting_on": "a reply"})):
            with self.subTest(words):
                for key in (self.KEY, "t/next"):
                    self.store.set_status(key, status, actor="founder", **more)
                self.open(self.KEY)
                self.until(self.tab, "location.hash.includes('view=%s')" % view)
                self.press(self.button(words))
                self.until(self.tab, NEXT)
                self.press(self.button(words))
                time.sleep(1)
                self.assertEqual([self.status(self.KEY), self.status("t/next")], ["open", status])
                self.press(self.button(words))               # a press they mean works
                helpers.eventually(lambda: self.status("t/next") == "open")

    def test_a_press_on_a_card_they_went_to_themselves_works_at_once(self):
        self.two()
        self.open(self.KEY)
        self.press("[...document.querySelectorAll('#pg-prev, #pg-next')].find(b => !b.disabled)")
        self.until(self.tab, NEXT)
        self.press(self.button("Mark done"))
        helpers.eventually(lambda: self.status("t/next") == "done")
        self.assertEqual(self.status(self.KEY), "open")

    def test_a_press_on_a_card_they_went_to_after_a_done_works_at_once(self):
        """The one that came by itself is not the one they press on: they went on from it."""
        self.two()
        self.make(key="t/third", title="The third one", priority=300)
        self.open(self.KEY)
        self.press(self.button("Mark done"))
        self.until(self.tab, "!(%s).includes('The card')" % TITLE)
        came, other, word = ("t/next", "t/third", "third") if self.js(NEXT) else ("t/third", "t/next", "next")
        # in the page itself, so that both presses are well inside the 0.7 s
        self.js("[...document.querySelectorAll('#pg-prev, #pg-next')].find(b => !b.disabled).click(); true")
        self.until(self.tab, TITLE + ".includes('%s')" % word)
        self.press(self.button("Mark done"))
        helpers.eventually(lambda: self.status(other) == "done")
        self.assertEqual(self.status(came), "open")

    def test_a_second_press_after_go_to_the_next_task_closes_nothing(self):
        """An agent closed the open task while they were writing: its card stays, with that button where the next one has Mark done."""
        self.two()
        for gap in (0, 0.2):
            with self.subTest(gap):
                self.open(self.KEY)
                self.type_in(".chat textarea", "x")
                self.store.set_status(self.KEY, "done", actor="agent")
                self.until(self.tab, "!!%s" % self.button("Go to the next task"))
                self.js("(c => { c.value = ''; c.dispatchEvent(new Event('input', {bubbles: true})); })(document.querySelector('.chat textarea')); true")
                self.press(self.button("Go to the next task"))
                self.until(self.tab, NEXT)
                time.sleep(gap)
                self.press(self.button("Mark done"))         # wherever the new card has it
                time.sleep(1)
                self.assertEqual(self.status("t/next"), "open")
                self.store.set_status(self.KEY, "open", actor="founder")

    def test_undo_beside_done_opens_it_again(self):
        self.two()
        self.open(self.KEY)
        self.press(self.button("Mark done"))
        self.until(self.tab, TITLE + ".includes('The next one') && /Undo/.test(%s)" % TOAST)
        self.press(self.button("Undo", "#toast"))
        self.until(self.tab, TITLE + ".includes('The card')")
        self.assertEqual([self.status(self.KEY), self.status("t/next")], ["open", "open"])

    def test_a_file_that_is_missing_is_asked_about_and_a_ticked_step_is_not(self):
        self.make([{"text": "Record it", "upload": True}])
        self.open(self.KEY, script="window.confirm = m => { window.said = m; return false; };")
        self.press(self.button("Mark done"))
        self.until(self.tab, self.SAID + " === 'Not done yet: step 1 has no file. Add it above, or tick the step, then press Mark done.'")
        self.assertIn("Step 1 has no file yet.", self.js("said"))
        self.store.set_step(self.KEY, 0, True, actor="founder")
        self.until(self.tab, "/1 of 1/.test(document.querySelector('.badge.progress').textContent)")
        self.press(self.button("Mark done"))
        helpers.eventually(lambda: self.status(self.KEY) == "done")

    def test_no_connection_is_said_beside_the_button(self):
        self.two()
        self.open(self.KEY, size=(390, 844))
        self.js(OFF)
        self.press(self.button("Mark done"))
        self.until(self.tab, self.SAID + " === 'Not marked done: no connection to the board. Press again when it is back.'")
        self.assertEqual(self.status(self.KEY), "open")
        self.js("window.fetch = window.__f; true")
        self.press(self.button("Mark done"))
        helpers.eventually(lambda: self.status(self.KEY) == "done")

    def test_an_answer_on_a_closed_task_says_the_agent_may_not_see_it(self):
        self.make([{"text": "When?", "choices": ["Friday", "Monday"]}])
        self.store.set_answer(self.KEY, 0, ["Friday"], actor="founder")
        for status, day in (("done", "Monday"), ("cancelled", "Friday")):
            with self.subTest(status):
                self.store.set_status(self.KEY, "open", actor="founder")
                self.store.set_status(self.KEY, status, actor="founder")
                self.open(self.KEY)
                self.press(self.button(day))
                self.until(self.tab, "/Press Reopen/.test(%s)" % TOAST)
                self.assertEqual(self.store.get(self.KEY)["answers"][0], [day])


class SignedOutTests(CardCase):
    def setUp(self):
        super().setUp()
        self.make()
        auth.store_passphrase("a passphrase for the test")

    def closed(self):
        self.tab = self.new_tab("http://localhost:%s/" % self.bport)
        self.until(self.tab, DIALOG)
        self.js("document.getElementById('signin-cancel').click(); true")

    def enter(self):
        self.js("document.getElementById('signin-pass').value = 'a passphrase for the test'; document.getElementById('signin-form').requestSubmit(); true")

    def test_a_closed_sign_in_stays_closed_and_leaves_a_way_back(self):
        self.closed()
        self.until(self.tab, "/You are signed out/.test(document.getElementById('empty').textContent) && !(%s)" % DIALOG)
        time.sleep(7)                                        # a poll later
        self.assertFalse(self.js(DIALOG))
        self.assertFalse(self.js("!!document.querySelector('.skel') || document.getElementById('detail-empty').checkVisibility()"))
        self.press("document.querySelector('#empty button')")
        self.until(self.tab, DIALOG)
        self.enter()
        self.until(self.tab, "!!document.querySelector('.row') && !document.getElementById('empty').checkVisibility()")
        self.assertEqual(self.js(CONN), "")

    def test_a_sign_in_in_another_tab_brings_this_one_back(self):
        self.closed()
        self.until(self.tab, "/You are signed out/.test(document.getElementById('empty').textContent)")
        first, self.tab = self.tab, self.new_tab("http://localhost:%s/" % self.bport)
        self.until(self.tab, DIALOG)
        self.enter()
        self.until(first, "!!document.querySelector('.row')")

    def test_a_sign_in_that_ran_out_keeps_the_tasks_and_has_a_button(self):
        self.open(self.KEY)
        self.js("localStorage.setItem('ftask_session', 'gone'); true")
        self.tab.call("Network.clearBrowserCookies")
        self.make(key="t/new")
        self.until(self.tab, DIALOG)
        self.js("document.getElementById('signin-cancel').click(); true")
        self.until(self.tab, CONN + " === 'Sign in again' && !!document.querySelector('.card')")
        self.press("document.querySelector('.conn-btn')")
        self.until(self.tab, DIALOG)
        self.enter()
        self.until(self.tab, CONN + " === ''")

    def test_a_wrong_passphrase_says_what_to_do(self):
        self.tab = self.new_tab("http://localhost:%s/" % self.bport)
        self.until(self.tab, DIALOG)
        self.js("document.getElementById('signin-pass').value = 'not this one'; document.getElementById('signin-form').requestSubmit(); true")
        self.until(self.tab, "/ftask passphrase/.test(document.getElementById('signin-err').textContent)")
