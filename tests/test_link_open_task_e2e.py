"""A task opened from a link is a task like any other once it is open, in a real headless Chrome: when it is done, the next one
takes its place. And a link to the task that is open keeps it open, whatever view the link names, with the words they are typing."""
import json
import time
import unittest

import helpers  # noqa: F401
from chromecase import CHROME
from test_approve_e2e import ApproveUiCase

TITLE = "(document.querySelector('.card h3') || {}).textContent"
NEW = TITLE + " === 'Brand new'"
READS = "performance.getEntriesByType('resource').filter(e => e.name.includes('/api/tasks?since=') && e.responseEnd > 0).length"
CHAT = "document.querySelector('.chat textarea')"


@unittest.skipUnless(CHROME, "Chrome is not installed")
class LinkToOpenTaskTests(ApproveUiCase):
    def setUp(self):
        super().setUp()
        self.store.upsert({"project": "Studio", "title": "Q", "key": "t/q", "priority": 50}, actor="agent")

    def add(self, **kw):
        return self.store.upsert({"project": "Studio", "title": "Brand new", "key": "t/new", "priority": 10, **kw}, actor="agent")["task"]

    def go(self, to):
        self.js("location.hash = %s; true" % json.dumps(to))

    def open_link(self, to):
        self.open_board(to, ready=NEW)

    def follow(self, to, view):
        """Follow a link, and wait until the page has made it one of its own addresses and has read the list again."""
        time.sleep(1.1)                                      # a list younger than that is not read again
        before = self.js(READS)
        self.go(to)
        self.until(self.tab, READS + " > %d" % before)
        time.sleep(0.3)
        self.until(self.tab, "location.hash.includes('view=%s') && location.hash.includes(%s)" % (view, json.dumps("task=" + self.store.get("t/new")["id"])))
        self.assertTrue(self.js(NEW))

    def say(self, text):
        self.js("(() => { const t = %s; t.value = %s; t.dispatchEvent(new Event('input')); return true; })()" % (CHAT, json.dumps(text)))

    def finish(self):
        self.store.set_status("t/new", "done", actor="founder")
        self.until(self.tab, TITLE + " !== 'Brand new' && !!" + TITLE)
        self.assertIn("view=todo", self.js("location.hash"))

    def test_a_task_opened_by_its_id_makes_way_for_the_next_one_when_it_is_done(self):
        t = self.add()
        self.open_link("#task=" + t["id"])
        self.assertIn("view=todo", self.js("location.hash"))
        self.finish()

    def test_a_board_left_alone_after_a_link_does_not_read_its_list_again_and_again(self):
        t = self.add()
        self.open_board(task="t/q", ready=TITLE + " === 'Q'")
        self.follow("#task=" + t["id"], "todo")
        helpers.eventually(lambda: self.store.snapshot()["version"] > self.store.version())      # the mark that it was opened is stored
        self.follow("#task=" + t["id"], "todo")              # so this read counts it
        before = self.js(READS)
        time.sleep(12)                                       # two polls
        self.assertEqual(self.js(READS), before)
        self.store.set_status("t/new", "done", actor="founder")
        self.until(self.tab, TITLE + " === 'Q'")             # and a real change still comes in

    def test_the_same_when_the_link_was_followed_on_the_open_board(self):
        t = self.add()
        self.open_board(task="t/q", ready=TITLE + " === 'Q'")
        self.follow("#task=" + t["id"], "todo")
        self.finish()

    def test_the_link_followed_twice_changes_nothing(self):
        t = self.add()
        self.open_link("#task=" + t["id"])
        for to in ("#task=" + t["id"], "#task=t/new", "#task=" + t["id"]):
            self.follow(to, "todo")
        self.finish()

    def test_the_only_task_goes_back_to_the_list_when_it_is_done(self):
        t = self.add(waiting_on="Sam")
        self.open_link("#task=" + t["id"])
        self.store.set_status(t["id"], "done", actor="founder")
        self.until(self.tab, "!document.querySelector('.card') && !location.hash.includes('task=')")
        self.assertIn("view=waiting", self.js("location.hash"))

    def test_a_link_that_names_another_view_keeps_the_open_task(self):
        t = self.add(waiting_on="Sam")
        self.open_link("#task=t/new")
        for to in ("#view=todo&task=" + t["id"], "#view=done&task=" + t["id"], "#view=waiting&project=Other&task=" + t["id"], "#task=" + t["id"], "#task=t/new"):
            self.follow(to, "waiting")

    def test_a_filter_in_the_link_stays(self):
        t = self.add()
        self.open_link("#project=Studio&task=" + t["id"])
        self.assertIn("project=Studio", self.js("location.hash"))
        self.finish()
        self.assertIn("project=Studio", self.js("location.hash"))

    def test_the_words_they_are_typing_stay_and_nothing_says_that_the_task_left(self):
        t = self.add(waiting_on="Sam")
        self.open_link("#task=t/new")
        self.say("half a thought")
        for to in ("#task=" + t["id"], "#task=t/new", "#view=todo&task=" + t["id"]):
            self.follow(to, "waiting")
            self.assertEqual(self.js(CHAT + ".value"), "half a thought")
            self.assertFalse(self.js("!!document.querySelector('.left-note')"))      # it has not gone anywhere

    def test_a_link_to_a_task_that_was_closed_while_they_typed_opens_it_where_it_is_now(self):
        t = self.add()
        self.open_link("#task=" + t["id"])
        self.say("half a thought")
        self.store.set_status(t["id"], "done", actor="agent")
        self.until(self.tab, "!!document.querySelector('.left-note')")               # kept, because of the words
        self.follow("#task=" + t["id"], "done")
        self.assertEqual(self.js(CHAT + ".value"), "half a thought")
        self.assertFalse(self.js("!!document.querySelector('.left-note')"))

    def test_a_task_that_was_closed_before_the_page_heard_of_it_opens_in_done(self):
        t = self.add()
        self.open_board(task="t/q", ready=TITLE + " === 'Q'")
        for to in ("#task=" + t["id"], "#task=t/new"):
            self.js("window.__f = window.__f || window.fetch; window.fetch = (u, o) => String(u).includes('/api/version') ? new Promise(() => {}) : window.__f(u, o); true")
            time.sleep(0.5)                                  # a poll that was on its way
            self.store.set_status(t["id"], "done", actor="founder")
            self.follow(to, "done")
            self.js("window.fetch = window.__f; true")
            self.store.set_status(t["id"], "open", actor="founder")
            self.go("#task=t/q")
            self.until(self.tab, TITLE + " === 'Q' && document.getElementById('pg-pos').textContent.includes('of 2')")

    def test_words_typed_before_the_list_was_read_again_keep_the_card(self):
        t = self.add()
        self.open_board(task="t/q", ready=TITLE + " === 'Q'")
        time.sleep(1.1)
        self.js("(() => { const f = window.fetch; window.fetch = async (u, o) => { if (String(u).includes('/api/version')) return new Promise(() => {}); "
                "if (!window.__go && String(u).includes('/api/tasks?')) await new Promise(k => { window.__go = k; }); return f(u, o); }; return true; })()")
        self.go("#task=" + t["id"])
        self.until(self.tab, NEW + " && !!window.__go")
        self.say("half a thought")
        self.store.set_status(t["id"], "done", actor="agent")
        self.js("window.__go(); true")
        self.until(self.tab, "!!document.querySelector('.left-note')")
        self.assertEqual(self.js(CHAT + ".value"), "half a thought")

    def test_mark_done_right_after_the_link_shows_the_next_one(self):
        t = self.add()
        self.open_board(task="t/q", ready=TITLE + " === 'Q'")
        self.js("location.hash = '#task=%s'; window.addEventListener('hashchange', () => [...document.querySelectorAll('.card .actions button')].find(b => b.textContent === 'Mark done').click(), { once: true }); true" % t["id"])
        self.until(self.tab, TITLE + " === 'Q'")
        self.assertEqual(self.store.get("t/new")["status"], "done")

    def test_a_link_to_an_ask_that_was_closed_while_they_typed_keeps_their_words(self):
        self.store.upsert({"project": "Ask", "title": "Brand new", "key": "founder/ask/x1", "steps": [{"text": "Which?", "choices": ["A", "B"]}]}, actor="agent")
        t = self.store.get("founder/ask/x1")
        self.open_link("#task=" + t["id"])
        self.say("half a thought")
        self.store.set_status(t["id"], "done", actor="agent")
        self.until(self.tab, "!!document.querySelector('.left-note')")
        self.go("#task=" + t["id"])
        time.sleep(2)
        self.assertEqual(self.js("location.pathname + " + CHAT + ".value"), "/half a thought")

if __name__ == "__main__":
    unittest.main()
