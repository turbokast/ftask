"""Findings of a second opinion on the code that proved real."""
import os
import unittest
from unittest import mock

import test_approve_e2e as ap
from helpers import TempDbCase
from ftask import ask, tmux, waiting
from ftask import store as st
from chromecase import CHROME

KEY = "p/menu"
BOX = "document.querySelector('li.approve-step textarea')"
NOTICES = "[...document.querySelectorAll('.step-gone pre')].map(p => p.textContent)"


class EachAgentReadsForItselfTests(TempDbCase):
    """What one agent has read says nothing about another: each has its own mark, so none closes over words it has not read."""
    def setUp(self):
        super().setUp()
        self.s = st.Store(self.db)
        self.s.upsert({"project": "P", "title": "Menu", "key": KEY}, actor="p/claude")

    def by(self, who, fn, *a):
        session, actor = who
        with mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": session}):
            return fn(KEY, *a, actor=actor)

    def test_the_second_agent_to_read_is_refused_too(self):
        for first, second in ((("one", "p/claude"), ("two", "p/claude")), (("", "p/claude"), ("", "q/claude")), (("one", "p/claude"), ("", "gem/x"))):
            for said in ("mark_seen", "add_reply", "add_handled"):
                with self.subTest(first=first, second=second, said=said):
                    self.s.add_message(KEY, "is the soup right")
                    self.by(first, getattr(self.s, said), *([] if said == "mark_seen" else ["yes"]))
                    self.assertTrue(self.by(second, self.s.mark_seen))
                    self.assertFalse(self.by(second, self.s.mark_seen))               # once for each message
                    self.s.add_message(KEY, "and the fish")
                    with self.assertRaisesRegex(st.ValidationError, "wrote again"):
                        self.by(second, self.s.set_status, "done")
                    self.assertTrue(self.by(second, self.s.mark_seen))
                    self.assertTrue(self.by(second, self.s.set_status, "done")["changed"])
                    self.s.set_status(KEY, "open", actor="founder")

    def test_what_it_read_before_the_chat_moved_to_an_ask_counts_there(self):
        one = ("one", "p/claude")
        self.s.add_message(KEY, "is the soup right")
        self.by(one, self.s.mark_seen)
        a = ask.from_task(self.s, KEY, "%012x" % 1)["ask"]
        self.s.add_message(a, "and the fish")
        with mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "one"}):
            with self.assertRaisesRegex(st.ValidationError, "wrote again"):
                self.s.set_status(a, "done", actor="p/claude")
            self.assertTrue(self.s.mark_seen(a, "p/claude"))
            self.assertTrue(self.s.set_status(a, "done", actor="p/claude")["changed"])

    def test_reading_the_task_again_after_the_move_says_nothing_about_the_ask(self):
        self.s.add_message(KEY, "is the soup right")
        a = ask.from_task(self.s, KEY, "%012x" % 1)["ask"]
        self.s.add_message(a, "first in the ask")
        with mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "one"}):
            self.s.mark_seen(a, "p/claude")
        self.s.add_message(a, "and the fish")
        self.s.set_status(KEY, "open", actor="founder")
        self.s.add_message(KEY, "back here")
        with mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "one"}):
            self.s.mark_seen(KEY, "p/claude")
            with self.assertRaisesRegex(st.ValidationError, "wrote again"):
                self.s.set_status(a, "done", actor="p/claude")

    def test_a_message_unread_when_the_chat_moved_keeps_the_ask_open_until_it_is_read(self):
        one = ("one", "p/claude")
        self.s.add_message(KEY, "is the soup right")
        self.by(one, self.s.mark_seen)
        self.s.add_message(KEY, "and the fish")
        a = ask.from_task(self.s, KEY, "%012x" % 1)["ask"]
        with mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "one"}):
            with self.assertRaisesRegex(st.ValidationError, "wrote again"):
                self.s.set_status(a, "done", actor="p/claude")
            self.assertTrue(self.s.mark_seen(a, "p/claude"))
            self.assertFalse(self.s.mark_seen(a, "p/claude"))                                # once
            self.assertTrue(self.s.set_status(a, "done", actor="p/claude")["changed"])

    def test_what_came_along_and_was_first_read_in_the_ask_counts_as_read_there(self):
        self.s.add_message(KEY, "is the soup right")
        a = ask.from_task(self.s, KEY, "%012x" % 1)["ask"]
        with mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "one"}):
            self.assertTrue(self.s.mark_seen(a, "p/claude"))
            self.assertFalse(self.s.mark_seen(a, "p/claude"))
            self.s.add_message(a, "and the fish")
            with self.assertRaisesRegex(st.ValidationError, "wrote again"):
                self.s.set_status(a, "done", actor="p/claude")
            self.assertTrue(self.s.mark_seen(a, "p/claude"))
            self.assertTrue(self.s.set_status(a, "done", actor="p/claude")["changed"])

    def test_a_message_read_before_the_chat_moved_does_not_keep_the_ask_open(self):
        self.s.add_message(KEY, "is the soup right")
        self.by(("one", "p/claude"), self.s.mark_seen)
        a = ask.from_task(self.s, KEY, "%012x" % 1)["ask"]
        with mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "one"}):
            self.assertFalse(self.s.mark_seen(a, "p/claude"))                                # nothing new to write down
            self.assertTrue(self.s.set_status(a, "done", actor="p/claude")["changed"])

    def test_only_what_moved_with_the_chat_counts_when_a_task_is_moved_twice(self):
        self.s.add_message(KEY, "is the soup right")
        ask.from_task(self.s, KEY, "%012x" % 1)
        self.s.set_status(KEY, "open", actor="founder")
        self.s.add_message(KEY, "and the fish")
        with mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "one"}):
            self.s.mark_seen(KEY, "p/claude")                                                 # read on the task, before the second move
        b = ask.from_task(self.s, KEY, "%012x" % 2)["ask"]
        self.s.set_status(KEY, "open", actor="founder")
        self.s.add_message(KEY, "something else")                                             # after it: not of this ask
        with mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "one"}):
            self.assertFalse(self.s.mark_seen(b, "p/claude"))
            self.assertTrue(self.s.set_status(b, "done", actor="p/claude")["changed"])

    def test_what_moved_can_still_be_read_on_the_task_after_the_move(self):
        self.s.add_message(KEY, "is the soup right")
        self.by(("one", "p/claude"), self.s.mark_seen)
        self.s.add_message(KEY, "and the fish")
        a = ask.from_task(self.s, KEY, "%012x" % 1)["ask"]
        with mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "one"}):
            self.s.mark_seen(KEY, "p/claude")                                                 # both messages are there too
            self.s.add_reply(KEY, "both are fine", actor="p/claude")
            self.assertTrue(self.s.set_status(a, "done", actor="p/claude")["changed"])
        self.s.set_status(a, "open", actor="founder")
        self.s.add_message(a, "and the wine")
        with mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "one"}):
            with self.assertRaisesRegex(st.ValidationError, "wrote again"):
                self.s.set_status(a, "done", actor="p/claude")

    def test_what_it_read_before_an_earlier_move_counts_in_the_second_ask(self):
        for typed in ("and the wine", ""):
            with self.subTest(typed=typed):
                key = KEY + typed[:3].strip() + "x"
                self.s.upsert({"project": "P", "title": "Menu", "key": key}, actor="agent")
                self.s.add_message(key, "is the soup right")
                with mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "one"}):
                    self.s.mark_seen(key, "p/claude")
                ask.from_task(self.s, key, "%012x" % 1, "and the fish")
                self.s.set_status(key, "open", actor="founder")
                self.s.add_message(key, "and the bread")
                b = ask.from_task(self.s, key, "%012x" % 2, typed)["ask"]
                with mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "one"}):
                    with self.assertRaisesRegex(st.ValidationError, "wrote again"):
                        self.s.set_status(b, "done", actor="p/claude")
                    self.assertTrue(self.s.mark_seen(b, "p/claude"))
                    self.assertTrue(self.s.set_status(b, "done", actor="p/claude")["changed"])

    def test_a_message_in_the_ask_is_not_read_by_reading_the_task(self):
        for n, order in enumerate(((0, 1), (1, 0))):                                          # moved again first, or read first
            with self.subTest(order=order):
                key = KEY + "o%d" % n
                self.s.upsert({"project": "P", "title": "Menu", "key": key}, actor="p/claude")
                self.s.add_message(key, "is the soup right")
                a = ask.from_task(self.s, key, "%012x" % 1)["ask"]
                with mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "one"}):
                    self.s.mark_seen(a, "p/claude")
                self.s.add_message(a, "only in the ask")
                self.s.set_status(key, "open", actor="founder")
                self.s.add_message(key, "back on the task")
                with mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "one"}):
                    for step in order:
                        (lambda: ask.from_task(self.s, key, "%012x" % 2), lambda: self.s.mark_seen(key, "p/claude"))[step]()
                    with self.assertRaisesRegex(st.ValidationError, "wrote again"):
                        self.s.set_status(a, "done", actor="p/claude")
                    self.assertTrue(self.s.mark_seen(a, "p/claude"))
                    self.assertTrue(self.s.set_status(a, "done", actor="p/claude")["changed"])

    def test_a_look_in_passing_under_the_same_name_does_not_keep_the_message_from_its_pane(self):
        self.by(("one", "p/claude"), self.s.add_reply, "yes")
        self.s.add_message(KEY, "and the fish")
        t = self.s.get(KEY)
        self.by(("", "q/claude"), self.s.mark_seen)
        self.by(("two", "p/claude"), self.s.mark_seen)
        self.assertEqual(tmux._moot(self.s._conn(), t["id"], t["thread"][-1]["seq"], False), "")

    def test_seen_keeps_the_time_of_the_first_who_read_it(self):
        self.s.add_message(KEY, "is the soup right")
        self.by(("one", "p/claude"), self.s.mark_seen)
        at = self.s.get(KEY)["thread"][0]["status"]["seen"]
        with mock.patch.object(st, "now", lambda: "2099-01-01T00:00:00.000Z"):
            self.by(("two", "p/claude"), self.s.mark_seen)
        self.assertEqual(self.s.get(KEY)["thread"][0]["status"]["seen"], at)


