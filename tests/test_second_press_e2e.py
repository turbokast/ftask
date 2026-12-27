"""What a hurried or interrupted person must not lose, in a real headless Chrome: a second press of Mark done, a press with no
connection, a sign-in they closed, an answer changed on a finished task."""
import time

import helpers
from ftask import auth
from test_board_page_e2e import CardCase

TITLE = "(document.querySelector('.card h3') || {}).textContent"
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
