"""Sign out asks first when a tab holds a note or an answer that is typed and not saved (real headless Chrome)."""
import json
import unittest
from unittest import mock

import helpers  # noqa: F401
from ftask import redact, server, store as st
from chromecase import CHROME
from test_approve_e2e import ApproveUiCase

NOTE, OWN = "document.querySelector('.note textarea')", "document.querySelector('.q-own input')"
MARKS = "Object.keys(localStorage).filter(k => k.startsWith('ftask-typed-')).length"


@unittest.skipUnless(CHROME, "Chrome is not installed")
class SignOutWordsTests(ApproveUiCase):
    def open_question(self, query=""):
        t = self.store.upsert({"project": "Studio", "title": "Q", "key": "t/q", "steps": ["Read it", {"text": "Which day?", "choices": ["Mon", "Tue"]}]}, actor="agent")["task"]
        self.open_board(query=query, task=t["id"], ready="document.querySelectorAll('.choice').length === 2")
        return self.tab

    def type_in(self, box, text):
        self.js("(() => { const b = %s; b.focus(); b.value = %s; b.dispatchEvent(new Event('input', { bubbles: true })); return true; })()" % (box, json.dumps(text)))

    def leave_box(self):
        self.js("document.activeElement.dispatchEvent(new Event('blur')); true")

    def asks(self, tab):
        self.ev(tab, "window.asked = 0; window.confirm = () => { window.asked++; return false; }; document.getElementById('sign-out').click(); true")
        return self.ev(tab, "window.asked || 0")      # gone when it signed out at once: a question, answered no, keeps the page

    def two_tabs(self, query=""):
        other = self.open_question(query)
        self.open_question(query)
        return other, self.tab

    def test_words_in_another_tab_are_asked_about(self):
        for query in ("", "?stream=1"):
            for box, text in ((NOTE, "ring Sam first"), (OWN, "Friday")):
                with self.subTest(box=box, query=query):
                    first, _ = self.two_tabs(query)
                    self.type_in(box, text + query)              # never what is stored already
                    self.until(first, MARKS + " === 1")       # what one tab stores reaches another a moment later
                    self.assertEqual(self.asks(first), 1)
                    self.leave_box()                          # saved: nothing to ask about
                    self.until(self.tab, MARKS + " === 0")

    def test_words_that_could_not_be_saved_are_asked_about_in_this_tab_and_another(self):
        for box, name, text in ((NOTE, "set_note", "ring Sam first"), (OWN, "set_answer", "Friday")):
            with self.subTest(box=box):
                first, _ = self.two_tabs()
                with mock.patch.object(self.store, name, side_effect=st.DatabaseBusy("database is busy")):
                    self.type_in(box, text)
                    self.leave_box()
                    self.until(self.tab, "/Not saved/.test(%s.closest('.note, .q-own').querySelector('.save-state').textContent)" % box)
                self.until(first, MARKS + " === 1")           # what one tab stores reaches another a moment later
                self.assertEqual(self.asks(first), 1)
                self.assertEqual(self.asks(self.tab), 1)
                self.type_in(box, text)
                self.leave_box()
                self.until(self.tab, MARKS + " === 0")

    def test_words_taken_out_again_or_a_closed_tab_leave_no_question(self):
        first, _ = self.two_tabs()
        self.type_in(NOTE, "x")
        self.type_in(NOTE, "")
        self.assertEqual(self.js(MARKS), 0)
        with mock.patch.object(self.store, "set_answer", side_effect=st.DatabaseBusy("database is busy")):      # an own answer is in its box alone
            self.type_in(OWN, "x")
            self.assertEqual(self.js(MARKS), 1)
            self.tab.call("Page.navigate", url="about:blank")
            self.until(first, MARKS + " === 0")

    def test_a_note_saved_by_the_click_itself_is_not_asked_about(self):
        self.open_question()
        self.js("(() => { const f = window.fetch; window.fetch = async (u, o) => { if (String(u).endsWith('/note')) await new Promise(k => setTimeout(k, 700)); return f(u, o); }; return true; })()")
        self.type_in(NOTE, "ring Sam first")
        self.leave_box()
        self.assertEqual(self.asks(self.tab), 0)
        self.until(self.tab, "document.readyState === 'complete' && document.getElementById('signin') && document.getElementById('signin').open")
        self.assertEqual(self.store.get("t/q")["note"], "ring Sam first")

    def test_a_task_left_with_an_unsaved_note_is_asked_about_until_it_is_saved(self):
        self.open_question()
        with mock.patch.object(self.store, "set_note", side_effect=st.DatabaseBusy("database is busy")):
            self.type_in(NOTE, "x")
            self.js("location.hash = '#view=todo'; true")
            self.until(self.tab, "!document.querySelector('.card')")
            self.assertEqual(self.js(MARKS), 1)                # it is kept in this tab
        self.js("location.hash = '#task=t/q'; true")
        helpers.eventually(lambda: self.store.get("t/q")["note"] == "x")
        self.until(self.tab, MARKS + " === 0")

    LATE = "(() => { const f = window.fetch; window.fetch = async (u, o) => { if (String(u).endsWith('/note')) await new Promise(k => setTimeout(k, %d)); return f(u, o); }; return true; })()"

    def to_the_list(self):
        self.js("document.activeElement.blur(); location.hash = '#view=todo'; true")
        self.until(self.tab, "!document.querySelector('.card')")

    def test_a_note_still_on_its_way_from_a_task_they_left_is_asked_about(self):
        first, _ = self.two_tabs()
        self.js(self.LATE % 2500)
        self.type_in(NOTE, "ring Sam first")
        self.leave_box()
        self.to_the_list()
        self.until(first, MARKS + " === 1")
        self.assertEqual(self.asks(first), 1)
        self.until(first, MARKS + " === 0")                   # stored, and nothing to ask about any more
        self.assertEqual(self.store.get("t/q")["note"], "ring Sam first")

    def test_a_save_that_takes_too_long_is_asked_about(self):
        self.open_question()
        self.js(self.LATE % 14000)
        self.type_in(NOTE, "ring Sam first")
        self.leave_box()
        self.to_the_list()
        self.js("window.asked = 0; window.confirm = () => { window.asked++; return false; }; document.getElementById('sign-out').click(); true")
        self.until(self.tab, "window.asked === 1")

    def test_a_note_that_failed_comes_back_after_streaming_mode_and_leaves_no_question(self):
        self.open_question()
        with mock.patch.object(self.store, "set_note", side_effect=st.DatabaseBusy("database is busy")):
            self.type_in(NOTE, "x")
            self.leave_box()
            self.until(self.tab, "/Not saved/.test(document.querySelector('.note .save-state').textContent)")
            self.js("document.getElementById('stream-toggle').click(); true")
            self.until(self.tab, "document.documentElement.hasAttribute('data-stream') && !!document.querySelector('.card')")
            self.assertEqual(self.js("document.querySelector('.note textarea').value"), "")        # kept in the tab, never shown on air
        self.js("window.confirm = () => true; document.getElementById('stream-toggle').click(); true")
        helpers.eventually(lambda: self.store.get("t/q")["note"] == "x")                            # off air it is tried again
        self.until(self.tab, MARKS + " === 0")
        self.assertEqual(self.asks(self.tab), 0)

    def test_the_words_are_kept_in_this_tab_only(self):
        self.open_question()
        self.type_in(NOTE, "ring Sam first")
        self.assertNotIn("ring Sam", self.js("JSON.stringify({ ...localStorage })"))

    def test_on_air_a_step_can_be_ticked_after_a_restart(self):
        self.open_question("?stream=1")
        with mock.patch.object(redact, "_REV_KEY", b"another run"):
            app = server.App(self.db)
            app.sessions = self.srv.app.sessions
            self.srv.app, self.store = app, app.store
            self.js("document.querySelector('input[data-index]').click(); true")
            helpers.eventually(lambda: self.store.get("t/q")["steps_done"] == [0])


del ApproveUiCase