class ALookInPassingTests(TempDbCase):
    """An agent that only looked at an ask another one has read is not the one that has it."""
    def setUp(self):
        super().setUp()
        self.s = st.Store(self.db)
        self.t = self.s.upsert({"project": "Ask", "title": "Soup", "key": ask.key_prefix() + "soup"}, actor="founder")["task"]["id"]
        self.first = self.message("is the soup right")

    def message(self, text):
        self.s.add_message(self.t, text)
        return self.s.get(self.t)["thread"][-1]["seq"]

    def by(self, session, fn, *a, **kw):
        with mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": session}):
            return fn(self.t, *a, **kw)

    def marks(self):
        return [e["detail"].get("also", False) for e in self.s.task_events(self.t) if e["kind"] == "seen"]

    def test_another_agent_is_started_when_the_one_that_read_it_has_ended(self):
        self.assertTrue(self.s.start_claim(self.t, self.first, "Codex", "started/codex", "one"))
        second = self.message("and the fish")
        self.by("one", self.s.mark_seen, "started/codex")
        self.s.start_ended(self.t, self.first, "one", "ended without an answer")
        self.by("two", self.s.mark_seen, "books/claude")
        self.assertEqual(self.marks(), [False, True])
        self.assertTrue(self.s.start_claim(self.t, second, "Codex", "started/codex", "three"))

    def test_not_while_the_one_that_read_it_first_may_be_at_work(self):
        self.by("one", self.s.mark_seen, "hotel/claude")
        self.by("two", self.s.mark_seen, "books/claude")
        self.assertFalse(self.s.start_claim(self.t, self.first, "Codex", "started/codex", "three"))

    def test_who_answered_before_does_not_look_in_passing(self):
        self.by("one", self.s.add_reply, "yes", actor="hotel/claude")
        self.message("and the fish")
        self.by("two", self.s.mark_seen, "books/claude")
        self.by("one", self.s.mark_seen, "hotel/claude")
        self.assertEqual(self.marks(), [False, False])


