"""Alerts on this computer: the board's page, open behind other windows, says when something needs its human. In a real headless Chrome;
the browser's own pop-up is replaced by a list, because nobody can look at a pop-up here."""
import base64
import json
import os
import time
from pathlib import Path

import helpers  # noqa: F401
from test_board_page_e2e import CardCase

SHOTS = os.environ.get("FTASK_SHOTS")
# __away: they work in another window. __ahead: ms the page's clock is ahead, so that nobody has to wait for the pause between two alerts.
STUB = """
window.__up = []; window.__away = false; window.__beside = false; window.__ahead = 0; window.__may = %s;
window.Notification = class { constructor(title, o) { if (window.__never) throw new TypeError('Illegal constructor'); this.title = title; this.body = o.body; __up.push(this); }
  close() { this.closed = true; } static get permission() { return window.__may; } static async requestPermission() { return window.__may = window.__answer || 'granted'; } };
Object.defineProperty(document, 'hidden', { get: () => window.__away }); document.hasFocus = () => !window.__away && !window.__beside;
const now = Date.now.bind(Date); Date.now = () => now() + window.__ahead; %s
"""
ON = "localStorage.setItem('ftask_tell', '1');"
Q = [{"text": "Which day?", "choices": ["Friday (recommended)", "Monday"]}]
UP = "JSON.stringify(window.__up.map(n => [n.title, n.body]))"
TOGGLE = "document.getElementById('tell-toggle')"