class ChangeWhileAWaitStartsTests(TempDbCase):
    """What happens while `ftask wait` is starting is not missed, whatever moment it falls on."""
    def setUp(self):
        super().setUp()
        self.s = st.Store(self.db)
        self.t = self.s.upsert({"project": "P", "title": "Menu", "key": KEY}, actor="p/claude")["task"]["id"]
        self.s.add_message(self.t, "is the soup right")

    def wait(self, kind, meanwhile, before=False, **kw):
        """`meanwhile` runs once, right after (or before) the wait has read the task."""
        real, ran = self.s.get, []
        def get(ref):
            t = None if before else real(ref)
            if not ran:
                ran.append(1)
                meanwhile()
            return t or real(ref)
        with mock.patch.object(self.s, "get", get):
            return waiting.wait(self.s, kind=kind, timeout=0, **(kw or {"ref": self.t}))

    def test_a_move(self):
        for before in (False, True):
            with self.subTest(before=before):
                r = self.wait("message", lambda: ask.from_task(self.s, self.t, "%012x" % before), before)
                self.assertFalse(r["timeout"])
                self.assertEqual(r["ask"], self.s.get(self.t)["moved_to"]["ask"])
                self.s.set_status(self.t, "open", actor="founder")
                self.s.add_message(self.t, "back here")

    def test_a_message_and_a_close(self):
        r = self.wait("message", lambda: self.s.add_message(self.t, "and the fish"))
        self.assertEqual([e["detail"]["text"] for e in r["events"]], ["and the fish"])
        r = self.wait("done", lambda: self.s.set_status(self.t, "done", actor="founder"))
        self.assertEqual((r["timeout"], r["events"][0]["kind"]), (False, "done"))

    def test_a_task_that_is_not_there_is_still_an_error(self):
        with self.assertRaises(st.NotFound):
            waiting.wait(self.s, ref="no/such", timeout=0)