class TellTests(CardCase):
    def board(self, on=True, may="granted", more="", **kw):
        self.open(script=STUB % (json.dumps(may), (ON if on else "") + more), ready="!document.getElementById('list').hasAttribute('aria-busy')", **kw)
        self.until(self.tab, "!!document.querySelector('.row') || !document.getElementById('empty').hidden")

    def away(self, yes=True):
        self.js("window.__away = %s, %s" % (json.dumps(yes), "1" if yes else "(document.dispatchEvent(new Event('visibilitychange')), window.dispatchEvent(new Event('focus')), 1)"))

    def up(self):
        return json.loads(self.js(UP))

    def said(self, n=1):
        self.until(self.tab, f"window.__up.length >= {n}")
        return self.up()

    def quiet(self, seconds=7):
        """Two polls long: nothing (more) came up."""
        had = self.up()
        time.sleep(seconds)
        self.assertEqual(self.up(), had)

    def shot(self, name):
        if SHOTS:
            (Path(SHOTS) / (name + ".png")).write_bytes(base64.b64decode(self.tab.call("Page.captureScreenshot", format="png")["data"]))

    def test_a_question_that_arrives_while_they_work_elsewhere_is_told_and_a_press_opens_it(self):
        self.make(key="t/old", title="Was there before")
        self.board()
        self.away()
        self.make(Q, title="Pick the launch day")
        self.assertEqual(self.said(), [["An agent needs you", "Pick the launch day"]])
        self.assertTrue(self.js("document.title").startswith("(2)"))          # the tab counts in the background too
        self.quiet()
        self.js("window.__up[0].onclick(), 1")
        self.until(self.tab, "!!document.querySelector('.card') && document.querySelector('.card h3').textContent.includes('Pick the launch day')")

    def test_nothing_comes_up_while_they_look_at_the_board_nor_for_it_later(self):
        self.board()
        self.make(Q)
        self.until(self.tab, "!!document.querySelector('.row')")
        self.away()
        self.quiet()
        self.assertEqual(self.up(), [])

    def test_what_comes_soon_after_an_alert_is_told_together_and_not_lost(self):
        self.board()
        self.away()
        self.make(Q, title="One")
        self.said()
        self.make(key="t/2", title="Two")
        self.make(key="t/3", title="Three")
        self.quiet()
        self.js("window.__ahead = 31000, 1")
        self.assertEqual(self.said(2)[1][0], "2 things need you")
        self.assertEqual(sorted(self.up()[1][1].split("\n")), ["Three", "Two"])

    def test_a_reply_is_told_and_what_is_not_for_them_is_not(self):
        self.make()
        self.board()
        self.away()
        self.make(key="t/n", title="Done for you", kind="notice", status="done")
        self.make(key="x/agents/own", title="The agents' own")
        self.make(key="ask/one", title="Their own ask")
        self.store.add_reply("x/agents/own", "Half-way", actor="agent")
        self.quiet()
        self.assertEqual(self.up(), [])
        self.store.add_reply(self.KEY, "Which of the two did you mean?", actor="agent")
        self.assertEqual(self.said(), [["An agent replied", "The card"]])

    def test_a_question_added_to_a_task_they_have_seen_is_told(self):
        self.make()
        self.board()
        self.away()
        self.make(Q)
        self.assertEqual(self.said(), [["An agent needs you", "The card"]])

    def test_nothing_comes_up_on_air(self):
        self.make()
        self.board()
        self.js("document.dispatchEvent(new KeyboardEvent('keydown', {altKey: true, shiftKey: true, code: 'KeyS', key: 'S', bubbles: true})), 1")
        self.until(self.tab, "document.documentElement.hasAttribute('data-stream') && !!document.querySelector('.row')")
        self.away()
        self.make(Q, key="t/secret", title="The secret plan")
        self.until(self.tab, "document.querySelectorAll('.row').length === 2")
        self.quiet()
        self.assertEqual(self.up(), [])

    def test_off_until_they_switch_it_on_and_off_again(self):
        self.make(key="t/old")
        self.store.set_status("t/old", "done", actor="founder")          # a new board says how to connect an agent instead
        self.board(on=False, may="default")
        offer = "document.querySelector('.tell-offer:not([hidden]) button')"
        self.until(self.tab, "!!" + offer)
        self.shot("tell-offer")
        self.away()
        self.make(title="Before")
        self.until(self.tab, "!!document.querySelector('.row')")
        self.quiet()
        self.assertEqual(self.up(), [])
        self.away(False)
        self.press(TOGGLE)
        self.assertEqual(self.said()[0][0], "Alerts are on")
        self.until(self.tab, TOGGLE + ".getAttribute('aria-pressed') === 'true'")
        self.shot("tell-on")
        self.press(TOGGLE)
        self.until(self.tab, TOGGLE + ".getAttribute('aria-pressed') === 'false'")
        self.away()
        self.make(key="t/after", title="After")
        self.until(self.tab, "document.querySelectorAll('.row').length === 2")
        self.quiet()
        self.assertEqual(len(self.up()), 1)

    def test_a_browser_that_says_no_is_explained(self):
        for more, words in (("window.__answer = 'denied';", "Your browser blocks alerts"), ("window.__never = true;", "This browser cannot show alerts")):
            self.board(on=False, may="default", more=more)
            self.press(TOGGLE)
            self.until(self.tab, "document.getElementById('toast').textContent.startsWith(%s)" % json.dumps(words))
            self.assertEqual(self.js(TOGGLE + ".getAttribute('aria-pressed')"), "false")

    def test_two_tabs_tell_once_and_not_while_the_other_is_looked_at(self):
        self.board()
        first = self.tab
        self.board()
        second = self.tab
        self.away()
        self.ev(first, "window.__away = false, window.dispatchEvent(new Event('focus')), 1")                      # they look at the first
        self.make(Q, title="Seen in the first tab")
        self.until(second, "!!document.querySelector('.row')")
        self.until(first, "!!document.querySelector('.row')")
        self.ev(first, "window.__away = true, 1")
        self.quiet(9)
        self.assertEqual(self.up(), [])
        self.make(Q, key="t/two", title="Told once")
        end = time.time() + 15
        while time.time() < end and not (len(json.loads(self.ev(first, UP))) + len(self.up())):
            time.sleep(0.3)
        time.sleep(7)
        self.assertEqual(json.loads(self.ev(first, UP)) + self.up(), [["An agent needs you", "Told once"]])

    def both(self, first):
        return json.loads(self.ev(first, UP)) + self.up()

    def test_what_they_saw_in_one_tab_is_not_told_by_the_other_much_later(self):
        self.board()
        first = self.tab
        self.board()
        self.away()
        self.ev(first, "window.__away = false, window.dispatchEvent(new Event('focus')), 1")
        self.make(Q)
        for tab in (first, self.tab):
            self.until(tab, "!!document.querySelector('.row')")
        self.quiet()
        for tab in (first, self.tab):                                   # they went on looking for longer than the tabs remember
            self.ev(tab, "window.__ahead = 200000, 1")
        self.quiet()
        self.ev(first, "window.__away = true, window.__ahead += 20000, 1")
        self.js("window.__ahead += 20000, 1")
        self.quiet()
        self.assertEqual(self.both(first), [])

    def test_two_tabs_share_the_pause_between_alerts(self):
        self.board()
        first = self.tab
        self.board()
        self.away()
        self.ev(first, "window.__away = true, 1")
        time.sleep(11)                                                  # nobody has looked at the board for a while
        for n in range(3):
            self.make(key=f"t/{n}", title=f"Job {n}")
            time.sleep(6)
        self.assertEqual(len(self.both(first)), 1, self.both(first))

    def test_a_reply_that_came_in_the_background_is_seen_once_they_are_back(self):
        self.make()
        self.board()
        self.js("location.hash = '#task=t/card', 1")
        self.until(self.tab, "!!document.querySelector('.card')")
        self.away()
        self.store.add_reply(self.KEY, "Done, have a look", actor="agent")
        self.said()
        self.assertEqual(self.store.get(self.KEY)["unread_replies"], 1)
        self.away(False)
        helpers.eventually(lambda: self.store.get(self.KEY)["unread_replies"] == 0)

    def test_beside_another_window_every_reply_is_told_and_stays_new(self):
        self.make()
        self.board()
        self.js("location.hash = '#task=t/card', 1")
        self.until(self.tab, "!!document.querySelector('.card')")
        self.js("window.__beside = true, 1")
        self.store.add_reply(self.KEY, "First", actor="agent")
        self.said()
        self.store.add_reply(self.KEY, "May I go on?", actor="agent")
        self.quiet()
        self.js("window.__ahead = 31000, 1")
        self.said(2)
        self.assertEqual(self.store.get(self.KEY)["unread_replies"], 2)

    def test_another_question_in_the_same_place_and_a_file_they_have_to_send_are_told(self):
        self.make(Q)
        self.board()
        self.away()
        self.make([{"text": "Which colour?", "choices": ["Red", "Blue"]}])
        self.said()
        self.js("window.__ahead = 31000, 1")
        self.make([{"text": "Which colour?", "choices": ["Red", "Blue"]}, {"text": "Send me the list", "upload": True}])
        self.said(2)
        self.assertNotIn("colour", self.js("localStorage.getItem('ftask_told')"))

    def test_what_they_did_themselves_on_another_device_is_not_told_but_what_the_agent_does_next_is(self):
        self.make(Q, title="Their own click")
        self.make(key="t/w", title="Waiting", status="waiting", waiting_on="the shop")
        self.store.set_status(self.KEY, "done", actor="founder")
        self.board()
        self.away()
        self.store.set_status(self.KEY, "open", actor="founder")
        self.store.set_status("t/w", "open", actor="founder")
        self.until(self.tab, "document.querySelectorAll('.row').length === 2")
        self.store.set_answer(self.KEY, 0, ["Friday (recommended)"], actor="founder")
        self.quiet(4)
        self.store.set_answer(self.KEY, 0, [], actor="founder")       # and takes it back
        self.quiet(4)
        self.assertEqual(self.up(), [])
        self.make([{"text": "Which week?", "choices": ["This", "Next"]}], title="Their own click")
        self.assertEqual(self.said(), [["An agent needs you", "Their own click"]])

    def test_what_the_agent_does_right_after_they_reopened_it_is_told(self):
        self.make(Q)
        self.store.set_status(self.KEY, "done", actor="founder")
        self.board(more="window.__hold = false; const f = window.fetch; window.fetch = (...a) => window.__hold ? Promise.reject(new TypeError('held')) : f(...a);")
        self.away()
        self.js("window.__hold = true, 1")
        self.store.set_status(self.KEY, "open", actor="founder")
        self.make(Q + [{"text": "Which hall?", "choices": ["Big", "Small"]}])
        self.js("window.__hold = false, 1")
        self.assertEqual(self.said(), [["An agent needs you", "The card"]])

    def test_a_call_time_that_begins_on_a_task_they_once_reopened_is_told(self):
        self.make(call_windows=["2001-01-01 09:00-10:00"])
        self.store.set_status(self.KEY, "done", actor="founder")
        self.store.set_status(self.KEY, "open", actor="founder")
        self.board()
        self.away()
        self.quiet(4)
        self.make(call_windows=["00:00-12:00", "12:00-23:59"])
        self.assertEqual(self.said(), [["An agent needs you", "The card"]])

    def test_an_approval_that_the_agents_change_cancelled_is_told(self):
        step = {"text": "Approve this email", "value": "Hello Ben", "approve": True, "link": "https://example.com/a"}
        self.make([step])
        self.store.set_approval(self.KEY, 0, "as_written", actor="founder")
        self.board()
        self.away()
        self.make([{**step, "link": "https://example.com/b"}])
        self.assertEqual(self.said(), [["An agent needs you", "The card"]])

    def test_what_ended_and_comes_back_is_told_again_also_after_a_reload(self):
        self.make(key="t/other", title="Other")
        self.board(more="window.__away = true;")
        self.make(Q)
        self.said()
        self.store.set_status(self.KEY, "done", actor="founder")
        self.board(more="window.__away = true; window.__ahead = 31000;")
        self.assertEqual(self.up(), [])
        self.store.set_status(self.KEY, "open", actor="agent")
        self.assertEqual(self.said(), [["An agent needs you", "The card"]])

    def test_an_alert_goes_away_when_nothing_in_it_needs_them_any_more(self):
        self.board()
        self.away()
        self.make(Q)
        self.said()
        self.quiet(4)
        self.assertFalse(self.js("!!window.__up[0].closed"))
        self.store.set_status(self.KEY, "done", actor="founder")
        self.until(self.tab, "window.__up[0].closed === true")

    def test_the_test_alert_stays_long_enough_to_be_seen(self):
        self.board(on=False, may="default")
        self.press(TOGGLE)
        self.said()
        self.js("window.dispatchEvent(new Event('focus')), 1")
        self.quiet(6)
        self.assertFalse(self.js("!!window.__up[0].closed"))
        self.js("window.__ahead = 11000, 1")
        self.until(self.tab, "window.__up[0].closed === true")

    def test_a_reply_on_an_ask_waits_while_they_are_on_the_ask_page_but_a_task_does_not(self):
        self.make(key="ask/one", title="An ask")
        self.board()
        self.away()
        here = "setInterval(() => localStorage.setItem('ftask_here', JSON.stringify(['ask', Date.now(), 1])), 300), 1"
        self.js(here)
        self.js("localStorage.setItem('ftask_here', JSON.stringify(['ask', Date.now(), 1])), 1")
        self.store.add_reply("ask/one", "Working on it", actor="agent")
        self.quiet()
        self.assertEqual(self.up(), [])
        self.make(title="A task")
        self.assertEqual(self.said(), [["An agent needs you", "A task"]])

    def test_the_ask_page_says_that_they_are_there(self):
        self.board()
        self.tab.call("Page.navigate", url=f"http://localhost:{self.bport}/x/ask")
        self.until(self.tab, "!!document.querySelector('.ask') && (JSON.parse(localStorage.getItem('ftask_here') || '[]')[0] === 'ask')")

    def test_a_sign_in_that_ends_says_nothing_on_air_nor_after_sign_out(self):
        self.make()
        self.board()
        self.js("document.dispatchEvent(new KeyboardEvent('keydown', {altKey: true, shiftKey: true, code: 'KeyS', key: 'S', bubbles: true})), 1")
        self.until(self.tab, "document.documentElement.hasAttribute('data-stream') && !!document.querySelector('.row')")
        self.away()
        self.srv.app.sessions._rows.clear()
        self.make(Q)
        self.until(self.tab, "document.getElementById('signin').open")
        self.assertEqual(self.up(), [])
        self.open(script=STUB % ('"granted"', ON + "localStorage.removeItem('ftask.stream'); document.cookie = 'ftask_stream=0; path=/'; window.__away = true; localStorage.removeItem('ftask_session');"),
                  ready="document.getElementById('signin').open")       # the page as it is after Sign out in another tab
        self.quiet(3)
        self.assertEqual(self.up(), [])

    def test_a_sign_in_that_ran_out_in_the_background_is_said_once(self):
        self.board()
        first = self.tab
        self.board()
        self.away()
        self.ev(first, "window.__away = true, 1")
        self.srv.app.sessions._rows.clear()
        self.make(Q)
        for tab in (first, self.tab):
            self.until(tab, "document.getElementById('signin').open")
        self.assertEqual(self.both(first), [["Sign in to your board", "Your sign-in has ended, so alerts have stopped."]])


class AwayTests(CardCase):
    def test_a_background_tab_does_not_lengthen_the_sign_in(self):
        import urllib.request
        s = self.srv.app.sessions
        token = s.create()
        row = next(iter(s._rows.values()))
        row["until"] -= 1000
        was = row["until"]

        def read(**more):
            urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{self.bport}/api/tasks", headers={"X-Ftask-Session": token, **more}), timeout=10).read()
        read(**{"X-Ftask-Away": "1"})
        self.assertEqual(row["until"], was)
        read()
        self.assertGreater(row["until"], was)
        s.revoke(token)
        with self.assertRaises(urllib.error.HTTPError) as e:
            read(**{"X-Ftask-Away": "1"})
        self.assertEqual(e.exception.code, 401)