@unittest.skipUnless(CHROME, "Chrome is not installed")
class AnotherStepAtTheQuestionsPlaceTests(ap.ApproveUiCase):
    """They are typing in a question's box when another step comes to its place: the page goes on, and their words stay."""
    Q = {"text": "Send it?", "choices": ["Yes", "No"]}
    PRESSED = "[...document.querySelectorAll('.choice')].map(b => b.getAttribute('aria-pressed'))"
    OWN = "document.querySelector('.q-own input')"

    def put(self, *steps):
        self.make(steps=list(steps))

    def open_typing(self, words="only if Sam agrees"):
        self.open_board(ready="document.querySelectorAll('.choice').length === 2")
        self.js("(() => { const o = %s; o.focus(); o.value = %r; o.dispatchEvent(new Event('input')); return true; })()" % (self.OWN, words))

    def reads(self, say="have a look"):
        """The page has read the list and gone through the whole open card: a reply shows at the end of it."""
        self.store.add_reply("t/mail", say, actor="agent")
        self.js("document.dispatchEvent(new Event('visibilitychange')); true")
        self.until(self.tab, "document.querySelector('.detail .card').textContent.includes(%r)" % say)
        self.assertEqual(self.js("document.getElementById('conn').textContent"), "")          # a crash here says "Offline, retrying"

    def test_an_approved_text_moves_into_the_place_of_the_question(self):
        self.put(self.Q, self.step())
        self.store.set_approval("t/mail", 1, "changed", text="My version.", actor="founder")
        self.open_typing()
        self.put(self.step(), self.Q)
        self.assertEqual(self.store.get("t/mail")["answers"][0]["words"], "My version.")      # the move put it there
        self.reads()
        self.assertEqual((self.js(self.OWN + ".value"), self.js(self.PRESSED)), ("only if Sam agrees", ["false", "false"]))
        self.until(self.tab, "!document.querySelector('.choice').disabled")                   # it stands lower now, so it waits a moment
        self.js("document.querySelector('.choice').click(); true")                            # refused: the question is not here now
        self.until(self.tab, NOTICES + ".includes('only if Sam agrees')")
        self.until(self.tab, BOX + " !== null")
        self.assertEqual(self.store.get("t/mail")["answers"].get(1), None)

    def test_a_pick_for_another_question_is_not_shown_on_this_one(self):
        self.put(self.Q)
        self.open_typing()
        self.put({"text": "Delete it?", "choices": ["Now", "Later"]})
        self.store.set_answer("t/mail", 0, ["Now"], actor="founder")                          # from their phone
        self.reads()
        self.assertEqual(self.js(self.PRESSED), ["false", "false"])
        self.assertFalse(self.js("document.querySelector('.choices').closest('li').classList.contains('is-done')"))
        self.assertEqual(self.js(self.OWN + ".value"), "only if Sam agrees")

    def test_a_tick_of_another_step_is_not_shown_on_this_one(self):
        self.put(self.Q, "Pay Sam")
        self.open_typing()
        ticks = "[...document.querySelectorAll('.detail input[data-index]')].map(c => [c.checked, c.closest('li').classList.contains('is-done')])"
        self.store.set_step("t/mail", 1, True, actor="founder")                               # from their phone: this one is
        self.reads()
        self.assertEqual(self.js(ticks), [[True, True]])
        self.put("Pay Sam", self.Q)
        self.store.set_answer("t/mail", 1, ["Yes"], actor="founder")
        self.assertEqual(self.store.get("t/mail")["steps_done"], [1])
        self.reads("and again")
        self.assertEqual(self.js(ticks), [[False, False]])

    def test_a_tick_stays_when_only_the_link_changed(self):
        self.put(self.Q, {"text": "Pay Sam", "link": "https://example.com/a"})
        self.store.set_step("t/mail", 1, True, actor="founder")
        self.open_typing()
        self.put(self.Q, {"text": "Pay Sam", "link": "https://example.com/b"})
        self.assertEqual(self.store.get("t/mail")["steps_done"], [1])
        self.reads()
        self.assertTrue(self.js("document.querySelector('.detail input[data-index]').checked"))

    def test_a_tick_stays_with_its_own_step_when_two_read_the_same(self):
        a, b = [{"text": "Open the page", "link": "https://example.com/" + x} for x in "ab"]
        self.put(self.Q, a, b)
        self.open_typing()
        self.put(self.Q, b, a)
        self.store.set_step("t/mail", 1, True, actor="founder")
        self.reads()
        self.assertEqual(self.js("[...document.querySelectorAll('.detail input[data-index]')].map(c => c.checked)"), [False, False])

    def test_a_tick_does_not_go_to_a_step_that_went_when_two_read_the_same(self):
        a, b, c = [{"text": "Open the page", "link": "https://example.com/" + x} for x in "abc"]
        self.put(self.Q, a, b)
        self.open_typing()
        self.put(self.Q, b, c)
        self.store.set_step("t/mail", 1, True, actor="founder")                               # b, drawn below
        self.reads()
        self.assertEqual(self.js("[...document.querySelectorAll('.detail input[data-index]')].map(c => c.checked)"), [False, False])

    def test_on_air_a_tick_is_not_shown_on_another_step_that_reads_the_same(self):
        self.put(self.Q, "Email bob@example.com")
        self.open_board("?stream=1", ready="document.documentElement.hasAttribute('data-stream') && document.querySelectorAll('.choice').length === 2")
        shown = "document.querySelector('.detail input[data-index]').closest('li').textContent"
        was = self.js(shown)
        self.assertNotIn("bob", was)
        self.js("(() => { const o = %s; o.focus(); o.value = 'only if'; o.dispatchEvent(new Event('input')); return true; })()" % self.OWN)
        ticked = "document.querySelector('.detail input[data-index]').checked"
        self.store.set_step("t/mail", 1, True, actor="founder")
        self.reads()
        self.assertTrue(self.js(ticked))                                                      # its own tick shows
        self.put(self.Q, "Email sam@example.com")
        self.store.set_step("t/mail", 1, True, actor="founder")
        self.reads("and again")
        self.assertEqual((self.js(ticked), self.js(shown)), (False, was))

    def test_the_same_question_still_shows_an_answer_from_another_device(self):
        self.put(self.Q)
        self.open_typing()
        self.store.set_answer("t/mail", 0, ["No"], actor="founder")
        self.reads()
        self.assertEqual(self.js(self.PRESSED), ["false", "true"])


if __name__ == "__main__":
    unittest.main()
