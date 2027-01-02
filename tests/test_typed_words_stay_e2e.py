"""They are typing on the open task when it leaves the view under them: their words and the card stay until they go on by themselves.
In a real headless Chrome. Also whose a task is on air, where the page gets no keys, and what Done counts."""
import json
import pathlib
import tempfile
import threading
import time
import unittest
from unittest import mock

import helpers  # noqa: F401
from ftask import ask, redact, store as st
from test_approve_e2e import ApproveUiCase, OPENING
from chromecase import CHROME

NOTE, CHAT = "document.querySelector('.note textarea')", "document.querySelector('.chat textarea')"
OWN, EDIT = "document.querySelector('.q-own input')", "document.querySelector('li.approve-step textarea')"
TITLE = "(document.querySelector('.card h3') || {}).textContent"
BAR = "(document.querySelector('.left-note') || {}).textContent"


@unittest.skipUnless(CHROME, "Chrome is not installed")
class TypedWordsStayTests(ApproveUiCase):
    def setUp(self):
        super().setUp()
        self.other = self.put("Second task", "t/two")

    def put(self, title, key, **kw):
        return self.store.upsert({"project": "Studio", "title": title, "key": key, **kw}, actor="agent")["task"]

    def open_board(self, *a, **kw):
        super().open_board(*a, **kw)
        self.tab.call("Emulation.setFocusEmulationEnabled", enabled=True)      # else a tab nobody looks at gets no blur

    def write(self, box, text, focus=True):
        self.js("(() => { const b = %s; %s b.value = %s; b.dispatchEvent(new Event('input')); return true; })()"
                % (box, "b.focus();" if focus else "", json.dumps(text)))

    def close(self, status="done", key="t/mail", **kw):
        self.store.set_status(key, status, actor="agent", **kw)
        self.until(self.tab, "!!document.querySelector('.left-note')")

    def stand_still(self):
        """Buttons that something above them has just moved wait a moment; so does he."""
        self.until(self.tab, "[...document.querySelectorAll('.approve-step .ap-actions button')].filter(b => b.offsetParent && b.textContent === 'Do not send').every(b => !b.disabled)")

    def press(self, label):
        self.js("[...document.querySelectorAll('.card .actions button')].find(b => b.offsetParent && b.textContent === %s).click(); true" % json.dumps(label))

    def shown_buttons(self):
        return self.js("[...document.querySelectorAll('.card .actions button')].filter(b => b.offsetParent).map(b => b.textContent)")

    def test_a_note_half_typed_when_the_agent_closes_the_task(self):
        self.open_board()
        self.write(NOTE, "Ring Sam fir")
        self.close()
        self.assertEqual(self.js("[%s, %s.value, document.activeElement === %s]" % (TITLE, NOTE, NOTE)), ["Approve the reply", "Ring Sam fir", True])
        self.assertIn("marked done while you were writing", self.js(BAR))
        self.assertEqual(self.shown_buttons(), ["Go to the next task", "Reopen it"])
        self.write(NOTE, "Ring Sam first")
        self.press("Go to the next task")
        self.until(self.tab, TITLE + " === 'Second task'")
        helpers.eventually(lambda: self.store.get("t/mail")["note"] == "Ring Sam first")
        self.assertEqual(self.js("document.querySelectorAll('.left-note').length"), 0)

    def test_a_message_can_still_be_sent_and_the_card_waits_for_them(self):
        self.open_board()
        self.write(CHAT, "wait for my call", focus=False)
        self.close("cancelled")
        self.assertIn("was cancelled", self.js(BAR))
        self.js("[...document.querySelectorAll('.chat button')].find(b => b.textContent === 'Send').click(); true")
        self.until(self.tab, "/wait for my call/.test(document.querySelector('.thread').textContent)")
        self.js("document.activeElement.blur(); true")
        time.sleep(2.5)                                   # nothing is typed any more: it still does not go by itself
        self.assertEqual(self.js(TITLE), "Approve the reply")
        self.press("Go to the next task")
        self.until(self.tab, TITLE + " === 'Second task'")

    def test_next_goes_to_the_task_that_took_its_place(self):
        self.put("Third task", "t/three")
        for button, title in (("next", "Third task"), ("prev", "Approve the reply")):
            with self.subTest(button):
                self.store.set_status("t/two", "open", actor="agent")
                self.open_board("#task=t/two", ready="!!" + NOTE)
                self.write(NOTE, "x " + button)
                self.close(key="t/two")
                self.js("document.getElementById('pg-%s').click(); true" % button)
                self.until(self.tab, TITLE + " === '%s'" % title)
                helpers.eventually(lambda: self.store.get("t/two")["note"] == "x " + button)

    def test_an_edit_survives_and_can_be_approved_after_reopening(self):
        self.open_board()
        self.write(EDIT, "Hello Sam, Tuesday.")
        self.close()
        self.assertEqual(self.js("[%s.value, %s.readOnly]" % (EDIT, EDIT)), ["Hello Sam, Tuesday.", False])
        self.assertIn("Reopen it to approve", self.js(BAR))
        self.press("Reopen it")
        self.until(self.tab, "!document.querySelector('.left-note') && document.querySelector('li.approve-step .ap-actions') && !document.querySelector('.ap-actions').hidden")
        self.assertEqual(self.store.get("t/mail")["status"], "open")
        self.assertEqual(self.js(EDIT + ".value"), "Hello Sam, Tuesday.")
        self.click("Approve my changes")
        helpers.eventually(self.decision)
        self.assertEqual(self.decision()["text"], "Hello Sam, Tuesday.")
        self.write(NOTE, "and again")                      # reopening is no leave to take the card the next time
        self.close()
        self.assertEqual(self.js(NOTE + ".value"), "and again")

    def test_parked_while_they_answer(self):
        self.put("Which colour?", "t/q", steps=[{"text": "Pick", "choices": ["Red", "Blue"]}])
        self.open_board("#task=t/q", ready="!!" + OWN)
        self.write(OWN, "Gre")
        self.close("waiting", "t/q", waiting_on="the printer")
        self.assertEqual(self.js(OWN + ".value"), "Gre")
        self.assertIn("went to Waiting", self.js(BAR))
        self.write(OWN, "Green")
        self.press("Go to the next task")
        helpers.eventually(lambda: self.store.get("t/q")["answers"].get(0) == ["Green"])

    def test_an_agents_job_whose_question_is_taken_away(self):
        self.put("Sort it", "t/agents/s", project="Agents", steps=[{"text": "Pick", "choices": ["Red", "Blue"]}])
        self.open_board("#task=t/agents/s", ready="!!" + OWN)
        self.write(CHAT, "leave the red")
        self.put("Sort it", "t/agents/s", project="Agents", steps=["Sort"])
        self.until(self.tab, "!!document.querySelector('.left-note')")
        self.until(self.tab, "/needs nothing from you/.test(%s)" % BAR)
        self.assertEqual(self.js("[%s, %s.value]" % (TITLE, CHAT)), ["Sort it", "leave the red"])

    def test_a_note_that_could_not_be_saved_is_not_left_behind_without_a_word(self):
        for name, press in (("go", lambda: self.press("Go to the next task")), ("pager", lambda: self.js("[...document.querySelectorAll('#pg-prev, #pg-next')].find(b => !b.disabled).click(); true"))):
            with self.subTest(name):
                self.store.set_status("t/mail", "open", actor="agent")
                self.open_board()
                self.write(NOTE, "Ring Sam first " + name)
                self.close()
                with mock.patch.object(self.store, "set_note", side_effect=st.DatabaseBusy("database is busy")):
                    press()
                    self.until(self.tab, "/your note is not saved/.test(%s)" % BAR)
                    self.assertEqual(self.js("[%s, %s.value]" % (TITLE, NOTE)), ["Approve the reply", "Ring Sam first " + name])
                    press()
                    self.until(self.tab, TITLE + " === 'Second task'")

    def test_a_task_they_reopened_stays_too_when_its_call_time_ends(self):
        self.open_board()
        self.write(NOTE, "a")
        self.close()
        self.press("Reopen it")
        self.until(self.tab, "!document.querySelector('.left-note') && %s === 'Approve the reply'" % TITLE)
        self.write(NOTE, "ab")
        self.make(call_windows=["2020-01-01 08:00-08:30"])
        self.until(self.tab, "/time to ring has passed/.test(%s)" % BAR)
        self.assertEqual(self.js("[%s, %s.value]" % (TITLE, NOTE)), ["Approve the reply", "ab"])

    def test_streaming_mode_with_a_kept_card(self):
        self.open_board()
        self.write(NOTE, "x")
        self.close()
        self.js("document.getElementById('stream-toggle').click(); true")
        self.until(self.tab, "document.documentElement.hasAttribute('data-stream') && %s === 'Approve the reply'" % TITLE)
        self.assertEqual(self.js("[document.getElementById('conn').textContent, document.querySelectorAll('.left-note').length]"), ["", 0])

    def test_the_last_one_leads_back_to_the_list(self):
        self.store.set_status("t/two", "done", actor="agent")
        self.open_board()
        self.write(NOTE, "x")
        self.close()
        self.press("Back to the list")
        self.until(self.tab, "!document.querySelector('.card')")

    def test_without_typing_the_next_one_comes_as_before(self):
        self.open_board()
        self.store.set_status("t/mail", "done", actor="agent")
        self.until(self.tab, TITLE + " === 'Second task'")

    def test_their_own_done_moves_on_though_an_edit_is_dropped(self):
        self.open_board()
        self.write(EDIT, "Mine.", focus=False)
        self.js("window.confirm = () => true; true")
        self.press("Mark done")
        self.until(self.tab, "!document.querySelector('.not-closed').hidden")
        self.press("Mark done")
        self.until(self.tab, TITLE + " === 'Second task'")
        self.assertEqual(self.store.get("t/mail")["status"], "done")

    def test_an_unsent_message_shows_on_the_closed_card_after_a_reload(self):
        self.open_board()
        self.write(CHAT, "wait")
        self.close()
        self.js("window.__old = true; location.reload(); true")
        self.until(self.tab, "!window.__old && document.readyState === 'complete' && !!" + CHAT)
        self.assertEqual(self.js(CHAT + ".value"), "wait")

    def test_a_message_box_they_only_stand_in_after_a_send_by_keyboard_does_not_hold_the_card(self):
        self.open_board()
        self.js("const b = document.querySelector('.chat textarea'); b.dataset.back = '1'; b.focus(); true")      # put there by the page (handBack)
        self.store.set_status("t/mail", "done", actor="agent")
        self.until(self.tab, TITLE + " === 'Second task'")

    def test_an_agents_job_stays_when_it_stops_being_late_and_goes_when_they_hide_it(self):
        self.put("Sort the pictures", "t/agents/pics", waiting_on="date 2020-01-01")
        self.open_board("#view=waiting&task=t/agents/pics", ready="!!" + CHAT)
        self.write(CHAT, "leave the red")
        self.put("Sort the pictures", "t/agents/pics", waiting_on="date 2099-01-01")
        self.until(self.tab, "/needs nothing from you/.test(%s)" % BAR)
        self.assertEqual(self.js(CHAT + ".value"), "leave the red")
        self.js("document.getElementById('claude-hidden-btn').click(); true")            # show them: it is back in the list
        self.until(self.tab, "!document.querySelector('.left-note')")
        self.js("document.getElementById('claude-hidden-btn').click(); true")
        self.until(self.tab, "!document.querySelector('.card')")

    def test_a_deleted_or_vanished_task_keeps_its_card(self):
        self.open_board()
        self.write(NOTE, "x")
        c = self.store._conn()
        try:
            c.execute("PRAGMA foreign_keys=OFF")
            c.execute("DELETE FROM tasks WHERE key='t/mail'"); c.commit()
        finally:
            c.close()
        self.put("Third task", "t/three")                 # something the page hears of
        self.until(self.tab, "/has left To do/.test(%s)" % BAR)
        self.assertEqual(self.js(NOTE + ".value"), "x")

    def test_reopened_from_waiting_they_go_along_with_it(self):
        self.store.set_status("t/mail", "waiting", actor="agent", waiting_on="Sam")
        self.store.set_status("t/two", "waiting", actor="agent", waiting_on="Sam")
        self.open_board("#view=waiting&task=t/mail")
        self.write(EDIT, "Hello Sam, Tuesday.")
        self.write(CHAT, "wait")
        self.close()
        self.js("[...document.querySelectorAll('.left-note button')].find(b => b.textContent === 'Reopen it').focus(); true")
        for kind in ("keyDown", "keyUp"):
            self.tab.call("Input.dispatchKeyEvent", type=kind, key="Enter", code="Enter", windowsVirtualKeyCode=13, text="\r" if kind == "keyDown" else "")
        self.until(self.tab, "!document.querySelector('.left-note') && /view=todo/.test(location.hash)")
        self.assertEqual(self.js("[%s, %s.value, %s.value]" % (TITLE, EDIT, CHAT)), ["Approve the reply", "Hello Sam, Tuesday.", "wait"])
        self.assertEqual(self.shown_buttons(), ["Mark done", "Cancel task"])      # it is in To do now, and waits on nobody
        self.assertFalse(self.js("[...document.querySelectorAll('.card .banner')].some(b => b.offsetParent && /Waiting on/.test(b.textContent))"))
        self.until(self.tab, "document.activeElement.matches('.card h3')")

    def test_a_note_saved_after_the_close_leaves_the_message_box(self):
        self.open_board()
        self.write(NOTE, "Ring Sam first")
        self.close()
        self.js("document.activeElement.blur(); true")
        helpers.eventually(lambda: self.store.get("t/mail")["note"] == "Ring Sam first")
        self.until(self.tab, "!!document.querySelector('.card.status-done')")           # drawn again as a finished task
        self.assertTrue(self.js("!!" + CHAT))
        self.assertIn("send them as a message", self.js(BAR))

    def test_an_edit_shows_on_the_closed_card_after_a_reload(self):
        self.open_board()
        self.write(EDIT, "Hello Sam, Tuesday.")
        self.close()
        self.js("window.__old = true; location.reload(); true")
        self.until(self.tab, "!window.__old && document.readyState === 'complete' && !!" + EDIT)
        self.assertEqual(self.js(EDIT + ".value"), "Hello Sam, Tuesday.")
        self.assertIn("It is not approved", self.js("document.querySelector('.ap-hint:not([hidden])').textContent"))
        self.assertFalse(self.js("[...document.querySelectorAll('.ap-actions')].some(b => b.offsetParent)"))

    def test_nothing_typed_is_not_called_words(self):
        self.open_board()
        self.js(CHAT + ".focus(); true")
        self.close()
        self.assertIn("marked done while you had it open.", self.js(BAR))
        self.assertNotIn("words", self.js(BAR))

    def test_moved_to_another_project_under_a_filter(self):
        self.open_board("#view=todo&project=Studio&task=" + self.task["id"])
        self.write(NOTE, "x")
        self.make(project="Garden")
        self.until(self.tab, "/moved to Garden/.test(%s)" % BAR)
        self.press("Stay on it")
        self.until(self.tab, "!document.querySelector('.left-note')")
        self.assertEqual(self.js("[%s, %s.value]" % (TITLE, NOTE)), ["Approve the reply", "x"])

    def test_the_arrow_that_is_off_does_nothing(self):
        self.open_board()
        self.write(NOTE, "x")
        self.close()
        self.js("document.activeElement.blur(); document.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowLeft', bubbles: true })); true")
        time.sleep(1.5)
        self.assertEqual(self.js(TITLE), "Approve the reply")
        self.js("document.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true })); true")
        self.until(self.tab, TITLE + " === 'Second task'")

    def slow_note(self):
        real = self.store.set_note
        def slow(*a, **kw):
            time.sleep(3)
            return real(*a, **kw)
        return mock.patch.object(self.store, "set_note", side_effect=slow)

    def test_moved_to_to_do_while_the_note_is_still_being_saved(self):
        self.open_board()
        self.write(NOTE, "Ring Sam first")
        self.close("waiting", waiting_on="Sam")
        with self.slow_note():
            self.js(NOTE + ".blur(); true")
            self.press("Move to To do")
            self.until(self.tab, "!document.querySelector('.left-note')", timeout=20)
        self.assertEqual(self.js("[%s, %s.value, /view=waiting/.test(location.hash)]" % (TITLE, NOTE)), ["Approve the reply", "Ring Sam first", False])
        helpers.eventually(lambda: self.store.get("t/mail")["note"] == "Ring Sam first")

    def test_reopened_in_waiting_while_the_note_is_still_being_saved(self):
        self.store.set_status("t/mail", "waiting", actor="agent", waiting_on="Sam")
        self.open_board("#view=waiting&task=t/mail")
        self.write(NOTE, "Ring Sam first")
        self.close()
        with self.slow_note():
            self.js(NOTE + ".blur(); true")
            self.press("Reopen it")
            self.until(self.tab, "!document.querySelector('.left-note') && /view=todo/.test(location.hash)", timeout=20)
        self.assertEqual(self.js("[%s, %s.value]" % (TITLE, NOTE)), ["Approve the reply", "Ring Sam first"])

    def test_a_refused_move_to_to_do_stays_put(self):
        self.open_board("#view=todo&task=" + self.task["id"])
        self.write(CHAT, "wait")
        self.close("waiting", waiting_on="Sam")
        with mock.patch.object(self.store, "set_status", side_effect=st.DatabaseBusy("database is busy")):
            self.press("Move to To do")
            self.until(self.tab, "/Not reopened: /.test((document.querySelector('.actions .not-closed') || {}).textContent)")
        time.sleep(1)
        self.assertEqual(self.js("[%s, %s.value, !!document.querySelector('.left-note'), /view=todo/.test(location.hash)]" % (TITLE, CHAT)),
                         ["Approve the reply", "wait", True, True])

    def test_an_edit_reopened_from_done_after_a_reload_comes_along(self):
        self.store.set_status("t/two", "done", actor="agent")
        self.open_board()
        self.write(EDIT, "Hello Sam, Tuesday.")
        self.close()
        self.js("window.__old = true; location.reload(); true")
        self.until(self.tab, "!window.__old && document.readyState === 'complete' && !!" + EDIT)
        self.press("Reopen")
        self.until(self.tab, "/view=todo/.test(location.hash) && !document.querySelector('.left-note') && (b => b && !b.hidden)(document.querySelector('.ap-actions'))")
        self.assertEqual(self.js("[%s, %s.value]" % (TITLE, EDIT)), ["Approve the reply", "Hello Sam, Tuesday."])
        self.until(self.tab, "!document.querySelector('.card .badge.st')")
        self.assertEqual(self.shown_buttons(), ["Mark done", "Cancel task"])

    def key(self, label):
        self.js("[...document.querySelectorAll('.card .actions button')].find(b => b.offsetParent && b.textContent === %s).focus(); true" % json.dumps(label))
        for kind in ("keyDown", "keyUp"):
            self.tab.call("Input.dispatchKeyEvent", type=kind, key="Enter", code="Enter", windowsVirtualKeyCode=13, text="\r" if kind == "keyDown" else "")

    def test_reopened_as_an_open_card_with_every_word_on_it(self):
        self.put("Which colour?", "t/q", steps=[{"text": "Pick", "choices": ["Red", "Blue"]}])
        self.open_board("#task=t/q", ready="!!" + OWN)
        self.write(NOTE, "Ring Sam first")
        self.close(key="t/q")
        self.js("document.activeElement.blur(); true")
        self.until(self.tab, "!!document.querySelector('.card.status-done')")           # the note is stored, and the card drawn as a finished one
        self.write(CHAT, "wait")
        self.js("document.activeElement.blur(); true")       # as a press of the mouse does
        self.write(OWN, "Navy", focus=False)
        self.press("Reopen it")
        self.until(self.tab, "!!document.querySelector('.card.status-open') && !document.querySelector('.left-note')")
        self.assertEqual(self.js("[%s, %s.value, %s.value, %s.value]" % (TITLE, NOTE, CHAT, OWN)), ["Which colour?", "Ring Sam first", "wait", "Navy"])
        self.assertEqual(self.shown_buttons(), ["Mark done", "Cancel task"])
        self.assertEqual(self.store.get("t/q")["answers"], {})      # not sent for them

    def failed_answer(self):
        self.put("Which colour?", "t/q", steps=[{"text": "Pick", "choices": ["Red", "Blue"]}])
        self.store.set_status("t/q", "waiting", actor="agent", waiting_on="Sam")
        self.open_board("#view=waiting&task=t/q", ready="!!" + OWN)
        with mock.patch.object(self.store, "set_answer", side_effect=st.DatabaseBusy("database is busy")):
            self.write(OWN, "Navy")
            self.js(OWN + ".blur(); true")
            self.until(self.tab, "/Not saved|not saved/.test(document.querySelector('.q-own').textContent)")

    def test_an_answer_that_did_not_save_is_tried_again_at_done(self):
        self.failed_answer()
        self.press("Move to To do")
        self.until(self.tab, "!!document.querySelector('.card.status-open')")
        self.press("Mark done")
        helpers.eventually(lambda: self.store.get("t/q")["status"] == "done")
        self.assertIn("Navy", json.dumps(self.store.get("t/q")["answers"]))

    def test_an_answer_to_the_old_question_is_never_put_to_a_changed_one(self):
        self.failed_answer()
        self.put("Which colour?", "t/q", steps=[{"text": "Pick", "choices": ["Delete all", "Keep one"]}])
        self.js("window.confirm = () => true; true")
        self.press("Move to To do")
        self.until(self.tab, "/view=todo/.test(location.hash) && %s === 'Which colour?'" % TITLE)
        time.sleep(1)
        self.press("Mark done")
        time.sleep(3)
        self.assertEqual(self.store.get("t/q")["answers"], {})
        self.assertIn("Navy", self.js("document.querySelector('.card').textContent + [...document.querySelectorAll('.card input')].map(x => x.value)"))

    def test_words_that_are_not_kept_in_the_tab_keep_their_box(self):
        self.open_board()
        self.write(CHAT, "wait")
        self.close()
        self.js("window.__old = true; location.reload(); true")
        self.until(self.tab, "!window.__old && document.readyState === 'complete' && !!" + CHAT)
        secret = "gh" + "p_" + "a1B2" * 9
        self.write(CHAT, secret)
        self.js(CHAT + ".blur(); true")
        self.store.set_status("t/mail", "cancelled", actor="agent")
        time.sleep(4)
        self.assertEqual(self.js(CHAT + ".value"), secret)

    def test_the_caret_stays_where_they_type_after_a_send_by_keyboard(self):
        self.open_board()
        self.js("const b = %s; b.dataset.back = '1'; b.focus(); b.value = 'Ring Sam'; b.dispatchEvent(new Event('input')); b.setSelectionRange(4, 4); window.__box = b; true" % CHAT)
        self.close("waiting", waiting_on="Sam")
        self.store.set_status("t/mail", "open", actor="agent")
        self.until(self.tab, "!document.querySelector('.left-note')")
        self.assertEqual(self.js("[document.activeElement === window.__box, window.__box.selectionStart]"), [True, 4])

    def test_the_ordinary_buttons_pressed_with_a_key_keep_the_focus_on_the_card(self):
        for date in ("Sam", "date 2099-01-20"):
            with self.subTest(date):
                self.store.set_status("t/mail", "waiting", actor="agent", waiting_on=date)
                self.open_board("#view=waiting&project=Studio&task=" + self.task["id"])
                self.write(CHAT, "wait")
                self.key("Move to To do")
                self.until(self.tab, "/view=todo&project=Studio/.test(location.hash) && !!document.querySelector('.card.status-open')")
                self.until(self.tab, "document.activeElement.matches('.card h3')")
                self.assertEqual(self.js("[%s, %s.value]" % (TITLE, CHAT)), ["Approve the reply", "wait"])
                self.assertNotIn("2099", self.js("document.querySelector('.card').textContent"))

    OPEN = ("[...document.querySelectorAll('.card .actions button')].filter(b => b.offsetParent && !b.disabled).map(b => b.textContent).join() === 'Mark done,Cancel task'"
            " && !document.querySelector('.card .badge.st')")

    def reopened_with_another_text(self):
        """An edit on a finished card, and the agent opens the task again with another text: the edit cannot come along."""
        self.open_board()
        self.write(EDIT, "Mine.")
        self.close()
        self.js("window.__old = true; location.reload(); true")
        self.until(self.tab, "!window.__old && document.readyState === 'complete' && %s && %s.value === 'Mine.'" % (EDIT, EDIT))
        steps = json.loads(json.dumps(self.store.get("t/mail")["steps"]))
        next(x for x in steps if x.get("approve"))["value"] = "Another text."
        self.store.upsert({"project": "Studio", "title": "Approve the reply", "key": "t/mail", "steps": steps}, actor="agent", reopen=True)
        self.until(self.tab, "/went back to To do/.test(%s)" % BAR)
        self.press("Stay on it")

    def test_an_edit_of_a_text_that_changed_comes_along_in_a_notice(self):
        self.reopened_with_another_text()
        self.until(self.tab, "!!document.querySelector('.card.status-open') && /view=todo/.test(location.hash) && " + self.OPEN)
        self.assertIn("Mine.", self.js("document.querySelector('.card .c-main').textContent"))
        self.assertEqual(self.js(EDIT + ".value"), "Another text.")

    SECRET = "gh" + "p_" + "a1B2" * 9

    def kept_by_a_secret(self, **kw):
        """A finished card with a note only its box has (it looks like a key), and the agent opens the task again: that card stays."""
        self.store.add_message("t/mail", "How long?", actor="founder")
        self.store.set_status("t/mail", "done", actor="agent")
        self.open_board("#view=done&task=" + self.task["id"], ready="!!" + NOTE)
        self.write(NOTE, self.SECRET, focus=False)
        self.close("open")
        self.press("Stay on it")
        self.until(self.tab, "/view=todo/.test(location.hash) && " + self.OPEN)
        self.assertEqual(self.js(NOTE + ".value"), self.SECRET)

    def test_words_that_cannot_come_along_still_get_the_buttons_of_an_open_task(self):
        self.kept_by_a_secret()
        self.assertNotIn("done", self.js("document.querySelector('.card .foot').textContent"))
        self.assertEqual(self.js("document.querySelector('.to-ask button').textContent"), "Move chat to Ask and mark done")
        self.press("Mark done")                            # it works, and leaves no words behind
        self.until(self.tab, "/note is not saved/.test(document.querySelector('.not-closed').textContent)")
        self.write(NOTE, "", focus=False)
        self.js("window.confirm = () => true; true")
        self.press("Mark done")
        helpers.eventually(lambda: self.store.get("t/mail")["status"] == "done")

    def test_a_card_that_cannot_be_drawn_again_says_what_it_waits_on_now(self):
        self.kept_by_a_secret()
        self.close("waiting", waiting_on="Zebedee")
        self.js("location.hash = '#view=waiting&task=%s'; true" % self.task["id"])
        self.until(self.tab, "!document.querySelector('.left-note')")
        self.assertEqual(self.shown_buttons(), ["Mark done", "Move to To do", "Cancel task"])
        self.assertEqual(self.js("[...document.querySelectorAll('.card .banner[data-parked]')].filter(x => x.offsetParent).map(x => x.textContent)"), ["Waiting on: Zebedee"])
        self.assertEqual(self.js(NOTE + ".value"), self.SECRET)

    def test_a_note_only_its_box_has_stays_when_the_chat_is_moved_in_another_tab(self):
        self.store.add_message("t/mail", "How long?", actor="founder")
        self.open_board()
        self.write(NOTE, self.SECRET, focus=False)
        ask.from_task(self.store, "t/mail", "a1b2c3d4e5f6", "", None)
        self.until(self.tab, "!!document.querySelector('.left-note')")
        time.sleep(1)
        self.assertEqual(self.js(NOTE + ".value"), self.SECRET)

    def decided_with_an_edit(self):
        self.store.set_status("t/mail", "waiting", actor="agent", waiting_on="Sam")
        self.open_board("#view=waiting&task=" + self.task["id"])
        self.write(EDIT, "Mine.", focus=False)
        self.js("[...document.querySelectorAll('.ap-actions button')].find(b => /original|as written/.test(b.textContent)).click(); true")
        helpers.eventually(lambda: self.store.get("t/mail")["answers"])
        self.until(self.tab, "!!document.querySelector('.ap-state button')")

    def undo(self):
        self.js("[...document.querySelectorAll('li.approve-step button')].find(b => /^Undo/.test(b.textContent)).click(); true")

    def test_undo_brings_the_edit_back_on_a_card_drawn_again(self):
        self.put("Third task", "t/three")
        self.store.set_status("t/three", "waiting", actor="agent", waiting_on="Sam")
        self.decided_with_an_edit()
        self.js("window.__card = document.querySelector('.card'); location.hash = '#view=waiting&task=%s'; true" % self.store.get("t/three")["id"])
        self.until(self.tab, TITLE + " === 'Third task'")
        self.js("history.back(); true")
        self.until(self.tab, TITLE + " === 'Approve the reply' && document.querySelector('.card') !== window.__card")
        self.undo()
        self.until(self.tab, EDIT + ".value === 'Mine.'")

    def test_an_edit_undo_can_bring_back_does_not_hide_a_new_step(self):
        self.decided_with_an_edit()
        self.write(CHAT, "wait", focus=False)
        steps = json.loads(json.dumps(self.store.get("t/mail")["steps"])) + [{"text": "Which day?", "choices": ["Monday", "Tuesday"]}]
        self.put("Approve the new reply", "t/mail", steps=steps)
        self.store.set_status("t/mail", "open", actor="agent")
        self.until(self.tab, "!!document.querySelector('.left-note')")
        self.press("Stay on it")
        self.until(self.tab, "/Which day/.test(document.querySelector('.card').textContent) && %s === 'Approve the new reply'" % TITLE)
        self.assertEqual(self.js(CHAT + ".value"), "wait")
        self.undo()
        self.until(self.tab, EDIT + ".value === 'Mine.'")

    def test_undo_never_puts_an_edit_into_another_text(self):
        self.decided_with_an_edit()
        steps = json.loads(json.dumps(self.store.get("t/mail")["steps"]))
        n = next(i for i, x in enumerate(steps) if x.get("approve"))
        steps[n].update(value="Hello Kim.", to="kim@example.com")
        self.put("Approve the reply", "t/mail", steps=steps)
        self.until(self.tab, EDIT + ".value === 'Hello Kim.' && [...document.querySelectorAll('.ap-actions button')].some(b => b.textContent === 'Approve as written' && !b.disabled)")
        self.click("Approve as written")
        self.until(self.tab, "!!document.querySelector('.ap-state button')")
        self.undo()
        self.until(self.tab, "!document.querySelector('.ap-actions').hidden")
        time.sleep(1)
        self.assertEqual(self.js(EDIT + ".value"), "Hello Kim.")
        self.assertIn("Mine.", self.js("document.querySelector('.card').textContent"))      # and it is not lost

    def test_an_edit_is_not_lost_when_the_text_is_approved_on_another_device(self):
        self.open_board()
        self.write(EDIT, "Mine.", focus=False)
        task = self.store.get("t/mail")
        n = next(i for i, x in enumerate(task["steps"]) if x.get("approve"))
        self.store.set_approval("t/mail", n, "as_written")
        self.until(self.tab, "!!document.querySelector('.ap-state button')")
        self.undo()
        self.until(self.tab, EDIT + ".value === 'Mine.'")

    def test_a_message_only_its_box_has_stays_when_the_chat_is_moved_in_another_tab(self):
        self.store.add_message("t/mail", "How long?", actor="founder")
        for box in (CHAT, EDIT):
            with self.subTest(box):
                self.store.set_status("t/mail", "open", actor="agent")
                self.open_board()
                self.write(box, self.SECRET, focus=False)
                if box == CHAT:
                    ask.from_task(self.store, "t/mail", "a1b2c3d4e5f6", "", None)
                else:
                    self.store.set_status("t/mail", "done", actor="founder")
                self.until(self.tab, "!!document.querySelector('.left-note')")
                time.sleep(1)
                self.assertEqual(self.js(box + ".value"), self.SECRET)

    def test_the_bar_that_goes_gives_the_title_the_focus(self):
        self.open_board()
        self.write(NOTE, "x")
        self.close()
        self.js("[...document.querySelectorAll('.left-note button')].find(b => b.textContent === 'Reopen it').focus(); true")
        self.store.set_status("t/mail", "open", actor="agent")
        self.until(self.tab, "!document.querySelector('.left-note')")
        self.until(self.tab, "document.activeElement.matches('.card h3.title')")

    def test_the_bar_never_moves_the_focus_to_another_button(self):
        self.open_board()
        self.write(NOTE, "x")
        self.close()
        focus = "[...document.querySelectorAll('.left-note button')].find(b => b.textContent === '%s').focus(); true"
        self.js(focus % "Reopen it")
        self.store.set_status("t/mail", "cancelled", actor="agent")
        self.until(self.tab, "/was cancelled/.test(%s)" % BAR)
        self.assertEqual(self.js("document.activeElement.textContent"), "Reopen it")
        self.store.set_status("t/mail", "waiting", actor="agent", waiting_on="Sam")
        self.until(self.tab, "/went to Waiting/.test(%s)" % BAR)
        self.assertTrue(self.js("document.activeElement.matches('.card h3.title')"))

    def test_the_bar_over_a_focused_button_gives_the_title_the_focus(self):
        self.open_board()
        self.write(CHAT, "wait", focus=False)
        self.js("[...document.querySelectorAll('.card .actions button')].find(b => b.textContent === 'Mark done').focus(); true")
        self.close("cancelled")
        self.assertTrue(self.js("document.activeElement.matches('.card h3.title')"))

    def test_undo_still_brings_their_edit_back_after_the_task_moved(self):
        self.store.set_status("t/mail", "waiting", actor="agent", waiting_on="Sam")
        self.open_board("#view=waiting&task=" + self.task["id"])
        self.write(EDIT, "Mine.", focus=False)
        self.js("[...document.querySelectorAll('.ap-actions button')].find(b => /original|as written/.test(b.textContent)).click(); true")
        helpers.eventually(lambda: self.store.get("t/mail")["answers"])
        self.until(self.tab, "!!document.querySelector('.ap-state button')")
        self.write(CHAT, "wait", focus=False)
        self.press("Move to To do")
        self.until(self.tab, "/view=todo/.test(location.hash) && " + self.OPEN)
        self.js("[...document.querySelectorAll('li.approve-step button')].find(b => /^Undo/.test(b.textContent)).click(); true")
        self.until(self.tab, EDIT + ".value === 'Mine.'")

    def test_a_button_they_tabbed_to_keeps_the_focus(self):
        self.store.set_status("t/mail", "waiting", actor="agent", waiting_on="Sam")
        self.open_board("#view=waiting&task=" + self.task["id"])
        self.write(CHAT, "wait")
        self.store.set_status("t/mail", "open", actor="agent")
        self.until(self.tab, "!!document.querySelector('.left-note')")
        self.js("document.querySelector('.chat-row button').focus(); true")
        self.press("Stay on it")
        self.until(self.tab, "!document.querySelector('.left-note')")
        time.sleep(1.5)
        self.assertEqual(self.js("document.activeElement.textContent"), "Send")
        self.assertTrue(self.js(self.OPEN))
        self.assertNotIn("Waiting on", self.js("document.querySelector('.card').innerText"))

    def test_a_search_for_what_it_waited_on_keeps_the_project(self):
        self.store.set_status("t/mail", "waiting", actor="agent", waiting_on="Zebedee")
        self.open_board("#view=waiting&project=Studio&task=" + self.task["id"])
        self.js("(q => { q.value = 'zebedee'; q.dispatchEvent(new Event('input')); })(document.getElementById('q')); true")
        self.write(CHAT, "wait")
        time.sleep(.5)
        self.press("Move to To do")
        self.until(self.tab, "/view=todo/.test(location.hash) && " + self.OPEN)
        self.assertIn("project=Studio", self.js("location.hash"))
        self.assertEqual(self.js("[%s, %s.value]" % (TITLE, CHAT)), ["Approve the reply", "wait"])

    def test_stay_on_it_once_is_enough_with_a_search_it_is_not_in_any_more(self):
        self.store.set_status("t/mail", "waiting", actor="agent", waiting_on="Zebedee")
        self.open_board("#view=waiting&project=Studio&task=" + self.task["id"])
        self.js("(q => { q.value = 'zebedee'; q.dispatchEvent(new Event('input')); })(document.getElementById('q')); true")
        self.write(CHAT, "wait")
        time.sleep(.5)
        self.close("open")
        self.press("Stay on it")
        self.until(self.tab, "/view=todo&project=Studio/.test(location.hash) && " + self.OPEN)
        self.assertEqual(self.js("[%s, %s.value, document.getElementById('q').value]" % (TITLE, CHAT)), ["Approve the reply", "wait", ""])

    def test_back_to_a_task_the_search_leaves_out_keeps_the_project(self):
        self.open_board("#view=todo&project=Studio&task=" + self.task["id"])
        self.js("location.hash = '#view=todo&project=Studio&task=%s'; true" % self.other["id"])
        self.until(self.tab, TITLE + " === 'Second task'")
        self.js("(q => { q.value = 'second'; q.dispatchEvent(new Event('input')); })(document.getElementById('q')); true")
        time.sleep(.5)
        self.js("history.back(); true")
        self.until(self.tab, TITLE + " === 'Approve the reply'")
        self.assertIn("project=Studio", self.js("location.hash"))

    def test_enter_never_presses_a_button_that_came_in_place_of_theirs(self):
        self.put("Ring Sam", "t/ring", steps=["Ring"], call_windows=["2020-01-01 08:00-08:30"])
        self.store.set_status("t/ring", "waiting", actor="agent", waiting_on="Sam")
        self.open_board("#view=waiting&task=t/ring", ready="!!" + CHAT)
        self.js("[...document.querySelectorAll('.card .actions button')].find(b => b.textContent === 'Move to To do').focus(); true")
        self.store.set_status("t/ring", "open", actor="agent")
        self.until(self.tab, self.OPEN)
        self.assertEqual(self.js("document.activeElement.matches('.card h3.title')"), True)
        for kind in ("keyDown", "keyUp"):
            self.tab.call("Input.dispatchKeyEvent", type=kind, key="Enter", code="Enter", windowsVirtualKeyCode=13, text="\r" if kind == "keyDown" else "")
        time.sleep(1.5)
        self.assertEqual(self.store.get("t/ring")["status"], "open")

    def test_parked_again_as_it_was_has_its_buttons_back(self):
        self.store.set_status("t/mail", "waiting", actor="agent", waiting_on="Sam")
        self.open_board("#view=waiting&task=" + self.task["id"])
        self.write(CHAT, "half a sent")                    # the caret stays in the box, so the card is never drawn again
        self.js("window.__box = %s; true" % CHAT)
        self.store.set_status("t/mail", "open", actor="agent")
        self.until(self.tab, "!!document.querySelector('.left-note')")
        self.press("Stay on it")
        self.until(self.tab, "/view=todo/.test(location.hash) && " + self.OPEN)
        self.close("waiting", waiting_on="Sam")
        self.js("history.back(); true")
        self.until(self.tab, "/view=waiting/.test(location.hash) && !document.querySelector('.left-note')")
        self.assertEqual(self.shown_buttons(), ["Mark done", "Move to To do", "Cancel task"])
        self.assertEqual(self.js("[%s === window.__box, %s.value]" % (CHAT, CHAT)), [True, "half a sent"])

    def test_go_on_without_it_is_no_yes_to_dropping_the_edit(self):
        self.open_board()
        self.write(EDIT, "Mine.", focus=False)
        self.close("waiting", waiting_on="Sam")
        self.press("Go to the next task")
        self.until(self.tab, "/^Not yet/.test(%s)" % BAR)
        self.press("Move to To do")
        self.until(self.tab, "!document.querySelector('.left-note')")
        self.js("window.confirm = () => true; true")
        self.press("Mark done")
        self.until(self.tab, "/press again here to drop them/.test(document.querySelector('.not-closed').textContent)")
        self.assertEqual(self.store.get("t/mail")["status"], "open")

    def test_an_edit_they_dropped_does_not_come_back(self):
        self.open_board()
        self.write(EDIT, "Mine.", focus=False)
        self.js("window.confirm = () => true; true")
        self.press("Mark done")
        self.until(self.tab, "!document.querySelector('.not-closed').hidden")
        self.press("Mark done")
        self.until(self.tab, TITLE + " === 'Second task'")
        self.js("location.hash = '#view=done&task=%s'; true" % self.task["id"])
        self.until(self.tab, TITLE + " === 'Approve the reply'")
        self.assertNotEqual(self.js(EDIT + ".value"), "Mine.")

    def test_an_edit_on_a_closed_task_does_not_hold_its_chat_back(self):
        self.store.add_message("t/mail", "How long?", actor="founder")
        self.open_board()
        self.write(EDIT, "Hello Sam, Tuesday.")
        self.close()
        self.js("window.__old = true; location.reload(); true")
        self.until(self.tab, "!window.__old && document.readyState === 'complete' && !!" + EDIT)
        self.js("[...document.querySelectorAll('.to-ask button')].find(b => b.textContent === 'Move chat to Ask').click(); true")
        self.until(self.tab, "location.pathname.startsWith('/x/ask/')")

    def test_back_in_the_list_but_not_in_their_search(self):
        self.open_board()
        self.write(CHAT, "wait")
        self.close()
        self.js("(q => { q.value = 'second'; q.dispatchEvent(new Event('input')); })(document.getElementById('q')); true")
        time.sleep(.5)
        self.store.set_status("t/mail", "open", actor="agent")
        self.until(self.tab, "/is not in your search/.test(%s)" % BAR)
        self.press("Stay on it")
        self.until(self.tab, "!document.querySelector('.left-note')")
        self.assertEqual(self.js("[%s, %s.value, document.getElementById('q').value]" % (TITLE, CHAT)), ["Approve the reply", "wait", ""])

    def test_an_old_draft_never_covers_the_answer_stored_since(self):
        self.put("Which colour?", "t/q", steps=[{"text": "Pick", "choices": ["Red", "Blue"]}])
        self.open_board("#task=t/q", ready="!!" + OWN)
        self.js("""fetch('/api/tasks/%s', { headers: { 'X-Ftask-Session': localStorage.getItem('ftask_session') } }).then(r => r.json()).then(t => {
            const s = t.steps[0], sig = JSON.stringify({ text: s.text, link: s.link, value: s.value, to: s.to, subject: s.subject, not_before: s.not_before, choices: s.choices });
            sessionStorage.setItem('ftask_drafts', JSON.stringify({ [t.id + ':own:0']: { sig, text: 'Greenish' } })); window.__set = 1; }); true""" % self.store.get("t/q")["id"])
        self.until(self.tab, "!!window.__set")
        self.js("window.__old = true; location.reload(); true")
        self.until(self.tab, "!window.__old && document.readyState === 'complete' && !!%s && %s.value === 'Greenish'" % (OWN, OWN))      # open: it is put back
        self.store.set_answer("t/q", 0, [], other="Navy", actor="founder")
        self.store.set_status("t/q", "done", actor="founder")
        self.js("window.__old = true; location.hash = '#view=done&task=t/q'; location.reload(); true")
        self.until(self.tab, "!window.__old && document.readyState === 'complete' && !!" + OWN)
        self.assertEqual(self.js(OWN + ".value"), "Navy")

    def test_a_finished_task_moved_to_another_project_is_not_called_closed(self):
        self.store.set_status("t/mail", "done", actor="agent")
        self.open_board("#view=done&project=Studio&task=" + self.task["id"])
        self.write(NOTE, "x")
        with self.store._conn() as c:
            c.execute("UPDATE tasks SET project='Garden' WHERE key='t/mail'")
        self.put("Newest", "t/poke")                       # the page reads the list again
        self.until(self.tab, "/moved to Garden/.test(%s)" % BAR)
        self.assertEqual(self.shown_buttons(), ["Back to the list", "Stay on it"])
        self.press("Stay on it")
        self.until(self.tab, "!document.querySelector('.left-note')")
        self.assertEqual(self.js("[%s, %s.value]" % (TITLE, NOTE)), ["Approve the reply", "x"])

    def test_a_link_to_an_ask_on_air_stays_on_the_board(self):
        ask = self.put("What about Friday?", "ask/a1")
        self.open_board("?stream=1#task=" + ask["id"], ready="/hidden while streaming/.test(document.body.textContent)", task=None)
        self.assertEqual(self.js("location.pathname"), "/")

    def test_on_air_the_agents_jobs_and_asks_stay_out_of_theirs(self):
        self.put("Sort the pictures", "t/agents/pics")
        self.put("What about Friday?", "ask/a1")
        self.open_board("?stream=1#view=todo", ready="document.querySelectorAll('#list .row').length > 0", task=None)
        self.assertTrue(self.js("document.documentElement.hasAttribute('data-stream')"))
        titles = self.js("[...document.querySelectorAll('#list .row .r-title')].map(x => x.textContent)")
        self.assertEqual(sorted(titles), ["Approve the reply", "Second task"])
        self.assertEqual(self.js("document.getElementById('cnt-todo').textContent"), "2")

    def steps(self):
        return json.loads(json.dumps(self.store.get("t/mail")["steps"]))

    def text_step(self, steps):
        return next(x for x in steps if x.get("approve"))

    def away_and_back(self):
        self.js("window.__card = document.querySelector('.card'); location.hash = '#view=waiting&task=%s'; true" % self.store.get("t/three")["id"])
        self.until(self.tab, TITLE + " === 'Third task'")

    def third(self):
        self.put("Third task", "t/three")
        self.store.set_status("t/three", "waiting", actor="agent", waiting_on="Sam")

    def test_an_edit_put_by_is_shown_at_once_when_its_text_changes(self):
        self.decided_with_an_edit()
        steps = self.steps()
        self.text_step(steps)["value"] = "Another text."
        self.put("Approve the reply", "t/mail", steps=steps)
        self.until(self.tab, EDIT + ".value === 'Another text.'")
        self.assertEqual(self.js("[...document.querySelectorAll('.card .step-gone pre')].map(x => x.textContent)"), ["Mine."])
        self.write(EDIT, "Newer.", focus=False)            # an edit of the new text does not take its place
        self.until(self.tab, "[...document.querySelectorAll('.ap-actions button')].some(b => b.textContent === 'Approve the original' && !b.disabled)")
        self.click("Approve the original")
        self.until(self.tab, "!!document.querySelector('.ap-state button')")
        self.undo()
        self.until(self.tab, EDIT + ".value === 'Newer.'")
        self.assertIn("Mine.", self.js("document.querySelector('.card').textContent"))

    def approved_elsewhere(self):
        steps = self.steps()
        self.store.set_approval("t/mail", steps.index(self.text_step(steps)), "as_written")

    def test_nor_when_they_were_on_another_task_then(self):
        self.third()
        self.store.set_status("t/mail", "waiting", actor="agent", waiting_on="Sam")
        self.open_board("#view=waiting&task=" + self.task["id"])
        self.write(EDIT, "Mine.", focus=False)
        self.away_and_back()
        self.approved_elsewhere()
        time.sleep(3)
        self.js("history.back(); true")
        self.until(self.tab, TITLE + " === 'Approve the reply' && !!document.querySelector('.ap-state button')")
        self.undo()
        self.until(self.tab, EDIT + ".value === 'Mine.'")

    def phone(self, decision, text=None):
        steps = self.steps()
        self.store.set_approval("t/mail", steps.index(self.text_step(steps)), decision, **({"text": text} if text else {}))

    def approved_with_changes(self, text):
        self.store.set_status("t/mail", "waiting", actor="agent", waiting_on="Sam")
        self.open_board("#view=waiting&task=" + self.task["id"])
        self.write(EDIT, text, focus=False)
        self.click("Approve my changes")
        self.until(self.tab, "!!document.querySelector('.ap-state button')")

    def test_an_edit_they_approved_gets_no_notice_when_the_step_changes(self):
        self.approved_with_changes("Mine.")
        steps = self.steps()
        self.text_step(steps)["value"] = "Another text."
        self.put("Approve the reply", "t/mail", steps=steps)
        self.until(self.tab, EDIT + ".value === 'Another text.'")
        time.sleep(1)
        self.assertEqual(self.js("document.querySelectorAll('.card .step-gone').length"), 0)

    def test_undo_brings_the_words_approved_last_not_older_ones(self):
        self.third()
        self.approved_with_changes("First words.")
        self.away_and_back()
        self.phone("clear")
        self.phone("changed", "Later, better words.")
        time.sleep(2)
        self.js("history.back(); true")
        self.until(self.tab, TITLE + " === 'Approve the reply' && %s.value === 'Later, better words.'" % EDIT)
        self.undo()
        self.until(self.tab, "!document.querySelector('.ap-actions').hidden")
        self.assertEqual(self.js(EDIT + ".value"), "Later, better words.")

    def test_edits_on_two_devices_are_both_there_after_undo(self):
        self.open_board()
        self.write(EDIT, "Laptop words.", focus=False)
        self.phone("changed", "Phone words.")
        self.until(self.tab, EDIT + ".value === 'Phone words.'")
        self.undo()
        self.until(self.tab, "!document.querySelector('.ap-actions').hidden")
        self.assertEqual(self.js("[%s.value, ...[...document.querySelectorAll('.card .step-gone pre')].map(x => x.textContent)]" % EDIT), ["Phone words.", "Laptop words."])

    def test_a_new_step_shows_beside_an_edit_though_the_status_is_the_same(self):
        self.open_board()
        self.write(EDIT, "Mine.", focus=False)
        self.write(CHAT, "wait", focus=False)
        self.put("Approve the reply", "t/mail", steps=self.steps() + [{"text": "Which day?", "choices": ["Monday", "Tuesday"]}])
        self.until(self.tab, "/Which day/.test(document.querySelector('.card').textContent)")
        self.assertEqual(self.js("[%s.value, %s.value]" % (EDIT, CHAT)), ["Mine.", "wait"])

    def test_a_new_step_above_their_edit_shows_and_the_edit_goes_with_its_text(self):
        self.open_board()
        self.write(EDIT, "Mine.", focus=False)
        self.put("Approve the reply", "t/mail", steps=[{"text": "Which day?", "choices": ["Monday", "Tuesday"]}] + self.steps())
        self.until(self.tab, "/Which day/.test(document.querySelector('.card').textContent)")
        self.assertEqual(self.js("[%s.value, document.querySelectorAll('.step-gone').length]" % EDIT), ["Mine.", 0])
        self.until(self.tab, "[...document.querySelectorAll('.ap-actions button')].some(b => b.textContent === 'Approve my changes' && !b.disabled)")
        self.click("Approve my changes")
        helpers.eventually(lambda: self.store.get("t/mail")["answers"].get(2))
        self.assertEqual(self.store.get("t/mail")["answers"][2]["text"], "Mine.")

    def undone_while_they_were_away(self):
        """Approved on the phone with the card open here, undone there while they were on another task: their edit is in the box."""
        self.third()
        self.store.set_status("t/mail", "waiting", actor="agent", waiting_on="Sam")
        self.open_board("#view=waiting&task=" + self.task["id"])
        self.write(EDIT, "Mine.", focus=False)
        self.phone("as_written")
        self.until(self.tab, "!!document.querySelector('.ap-state button')")
        self.away_and_back()
        self.phone("clear")
        time.sleep(2)
        self.js("history.back(); true")
        self.until(self.tab, TITLE + " === 'Approve the reply' && %s.value === 'Mine.'" % EDIT)

    def test_an_edit_they_took_out_themselves_stays_out(self):
        self.undone_while_they_were_away()
        self.write(EDIT, self.text_step(self.steps())["value"], focus=False)
        self.put("Newest", "t/poke")
        time.sleep(3)
        self.assertNotEqual(self.js(EDIT + ".value"), "Mine.")

    def test_an_edit_they_typed_on_gets_one_notice_when_the_text_changes(self):
        self.undone_while_they_were_away()
        self.write(EDIT, "Mine. And more.", focus=False)
        self.away_and_back()
        steps = self.steps()
        self.text_step(steps)["value"] = "Another text."
        self.put("Approve the new reply", "t/mail", steps=steps)
        self.until(self.tab, "/Approve the new reply/.test(document.getElementById('list').textContent)")
        self.js("history.back(); true")
        self.until(self.tab, TITLE + " === 'Approve the new reply' && %s.value === 'Another text.'" % EDIT)
        self.assertEqual(self.js("[...document.querySelectorAll('.card .step-gone pre')].map(x => x.textContent)"), ["Mine. And more."])

    def test_the_edit_is_back_when_it_was_undone_on_another_device(self):
        self.decided_with_an_edit()
        self.phone("clear")
        self.until(self.tab, EDIT + ".value === 'Mine.'")

    def test_the_edit_is_back_when_the_task_was_cancelled_and_opened_again(self):
        self.decided_with_an_edit()
        self.store.set_status("t/mail", "cancelled", actor="agent")
        self.until(self.tab, "!document.querySelector('.card')")
        self.store.set_status("t/mail", "open", actor="agent")
        self.until(self.tab, "document.getElementById('cnt-todo').textContent === '2'")
        self.js("location.hash = '#view=todo&task=%s'; true" % self.task["id"])
        self.until(self.tab, "%s && %s.value === 'Mine.'" % (EDIT, EDIT))

    # The approval of their own version stops counting: the words are in the store, so any card on any device shows them.
    BESIDE = "[...document.querySelectorAll('.ap-own')].filter(x => x.offsetParent).map(x => x.querySelector('pre').textContent)"
    GONE = "[...document.querySelectorAll('.card .step-gone pre')].filter(x => x.offsetParent).map(x => x.textContent)"

    def withdrawn(self, **change):
        """Approved on another device; then the agent changed the step, or cancelled the task and opened it again."""
        self.phone("changed", "My version.")
        if change:
            steps = self.steps()
            self.text_step(steps).update(change)
            self.put("Approve the reply", "t/mail", steps=steps)
        else:
            self.store.set_status("t/mail", "cancelled", actor="agent")
            self.store.set_status("t/mail", "open", actor="agent")

    def box(self):
        return self.js("[%s.value, %s, %s]" % (EDIT, self.BESIDE, self.GONE))

    def test_their_approved_version_is_back_in_the_box_after_a_cancel(self):
        self.withdrawn()
        self.open_board()
        self.assertEqual(self.box(), ["My version.", [], []])
        self.assertIn("cancelled after you decided", self.js("document.querySelector('.approve-step').textContent"))
        self.assertIn("It is not approved now", self.js("document.querySelector('.ap-hint').textContent"))
        self.assertEqual(self.decision()["decision"], "stale")
        self.click("Approve my changes")
        helpers.eventually(lambda: self.decision()["decision"] == "changed")
        self.assertEqual(self.decision()["text"], "My version.")

    def test_a_version_they_took_out_again_stays_out_and_what_they_typed_on_stays(self):
        self.withdrawn()
        self.open_board()
        self.write(EDIT, "My version. More.", focus=False)
        self.js("window.__old = true; location.reload(); true")
        self.until(self.tab, "!window.__old && !!%s" % EDIT)
        self.assertEqual(self.box(), ["My version. More.", [], []])
        original = self.text_step(self.steps())["value"]
        self.write(EDIT, original, focus=False)
        self.js("window.__old = true; location.reload(); true")
        self.until(self.tab, "!window.__old && !!%s" % EDIT)
        self.assertEqual(self.box(), [original, [], []])

    def test_their_approved_version_shows_beside_a_changed_text(self):
        self.withdrawn(value="Another text.")
        self.open_board()
        self.assertEqual(self.box(), ["Another text.", ["My version."], []])
        self.assertIn("You approved this for the earlier version", self.js("document.querySelector('.ap-own').textContent"))
        self.click("Approve as written")
        self.until(self.tab, "!!document.querySelector('.ap-state button')")
        self.assertEqual(self.box(), ["Another text.", [], []])
        self.js("window.__old = true; location.reload(); true")
        self.until(self.tab, "!window.__old && !!document.querySelector('.ap-state button')")
        self.undo()
        self.until(self.tab, "!document.querySelector('.ap-actions').hidden")
        self.assertEqual(self.box(), ["Another text.", ["My version."], []])

    def test_never_in_the_box_of_another_recipient(self):
        self.withdrawn(to="kim@example.com")
        original = self.text_step(self.steps())["value"]
        self.open_board()
        self.assertEqual(self.box(), [original, ["My version."], []])

    def test_said_once_when_the_text_changes_in_front_of_them(self):
        self.approved_with_changes("Mine.")
        steps = self.steps()
        self.text_step(steps)["value"] = "Another text."
        self.put("Approve the reply", "t/mail", steps=steps)
        self.until(self.tab, EDIT + ".value === 'Another text.'")
        self.assertEqual(self.box(), ["Another text.", ["Mine."], []])

    def test_put_back_and_then_the_text_changes(self):
        self.withdrawn()
        self.open_board()
        steps = self.steps()
        self.text_step(steps)["value"] = "Another text."
        self.put("Approve the reply", "t/mail", steps=steps)
        self.until(self.tab, EDIT + ".value === 'Another text.'")      # they typed nothing here: the new text shows at once
        self.assertEqual(self.box(), ["Another text.", ["My version."], []])
        self.js("window.__old = true; location.reload(); true")
        self.until(self.tab, "!window.__old && !!%s" % EDIT)
        self.assertEqual(self.box(), ["Another text.", ["My version."], []])

    def test_put_back_and_then_a_step_comes_above(self):
        self.withdrawn()
        self.open_board()
        self.put("Approve the reply", "t/mail", steps=[{"text": "Which day?", "choices": ["Monday", "Tuesday"]}] + self.steps())
        self.until(self.tab, "/Which day/.test(document.querySelector('.card').textContent)")
        self.assertEqual(self.box(), ["My version.", [], []])

    def test_an_older_edit_on_this_device_is_beside_it(self):
        self.third()
        self.store.set_status("t/mail", "waiting", actor="agent", waiting_on="Sam")
        self.open_board("#view=waiting&task=" + self.task["id"])
        self.write(EDIT, "Laptop words.", focus=False)
        self.away_and_back()
        self.withdrawn()
        self.store.set_status("t/mail", "waiting", actor="agent", waiting_on="Sam")
        time.sleep(2)
        self.js("history.back(); true")
        self.until(self.tab, TITLE + " === 'Approve the reply' && %s.value === 'My version.'" % EDIT)
        self.assertEqual(self.box(), ["My version.", [], ["Laptop words."]])

    def test_put_back_and_then_only_the_time_changes(self):
        for above in ([], [{"text": "Which day?", "choices": ["Monday", "Tuesday"]}]):
            with self.subTest(above=len(above)):
                self.store.upsert({"project": "Studio", "title": "Approve the reply", "key": "t/mail", "steps": ["Read the brief", self.step()]}, actor="agent")
                self.withdrawn()
                self.open_board()
                self.assertEqual(self.box(), ["My version.", [], []])
                steps = self.steps()
                self.text_step(steps)["not_before"] = "2030-01-01T09:00:00Z"
                self.put("Approve the reply", "t/mail", steps=above + steps)
                self.until(self.tab, "/Not before/.test(document.querySelector('.approve-step').textContent)")
                self.assertEqual(self.box(), ["My version.", [], []])
                self.js("window.__old = true; location.reload(); true")
                self.until(self.tab, "!window.__old && !!%s" % EDIT)
                self.assertEqual(self.box(), ["My version.", [], []])

    def test_undo_on_another_device_gives_the_words_just_undone(self):
        self.withdrawn()
        self.phone("changed", "Newer.")
        self.open_board()
        self.until(self.tab, "!!document.querySelector('.ap-state button')")
        self.undo()
        self.until(self.tab, "!document.querySelector('.ap-actions').hidden")
        self.assertEqual(self.box(), ["Newer.", [], []])

    def test_an_edit_put_by_is_beside_it_at_once(self):
        self.third()
        self.decided_with_an_edit()
        self.away_and_back()
        self.phone("clear")
        self.withdrawn()
        self.store.set_status("t/mail", "waiting", actor="agent", waiting_on="Sam")
        time.sleep(2)
        self.js("history.back(); true")
        self.until(self.tab, TITLE + " === 'Approve the reply' && %s.value === 'My version.'" % EDIT)
        self.assertEqual(self.box(), ["My version.", [], ["Mine."]])

    BOXES = "[...document.querySelectorAll('li.approve-step')].map(l => [l.querySelector('.ap-meta').textContent, l.querySelector('textarea').value, l.querySelector('.ap-own').hidden])"

    def two(self, words=("MY ANN", "MY BOB"), **ann):
        """Two emails on one card, their own versions approved, then cancelled and opened again."""
        steps = [self.step(text="Mail Ann", to="ann@example.com", value="For Ann"), self.step(text="Mail Bob", to="bob@example.com", value="For Bob")]
        self.put("Approve the reply", "t/mail", steps=steps)
        for i, w in enumerate(words):
            if w:
                self.store.set_approval("t/mail", i, "changed", text=w)
        self.store.set_status("t/mail", "cancelled", actor="agent")
        self.store.set_status("t/mail", "open", actor="agent")
        return steps

    def test_two_emails_that_change_places_never_swap_their_words(self):
        want = {"ann": ["To: ann@example.com", "MY ANN", True], "bob": ["To: bob@example.com", "MY BOB", True]}
        time_on = lambda s: {**s, "not_before": "2020-01-01T09:00:00Z"}
        cases = {"above": lambda a, b: ["Read", a, b], "swapped": lambda a, b: [b, a], "swapped, new times": lambda a, b: [time_on(b), time_on(a)], "above, one new time": lambda a, b: ["Read", time_on(a), b]}
        for name, new in cases.items():
            for live in (True, False):
                with self.subTest(name, live=live):
                    self.put("Approve the reply", "t/mail", steps=["Nothing"])
                    a, b = self.two()
                    self.open_board(ready="document.querySelectorAll('li.approve-step').length === 2")
                    self.assertEqual(self.js(self.BOXES), [want["ann"], want["bob"]])
                    if not live:
                        self.js("location.hash = '#view=todo&task=%s'; true" % self.other["id"])
                        self.until(self.tab, TITLE + " === 'Second task'")
                    steps = new(a, b)
                    self.put("Approve the reply", "t/mail", steps=steps)
                    order = [want["ann" if s["to"].startswith("ann") else "bob"] for s in steps if isinstance(s, dict)]
                    if not live:
                        time.sleep(2)
                        self.js("history.back(); true")
                    self.until(self.tab, "JSON.stringify(%s) === %s" % (self.BOXES, json.dumps(json.dumps(order, separators=(",", ":")))))
                    self.js("window.__old = true; location.reload(); true")
                    self.until(self.tab, "!window.__old && document.querySelectorAll('li.approve-step').length === 2")
                    self.assertEqual(self.js("[%s, %s]" % (self.BOXES, self.GONE)), [order, []])
        self.click("Approve my changes")
        helpers.eventually(lambda: [x for x in self.store.approvals("t/mail") if x["ready"]])
        self.assertEqual([(x["to"], x["text"]) for x in self.store.approvals("t/mail") if x["ready"]], [("ann@example.com", "MY ANN")])

    def test_an_edit_of_the_other_email_goes_with_it(self):
        a, b = self.two(words=(None, None))
        self.open_board(ready="document.querySelectorAll('li.approve-step').length === 2")
        self.write("document.querySelectorAll('li.approve-step textarea')[1]", "edit for Bob", focus=False)
        self.store.set_approval("t/mail", 0, "changed", text="MY ANN")
        self.store.set_status("t/mail", "cancelled", actor="agent")
        self.store.set_status("t/mail", "open", actor="agent")
        self.put("Approve the reply", "t/mail", steps=["Read", a, b])
        self.js("window.__old = true; location.reload(); true")
        self.until(self.tab, "!window.__old && document.querySelectorAll('li.approve-step').length === 2")
        self.assertEqual([x[1] for x in self.js(self.BOXES)], ["MY ANN", "edit for Bob"])
        self.assertEqual(self.js(self.GONE), [])

    def test_undo_of_as_written_elsewhere_still_shows_their_version(self):
        self.third()
        self.store.set_status("t/mail", "waiting", actor="agent", waiting_on="Sam")
        self.open_board("#view=waiting&task=" + self.task["id"])
        self.write(EDIT, "Laptop words.", focus=False)
        self.away_and_back()
        self.withdrawn()
        self.phone("as_written")
        self.store.set_status("t/mail", "waiting", actor="agent", waiting_on="Sam")
        time.sleep(2)
        self.js("history.back(); true")
        self.until(self.tab, TITLE + " === 'Approve the reply' && !!document.querySelector('.ap-state button')")
        self.undo()
        self.until(self.tab, EDIT + ".value === 'My version.'")
        self.assertEqual(self.box(), ["My version.", [], ["Laptop words."]])

    def test_a_card_held_by_an_edit_never_shows_the_decision_on_another_email(self):
        for name, bob in (("changed", {"value": "For Bob, v2"}), ("removed", None)):
            with self.subTest(name):
                self.put("Approve the reply", "t/mail", steps=["Nothing"])
                a, b = self.two(words=(None, None))
                self.open_board(ready="document.querySelectorAll('li.approve-step').length === 2")
                self.write("document.querySelectorAll('li.approve-step textarea')[1]", "edit for Bob", focus=False)
                self.put("Approve the reply", "t/mail", steps=["Read", a] + ([{**b, **bob}] if bob else []))
                self.store.set_approval("t/mail", 1, "changed", text="MY ANN")
                time.sleep(3)
                self.assertEqual(self.js("[...document.querySelectorAll('li.approve-step')].filter(l => /bob@/.test(l.textContent)).map(l => l.dataset.mode)"), ["pending"])
                for to, text, _ in self.js(self.BOXES):
                    self.assertFalse("bob" in to and text == "MY ANN", (to, text))
                self.assertIn("edit for Bob", self.js("[...document.querySelectorAll('.card textarea')].map(x => x.value).join() + document.querySelector('.card').textContent"))

    def test_the_notice_comes_on_a_card_they_are_typing_on(self):
        self.open_board()
        self.write(EDIT, "Typing", focus=True)
        self.withdrawn(value="Text two.")
        self.until(self.tab, "%s.length === 1" % self.BESIDE)
        self.assertEqual(self.box(), ["Typing", ["My version."], []])

    def test_the_notice_stays_while_they_type_and_the_text_changes_again(self):
        self.withdrawn(value="Text two.")
        self.open_board()
        self.write(EDIT, "Typing", focus=True)
        steps = self.steps()
        self.text_step(steps)["value"] = "Text three."
        self.put("Approve the reply", "t/mail", steps=steps)
        time.sleep(3)
        self.assertEqual(self.box(), ["Typing", ["My version."], []])

    def test_a_cancelled_task_shows_it_beside_the_text(self):
        self.phone("changed", "My version.")
        self.store.set_status("t/mail", "cancelled", actor="agent")
        self.open_board("#view=done&task=" + self.task["id"])
        self.assertEqual(self.box()[1:], [["My version."], []])

    def test_their_approved_version_is_not_on_air(self):
        self.withdrawn(value="Another text.")
        self.open_board("?stream=1", ready="!!document.querySelector('.approve-step')")
        self.assertNotIn("My version.", self.js("document.documentElement.outerHTML + JSON.stringify({ ...sessionStorage })"))

    def writes_while_withdrawn(self, words):
        """They write in the box while their other version, approved on another device, is withdrawn."""
        self.open_board()
        self.write(EDIT, words)
        self.withdrawn()
        self.until(self.tab, "!document.querySelector('.approve-step > .ap-box > .banner').hidden")

    def test_what_they_write_now_is_what_they_approve_with_the_older_version_beside_it(self):
        self.writes_while_withdrawn("Typing")
        self.js("document.activeElement.blur(); true")       # as a click on the button does
        self.put("Newest", "t/poke")
        self.until(self.tab, self.BESIDE + ".length === 1")
        self.assertEqual(self.box(), ["Typing", ["My version."], []])
        self.stand_still()
        self.click("Approve my changes")
        self.until(self.tab, "!!document.querySelector('.ap-state button')")
        self.assertEqual((self.decision()["decision"], self.decision()["text"]), ("changed", "Typing"))
        self.assertEqual(self.box(), ["Typing", [], []])
        self.undo()
        self.until(self.tab, "!document.querySelector('.ap-actions').hidden")
        self.assertEqual(self.js("[%s.value, %s]" % (EDIT, self.GONE)), ["Typing", []])

    def test_approved_here_and_undone_elsewhere_while_they_were_on_another_task(self):
        for before in (False, True):                          # True: an older version of theirs was withdrawn first, and is back in the box
            with self.subTest(before=before):
                self.third() if not before else None
                self.store.set_status("t/mail", "open", actor="agent")
                if before:
                    self.withdrawn()
                self.store.set_status("t/mail", "waiting", actor="agent", waiting_on="Sam")
                self.open_board("#view=waiting&task=" + self.task["id"])
                self.write(EDIT, "Mine.", focus=False)
                self.click("Approve my changes")
                self.until(self.tab, "!!document.querySelector('.ap-state button')")
                self.away_and_back()
                self.phone("clear")
                time.sleep(2.5)
                self.js("history.back(); true")
                self.until(self.tab, TITLE + " === 'Approve the reply' && %s.value === 'Mine.'" % EDIT)
                self.assertEqual(self.js(self.GONE), [])

    def test_nothing_is_said_about_words_that_were_approved_elsewhere_and_sent(self):
        self.open_board()
        self.write(EDIT, "Mine.", focus=False)
        self.phone("changed", "Mine.")
        self.until(self.tab, "!!document.querySelector('.ap-state button')")
        self.assertIsNone(self.js("sessionStorage.getItem('ftask_drafts')"))
        self.store.mark_used("t/mail", 1, actor="agent")
        self.put("Approve the reply", "t/mail", steps=["Read the brief", self.step(value="Next mail")])
        self.until(self.tab, EDIT + ".value === 'Next mail'")
        self.assertEqual(self.box(), ["Next mail", [], []])

    def test_nothing_is_said_when_the_agent_takes_their_words_over(self):
        self.withdrawn()
        self.open_board()
        self.assertEqual(self.box(), ["My version.", [], []])
        self.put("Approve the reply", "t/mail", steps=["Read the brief", self.step(value="My version.")])
        self.js("window.__old = true; location.reload(); true")
        self.until(self.tab, "!window.__old && document.readyState === 'complete' && !!document.querySelector('.approve-step')")
        self.assertEqual(self.box(), ["My version.", [], []])

    def test_a_withdrawn_decision_is_never_said_on_another_email(self):
        ann, bob = self.step(text="Mail Ann", to="ann@example.com", value="For Ann"), self.step(text="Mail Bob", to="bob@example.com", value="For Bob")
        self.put("Approve the reply", "t/mail", steps=[ann, bob])
        self.store.set_approval("t/mail", 0, "changed", text="MY ANN")
        self.open_board(ready="document.querySelectorAll('.approve-step').length === 2")
        self.write("document.querySelectorAll('.approve-step textarea')[1]", "Edit for Bob", focus=False)
        self.put("Approve all", "t/mail", steps=["Read", ann, {**bob, "value": "For Bob, 2"}])
        self.until(self.tab, "/Approve all/.test(document.getElementById('list').textContent)")
        time.sleep(1.5)
        said = self.js("(li => li.offsetParent && [...li.querySelectorAll('.banner')].filter(x => x.offsetParent).map(x => x.textContent).join())([...document.querySelectorAll('.approve-step')].find(li => /Mail Bob/.test(li.textContent)))")
        self.assertNotIn("after you decided", said)

    # Undo and words that were sent, a step further (ezdyzd).
    def elsewhere(self):
        self.js("location.hash = '#view=todo&task=%s'; true" % self.other["id"])
        self.until(self.tab, TITLE + " === 'Second task'")

    def seen(self):
        """The page has read all that happened so far: the task on the screen, changed last, shows its change."""
        self.marks = getattr(self, "marks", 0) + 1
        self.put("Second task", "t/two", why="Seen %d." % self.marks)
        self.until(self.tab, "document.querySelector('.card').textContent.includes('Seen %d.')" % self.marks)

    def come_back(self, saving=False):
        """Back on the mail once the page has read what happened meanwhile. Come back before that and their edit holds the card as it was.
        `saving`: a save is still on its way, and until it is answered the page reads nothing."""
        if not saving:
            self.seen()
        self.js("location.hash = '#view=todo&task=%s'; true" % self.task["id"])
        self.until(self.tab, TITLE + " === 'Approve the reply' && !!" + EDIT)
        time.sleep(.7)
        self.notices_answered()

    def notices_answered(self):
        """A notice is hidden while the board is asked whether its words were sent, for 8 seconds at most."""
        self.until(self.tab, "![...document.querySelectorAll('.card .step-gone')].some(x => x.hidden)")

    def reload_page(self):
        self.js("window.__old = true; location.reload(); true")
        self.until(self.tab, "!window.__old && document.readyState === 'complete' && !!document.querySelector('.card')", timeout=OPENING)
        self.notices_answered()

    def approves(self, words="Mine."):
        self.open_board()
        self.write(EDIT, words, focus=False)
        self.click("Approve my changes")
        self.until(self.tab, "!!document.querySelector('.ap-state button')")

    def test_undone_elsewhere_after_a_reload_here(self):
        for typed_only in (False, True):                      # True: typed here, and approved the same words on the phone
            with self.subTest(typed_only=typed_only):
                if typed_only:
                    self.phone("clear")
                    self.open_board()
                    self.write(EDIT, "Mine.", focus=False)
                    self.phone("changed", "Mine.")
                    self.until(self.tab, "!!document.querySelector('.ap-state button')")
                else:
                    self.approves()
                self.elsewhere()
                self.reload_page()
                self.phone("clear")
                self.come_back()
                self.assertEqual(self.box(), ["Mine.", [], []])

    def test_undone_elsewhere_and_then_the_agent_changes_the_steps(self):
        self.approves()
        self.elsewhere()
        self.phone("clear")
        self.put("Approve the reply", "t/mail", steps=["New first", "Read the brief", self.step()])
        self.come_back()
        self.assertEqual(self.box(), ["Mine.", [], []])
        self.until(self.tab, "![...document.querySelectorAll('.ap-actions button')].some(b => b.disabled)")      # they rest a moment under a changed step
        self.click("Approve my changes")
        self.until(self.tab, "!!document.querySelector('.ap-state button')")
        self.elsewhere()
        self.phone("clear")
        self.put("Approve the reply", "t/mail", steps=["New first", "Read the brief", self.step(value="Text two.")])
        self.come_back()
        self.assertEqual(self.box(), ["Text two.", [], ["Mine."]])

    def test_the_same_words_for_two_people_are_not_taken_over_by_the_agent(self):
        ann, bob = self.step(text="Mail Ann", to="ann@example.com", value="Thanks"), self.step(text="Mail Bob", to="bob@example.com", value="For Bob")
        self.put("Approve the reply", "t/mail", steps=[ann, bob])
        self.open_board(ready="document.querySelectorAll('.approve-step').length === 2")
        self.write("document.querySelectorAll('.approve-step textarea')[1]", "Thanks", focus=False)
        self.elsewhere()
        self.store.set_approval("t/mail", 0, "as_written")
        self.store.mark_used("t/mail", 0, actor="agent")       # sent to Ann, not to Bob
        self.put("Approve the reply", "t/mail", steps=[ann, {**bob, "value": "For Bob, 2"}])
        self.come_back()
        time.sleep(1)
        self.assertEqual(self.js(self.GONE), ["Thanks"])

    def sent(self, then="Next mail"):
        self.phone("changed", "Mine.")
        self.store.mark_used("t/mail", 1, actor="agent")
        self.put("Approve the reply", "t/mail", steps=["Read the brief", self.step(value=then)])

    def test_nothing_is_said_about_sent_words_when_this_page_saw_none_of_it(self):
        for how in ("elsewhere", "open", "reload"):
            with self.subTest(how=how):
                self.put("Approve the reply", "t/mail", steps=["Read the brief", self.step(value="For " + how)])
                self.open_board()
                self.write(EDIT, "Mine.", focus=False)
                if how == "elsewhere":
                    self.elsewhere()
                self.sent("Next, " + how)
                self.come_back() if how == "elsewhere" else self.reload_page() if how == "reload" else None
                self.until(self.tab, "%s && %s.value === 'Next, %s' && !document.querySelector('.card .step-gone')" % (EDIT, EDIT, how))
                time.sleep(2.5)
                self.assertEqual(self.box(), ["Next, " + how, [], []])

    def test_sent_words_do_not_come_back_when_the_same_text_is_asked_again(self):
        self.approves()
        original = self.js("document.querySelector('.ap-orig pre').textContent")
        self.elsewhere()
        self.store.mark_used("t/mail", 1, actor="agent")
        self.put("Approve the reply", "t/mail", steps=["Wait"])
        time.sleep(2.5)
        self.put("Approve the reply", "t/mail", steps=["Read the brief", self.step()])
        self.come_back()
        self.until(self.tab, EDIT + ".value !== 'Mine.'")
        self.assertEqual(self.box(), [original, [], []])

    def test_what_they_write_now_is_approved_when_the_send_time_moves_too(self):
        for seen in (True, False):                            # False: they press before the page has read the change
            with self.subTest(seen=seen):
                self.put("Approve the reply", "t/mail", steps=["Read the brief", self.step(value="Mail %s" % seen, not_before="2030-06-01T09:00:00Z")])
                self.open_board()
                self.write(EDIT, "Typing")
                self.phone("changed", "My version.")
                self.put("Approve the reply", "t/mail", steps=["Read the brief", self.step(value="Mail %s" % seen, not_before="2030-01-01T09:00:00Z")])
                if seen:
                    self.until(self.tab, self.BESIDE + ".length === 1")
                self.js("document.activeElement.blur(); true")
                self.stand_still()
                self.click("Approve my changes")
                time.sleep(3)
                self.assertEqual(self.box(), ["Typing", ["My version."], []])
                self.click("Approve my changes")
                self.until(self.tab, "!!document.querySelector('.ap-state button')")
                self.assertEqual((self.decision()["decision"], self.decision()["text"]), ("changed", "Typing"))

    def test_a_decision_on_one_of_two_alike_texts_is_not_said_on_the_other(self):
        a, b = [{"text": "Approve this post", "approve": True, "value": v} for v in ("Post A", "Post B")]
        self.put("Approve the reply", "t/mail", steps=[a, b])
        self.store.set_approval("t/mail", 0, "changed", text="MY A")
        self.open_board(ready="document.querySelectorAll('.approve-step').length === 2")
        self.write("document.querySelectorAll('.approve-step textarea')[1]", "Edit for B", focus=False)
        self.put("Approve all", "t/mail", steps=["Read", a, {**b, "value": "Post B, 2"}])
        self.until(self.tab, "/Approve all/.test(document.getElementById('list').textContent)")
        time.sleep(1.5)
        said = self.js("[...document.querySelectorAll('.approve-step')].filter(li => li.querySelector('textarea').value === 'Edit for B').map(li => [...li.querySelectorAll('.banner')].filter(x => x.offsetParent).map(x => x.textContent).join()).join()")
        self.assertNotIn("after you decided", said)

    def two_mails(self, **kw):
        ann, bob = [self.step(text="Approve this email", to=x + "@example.com", value="For " + x, **kw) for x in ("ann", "bob")]
        self.put("Approve the reply", "t/mail", steps=[ann, bob])
        self.open_board(ready="document.querySelectorAll('.approve-step').length === 2")
        return ann, bob

    BOX = "document.querySelectorAll('.approve-step textarea')[%d]"

    def approve_box(self, i, words):
        self.write(self.BOX % i, words, focus=False)
        self.js("[...document.querySelectorAll('.approve-step')[%d].querySelectorAll('.ap-actions button')].find(b => /my changes/.test(b.textContent)).click(); true" % i)
        self.until(self.tab, "!!document.querySelectorAll('.approve-step')[%d].querySelector('.ap-state button')" % i)

    def test_words_sent_to_somebody_else_or_for_an_earlier_mail_do_not_count_as_theirs(self):
        ann, bob = self.two_mails()
        self.write(self.BOX % 1, "Thanks", focus=False)
        self.store.set_approval("t/mail", 0, "changed", text="Thanks")
        self.store.mark_used("t/mail", 0, actor="agent")
        self.elsewhere()
        self.put("Approve the reply", "t/mail", steps=[ann, {**bob, "value": "For bob, 2"}])
        self.come_back()
        time.sleep(1)
        self.assertEqual(self.js(self.GONE), ["Thanks"])
        self.js("[...document.querySelectorAll('.step-gone button')].forEach(b => b.click()); true")
        # the mail before this one, at the same step, went with the same words
        self.store.set_approval("t/mail", 1, "changed", text="Mine.")
        self.store.mark_used("t/mail", 1, actor="agent")
        self.put("Approve the reply", "t/mail", steps=[ann, {**bob, "value": "Mail 2"}])
        self.until(self.tab, (self.BOX % 1) + ".value === 'Mail 2'")
        self.write(self.BOX % 1, "Mine.", focus=False)
        self.elsewhere()
        self.put("Approve the reply", "t/mail", steps=[ann, {**bob, "value": "Mail 3"}])
        self.come_back()
        self.reload_page()                                    # their edit holds the card until then
        self.until(self.tab, (self.BOX % 1) + ".value === 'Mail 3'")
        time.sleep(1)
        self.assertEqual(self.js(self.GONE), ["Mine."])

    def test_words_sent_once_and_approved_and_undone_again_come_back(self):
        self.phone("changed", "Mine.")
        self.store.mark_used("t/mail", 1, actor="agent")
        self.put("Approve the reply", "t/mail", steps=["Wait"])
        self.put("Approve the reply", "t/mail", steps=["Read the brief", self.step()])
        self.approves()
        self.elsewhere()
        self.phone("clear")
        self.come_back()
        time.sleep(1)
        self.assertEqual(self.box(), ["Mine.", [], []])

    def test_a_decision_on_another_step_says_nothing_about_these_words(self):
        for same in (False, True):                            # True: the same words for both, and only one undone
            with self.subTest(same=same):
                ann, bob = self.two_mails(subject="Again" if same else "First")
                self.approve_box(1, "Thanks" if same else "MY BOB")
                self.approve_box(0, "Thanks" if same else "MY ANN")
                self.elsewhere()
                self.store.set_approval("t/mail", 1, "clear")
                if not same:
                    self.put("Approve the reply", "t/mail", steps=[{**ann, "value": "For ann, 2"}, bob])
                self.come_back()
                self.assertEqual(self.js((self.BOX % 1) + ".value"), "Thanks" if same else "MY BOB")

    def test_the_question_is_asked_again_when_the_board_was_busy(self):
        self.open_board()
        self.write(EDIT, "Mine.", focus=False)
        self.elsewhere()
        self.js("(() => { const f = window.fetch; let n = 0; window.fetch = (u, o) => /was-sent$/.test(String(u)) && !n++ ? Promise.reject(new Error('busy')) : f(u, o); return true; })()")
        self.sent()
        self.come_back()
        self.until(self.tab, "%s.value === 'Next mail' && !document.querySelector('.card .step-gone')" % EDIT)

    def test_a_slow_clock_never_makes_an_older_sending_count(self):
        self.phone("changed", "Mine.")
        self.store.mark_used("t/mail", 1, actor="agent")
        self.put("Approve the reply", "t/mail", steps=["Wait"])
        self.put("Approve the reply", "t/mail", steps=["Read the brief", self.step()])
        self.open_board()
        self.js("Date.now = (f => () => f() - 3600000)(Date.now.bind(Date)); true")
        self.write(EDIT, "Mine.", focus=False)
        self.elsewhere()
        self.put("Approve the reply", "t/mail", steps=["Read the brief", self.step(value="Text two.")])
        self.come_back()
        self.reload_page()
        self.until(self.tab, EDIT + ".value === 'Text two.'")
        time.sleep(1)
        self.assertEqual(self.js(self.GONE), ["Mine."])

    def test_a_late_answer_about_one_email_leaves_the_box_of_the_next_alone(self):
        self.open_board()
        self.write(EDIT, "Mine.", focus=False)
        self.js("(() => { const f = window.fetch; window.fetch = (u, o) => /was-sent$/.test(String(u)) ? new Promise(ok => { window.__asked = true; setTimeout(ok, 5000); }).then(() => f(u, o)).then(r => { window.__answered = true; return r; }) : f(u, o); return true; })()")
        # it reads the next mail in one go: had it seen the approval on the phone first, the box would rightly have the new text
        self.js("(() => { const f = window.fetch, held = new Promise(ok => { window.__read = ok; }); window.fetch = (u, o) => /api\\/tasks(\\?|$)/.test(String(u)) ? held.then(() => f(u, o)) : f(u, o); return true; })()")
        self.sent("Mail 2")
        self.js("window.__read(); true")
        self.until(self.tab, "!!window.__asked")              # it has read the next mail
        time.sleep(.7)
        self.stand_still()
        self.click("Approve my changes")
        self.until(self.tab, "!!window.__answered")
        time.sleep(.7)
        self.assertEqual(self.js(EDIT + ".value"), "Mine.")
        self.click("Approve my changes")
        self.until(self.tab, "!!document.querySelector('.ap-state button')")
        self.assertEqual((self.decision()["decision"], self.decision()["text"]), ("changed", "Mine."))

    def test_undone_elsewhere_while_another_step_took_its_place(self):
        for again in (False, True):                           # True: the other one is approved at its new place as well
            with self.subTest(again=again):
                ann, bob = self.two_mails(subject="Again" if again else "First")
                self.approve_box(1, "MY BOB")
                self.approve_box(0, "MY ANN")
                self.elsewhere()
                self.store.set_approval("t/mail", 1, "clear")
                self.put("Approve the reply", "t/mail", steps=["New first", ann, bob])
                if again:
                    self.store.set_approval("t/mail", 1, "changed", text="MY ANN")
                self.come_back()
                self.assertEqual(self.js("[%s.value, %s.value]" % (self.BOX % 0, self.BOX % 1)), ["MY ANN", "MY BOB"])

    def test_a_notice_waits_for_the_board_but_not_for_ever(self):
        for busy in (False, True):                            # True: the board does not answer
            with self.subTest(busy=busy):
                self.put("Approve the reply", "t/mail", steps=["Read the brief", self.step(value="Mail %s" % busy)])
                self.approves()
                self.js("(() => { const f = window.fetch; window.fetch = (u, o) => /was-sent$/.test(String(u)) ? new Promise(ok => { window.__answer = () => ok(f(u, o)); }) : f(u, o); return true; })()")
                self.store.mark_used("t/mail", 1, actor="agent")
                self.put("Approve the reply", "t/mail", steps=["Read the brief", self.step(value="Next %s" % busy)])
                self.js("new Promise(ok => { const t = setInterval(() => { if (document.querySelector('.card .step-gone')) { clearInterval(t); window.__first = %s; ok(true); } }, 5); }); true" % self.GONE)
                self.until(self.tab, "!!window.__answer && !!window.__first")
                self.assertEqual(self.js("window.__first"), [])       # nothing on the screen before the board has answered
                if busy:
                    self.until(self.tab, self.GONE + ".join() === 'Mine.'")
                self.js("window.__answer(); true")
                self.until(self.tab, "!document.querySelector('.card .step-gone')")

    def test_a_slow_board_never_calls_sent_words_not_approved(self):
        self.approves()
        self.js("(() => { const f = window.fetch; window.fetch = (u, o) => /was-sent$/.test(String(u)) ? new Promise(ok => setTimeout(ok, 3000)).then(() => f(u, o)) : f(u, o); return true; })()")
        self.js("window.__seen = []; setInterval(() => window.__seen.push(...%s), 20); true" % self.GONE)
        self.store.mark_used("t/mail", 1, actor="agent")
        self.put("Approve the reply", "t/mail", steps=["Read the brief", self.step(value="Next mail")])
        self.until(self.tab, "!!document.querySelector('.card .step-gone')")
        self.until(self.tab, "!document.querySelector('.card .step-gone')")
        self.assertEqual(self.js("window.__seen"), [])

    # What the review of these found (ezdyzd): whose words they are, also when two people get the same ones.
    def boxes(self):
        return self.js("[...document.querySelectorAll('.approve-step textarea')].map(x => x.value)")

    def test_an_edit_for_one_person_stays_when_the_same_words_went_to_another(self):
        ann, bob = self.two_mails()
        for i in (0, 1):
            self.write(self.BOX % i, "Thanks", focus=False)
        self.elsewhere()
        self.store.set_approval("t/mail", 0, "changed", text="Thanks")
        self.store.mark_used("t/mail", 0, actor="agent")
        self.put("Approve the reply", "t/mail", steps=[{**ann, "value": "For ann, 2"}, bob])
        self.come_back()
        self.until(self.tab, "!document.querySelector('.card .step-gone')")
        self.assertEqual(self.boxes(), ["For ann, 2", "Thanks"])

    def test_words_that_come_back_leave_an_edit_at_that_place_in_sight(self):
        ann, bob = self.two_mails()
        self.approve_box(0, "MY ANN")
        self.write(self.BOX % 1, "Edit for Bob", focus=False)
        self.elsewhere()
        self.store.set_approval("t/mail", 0, "clear")
        self.put("Approve the reply", "t/mail", steps=["New first", ann])
        self.come_back()
        self.assertEqual([self.boxes(), self.js(self.GONE)], [["MY ANN"], ["Edit for Bob"]])

    def test_undo_after_the_text_was_sent_gives_the_words_back(self):
        self.approves()
        self.elsewhere()
        self.store.mark_used("t/mail", 1, actor="agent")
        self.phone("clear")
        self.come_back()
        time.sleep(1)
        self.assertEqual(self.box(), ["Mine.", [], []])

    def test_words_whose_approval_went_with_the_step_are_not_called_unapproved(self):
        self.approves()
        self.elsewhere()
        self.put("Approve the reply", "t/mail", steps=["Read the brief", {"text": "Pick one", "choices": ["A", "B"]}])
        time.sleep(2.5)
        for again in (False, True):                           # True: after a reload as well
            self.reload_page() if again else self.js("location.hash = '#view=todo&task=%s'; true" % self.task["id"])
            self.until(self.tab, TITLE + " === 'Approve the reply' && !!document.querySelector('.card .step-gone')")
            said = self.js("document.querySelector('.card .step-gone').textContent")
            self.assertIn("You approved this for a text that has changed or gone", said)
            self.assertIn("in the box:Mine.", said)

    def test_the_version_approved_for_one_person_does_not_stand_for_the_words_of_another(self):
        for undone in (False, True):
            with self.subTest(undone=undone):
                ann, bob = self.two_mails(subject="Again" if undone else "First")
                self.store.set_approval("t/mail", 0, "changed", text="Thanks")
                ann = {**ann, "value": "For ann, 2"}
                self.put("Approve the reply", "t/mail", steps=[ann, bob])
                self.until(self.tab, (self.BOX % 0) + ".value === 'For ann, 2'")
                self.until(self.tab, "![...document.querySelectorAll('.ap-actions button')].some(b => b.disabled && /written/.test(b.textContent))")
                self.approve_box(1, "Thanks") if undone else self.write(self.BOX % 1, "Thanks", focus=False)
                self.elsewhere()
                if undone:
                    self.store.set_approval("t/mail", 1, "clear")
                self.put("Approve the reply", "t/mail", steps=[ann, {**bob, "value": "For bob, 2"}])
                self.come_back()
                self.reload_page()                            # an edit can hold the card until then
                self.until(self.tab, (self.BOX % 1) + ".value === 'For bob, 2'")
                time.sleep(1)
                self.assertEqual([self.boxes(), self.js(self.GONE)], [["For ann, 2", "For bob, 2"], ["Thanks"]])
                self.js("[...document.querySelectorAll('.step-gone button')].forEach(b => b.click()); true")

    def test_a_version_back_in_the_box_never_holds_an_older_recipient_on_the_screen(self):
        for there, change in ((True, {"to": "new@example.com"}), (False, {"subject": "New subject"}), (False, {"link": "https://example.com/new"})):
            with self.subTest(there=there, change=change):
                self.put("Approve the reply", "t/mail", steps=["Read the brief", self.step(value="Mail for %s" % list(change))])
                self.withdrawn()
                self.open_board()
                self.until(self.tab, EDIT + ".value === 'My version.'")
                if not there:
                    self.elsewhere()
                steps = self.steps()
                self.text_step(steps).update(change)
                self.put("Approve the reply", "t/mail", steps=steps)
                if not there:
                    self.come_back()
                self.until(self.tab, self.BESIDE + ".length === 1")      # they typed nothing: drawn again, with their version once
                self.assertEqual(self.box(), [self.text_step(steps)["value"], ["My version."], []])
                self.assertEqual(self.js("document.querySelector('.card').innerText.split('My version.').length"), 2)
                if there:
                    self.assertIn("new@example.com", self.js("document.querySelector('.approve-step .ap-meta').textContent"))

    def test_words_kept_beside_a_step_stay_stored_when_the_same_went_to_another(self):
        ann, bob = self.two_mails()
        for i in (0, 1):
            self.write(self.BOX % i, "Thanks", focus=False)
        bob = {**bob, "to": "robert@example.com"}
        self.put("Approve the reply", "t/mail", steps=[ann, bob])
        self.js("[...document.querySelectorAll('.approve-step')[1].querySelectorAll('.ap-actions button')].find(b => /my changes/.test(b.textContent)).click(); true")
        self.until(self.tab, "/robert@example.com/.test(document.querySelectorAll('.approve-step')[1].textContent)")
        self.elsewhere()
        self.reload_page()
        self.store.set_approval("t/mail", 0, "changed", text="Thanks")
        self.store.mark_used("t/mail", 0, actor="agent")
        self.put("Approve the reply", "t/mail", steps=[{**ann, "value": "For ann, 2"}, bob])
        self.come_back()
        for again in (False, True):                           # True: after one more reload
            if again:
                self.reload_page()
            self.until(self.tab, self.GONE + ".length === 1")
            time.sleep(1)
            self.assertEqual([self.boxes(), self.js(self.GONE)], [["For ann, 2", "For bob"], ["Thanks"]])

    def test_the_same_words_for_two_posts_that_differ_only_in_their_text(self):
        a, b = [{"text": "Approve this post", "approve": True, "value": v} for v in ("Post A", "Post B")]
        self.put("Approve the reply", "t/mail", steps=[a, b])
        self.open_board(ready="document.querySelectorAll('.approve-step').length === 2")
        for i in (0, 1):
            self.write(self.BOX % i, "Same words", focus=False)
        self.elsewhere()
        self.store.set_approval("t/mail", 0, "changed", text="Same words")
        self.store.mark_used("t/mail", 0, actor="agent")
        self.put("Approve the reply", "t/mail", steps=[{**a, "value": "Post A2"}, b])
        self.come_back()
        self.until(self.tab, "!document.querySelector('.card .step-gone')")
        self.assertEqual(self.boxes(), ["Post A2", "Same words"])

    def test_the_same_words_for_another_thread_are_not_taken_over_by_the_agent(self):
        one, two = [{"text": "Approve this reply", "approve": True, "value": v, "link": "https://example.com/" + at} for v, at in (("Thanks", "one"), ("Hello", "two"))]
        self.put("Approve the reply", "t/mail", steps=[one, two])
        self.open_board(ready="document.querySelectorAll('.approve-step').length === 2")
        self.write(self.BOX % 1, "Thanks", focus=False)
        self.elsewhere()
        self.put("Approve the reply", "t/mail", steps=[one, {**two, "value": "Hello 2"}])
        self.come_back()
        self.assertEqual([self.boxes(), self.js(self.GONE)], [["Thanks", "Hello 2"], ["Thanks"]])

    # What the review of the port found (8f76e8, on our own board).
    def test_words_undone_and_approved_and_sent_again_elsewhere_get_no_notice(self):
        for first in (True, False):                           # False: only the second approval was sent
            with self.subTest(first=first):
                self.put("Approve the reply", "t/mail", steps=["Read the brief", self.step(value="Mail %s" % first)])
                self.approves()
                if first:
                    self.store.mark_used("t/mail", 1, actor="agent")
                self.elsewhere()
                self.phone("clear")
                self.phone("changed", "Mine.")
                self.store.mark_used("t/mail", 1, actor="agent")
                self.put("Approve the reply", "t/mail", steps=["Read the brief", self.step(value="Next %s" % first)])
                self.come_back()
                self.settles(lambda: [self.box()[0], self.js(self.GONE)], ["Next %s" % first, []])

    def test_words_kept_from_two_versions_go_together_once_they_decide(self):
        self.open_board()
        for words, to in (("v1 words", "b@example.com"), ("v2 words", "c@example.com")):
            self.write(EDIT, words, focus=False)
            steps = self.steps()
            self.text_step(steps)["to"] = to
            self.put("Approve the reply", "t/mail", steps=steps)
            self.click("Approve my changes")
            self.until(self.tab, "/%s/.test(document.querySelector('.approve-step .ap-meta').textContent)" % to)
            self.until(self.tab, "document.querySelector('.approve-step .ap-moved').textContent.includes('%s')" % words)
            self.until(self.tab, "[...document.querySelectorAll('.ap-actions button')].some(b => !b.disabled && /written/.test(b.textContent))")
        self.click("Approve as written")
        self.until(self.tab, "!!document.querySelector('.ap-state button')")
        self.elsewhere()
        self.come_back()
        self.assertEqual(self.js(self.GONE), [])

    def test_an_edit_stays_when_an_answer_with_the_same_words_lost_its_question(self):
        q, mail = {"text": "Pick", "choices": ["A", "B"]}, self.step()
        self.put("Approve the reply", "t/mail", steps=[q, mail])
        self.open_board()
        self.write("document.querySelector('.q-own input')", "Thanks", focus=True)
        self.put("Approve the reply", "t/mail", steps=[{**q, "choices": ["A", "C"]}, mail])
        self.js("document.activeElement.blur(); true")
        self.until(self.tab, "/\\bC\\b/.test(document.querySelector('.card').innerText)")
        time.sleep(1)
        self.write(EDIT, "Thanks", focus=False)
        self.elsewhere()
        self.put("Approve the reply", "t/mail", steps=["Read", mail])
        self.put("Newest", "t/poke")                          # the page has read the change once this one is in the list
        self.until(self.tab, "/Newest/.test(document.body.innerText)")
        self.come_back()
        for again in (False, True):                           # True: after a reload
            if again:
                self.reload_page()
            self.assertEqual([self.boxes(), self.js(self.GONE)], [["Thanks"], ["Thanks"]])

    def test_a_late_refusal_for_one_post_leaves_the_same_words_for_the_other(self):
        a, b = [{"text": "Approve this post", "approve": True, "value": v} for v in ("Post A", "Post B")]
        self.put("Approve the reply", "t/mail", steps=[a, b])
        self.open_board(ready="document.querySelectorAll('.approve-step').length === 2")
        for i in (0, 1):
            self.write(self.BOX % i, "Same words", focus=False)
        self.js("(() => { const f = window.fetch; window.fetch = (u, o) => /approve$/.test(String(u)) ? new Promise(ok => { window.__save = () => ok(f(u, o)); }) : f(u, o); return true; })()")
        self.js("[...document.querySelectorAll('.approve-step')[0].querySelectorAll('.ap-actions button')].find(b => /my changes/.test(b.textContent)).click(); true")
        self.until(self.tab, "!!window.__save")
        self.put("Approve the reply", "t/mail", steps=[{**a, "value": "Post A2"}, b])
        self.elsewhere()
        self.come_back(saving=True)
        self.js("window.__save(); true")
        for again in (False, True):                           # True: after a reload
            if again:
                self.reload_page()
            self.settles(lambda: [self.boxes(), self.js(self.GONE)], [["Post A2", "Same words"], ["Same words"]])

    def test_no_notice_says_that_words_they_had_approved_were_not(self):
        self.approves()
        self.click("Undo")
        self.until(self.tab, EDIT + ".value === 'Mine.' && !" + EDIT + ".readOnly")
        self.click("Approve the original")
        self.until(self.tab, "!!document.querySelector('.ap-state button')")
        self.elsewhere()
        steps = self.steps()
        self.text_step(steps)["value"] = "Changed"
        self.put("Approve the reply", "t/mail", steps=steps)
        self.come_back()
        self.until(self.tab, self.GONE + ".join() === 'Mine.'")
        said = self.js("document.querySelector('.card .step-gone').textContent")
        self.assertIn("It is not approved, and", said)
        self.assertNotIn("was not approved", said)

    # What the review of round 4 found (m34kqk).
    HOLD = "(() => { const f = window.fetch; window.fetch = (u, o) => /%s$/.test(String(u)) && !window.__save ? new Promise(ok => { window.__save = () => ok(f(u, o)); }) : f(u, o); return true; })()"
    CHANGES = "[...document.querySelectorAll('.approve-step')[%d].querySelectorAll('.ap-actions button')].find(b => /%s/.test(b.textContent)).click(); true"

    def test_a_tick_on_a_step_that_went_says_so(self):
        mail = self.step()
        self.put("Approve the reply", "t/mail", steps=[mail, "Read the brief", "Ring Sam"])
        self.open_board()
        self.write(EDIT, "Mine.", focus=False)
        self.js(self.HOLD % "step")
        self.js("(b => { b.focus(); b.click(); return true; })(document.querySelector('.card input[data-index=\"2\"]'))")
        self.until(self.tab, "!!window.__save")
        self.put("Approve the reply", "t/mail", steps=[mail, "Read the brief"])
        self.js("window.__save(); true")
        self.until(self.tab, "/replaced or removed the step you were on/.test((document.querySelector('.card .step-gone') || {}).textContent)")
        self.assertNotIn("Ring Sam", self.js("document.querySelector('.card').textContent"))
        self.assertEqual(self.boxes(), ["Mine."])

    def test_after_a_late_refusal_the_card_has_the_steps_as_they_are_now(self):
        for name, after, want in (
                ("removed", lambda a, b, a2: [b], ["Same words"]),
                ("swapped", lambda a, b, a2: [b, a2], ["Same words", "Post A2"]),
                ("inserted", lambda a, b, a2: [{**a, "value": "New"}, a2, b], ["New", "Post A2", "Same words"])):
            with self.subTest(name):
                a, b, a2 = [{"text": "Approve this post " + name, "approve": True, "value": v} for v in ("Post A", "Post B", "Post A2")]
                self.put("Approve the reply", "t/mail", steps=[a, b])
                self.open_board(ready="document.querySelectorAll('.approve-step').length === 2")
                self.js("sessionStorage.clear(); true")
                self.js("window.__old = true; location.reload(); true")
                self.until(self.tab, "!window.__old && document.readyState === 'complete' && document.querySelectorAll('.approve-step').length === 2")
                for i in (0, 1):
                    self.write(self.BOX % i, "Same words", focus=False)
                self.js(self.HOLD % "approve")
                self.js(self.CHANGES % (0, "my changes"))
                self.until(self.tab, "!!window.__save")
                self.put("Approve the reply", "t/mail", steps=after(a, b, a2))
                self.elsewhere()
                self.come_back(saving=True)
                self.js("window.__save(); true")
                self.settles(lambda: [self.boxes(), self.js(self.GONE)], [want, ["Same words"]])

    def test_words_beside_one_of_two_alike_posts_stay_when_the_other_is_decided(self):
        a, b = [{"text": "Approve this post", "approve": True, "value": v, "to": "x@example.com"} for v in ("Post A", "Post B")]
        self.put("Approve the reply", "t/mail", steps=[a, b])
        self.open_board(ready="document.querySelectorAll('.approve-step').length === 2")
        for i in (0, 1):
            self.write(self.BOX % i, "Same words", focus=False)
        self.put("Approve the reply", "t/mail", steps=[{**x, "to": "y@example.com"} for x in (a, b)])
        for i in (0, 1):
            self.stand_still()
            self.js(self.CHANGES % (i, "my changes"))
            self.until(self.tab, "document.querySelectorAll('.approve-step')[%d].querySelector('.ap-moved').textContent.includes('Same words')" % i)
        self.until(self.tab, "[...document.querySelectorAll('.approve-step')[0].querySelectorAll('.ap-actions button')].some(b => !b.disabled && /written/.test(b.textContent))")
        self.js(self.CHANGES % (0, "as written"))
        self.until(self.tab, "!!document.querySelector('.ap-state button')")
        self.reload_page()
        self.assertEqual([self.boxes(), self.js(self.GONE)], [["Post A", "Post B"], ["Same words"]])

    def test_words_undone_here_whose_text_then_changed_are_said_to_have_been_approved(self):
        for typed in (False, True):                           # True: they wrote on after Undo, and those words never were
            with self.subTest(typed=typed):
                self.put("Approve the reply", "t/mail", steps=["Read the brief", self.step(value="Mail %s" % typed)])
                self.approves()
                self.click("Undo")
                self.until(self.tab, EDIT + ".value === 'Mine.' && !" + EDIT + ".readOnly")
                if typed:
                    self.write(EDIT, "Mine, longer.", focus=False)
                self.elsewhere()
                self.put("Approve the reply", "t/mail", steps=["Read the brief", self.step(value="Next %s" % typed)])
                self.come_back()
                self.until(self.tab, self.GONE + ".length === 1")
                said = self.js("document.querySelector('.card .step-gone').textContent")
                self.assertIn("Nothing was saved" if typed else "You approved this for a text that has changed", said)
                self.js("document.querySelector('.card .step-gone button').click(); true")

    def said_about(self, words):
        self.until(self.tab, self.GONE + ".join() === %s" % json.dumps(words))
        return self.js("document.querySelector('.card .step-gone').textContent")

    def test_words_approved_before_are_known_as_such_after_a_refused_press(self):
        self.approves()
        self.click("Undo")
        self.until(self.tab, EDIT + ".value === 'Mine.' && !" + EDIT + ".readOnly")
        def change(value):
            steps = self.steps()
            self.text_step(steps)["value"] = value
            self.put("Approve the reply", "t/mail", steps=steps)
        change("Second")
        self.click("Approve my changes")
        self.until(self.tab, "/Your earlier edit is still in the box|Your edit is kept in the box/.test(document.querySelector('.approve-step').innerText)")
        self.elsewhere()
        change("Third")
        self.come_back()
        self.reload_page()
        self.assertIn("You approved this for a text that has changed", self.said_about("Mine."))

    def test_words_approved_before_are_known_as_such_after_the_original_was_approved_and_undone(self):
        self.approves()
        self.click("Undo")
        self.until(self.tab, EDIT + ".value === 'Mine.' && !" + EDIT + ".readOnly")
        self.click("Approve the original")
        self.until(self.tab, "!!document.querySelector('.ap-state button') && " + EDIT + ".value !== 'Mine.'")
        self.click("Undo")
        self.until(self.tab, EDIT + ".value === 'Mine.' && !" + EDIT + ".readOnly")
        self.elsewhere()
        steps = self.steps()
        self.text_step(steps)["value"] = "Changed"
        self.put("Approve the reply", "t/mail", steps=steps)
        self.come_back()
        self.assertIn("You approved this for a text that has changed", self.said_about("Mine."))

    def test_words_approved_for_one_post_are_not_said_to_be_approved_for_the_other(self):
        a, b = [{"text": "Approve this post", "approve": True, "value": v} for v in ("Post A", "Post B")]
        self.put("Approve the reply", "t/mail", steps=[a, b])
        self.open_board(ready="document.querySelectorAll('.approve-step').length === 2")
        self.approve_box(0, "Same words")
        self.click("Undo")
        self.until(self.tab, "!document.querySelector('.ap-state button')")
        self.write(self.BOX % 1, "Same words", focus=False)
        self.elsewhere()
        self.put("Approve the reply", "t/mail", steps=[a, {**b, "value": "Post B2"}])
        self.put("Newest", "t/poke")
        self.until(self.tab, "/Newest/.test(document.body.innerText)")
        self.come_back()
        self.assertEqual(self.boxes(), ["Same words", "Post B2"])
        self.assertIn("Nothing was saved", self.said_about("Same words"))

    def test_the_same_words_for_two_alike_posts_that_both_changed_get_a_notice_each(self):
        a, b = [{"text": "Approve this post", "approve": True, "value": v} for v in ("Post A", "Post B")]
        self.put("Approve the reply", "t/mail", steps=[a, b])
        self.open_board(ready="document.querySelectorAll('.approve-step').length === 2")
        for i in (0, 1):
            self.write(self.BOX % i, "Same words", focus=False)
        self.elsewhere()
        self.put("Approve the reply", "t/mail", steps=[{**x, "value": x["value"] + "2"} for x in (a, b)])
        self.put("Newest", "t/poke")
        self.until(self.tab, "/Newest/.test(document.body.innerText)")
        self.come_back()
        self.assertEqual([self.boxes(), self.js(self.GONE)], [["Post A2", "Post B2"], ["Same words"] * 2])
        self.js("document.querySelector('.card .step-gone button').click(); true")
        self.reload_page()
        self.assertEqual([self.boxes(), self.js(self.GONE)], [["Post A2", "Post B2"], ["Same words"]])

    # Alike posts and late refusals (znm9sv).
    KEPT = "[...document.querySelectorAll('.card .ap-moved:not(.step-gone):not(.ap-own) pre')].filter(x => x.offsetParent).map(x => x.textContent)"

    def alike(self, **kw):
        a, b = [{"text": "Approve this post", "approve": True, "value": v, **kw} for v in ("Post A", "Post B")]
        self.steps_are(a, b)
        self.open_board(ready="document.querySelectorAll('.approve-step').length === 2")
        for i in (0, 1):
            self.write(self.BOX % i, "Same words", focus=False)
        return a, b

    def steps_are(self, *steps):
        self.put("Approve the reply", "t/mail", steps=list(steps))

    def steps_become(self, *steps):                           # they are on another task, and the page has read them when they come back
        self.elsewhere()
        self.steps_are(*steps)
        self.newest = getattr(self, "newest", 0) + 1
        self.put("Newest %d" % self.newest, "t/poke")
        self.until(self.tab, "/Newest %d/.test(document.body.innerText)" % self.newest)
        self.come_back()

    def refused_beside(self, i):
        self.js(self.CHANGES % (i, "my changes"))
        self.until(self.tab, "((document.querySelectorAll('.approve-step')[%d].querySelector('.ap-moved') || {}).textContent || '').includes('Same words')" % i)

    def notices(self, n):                                     # one is hidden for a moment while the board is asked whether the words were sent
        self.until(self.tab, self.GONE + ".length === %d" % n)
        self.assertEqual(self.js(self.GONE), ["Same words"] * n)

    def dismiss_first(self):
        self.js("document.querySelector('.card .step-gone button').click(); true")

    def undone(self):
        self.click("Undo")
        self.until(self.tab, EDIT + ".value === 'Mine.' && !" + EDIT + ".readOnly")

    def test_words_of_the_second_post_get_a_notice_while_the_same_words_are_beside_the_first(self):
        a, b = self.alike(to="x@example.com")
        a2 = {**a, "to": "y@example.com"}
        self.steps_are(a2, b)
        self.refused_beside(0)
        self.steps_become(a2, {**b, "value": "Post B2"})
        self.notices(1)
        self.assertEqual(self.js(self.KEPT), ["Same words"])
        self.write(self.BOX % 1, "New for B", focus=False)
        self.until(self.tab, "[...document.querySelectorAll('.approve-step')[0].querySelectorAll('.ap-actions button')].some(b => !b.disabled && /written/.test(b.textContent))")
        self.js(self.CHANGES % (0, "as written"))
        self.until(self.tab, "!!document.querySelector('.ap-state button')")
        self.reload_page()
        self.notices(1)
        self.assertEqual(self.boxes(), ["Post A", "New for B"])

    def test_words_beside_one_post_stay_when_the_other_became_a_question(self):
        a, b = self.alike(to="x@example.com")
        b2 = {**b, "to": "y@example.com"}
        self.steps_are(a, b2)
        self.refused_beside(1)
        self.steps_are({"text": "Pick", "choices": ["A", "B"]}, b2)
        self.js(self.CHANGES % (0, "my changes"))
        self.until(self.tab, self.GONE + ".length === 1")
        self.dismiss_first()
        self.reload_page()
        self.notices(1)

    def test_two_alike_posts_that_changed_one_after_the_other_keep_a_notice_each(self):
        a, b = self.alike()
        self.js(self.CHANGES % (0, "original"))
        self.until(self.tab, "!!document.querySelector('.ap-state button')")
        a2 = {**a, "value": "Post A2"}
        self.steps_become(a2, b)
        self.elsewhere()
        self.reload_page()
        self.steps_become(a2, {**b, "value": "Post B2"})
        self.notices(2)
        self.dismiss_first()
        self.reload_page()
        self.notices(1)

    def test_words_approved_for_an_earlier_email_are_not_said_to_be_approved_for_the_next(self):
        self.approves()
        self.undone()
        steps = self.steps()
        self.text_step(steps).update(value="Other mail", to="new@example.com")
        self.steps_become(*steps)
        self.assertIn("You approved this", self.said_about("Mine."))
        self.write(EDIT, "Mine.", focus=False)
        self.until(self.tab, "[...document.querySelectorAll('.ap-actions button')].some(b => !b.disabled && /original/.test(b.textContent))")
        self.click("Approve the original")
        self.until(self.tab, "!!document.querySelector('.ap-state button')")
        self.undone()
        self.text_step(steps)["value"] = "Third"
        self.steps_become(*steps)
        self.until(self.tab, self.GONE + ".length === 2")
        self.assertEqual(self.js("[...document.querySelectorAll('.card .step-gone')].map(x => /You approved this/.test(x.textContent)).sort()"), [False, True])

    def test_after_a_late_refusal_words_stay_with_the_post_that_only_moved(self):
        a, b = [{"text": "Approve this post", "approve": True, "value": v} for v in ("Post A", "Post B")]
        self.steps_are(a, b)
        self.open_board(ready="document.querySelectorAll('.approve-step').length === 2")
        self.approve_box(0, "Mine.")
        self.undone()
        self.until(self.tab, "[...document.querySelectorAll('.ap-actions button')].some(b => !b.disabled && /my changes/.test(b.textContent))")
        self.js(self.HOLD % "approve")
        self.js(self.CHANGES % (0, "my changes"))
        self.until(self.tab, "!!window.__save")
        self.steps_are({**a, "value": "New"}, a, b)
        self.elsewhere()
        self.come_back(saving=True)
        self.js("window.__save(); true")
        for again in (False, True):
            if again:
                self.reload_page()
            self.settles(lambda: [self.boxes(), self.js(self.GONE)], [["New", "Mine.", "Post B"], []])

    def test_after_a_late_refusal_a_plain_step_above_does_not_double_the_words(self):
        for stays in (False, True):                           # True: they stay on the card
            with self.subTest(stays=stays):
                a, b = [{"text": "Approve this post %s" % stays, "approve": True, "value": v} for v in ("Post A", "Post B")]
                self.steps_are(a, b)
                self.open_board(ready="document.querySelectorAll('.approve-step').length === 2")
                self.write(self.BOX % 0, "Mine.", focus=False)
                self.js("window.__save = null; true")
                self.js(self.HOLD % "approve")
                self.js(self.CHANGES % (0, "my changes"))
                self.until(self.tab, "!!window.__save")
                self.steps_are("Read first", a, b)
                if not stays:
                    self.elsewhere()
                    self.come_back(saving=True)
                self.js("window.__save(); true")
                self.until(self.tab, "/Read first/.test(document.querySelector('.card .steps').textContent)")      # the boxes look right before the answer, too
                for again in (False, True):
                    if again:
                        self.reload_page()
                    self.settles(lambda: [self.boxes(), [x for x in self.js(self.GONE) if x]], [["Mine.", "Post B"], []])
                    self.assertNotIn("replaced or removed", self.js("document.querySelector('.card').textContent"))

    def test_words_approved_before_a_new_link_are_known_as_such(self):
        steps = self.steps()
        self.text_step(steps)["link"] = "https://example.com/one"
        self.steps_are(*steps)
        self.approves()
        self.undone()
        self.text_step(steps)["link"] = "https://example.com/two"
        self.steps_are(*steps)
        self.click("Approve my changes")
        self.until(self.tab, "/Your earlier edit is still in the box|Your edit is kept in the box/.test(document.querySelector('.approve-step').innerText)")
        self.text_step(steps)["value"] = "Changed"
        self.steps_become(*steps)
        self.assertIn("You approved this for a text that has changed", self.said_about("Mine."))

    def test_words_undone_on_the_phone_after_a_step_came_above_are_known_as_approved(self):
        self.approves()
        self.elsewhere()
        self.phone("clear")
        self.steps_are("New first", *self.steps())
        self.phone("as_written")
        self.put("Newest", "t/poke")
        self.until(self.tab, "/Newest/.test(document.body.innerText)")
        self.come_back()
        self.until(self.tab, "!!document.querySelector('.ap-state button')")
        self.undone()
        steps = self.steps()
        self.text_step(steps)["value"] = "Changed"
        self.steps_become(*steps)
        self.assertIn("You approved this for a text that has changed", self.said_about("Mine."))

    # What the review of round 5 found (kckuzm).
    def two_posts(self, *words):
        a, b = [{"text": "Approve this post", "approve": True, "value": v} for v in ("Post A", "Post B")]
        self.steps_are(a, b)
        self.open_board(ready="document.querySelectorAll('.approve-step').length === 2")
        self.js("sessionStorage.clear(); true")
        self.js("window.__old = true; location.reload(); true")
        self.until(self.tab, "!window.__old && document.readyState === 'complete' && document.querySelectorAll('.approve-step').length === 2")
        for i, w in enumerate(words):
            self.write(self.BOX % i, w, focus=False)
        self.js(self.HOLD % "approve")
        self.js(self.CHANGES % (0, "my changes"))
        self.until(self.tab, "!!window.__save")
        return a, b

    def test_what_they_write_on_while_a_save_runs_is_not_replaced_when_it_is_refused(self):
        for name, after, box in (("moved", lambda a, b: [{**a, "value": "New"}, a, b], 1), ("changed", lambda a, b: [{**a, "value": "Post A2"}, b], None)):
            with self.subTest(name):
                a, b = self.two_posts("Mine.")
                self.steps_are(*after(a, b))
                self.elsewhere()
                self.come_back(saving=True)
                self.write(self.BOX % 0, "Mine, longer.", focus=False)
                self.js("window.__save(); true")
                time.sleep(2.5)
                self.reload_page()
                time.sleep(1.5)
                self.assertIn("Mine, longer.", self.boxes() if box else self.js(self.GONE))
                if box:
                    self.assertEqual(self.boxes(), ["New", "Mine, longer.", "Post B"])

    def test_words_go_with_a_post_that_only_moved_also_when_the_other_has_unsent_words(self):
        for name, after, want in (
                ("plain", lambda a, b: ["Read first", a, b], ["W1", "W2"]),
                ("inserted", lambda a, b: [{**a, "value": "New"}, a, b], ["New", "W1", "W2"]),
                ("swapped", lambda a, b: [b, a], ["W2", "W1"])):
            for stays, other in ((True, True), (False, True), (True, False)):      # other: the second post has unsent words too
                with self.subTest(name, stays=stays, other=other):
                    a, b = self.two_posts(*(["W1", "W2"] if other else ["W1"]))
                    self.steps_are(*after(a, b))
                    if not stays:
                        self.elsewhere()
                        self.come_back(saving=True)
                    self.js("window.__save(); true")
                    if name == "plain":
                        self.until(self.tab, "/Read first/.test(document.querySelector('.card .steps').textContent)")      # the boxes look right before the answer, too
                    for again in (False, True):
                        if again:
                            self.reload_page()
                        self.settles(lambda: [self.boxes(), self.js(self.GONE), self.js(self.KEPT)], [["Post B" if x == "W2" and not other else x for x in want], [], []])
                        self.assertNotIn("replaced or removed", self.js("document.querySelector('.card').textContent"))

    def test_they_keep_their_place_when_the_card_is_drawn_again_for_a_moved_post(self):
        at = "(a => a.closest('.approve-step') ? [...document.querySelectorAll('.approve-step')].indexOf(a.closest('.approve-step')) + ' ' + a.className : a.textContent)(document.activeElement)"
        for where, want in (("[...document.querySelectorAll('.approve-step')[1].querySelectorAll('.ap-actions button')][2]", "2 q-text"),
                            ("[...document.querySelectorAll('.card .actions button')].find(b => b.offsetParent)", None)):
            with self.subTest(want):
                a, b = self.two_posts("W1", "W2")
                self.js("%s.focus(); true" % where)
                here = self.js(at)
                self.steps_are({**a, "value": "New"}, a, b)
                self.js("window.__save(); true")
                self.until(self.tab, "document.querySelectorAll('.approve-step').length === 3")
                time.sleep(1)
                self.assertEqual([self.js(at), self.boxes()], [want or here, ["New", "W1", "W2"]])

    def test_a_new_notice_leaves_an_older_one_with_the_same_words_after_a_reload(self):
        a, b = [{"text": "Approve this post", "approve": True, "value": v} for v in ("Post A", "Post B")]
        self.steps_are(a, b)
        self.open_board(ready="document.querySelectorAll('.approve-step').length === 2")
        self.write(self.BOX % 0, "Same words", focus=False)
        self.steps_become(b)
        self.notices(1)
        self.write(self.BOX % 0, "Same words", focus=False)
        self.until(self.tab, "[...document.querySelectorAll('.ap-actions button')].some(b => !b.disabled && /original/.test(b.textContent))")
        self.js(self.CHANGES % (0, "original"))
        self.until(self.tab, "!!document.querySelector('.ap-state button')")
        self.elsewhere()
        self.reload_page()
        self.steps_become({**b, "value": "Post B2"})
        self.notices(2)
        self.reload_page()
        self.notices(2)

    def test_a_half_written_note_or_message_comes_along_with_a_post_that_moved(self):
        for box in (".note textarea", ".chat textarea"):
            with self.subTest(box):
                a, b = self.two_posts("W1", "W2")
                at = "document.querySelector('.card %s')" % box
                self.write(at, "Half a thought", focus=False)
                self.steps_are({**a, "value": "New"}, a, b)
                self.js("window.__save(); true")
                self.until(self.tab, "document.querySelectorAll('.approve-step').length === 3")
                time.sleep(1)
                self.assertEqual([self.boxes(), self.js(self.GONE), self.js(at + ".value")], [["New", "W1", "W2"], [], "Half a thought"])
                self.write(at, "", focus=False)

    def message_on_its_way_when_a_post_moved(self, fail=None):
        """The card was drawn again with the message still in its box and Send ready, so a second press sent it twice."""
        a, b = [{"text": "Approve this post", "approve": True, "value": v} for v in ("Post A", "Post B")]
        self.steps_are(a, b)
        self.open_board(ready="document.querySelectorAll('.approve-step').length === 2")
        for i, w in enumerate(("W1", "W2")):
            self.write(self.BOX % i, w, focus=False)
        go, real = threading.Event(), self.store.add_message

        def late(*x, **kw):
            go.wait(20)
            if fail:
                raise st.ValidationError(fail)
            return real(*x, **kw)
        p = mock.patch.object(self.store, "add_message", late)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(go.set)
        self.write(CHAT, "Ring her first")
        # the page has read the change, and leaves the card alone while they are in the message box
        self.steps_are({**a, "value": "New"}, a, b)
        self.store.add_reply("t/mail", "There is a new post", actor="agent")
        self.until(self.tab, "document.querySelector('.thread').textContent.includes('There is a new post')")
        self.assertEqual(self.js("document.querySelectorAll('.approve-step').length"), 2)
        self.stand_still()
        self.js(self.SEND + ".click(); true")
        self.js("document.activeElement.blur(); true")
        self.js(self.CHANGES % (0, "my changes"))
        # drawn again at once, their words at their posts; the message is not offered again
        self.until(self.tab, "document.querySelectorAll('.approve-step').length === 3")
        self.assertEqual([self.boxes(), self.js(CHAT + ".value"), self.js(self.SEND + ".disabled")], [["New", "W1", "W2"], "Ring her first", True])
        self.press_send_again()
        return go

    SEND = "[...document.querySelectorAll('.chat button')].find(b => b.textContent.startsWith('Send'))"

    def press_send_again(self):
        self.js(self.SEND + ".click(); true")
        self.js(CHAT + ".dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', bubbles: true, cancelable: true})); true")
        time.sleep(0.5)

    def said(self):
        return [m["text"] for m in self.store.get("t/mail")["thread"] if m["kind"] == "message"]

    def test_a_message_on_its_way_is_not_offered_again_when_a_post_moved(self):
        self.message_on_its_way_when_a_post_moved().set()
        self.until(self.tab, "%s.value === '' && !%s.disabled" % (CHAT, self.SEND))
        time.sleep(1)
        self.assertEqual(self.said(), ["Ring her first"])
        for again in (False, True):
            if again:
                self.reload_page()
            self.assertEqual([self.boxes(), self.js(self.GONE), self.js(self.BESIDE)], [["New", "W1", "W2"], [], []])
        self.write(CHAT, "And Sam", focus=False)               # the new card sends as any other
        self.js(self.SEND + ".click(); true")
        helpers.eventually(lambda: self.said() == ["Ring her first", "And Sam"])

    def test_a_message_that_failed_after_a_post_moved_says_so_and_can_be_sent_again(self):
        self.message_on_its_way_when_a_post_moved(fail="no room").set()
        self.until(self.tab, "!%s.disabled" % self.SEND)
        self.assertIn("Not sent: no room", self.js("document.querySelector('.chat .save-state').textContent"))
        self.assertEqual([self.js(CHAT + ".value"), self.said()], ["Ring her first", []])
        mock.patch.stopall()
        self.js(self.SEND + ".click(); true")
        helpers.eventually(lambda: self.said() == ["Ring her first"])

    def test_they_leave_and_come_back_while_a_message_is_on_its_way(self):
        self.open_board()
        go, real = threading.Event(), self.store.add_message
        self.addCleanup(go.set)
        with mock.patch.object(self.store, "add_message", lambda *x, **kw: go.wait(20) and real(*x, **kw)):
            self.write(CHAT, "Ring her first", focus=False)
            self.js(self.SEND + ".click(); true")
            self.elsewhere()
            self.come_back(saving=True)
            self.press_send_again()
            go.set()
            self.until(self.tab, "%s.value === '' && !%s.disabled" % (CHAT, self.SEND))
            time.sleep(0.5)
        self.assertEqual(self.said(), ["Ring her first"])

    def test_what_they_write_on_while_the_message_goes_is_said_to_be_unsent(self):
        go = self.message_on_its_way_when_a_post_moved()
        self.write(CHAT, "Ring her first, then Sam", focus=False)
        go.set()
        self.until(self.tab, "!%s.disabled" % self.SEND)
        self.assertEqual(self.js(CHAT + ".value"), ", then Sam")       # what was sent has left the box
        self.assertRegex(self.js(self.STATE), "^(Sent to|Saved).*[.] What you typed since is not sent[.]$")
        self.assertEqual(self.said(), ["Ring her first"])

    STATE = "document.querySelector('.chat .save-state').textContent"

    def test_the_line_never_stays_at_sending_when_they_emptied_the_box(self):
        go = self.message_on_its_way_when_a_post_moved()
        self.write(CHAT, "", focus=False)
        self.assertEqual(self.js(self.STATE), "Sending\u2026")
        go.set()
        self.until(self.tab, "!%s.disabled" % self.SEND)
        self.assertRegex(self.js(self.STATE), "^(Sent to|Saved)")
        self.assertEqual(self.said(), ["Ring her first"])

    def answer_lost(self, text="Yes", **kw):
        """The board stores their message, but the page never hears it; and it does not read the list until told to."""
        self.open_board(**kw)
        self.js("""(() => { const f = window.fetch; window.__cut = 'after'; window.__hold = true;
            window.fetch = async (u, o) => {
              if (String(u).endsWith('/message') && window.__cut) { const how = window.__cut; window.__cut = ''; if (how === 'after') await f(u, o); throw new TypeError('Failed to fetch'); }
              if (window.__hold && !(o && o.body) && !String(u).endsWith('/message')) throw new TypeError('Failed to fetch');
              return f(u, o); }; return true; })()""")
        self.write(CHAT, text, focus=False)
        self.js(self.SEND + ".click(); true")
        self.until(self.tab, self.STATE + ".startsWith('No answer from the board') && !%s.disabled" % self.SEND)

    def test_a_message_whose_answer_was_lost_is_stored_once_when_sent_again(self):
        self.answer_lost()
        self.assertEqual(self.said(), ["Yes"])
        self.write(CHAT, "Yes, but", focus=False)             # written on and taken back: still the same message
        self.write(CHAT, "Yes", focus=False)
        self.js(self.SEND + ".click(); true")
        self.until(self.tab, "%s.value === '' && !%s.disabled" % (CHAT, self.SEND))
        self.assertEqual(self.said(), ["Yes"])
        self.js("window.__hold = false; true")
        self.write(CHAT, "Yes", focus=False)                  # the same word to a later question is a message of its own
        self.js(self.SEND + ".click(); true")
        helpers.eventually(lambda: self.said() == ["Yes", "Yes"])

    def test_a_message_whose_answer_was_lost_leaves_the_box_once_it_is_seen_to_have_arrived(self):
        self.answer_lost()
        self.js("window.__hold = false; true")
        self.until(self.tab, "%s.value === '' && %s === 'Sent to the agent'" % (CHAT, self.STATE))
        self.write(CHAT, "Yes", focus=False)
        self.js(self.SEND + ".click(); true")
        helpers.eventually(lambda: self.said() == ["Yes", "Yes"])

    def test_the_same_words_after_an_emptied_box_are_a_new_message(self):
        self.answer_lost()
        self.write(CHAT, "", focus=False)
        self.write(CHAT, "Yes", focus=False)
        self.js(self.SEND + ".click(); true")
        helpers.eventually(lambda: self.said() == ["Yes", "Yes"])

    def test_a_message_that_never_reached_the_board_goes_when_sent_again_after_a_reload(self):
        self.answer_lost("Ring her first")
        self.reload_page()
        self.until(self.tab, CHAT + ".value === ''")           # it had arrived: not offered again
        self.assertEqual(self.said(), ["Ring her first"])
        self.js("const g = window.fetch; window.fetch = async (u, o) => { if (String(u).endsWith('/message')) { window.fetch = g; throw new TypeError('Failed to fetch'); } return g(u, o); }; true")
        self.write(CHAT, "And Sam", focus=False)
        self.js(self.SEND + ".click(); true")
        self.until(self.tab, self.STATE + ".startsWith('No answer from the board')")
        self.reload_page()
        self.assertEqual(self.js(CHAT + ".value"), "And Sam")
        self.assertEqual(self.said(), ["Ring her first"])
        self.js(self.SEND + ".click(); true")
        helpers.eventually(lambda: self.said() == ["Ring her first", "And Sam"])

    def test_a_new_message_with_the_same_words_is_not_taken_for_the_one_that_arrived(self):
        self.answer_lost()
        self.write(CHAT, "", focus=False)
        self.assertNotIn("Press Send again", self.js(self.STATE))
        self.js("window.__cut = 'before'; true")
        self.write(CHAT, "Yes", focus=False)
        self.js(self.SEND + ".click(); true")                 # this one never reaches the board
        self.until(self.tab, self.STATE + ".includes('Press Send again') && !%s.disabled" % self.SEND)
        self.js("window.__hold = false; true")
        self.until(self.tab, "document.querySelector('.thread').textContent.includes('Yes')")
        self.assertEqual((self.js(CHAT + ".value"), self.said()), ("Yes", ["Yes"]))
        self.js(self.SEND + ".click(); true")
        helpers.eventually(lambda: self.said() == ["Yes", "Yes"])

    def test_on_air_too_the_box_empties_once_the_message_is_seen_to_have_arrived(self):
        self.answer_lost(query="?stream=1", ready="!!document.querySelector('.approve-step')")
        self.js("window.__hold = false; true")
        self.until(self.tab, "%s.value === '' && %s === 'Sent to the agent'" % (CHAT, self.STATE))

    def test_done_says_that_a_message_may_not_have_arrived(self):
        self.answer_lost()
        self.press("Mark done")
        self.until(self.tab, "document.querySelector('.card .actions').textContent.includes('your message may not have arrived. Press Send again (it will not arrive twice)')")
        self.assertEqual(self.store.get("t/mail")["status"], "open")

    def test_a_fault_of_the_board_says_that_the_message_may_have_arrived(self):
        self.open_board()
        with mock.patch.object(self.store, "listeners", side_effect=st.DatabaseBusy("the database is busy")):      # after it was stored
            self.write(CHAT, "Yes", focus=False)
            self.js(self.SEND + ".click(); true")
            self.until(self.tab, self.STATE + ".startsWith('The board had a fault (the database is busy)') || %s.value === ''" % CHAT)
        if self.js(CHAT + ".value"):
            self.js(self.SEND + ".click(); true")
        self.until(self.tab, CHAT + ".value === ''")
        self.assertEqual(self.said(), ["Yes"])

    def test_words_typed_on_after_a_message_whose_answer_was_lost_do_not_send_it_again(self):
        for reload in (False, True):
            with self.subTest(reload=reload):
                had = len(self.said())
                self.answer_lost("Ring her first")
                self.write(CHAT, "Ring her first and then Sam", focus=False)
                if reload:
                    self.reload_page()
                else:
                    self.js("window.__hold = false; true")
                self.until(self.tab, CHAT + ".value === 'and then Sam'")
                self.assertRegex(self.js(self.STATE), "not sent[.]$")
                self.js(self.SEND + ".click(); true")
                helpers.eventually(lambda: self.said()[had:] == ["Ring her first", "and then Sam"])

    def test_other_words_that_are_refused_do_not_make_the_first_message_new(self):
        self.answer_lost()
        self.write(CHAT, "Yes, and more", focus=False)
        with mock.patch.object(self.store, "add_message", side_effect=st.ValidationError("no room")):
            self.js(self.SEND + ".click(); true")
            self.until(self.tab, self.STATE + " === 'Not sent: no room'")
        self.write(CHAT, "Yes", focus=False)
        self.assertIn("Press Send again: it will not arrive twice", self.js(self.STATE))
        self.js(self.SEND + ".click(); true")
        self.until(self.tab, "%s.value === '' && !%s.disabled" % (CHAT, self.SEND))
        self.assertEqual(self.said(), ["Yes"])

    def test_words_that_moved_to_the_ask_are_not_offered_again_after_a_lost_answer(self):
        for typed in (False, True):                           # True: a letter typed and taken back meanwhile
            with self.subTest(typed=typed):
                self.store.set_status("t/mail", "open", actor="founder")
                self.store.add_message("t/mail", "Is it right", actor="founder")
                self.open_board()
                self.js("""(() => { const f = window.fetch; window.__n = {}; window.__hold = true; window.confirm = () => true;
                    window.fetch = async (u, o) => { u = String(u);
                      if (u.endsWith('/message') && !window.__n.m) { window.__n.m = 1; throw new TypeError('Failed to fetch'); }
                      if (u.endsWith('/to-ask') && !window.__n.a) { window.__n.a = 1; await f(u, o); throw new TypeError('Failed to fetch'); }
                      if (window.__hold && !(o && o.body)) throw new TypeError('Failed to fetch');
                      return f(u, o); }; return true; })()""")
                self.write(CHAT, "Yes", focus=False)
                self.js(self.SEND + ".click(); true")
                self.until(self.tab, self.STATE + ".startsWith('No answer') && !%s.disabled" % self.SEND)
                self.js("document.querySelector('.to-ask button').click(); true")
                self.until(self.tab, "document.querySelector('.to-ask').textContent.includes('Not moved')")
                if typed:
                    self.write(CHAT, "Yess", focus=False)
                    self.write(CHAT, "Yes", focus=False)
                self.js("window.__hold = false; true")
                self.js("(b => b && b.click())(%s); true" % self.SEND)          # to the ask, where the message is; or the page had read of the move just before
                self.until(self.tab, "location.pathname.startsWith('/x/ask/') || !!document.querySelector('.to-ask a')")
                self.assertNotIn("did not send it", self.js("document.body.textContent"))
                self.assertEqual([m["text"] for m in self.store.asks("ask/")[0]["thread"] if m["kind"] == "message"], ["Is it right", "Yes"])

    def test_an_answer_that_breaks_off_is_a_lost_one(self):
        self.open_board()
        self.js("""(() => { const f = window.fetch; window.__hold = true; window.confirm = () => true;
            window.fetch = async (u, o) => {
              if (window.__hold && !(o && o.body)) throw new TypeError('Failed to fetch');
              const r = await f(u, o);
              if (!/(message|to-ask)$/.test(String(u)) || window[u]) return r;
              window[u] = 1; return new Response('{"task": {"id"', { status: 200 }); }; return true; })()""")
        self.write(CHAT, "Yes", focus=False)
        self.js(self.SEND + ".click(); true")
        self.until(self.tab, self.STATE + ".startsWith('No answer') && !%s.disabled" % self.SEND)
        self.js(self.SEND + ".click(); true")
        self.until(self.tab, "%s.value === '' && !%s.disabled" % (CHAT, self.SEND))
        self.assertEqual(self.said(), ["Yes"])
        self.write(CHAT, "And Sam", focus=False)
        self.js("document.querySelector('.to-ask button').click(); true")
        self.until(self.tab, "document.querySelector('.to-ask').textContent.includes('Press again: it moves only once.')")
        self.assertEqual(self.js(CHAT + ".value"), "And Sam")
        self.js("document.querySelector('.to-ask button').click(); true")
        self.until(self.tab, "location.pathname.startsWith('/x/ask/')")
        self.assertEqual([[m["text"] for m in a["thread"]] for a in self.store.asks("ask/")], [["Yes", "And Sam"]])

    def test_a_message_that_arrived_is_not_offered_when_the_chat_was_moved_elsewhere(self):
        self.answer_lost()
        ask.from_task(self.store, "t/mail", "0123456789ab")
        self.js("window.__hold = false; true")
        self.until(self.tab, "!%s" % CHAT)
        self.js("location.hash = '#task=%s'; true" % self.task["id"])
        self.until(self.tab, "!!document.querySelector('.to-ask a')")
        self.assertNotIn("did not send it", self.js("document.querySelector('.to-ask').textContent"))

    def test_send_comes_back_when_the_board_never_answers(self):
        self.open_board()
        self.js("""(() => { const f = window.fetch, t = AbortSignal.timeout.bind(AbortSignal); AbortSignal.timeout = ms => { window.__ms = ms; return t(500); };
            window.fetch = (u, o) => String(u).endsWith('/message') && !window.__n ? (window.__n = 1, new Promise((ok, no) => o.signal.addEventListener('abort', () => no(o.signal.reason)))) : f(u, o); return true; })()""")
        self.write(CHAT, "Yes", focus=False)
        self.js(self.SEND + ".click(); true")
        self.until(self.tab, self.STATE + ".startsWith('No answer') && !%s.disabled" % self.SEND)
        self.assertEqual(self.js("window.__ms"), 45000)
        self.js(self.SEND + ".click(); true")
        helpers.eventually(lambda: self.said() == ["Yes"])

    def test_a_letter_taken_out_and_put_back_while_it_goes_is_the_same_message(self):
        go = self.message_on_its_way_when_a_post_moved()
        self.write(CHAT, "Ring her firs", focus=False)
        self.write(CHAT, "Ring her first", focus=False)
        go.set()
        self.until(self.tab, "%s.value === '' && !%s.disabled" % (CHAT, self.SEND))
        self.assertEqual(self.said(), ["Ring her first"])

    def test_an_emptied_box_says_sent_once_the_message_shows(self):
        self.answer_lost()
        self.write(CHAT, "", focus=False)
        self.js("window.__hold = false; true")
        self.until(self.tab, self.STATE + " === 'Sent to the agent'")

    def test_the_mark_survives_an_edit_a_visit_elsewhere_and_a_no(self):
        self.answer_lost()
        self.write(CHAT, "Yes, but", focus=False)
        self.elsewhere()
        time.sleep(1)
        self.js("location.hash = '#view=todo&task=%s'; true" % self.task["id"])
        self.until(self.tab, TITLE + " === 'Approve the reply' && !!" + CHAT)
        self.assertEqual(self.js(CHAT + ".value"), "Yes, but")
        self.write(CHAT, "Yes", focus=False)
        with mock.patch.object(self.store, "add_message", side_effect=st.ValidationError("no room")):
            self.js(self.SEND + ".click(); true")
            self.until(self.tab, self.STATE + " === 'Not sent again (the first try may have arrived): no room'")
        self.js(self.SEND + ".click(); true")
        self.until(self.tab, "%s.value === '' && !%s.disabled" % (CHAT, self.SEND))
        self.assertEqual(self.said(), ["Yes"])

    def test_the_chat_moves_to_an_ask_with_a_message_whose_answer_was_lost_once(self):
        self.answer_lost()
        self.js("window.confirm = () => true; document.querySelector('.to-ask button').click(); true")
        self.until(self.tab, "location.pathname.startsWith('/x/ask/')")
        a, = self.store.asks("ask/")
        self.assertEqual([m["text"] for m in a["thread"] if m["kind"] == "message"], ["Yes"])

    def in_ask(self):
        return [m["text"] for m in self.store.asks("ask/")[0]["thread"] if m["kind"] == "message"]

    MOVE = "document.querySelector('.to-ask button')"

    def test_words_that_moved_to_the_ask_are_not_offered_again_with_what_they_typed_since(self):
        for reload, again in ((False, False), (True, False), (False, True)):         # again: they pressed Move a second time, with the longer text
            with self.subTest(reload=reload, again=again):
                self.store.set_status("t/mail", "open", actor="founder")
                self.store.add_message("t/mail", "Is it right", actor="founder")
                self.open_board()
                self.js("""(() => { const f = window.fetch; window.__hold = true; window.confirm = () => true;
                    window.fetch = async (u, o) => { const r = window.__hold && !(o && o.body) ? null : await f(u, o);
                      if (!r || (String(u).endsWith('/to-ask') && !window.__n)) { window.__n = 1; throw new TypeError('Failed to fetch'); }
                      return r; }; return true; })()""")
                self.write(CHAT, "And Sam", focus=False)
                self.js(self.MOVE + ".click(); true")
                self.until(self.tab, "document.querySelector('.to-ask').textContent.includes('Press again')")
                self.write(CHAT, "And Sam and Bob", focus=False)
                if again:
                    self.js(self.MOVE + ".click(); true")
                    self.until(self.tab, "document.querySelector('.to-ask').textContent.includes('Not moved: ')")
                self.js("window.__hold = false; true")
                if reload:
                    self.reload_page()
                    self.js("location.hash = '#task=%s'; true" % self.task["id"])
                self.until(self.tab, "!!document.querySelector('.to-ask a')")
                self.assertIn("did not send it: \u201cand Bob\u201d", self.js("document.querySelector('.to-ask').textContent"))
                self.assertEqual(self.in_ask()[-2:], ["Is it right", "And Sam"])
                self.js("sessionStorage.clear(); true")

    def test_a_move_that_landed_unheard_after_a_lost_message_offers_nothing_again(self):
        self.answer_lost()
        self.write(CHAT, "Yes but only on Monday", focus=False)
        self.js("""(() => { const f = window.fetch; window.confirm = () => true;
            window.fetch = async (u, o) => { const r = await f(u, o); if (String(u).endsWith('/to-ask')) throw new TypeError('Failed to fetch'); return r; }; return true; })()""")
        self.js(self.MOVE + ".click(); true")
        self.until(self.tab, "document.querySelector('.to-ask').textContent.includes('Press again')")
        self.js("window.__hold = false; true")
        self.until(self.tab, "!!document.querySelector('.to-ask a')")
        self.assertNotIn("did not send it", self.js("document.querySelector('.to-ask').textContent"))
        self.assertEqual(self.in_ask(), ["Yes", "Yes but only on Monday"])

    def test_a_failed_move_after_a_lost_message_keeps_what_they_typed_since(self):
        self.answer_lost()
        self.write(CHAT, "Yes but only on Monday", focus=False)
        self.js("""(() => { const f = window.fetch; window.confirm = () => true;
            window.fetch = async (u, o) => { if (String(u).endsWith('/to-ask')) throw new TypeError('Failed to fetch'); return f(u, o); }; return true; })()""")
        self.js(self.MOVE + ".click(); true")
        self.until(self.tab, "document.querySelector('.to-ask').textContent.includes('Press again')")
        self.js("window.__hold = false; true")
        self.until(self.tab, "document.querySelector('.thread').textContent.includes('Yes')")
        time.sleep(1)
        self.assertIn("but only on Monday", self.js(CHAT + ".value"))
        self.assertNotRegex(self.js(self.STATE), "^Sent to the agent$")

    def test_the_move_comes_back_when_the_board_never_answers(self):
        self.store.add_message("t/mail", "Is it right", actor="founder")
        self.open_board()
        self.js("""(() => { const f = window.fetch, t = AbortSignal.timeout.bind(AbortSignal); AbortSignal.timeout = ms => t(500); window.confirm = () => true;
            window.fetch = (u, o) => String(u).endsWith('/to-ask') && !window.__n ? (window.__n = 1, new Promise((ok, no) => o.signal && o.signal.addEventListener('abort', () => no(o.signal.reason)))) : f(u, o); return true; })()""")
        self.write(CHAT, "And Sam", focus=False)
        self.js(self.MOVE + ".click(); true")
        self.until(self.tab, "document.querySelector('.to-ask').textContent.includes('Press again') && !%s.readOnly" % CHAT)
        self.js(self.MOVE + ".click(); true")
        self.until(self.tab, "location.pathname.startsWith('/x/ask/')")
        self.assertEqual(self.in_ask(), ["Is it right", "And Sam"])

    def test_a_refused_move_keeps_the_words_when_they_left_and_came_back(self):
        self.store.add_message("t/mail", "Is it right", actor="founder")
        self.open_board()
        self.js("window.confirm = () => true; true")
        go = threading.Event()
        self.addCleanup(go.set)

        def no(*a, **kw):
            go.wait(20)
            raise st.ValidationError("no room")
        with mock.patch.object(ask, "from_task", no):
            self.write(CHAT, "And Sam", focus=False)
            self.js(self.MOVE + ".click(); true")
            self.until(self.tab, CHAT + ".readOnly")
            self.elsewhere()
            self.come_back(saving=True)
            self.assertTrue(self.js(CHAT + ".readOnly"))
            go.set()
            self.until(self.tab, "document.querySelector('.to-ask').textContent.includes('Not moved: no room') && !%s.readOnly" % CHAT)
        self.write(CHAT, "And Sam and ring Bob", focus=False)
        self.reload_page()
        self.assertEqual(self.js(CHAT + ".value"), "And Sam and ring Bob")
        self.assertIn("it is not sent", self.js(self.STATE))

    def test_a_card_they_came_back_to_says_that_the_words_of_a_refused_move_are_not_sent(self):
        self.store.add_message("t/mail", "Is it right", actor="founder")
        self.open_board()
        go = threading.Event()
        self.addCleanup(go.set)

        def no(*a, **kw):
            go.wait(20)
            raise st.ValidationError("no room")
        with mock.patch.object(ask, "from_task", no):
            self.write(CHAT, "And Sam", focus=False)
            self.js("window.confirm = () => true; %s.click(); true" % self.MOVE)
            self.until(self.tab, CHAT + ".readOnly")
            self.elsewhere()
            self.come_back(saving=True)
            go.set()
            self.until(self.tab, "document.querySelector('.to-ask').textContent.includes('Not moved: no room') && !%s.readOnly" % CHAT)
        self.assertEqual(self.js("[%s, %s._unsure()]" % (self.STATE, CHAT)), ["You typed this earlier; it is not sent.", False])

    def test_an_older_message_that_shows_does_not_vouch_for_the_newest(self):
        self.answer_lost()
        self.js("window.__cut = 'before'; true")
        self.write(CHAT, "Ring Bob", focus=False)
        self.js(self.SEND + ".click(); true")
        self.until(self.tab, "!%s.disabled && %s.includes('Press Send again')" % (self.SEND, self.STATE))
        self.write(CHAT, "Ring Bob at nine", focus=False)
        self.js("window.__hold = false; true")
        self.until(self.tab, "document.querySelector('.thread').textContent.includes('Yes')")
        time.sleep(1)
        self.assertEqual(self.js(CHAT + ".value"), "Ring Bob at nine")
        self.assertTrue(self.js(self.STATE).startswith("No answer from the board"))

    def test_two_lost_answers_in_a_row_do_not_make_the_first_message_new(self):
        self.answer_lost()
        self.js("window.__cut = 'after'; true")
        self.write(CHAT, "Yes, and more", focus=False)
        self.js(self.SEND + ".click(); true")
        self.until(self.tab, "!%s.disabled && %s.includes('Press Send again')" % (self.SEND, self.STATE))
        self.write(CHAT, "Yes", focus=False)
        self.js(self.SEND + ".click(); true")
        self.until(self.tab, "%s.value === '' && !%s.disabled" % (CHAT, self.SEND))
        self.assertEqual(self.said(), ["Yes", "Yes, and more"])

    def test_the_longer_of_two_lost_messages_that_arrived_leaves_the_box(self):
        for reload in (False, True):
            with self.subTest(reload=reload):
                had = len(self.said())
                self.open_board()
                self.js("""(() => { const f = window.fetch; window.__cut = 'before'; window.__hold = true;
                    window.fetch = async (u, o) => {
                      if (String(u).endsWith('/message') && window.__cut) { const how = window.__cut; window.__cut = ''; if (how === 'after') await f(u, o); throw new TypeError('Failed to fetch'); }
                      if (window.__hold && !(o && o.body)) throw new TypeError('Failed to fetch');
                      return f(u, o); }; return true; })()""")
                for words, cut in (("Yes", "after"), ("Yes, and more", "")):
                    self.write(CHAT, words, focus=False)
                    self.js(self.SEND + ".click(); true")
                    self.until(self.tab, "!%s.disabled && %s.includes('Press Send again')" % (self.SEND, self.STATE))
                    self.js("window.__cut = %r; true" % cut)
                if reload:
                    self.reload_page()
                self.js("window.__hold = false; true")
                self.until(self.tab, CHAT + ".value === ''")
                self.assertEqual(self.said()[had:], ["Yes, and more"])

    def test_a_lost_message_does_not_come_back_with_a_card_drawn_again(self):
        for more, left in (("", ""), (" and Bob", "and Bob")):
            with self.subTest(more=more):
                self.steps_are({"text": "An old step"})
                had = len(self.said())
                self.answer_lost(ready="!!" + CHAT)
                self.write(CHAT, "Yes" + more, focus=False)
                self.js("document.activeElement.blur(); true")
                self.steps_are({"text": "A new step"})
                self.js("window.__hold = false; true")
                self.until(self.tab, "document.querySelector('.card .steps').textContent.includes('A new step')")
                time.sleep(1)
                self.assertEqual(self.js(CHAT + ".value"), left)
                self.assertEqual(self.said()[had:], ["Yes"])
                self.write(CHAT, "", focus=False)

    def test_a_new_text_over_a_refused_one_stays_whole(self):
        self.answer_lost()
        self.write(CHAT, "Yes, and more", focus=False)
        go = threading.Event()
        self.addCleanup(go.set)

        def no(*x, **kw):
            go.wait(20)
            raise st.ValidationError("no room")
        with mock.patch.object(self.store, "add_message", no):
            self.js(self.SEND + ".click(); true")
            self.write(CHAT, "", focus=False)
            self.write(CHAT, "Yesterday was fine", focus=False)
            go.set()
            self.until(self.tab, self.STATE + ".startsWith('Not sent')")
        self.js("window.__hold = false; true")
        self.until(self.tab, "document.querySelector('.thread').textContent.includes('Yes')")
        time.sleep(1)
        self.assertEqual(self.js(CHAT + ".value"), "Yesterday was fine")

    def test_half_a_word_or_number_never_leaves_the_box(self):
        for sent, whole in (("Yes", "Yesterday was fine"), ("Pay 10", "Pay 10.50"), ("Ask Sam", "Ask Sam's wife"), ("Pay 10", "Pay 10 000"), ("Pay 10", "Pay 10%"), ("Pay 10", "Pay 10 0"), ("Pay 10", "Pay 10."), ("At 10", "At 10:"),
                            ("See example.com", "See example.com/?id=5"), ("Use C", "Use C++ here"), ("Ok \U0001f44d", "Ok \U0001f44d\U0001f3fd"), ("Cafe", "Cafe\u0301 at noon")):
            with self.subTest(whole):
                self.answer_lost(sent)
                self.write(CHAT, whole, focus=False)
                self.js("window.__hold = false; true")
                self.until(self.tab, self.STATE + ".startsWith('Sent to the agent')")
                self.assertEqual(self.js(CHAT + ".value"), whole)
                self.write(CHAT, "", focus=False)

    def test_words_they_changed_after_a_lost_message_stay_whole(self):
        self.answer_lost("Ring her first")
        self.write(CHAT, "Ring him first", focus=False)
        self.js("window.__hold = false; true")
        self.until(self.tab, self.STATE + ".startsWith('Sent to the agent')")
        self.assertEqual(self.js(CHAT + ".value"), "Ring him first")

    def test_the_cursor_stays_at_its_letter_when_the_sent_words_go(self):
        self.answer_lost("Ring her first")
        self.write(CHAT, "Ring her first and then Sam", focus=False)
        self.js("(c => { c.focus(); c.setSelectionRange(18, 18); return true; })(%s)" % CHAT)
        self.js("window.__hold = false; true")
        self.until(self.tab, CHAT + ".value === 'and then Sam'")
        self.assertEqual(self.js("[%s.selectionStart, %s.selectionEnd]" % (CHAT, CHAT)), [3, 3])

    def test_the_word_a_phones_keyboard_still_holds_is_not_doubled(self):
        self.answer_lost()
        self.js("(c => { c.focus(); c.setSelectionRange(99, 99); return true; })(%s)" % CHAT)
        self.tab.call("Input.insertText", text=" and ")
        self.tab.call("Input.imeSetComposition", text="mo", selectionStart=2, selectionEnd=2)
        self.js("window.__hold = false; true")
        self.until(self.tab, "document.querySelector('.thread').textContent.includes('Yes')")
        time.sleep(1)
        self.assertEqual(self.js(CHAT + ".value"), "Yes and mo")
        self.tab.call("Input.imeSetComposition", text="more", selectionStart=4, selectionEnd=4)
        self.tab.call("Input.insertText", text="more")
        self.until(self.tab, CHAT + ".value === 'and more'")
        self.assertRegex(self.js(self.STATE), "not sent[.]$")

    def typing_when_it_lands(self, first, word):
        """They send "Yes", type `first`, and are in the middle of `word` on a phone's keyboard when the board has stored the message."""
        self.open_board()
        go, real = threading.Event(), self.store.add_message
        self.addCleanup(go.set)
        with mock.patch.object(self.store, "add_message", lambda *x, **kw: go.wait(20) and real(*x, **kw)):
            self.write(CHAT, "Yes")
            self.js(self.SEND + ".click(); true")
            self.js("(c => { c.focus(); c.setSelectionRange(99, 99); return true; })(%s)" % CHAT)
            self.tab.call("Input.insertText", text=first)
            self.tab.call("Input.imeSetComposition", text=word, selectionStart=len(word), selectionEnd=len(word))
            go.set()
            self.until(self.tab, "!%s.disabled" % self.SEND)
        self.assertEqual(self.js(CHAT + ".value"), "Yes" + first + word)

    def test_a_word_still_being_typed_when_the_message_lands_is_not_doubled(self):
        self.typing_when_it_lands(" and ", "mo")
        self.tab.call("Input.imeSetComposition", text="more", selectionStart=4, selectionEnd=4)
        self.tab.call("Input.insertText", text="more")
        self.until(self.tab, CHAT + ".value === 'and more'")
        self.js(self.SEND + ".click(); true")
        helpers.eventually(lambda: self.said() == ["Yes", "and more"])

    def test_send_tapped_in_the_middle_of_a_word_does_not_send_the_message_before_it_again(self):
        self.typing_when_it_lands(" ", "thanks")
        time.sleep(1)
        self.js("(b => { b.focus(); b.click(); return true; })(%s)" % self.SEND)      # the word ends and Send is pressed in one go
        helpers.eventually(lambda: self.said() == ["Yes", "thanks"])

    def test_move_tapped_in_the_middle_of_a_word_takes_along_only_what_was_not_sent(self):
        self.typing_when_it_lands(" ", "thanks")
        time.sleep(1)
        self.js("window.confirm = () => true; (b => { b.focus(); b.click(); return true; })(%s)" % self.MOVE)
        self.until(self.tab, "location.pathname.startsWith('/x/ask/')")
        self.assertEqual(self.in_ask(), ["Yes", "thanks"])

    def test_send_comes_back_when_the_board_restarted_and_then_hangs(self):
        self.open_board()
        self.js("""(() => { const f = window.fetch, t = AbortSignal.timeout.bind(AbortSignal); AbortSignal.timeout = ms => t(500);
            window.fetch = (u, o) => String(u).endsWith('/message') ? Promise.resolve(new Response('{}', { status: 403 }))
              : String(u) === '/api/csrf' ? new Promise((ok, no) => o.signal && o.signal.addEventListener('abort', () => no(o.signal.reason))) : f(u, o); return true; })()""")
        self.write(CHAT, "Yes", focus=False)
        self.js(self.SEND + ".click(); true")
        self.until(self.tab, self.STATE + ".startsWith('No answer') && !%s.disabled" % self.SEND)

    def test_the_45_seconds_are_for_the_whole_press(self):
        self.open_board()
        self.js("""(() => { const f = window.fetch; window.__ms = []; AbortSignal.timeout = ms => { window.__ms.push(ms); return new AbortController().signal; };
            window.fetch = async (u, o) => { u = String(u); if (!u.endsWith('/message') && u !== '/api/csrf') return f(u, o);
              await new Promise(r => setTimeout(r, 300)); return u === '/api/csrf' || window.__n ? f(u, o) : (window.__n = 1, new Response('{}', { status: 403 })); }; return true; })()""")
        self.write(CHAT, "Yes", focus=False)
        self.js(self.SEND + ".click(); true")
        helpers.eventually(lambda: self.said() == ["Yes"])
        first, csrf, second = self.js("window.__ms")
        self.assertEqual(first, 45000)
        self.assertLessEqual(csrf, 44800)
        self.assertLessEqual(second, csrf - 200)

    def test_a_note_that_never_gets_an_answer_does_not_hold_the_card_for_ever(self):
        self.open_board()
        self.js("""(() => { const f = window.fetch, t = AbortSignal.timeout.bind(AbortSignal); AbortSignal.timeout = ms => { window.__ms = ms; return t(500); };
            window.fetch = (u, o) => String(u).endsWith('/note') && !window.__n ? (window.__n = 1, new Promise((ok, no) => o.signal && o.signal.addEventListener('abort', () => no(o.signal.reason)))) : f(u, o); return true; })()""")
        self.write(NOTE, "Only on Monday")
        self.js("document.activeElement.blur(); true")
        self.until(self.tab, "window.__ms === 45000")
        time.sleep(1)
        self.press("Mark done")
        helpers.eventually(lambda: self.store.get("t/mail")["note"].count("Only on Monday") == 1)

    def test_a_note_that_was_stored_and_never_answered_is_not_stored_twice(self):
        for query in ("", "?stream=1"):
            for then in ("Only on Monday", "Only on Friday"):
                with self.subTest(query=query, then=then):
                    self.store.set_note("t/mail", "", actor="founder")
                    self.open_board(query=query, ready="!!" + NOTE)
                    self.js("""(() => { const f = window.fetch, t = AbortSignal.timeout.bind(AbortSignal); AbortSignal.timeout = ms => t(1500);
                        window.fetch = async (u, o) => { if (window.__n === 1 && !(o && o.body)) throw new TypeError('Failed to fetch');      // no list: that would show it as stored
                          if (!String(u).endsWith('/note') || window.__n) return f(u, o);
                          window.__n = 1; await f(u, { ...o, signal: undefined });
                          return new Promise((ok, no) => o.signal.aborted ? no(o.signal.reason) : o.signal.addEventListener('abort', () => no(o.signal.reason))); }; return true; })()""")
                    self.write(NOTE, "Only on Monday")
                    self.js("document.activeElement.blur(); true")
                    self.until(self.tab, "document.querySelector('.note .save-state').textContent.startsWith('Not saved')")
                    self.assertIn("answer was lost", self.js("document.querySelector('.note .save-state').textContent"))
                    self.js("window.__n = 2; true")
                    self.write(NOTE, then)
                    self.js("document.activeElement.blur(); true")
                    self.until(self.tab, "document.querySelector('.note .save-state').textContent.startsWith('Saved') || document.querySelector('.note .save-state').textContent.startsWith('Added')")
                    self.assertEqual(self.store.get("t/mail")["note"], then)
                    self.js("sessionStorage.clear(); true")

    NSTATE = "document.querySelector('.note .save-state').textContent"

    def note_answers_lost(self, *which, ready="!!" + NOTE, hold=True, **kw):
        """The saves of the note with these numbers (from 1) are stored, but the page never hears it; it reads no list while window.__hold."""
        self.open_board(ready=ready, **kw)
        self.js("""(() => { const f = window.fetch, lost = %s; window.__n = 0; window.__hold = %s; window.__bodies = [];
            window.fetch = async (u, o) => {
              if (String(u).endsWith('/note')) { const n = ++window.__n; window.__bodies.push(JSON.parse(o.body).note); if (window.__late) await window.__late; const mine = (window.__turn || Promise.resolve()).then(() => f(u, o)); window.__turn = mine; const r = await mine; if (lost.includes(n)) throw new TypeError('Failed to fetch'); return r; }
              if (window.__hold && !(o && o.body)) throw new TypeError('Failed to fetch');
              return f(u, o); }; return true; })()""" % (json.dumps(which), json.dumps(hold)))

    def leave_note(self, words):
        self.write(NOTE, words)
        self.js("document.activeElement.blur(); true")

    def stored(self):
        return self.store.get("t/mail")["note"]

    def test_a_note_reworded_after_the_card_was_drawn_again_is_stored_once(self):
        self.note_answers_lost(1)
        self.leave_note("Only on Monday")
        self.until(self.tab, self.NSTATE + ".startsWith('Not saved, or')")
        self.write(NOTE, "Only on Fri", focus=False)
        self.steps_are({"text": "A new step"})
        self.js("window.__hold = false; true")
        self.until(self.tab, "document.querySelector('.card .steps').textContent.includes('A new step')")
        self.assertEqual(self.js(NOTE + ".value"), "Only on Fri")
        self.leave_note("Only on Friday")
        self.until(self.tab, self.NSTATE + " === 'Saved'")
        self.assertEqual(self.stored(), "Only on Friday")

    def test_two_saves_of_a_note_at_the_same_time_leave_one_note(self):
        self.note_answers_lost(2)
        self.js("window.__late = new Promise(r => { window.__go = r; }); true")
        self.leave_note("Ring Sam")
        self.leave_note("Ring Sam today")
        self.js("window.__go(); true")
        helpers.eventually(lambda: self.stored() == "Ring Sam today")
        self.until(self.tab, "/^(Not saved, or|Unsaved)/.test(%s)" % self.NSTATE)      # whichever answer the page takes in last
        self.leave_note("Ring Sam tomorrow")
        self.until(self.tab, self.NSTATE + " === 'Saved'")
        self.assertEqual(self.stored(), "Ring Sam tomorrow")

    def test_a_note_they_take_back_after_a_lost_answer_is_taken_back(self):
        for was in ("", "Old"):
            for hold in (True, False):
                with self.subTest(was=was, hold=hold):
                    self.store.set_note("t/mail", was, actor="founder")
                    self.note_answers_lost(1)
                    self.leave_note("Only on Monday")
                    self.until(self.tab, self.NSTATE + ".startsWith('Not saved, or')")
                    self.js("%s.focus(); window.__hold = %s; true" % (NOTE, json.dumps(hold)))
                    self.leave_note(was)
                    helpers.eventually(lambda: self.stored() == was)
                    self.js("window.__hold = false; true")
                    time.sleep(3)
                    self.assertEqual([self.js(NOTE + ".value"), self.stored()], [was, was])

    def test_a_line_their_phone_took_out_last_stays_out_after_a_lost_answer(self):
        for phone, want in ((("P\nQ", "P"), "P\nx"), ((), "P\nQ\nx")):      # the page itself took it out last: typed again it is there
            with self.subTest(phone=phone):
                self.store.set_note("t/mail", "P\nQ", actor="founder")
                self.note_answers_lost(1, ready="!!" + NOTE + " && " + NOTE + ".value === 'P\\nQ'")
                self.leave_note("P")
                self.until(self.tab, self.NSTATE + ".startsWith('Not saved, or')")
                for note in phone:
                    self.store.set_note("t/mail", note, actor="founder")
                self.leave_note("P\nQ\nx")
                self.until(self.tab, self.NSTATE + " === 'Saved'")
                self.assertEqual(self.stored(), want)
                self.js("window.__hold = false; sessionStorage.clear(); true")
                self.until(self.tab, NOTE + ".value === " + json.dumps(want))

    def test_a_note_whose_answer_was_lost_is_called_saved_once_it_is_seen(self):
        self.note_answers_lost(1)
        self.leave_note("Only on Monday")
        self.until(self.tab, self.NSTATE + ".startsWith('Not saved, or')")
        self.js("window.__hold = false; true")
        self.until(self.tab, self.NSTATE + " === 'Saved'")
        self.assertEqual(self.js("window.__n"), 1)

    def test_the_box_follows_the_note_again_after_a_taken_back_note_whose_answer_was_lost_too(self):
        self.note_answers_lost(1, 2)
        for words in ("Only on Monday", ""):
            self.leave_note(words)
            self.until(self.tab, self.NSTATE + ".startsWith('Not saved, or')")
        self.assertEqual(self.stored(), "")
        self.js("window.__hold = false; true")
        self.until(self.tab, self.NSTATE + " === 'Saved'")
        self.store.set_note("t/mail", "Agent says hi", actor="agent")
        self.until(self.tab, NOTE + ".value === 'Agent says hi'")

    def test_on_air_the_two_requests_of_one_note_share_the_45_seconds(self):
        self.note_answers_lost(1, query="?stream=1", hold=False)
        self.leave_note("Only on Monday")
        self.until(self.tab, self.NSTATE + ".startsWith('Not saved, or')")
        self.js("""window.__ms = []; AbortSignal.timeout = ms => { window.__ms.push(ms); return new AbortController().signal; };
            window.__late = new Promise(r => setTimeout(r, 400)); true""")
        self.leave_note("Only on Friday")
        self.until(self.tab, self.NSTATE + " === 'Saved'")
        first, second = self.js("window.__ms")
        self.assertEqual(first, 45000)
        self.assertLessEqual(second, 44700)
        self.assertEqual(self.stored(), "Only on Friday")

    def test_on_air_a_fault_of_the_board_after_the_note_was_stored_does_not_store_it_twice(self):
        self.open_board(query="?stream=1", ready="!!" + NOTE)
        real = self.store.set_note

        def fault(*a, **kw):
            real(*a, **kw)
            raise st.DatabaseBusy("the database is busy")
        with mock.patch.object(self.store, "set_note", fault):
            self.leave_note("Only on Monday")
            self.until(self.tab, self.NSTATE + ".startsWith('Not saved, or')")
        self.leave_note("Only on Friday")
        self.until(self.tab, self.NSTATE + " === 'Saved'")
        self.assertEqual(self.stored(), "Only on Friday")

    # ---------- a note belongs to the task, not to the card it was typed on (skre9x) ----------
    IN_TAB = "sessionStorage.getItem('ftask_drafts')"

    def to_task(self, key, title):
        self.js("location.hash = '#task=%s'; true" % key)
        self.until(self.tab, TITLE + " === %s && !!%s" % (json.dumps(title), NOTE))

    def again_after(self, ms):
        """A save without an answer is tried again by itself after `ms`, not after 12 s (NOTE_AGAIN)."""
        self.js("(() => { const f = window.setTimeout; window.setTimeout = (fn, t, ...a) => f(fn, t === 12000 ? %d : t, ...a); return true; })()" % ms)

    def there_and_back(self):
        self.to_task("t/two", "Second task")
        self.to_task("t/mail", "Approve the reply")

    def busy_board(self):
        return mock.patch.object(self.store, "set_note", side_effect=st.DatabaseBusy("database is busy"))

    def test_a_note_that_did_not_get_through_is_there_again_and_saved(self):
        for way in ("another task", "reload"):
            for words, was in (("Only on Monday", ""), ("", "Old words")):
                with self.subTest(way=way, words=words):
                    self.store.set_note("t/mail", was, actor="founder")
                    self.open_board(ready="!!" + NOTE)
                    with self.busy_board():
                        self.leave_note(words)
                        self.until(self.tab, self.NSTATE + ".startsWith('Not saved')")
                        if way == "reload":
                            self.reload_page()
                            self.until(self.tab, "!!" + NOTE)
                        else:
                            self.there_and_back()
                        self.assertEqual(self.js(NOTE + ".value"), words)
                    if way == "another task":
                        self.there_and_back()
                    else:
                        self.reload_page()
                    helpers.eventually(lambda: self.stored() == words)
                    self.until(self.tab, self.IN_TAB + " === null")

    def test_they_are_told_when_a_note_does_not_get_through_after_they_left_and_it_is_tried_again(self):
        self.open_board(ready="!!" + NOTE)
        self.again_after(1500)
        with self.busy_board():
            self.write(NOTE, "Only on Monday")
            self.to_task("t/two", "Second task")
            self.until(self.tab, "/Approve the reply.*not saved yet/.test(document.getElementById('toast').textContent)")
        helpers.eventually(lambda: self.stored() == "Only on Monday")      # they did not go back to it
        self.until(self.tab, "/Approve the reply.*is saved now/.test(document.getElementById('toast').textContent)")
        self.until(self.tab, self.IN_TAB + " === null")
        self.assertEqual(self.js("[%s, %s.value]" % (TITLE, NOTE)), ["Second task", ""])

    def test_after_a_lost_answer_and_another_task_the_next_words_take_the_place_of_the_old_ones(self):
        for then in ("Only on Friday", ""):
            with self.subTest(then=then):
                self.store.set_note("t/mail", "", actor="founder")
                self.note_answers_lost(1, hold=False)
                self.again_after(600000)
                self.write(NOTE, "Only on Monday")
                self.to_task("t/two", "Second task")
                helpers.eventually(lambda: self.stored() == "Only on Monday")
                self.to_task("t/mail", "Approve the reply")
                self.leave_note(then)
                self.until(self.tab, self.NSTATE + " === 'Saved' || !%s" % self.NSTATE)
                helpers.eventually(lambda: self.stored() == then)
                time.sleep(1)
                self.assertEqual([self.stored(), self.js(NOTE + ".value"), self.js(self.IN_TAB)], [then, then, None])

    def test_two_saves_that_would_finish_out_of_order_leave_the_last_one(self):
        self.open_board(ready="!!" + NOTE)
        self.js("""(() => { const f = window.fetch; window.__n = 0; window.fetch = async (u, o) => {
            if (String(u).endsWith('/note') && ++window.__n === 1) await new Promise(r => setTimeout(r, 1500));
            return f(u, o); }; return true; })()""")
        self.leave_note("Ring Sam")
        self.leave_note("Ring Ann")
        self.until(self.tab, self.NSTATE + " === 'Saved'")
        time.sleep(2)
        self.assertEqual([self.stored(), self.js(NOTE + ".value")], ["Ring Ann", "Ring Ann"])

    def test_words_typed_in_the_card_opened_again_while_the_first_save_runs(self):
        self.open_board(ready="!!" + NOTE)
        self.js("""(() => { const f = window.fetch; window.__n = 0; window.fetch = async (u, o) => {
            if (String(u).endsWith('/note') && ++window.__n === 1) await new Promise(r => { window.__go = r; });
            return f(u, o); }; return true; })()""")
        self.leave_note("Ring Sam")
        self.there_and_back()
        self.assertEqual(self.js(NOTE + ".value"), "Ring Sam")
        self.write(NOTE, "Ring Sam and Ann")
        self.js("window.__go(); true")
        helpers.eventually(lambda: self.stored() == "Ring Sam")
        self.assertEqual(self.js(NOTE + ".value"), "Ring Sam and Ann")
        self.js("document.activeElement.blur(); true")
        self.until(self.tab, self.NSTATE + " === 'Saved'")
        self.assertEqual([self.stored(), self.js(self.IN_TAB)], ["Ring Sam and Ann", None])

    def test_a_note_that_had_arrived_does_not_come_back_over_what_another_device_wrote(self):
        for now in ("", "Ring Ann"):
            with self.subTest(now=now):
                self.store.set_note("t/mail", "", actor="founder")
                self.note_answers_lost(1, hold=False)
                self.again_after(600000)
                self.write(NOTE, "Ring Sam")
                self.to_task("t/two", "Second task")
                helpers.eventually(lambda: self.stored() == "Ring Sam")
                self.store.set_note("t/mail", now, actor="founder", base="Ring Sam")
                time.sleep(3)
                self.to_task("t/mail", "Approve the reply")
                self.until(self.tab, NOTE + ".value === " + json.dumps(now))
                self.assertEqual([self.stored(), self.js(self.IN_TAB)], [now, None])

    def test_an_agents_note_written_meanwhile_stays_with_his_kept_words(self):
        self.open_board(ready="!!" + NOTE)
        with self.busy_board():
            self.leave_note("Only on Monday")
            self.until(self.tab, self.NSTATE + ".startsWith('Not saved')")
            self.to_task("t/two", "Second task")
        self.store.set_note("t/mail", "The invoice came", actor="agent")
        self.to_task("t/mail", "Approve the reply")
        helpers.eventually(lambda: "Only on Monday" in self.stored())
        self.assertTrue(self.stored().startswith("Only on Monday\n") and self.stored().endswith("The invoice came"), self.stored())

    def test_words_they_took_back_do_not_return_when_the_first_save_arrives_late(self):
        self.open_board(ready="!!" + NOTE)
        self.again_after(600000)
        self.js("""(() => { const f = window.fetch; let n = 0; window.fetch = (u, o) => {
            if (String(u).endsWith('/note') && ++n === 1) { window.__late = () => f(u, { ...o, signal: undefined }).then(() => { window.__came = true; }); return Promise.reject(new TypeError('Failed to fetch')); }
            return f(u, o); }; return true; })()""")
        self.leave_note("Ring Sam")
        self.until(self.tab, self.NSTATE + ".startsWith('Not saved, or')")
        self.leave_note("")
        self.until(self.tab, self.NSTATE + " === 'Saved'")
        self.js("window.__late(); true")
        self.until(self.tab, "window.__came === true")
        time.sleep(1)
        self.assertEqual([self.stored(), self.js(NOTE + ".value")], ["", ""])

    def test_many_wordings_without_an_answer_leave_only_the_last(self):
        self.note_answers_lost(1)
        self.again_after(600000)
        self.leave_note("Wording 1")
        self.until(self.tab, self.NSTATE + ".startsWith('Not saved, or')")
        self.js("window.__f0 = window.fetch; window.fetch = () => Promise.reject(new TypeError('Failed to fetch')); true")
        for i in range(2, 10):
            self.leave_note("Wording %d" % i)
            self.until(self.tab, self.NSTATE + ".startsWith('Not saved, or')")
        self.js("window.fetch = window.__f0; true")
        self.leave_note("Wording 10")
        self.until(self.tab, self.NSTATE + " === 'Saved'")
        self.assertEqual(self.stored(), "Wording 10")

    def test_many_long_wordings_without_an_answer_still_fit_in_one_request(self):
        self.open_board(ready="!!" + NOTE)
        self.js("(() => { const f = window.fetch; window.__down = true; window.fetch = (u, o) => window.__down && String(u).endsWith('/note') ? Promise.reject(new TypeError('Failed to fetch')) : f(u, o); return true; })()")
        for i in range(20):
            self.write(NOTE, "\u6c49" * 19000 + str(i))
            self.js(NOTE + "._save().then(() => { window.__tried = %d }); true" % i)
            self.until(self.tab, "window.__tried === %d" % i)
        self.js("window.__down = false; true")
        self.write(NOTE, "short words")
        self.js(NOTE + ".blur(); true")
        self.until(self.tab, self.NSTATE + " === 'Saved'")
        self.assertEqual(self.stored(), "short words")

    def test_it_is_tried_again_also_with_the_cursor_in_the_box_and_after_streaming_mode(self):
        self.open_board(ready="!!" + NOTE)
        self.again_after(700)
        with self.busy_board():
            self.write(NOTE, "Ring Sam")
            self.js("%s.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', ctrlKey: true, bubbles: true })); true" % NOTE)
            self.until(self.tab, self.NSTATE + ".startsWith('Not saved, or')")
        self.until(self.tab, self.NSTATE + " === 'Saved'")
        self.assertEqual([self.stored(), self.js("document.activeElement === " + NOTE)], ["Ring Sam", True])
        with self.busy_board():
            self.leave_note("Ring Ann")
            self.until(self.tab, self.NSTATE + ".startsWith('Not saved, or')")
            self.to_task("t/two", "Second task")
            self.js("window.confirm = () => true; document.getElementById('stream-toggle').click(); true")
            self.until(self.tab, "document.documentElement.hasAttribute('data-stream') && !!" + NOTE)
        time.sleep(2)
        self.assertEqual(self.stored(), "Ring Sam")
        self.js("document.getElementById('stream-toggle').click(); true")
        helpers.eventually(lambda: self.stored() == "Ring Ann")

    def test_words_like_a_password_do_not_make_it_forget_what_was_sent_before(self):
        for air in ("", "?stream=1"):
            with self.subTest(air=air):
                self.store.set_note("t/mail", "", actor="founder")
                self.note_answers_lost(1, query=air)
                self.again_after(600000)
                self.leave_note("Ring Sam")
                self.until(self.tab, self.NSTATE + ".startsWith('Not saved, or')")
                self.write(NOTE, "use " + "sk_" + "live_" + "4eC39HqLyjWDarjtT1zdp7dc4eC39Hq")
                self.assertNotIn("4eC39", self.js(self.IN_TAB))
                with self.busy_board():
                    self.reload_page()
                    self.until(self.tab, NOTE + ".value === 'Ring Sam' || " + self.NSTATE + " === 'Saved'")
                    self.until(self.tab, "!%s.disabled" % NOTE)
                    self.leave_note("Ring Ann")
                self.leave_note("Ring Ann")
                self.until(self.tab, self.NSTATE + " === 'Saved'")
                self.assertEqual(self.stored(), "Ring Ann")

    AIR = {"query": "?stream=1", "hold": False}

    def air_there_and_back(self):
        ids = [self.store.get(k)["id"] for k in ("t/two", "t/mail")]
        for i in ids:
            self.js("location.hash = '#view=todo&task=%s'; true" % i)
            self.until(self.tab, "(document.querySelector('.card') || {dataset: {}}).dataset.id === '%s' && !!%s" % (i, NOTE))

    def test_on_air_emptying_the_box_takes_a_note_back_whose_answer_was_lost(self):
        for was in ("", "Old words"):
            for away in (False, True):
                with self.subTest(was=was, away=away):
                    self.store.set_note("t/mail", was, actor="founder")
                    self.note_answers_lost(1, **self.AIR)
                    self.again_after(600000)
                    self.leave_note("Only on Monday")
                    self.until(self.tab, self.NSTATE + ".startsWith('Not saved, or')")
                    helpers.eventually(lambda: "Only on Monday" in self.stored())
                    if away:
                        self.js("window.__f0 = window.fetch; window.fetch = (u, o) => String(u).endsWith('/note') ? Promise.reject(new TypeError('Failed to fetch')) : window.__f0(u, o); true")
                        self.air_there_and_back()
                        self.assertEqual(self.js(NOTE + ".value"), "Only on Monday")
                        self.js("window.fetch = window.__f0; true")
                    self.leave_note("")
                    helpers.eventually(lambda: self.stored() == was)
                    self.until(self.tab, self.NSTATE + " === 'Saved'")
                    self.assertIsNone(self.js(self.IN_TAB))

    def test_on_air_words_whose_answer_was_lost_go_also_when_something_stands_below_them(self):
        for then, want in (("", "Old words\nLater"), ("Ring Ann", "Old words\nRing Ann\nLater")):
            with self.subTest(then=then):
                self.store.set_note("t/mail", "Old words", actor="founder")
                self.note_answers_lost(1, **self.AIR)
                self.again_after(600000)
                self.leave_note("Ring Sam")
                self.until(self.tab, self.NSTATE + ".startsWith('Not saved, or')")
                helpers.eventually(lambda: "Ring Sam" in self.stored())
                self.store.set_note("t/mail", "Later", actor="founder", append=True)      # on their phone
                self.leave_note(then)
                self.until(self.tab, self.NSTATE + " === 'Saved'")
                self.assertEqual(self.stored(), want)

    def test_on_air_a_note_emptied_while_it_is_being_saved_is_taken_back(self):
        for leave_first in (True, False):
            with self.subTest(leave_first=leave_first):
                self.store.set_note("t/mail", "Old words", actor="founder")
                self.open_board(query="?stream=1", ready="!!" + NOTE)
                self.js("""(() => { const f = window.fetch; let n = 0; window.fetch = async (u, o) => {
                    if (String(u).endsWith('/note') && ++n === 1) await new Promise(r => { window.__go = r; });
                    return f(u, o); }; return true; })()""")
                self.leave_note("Ring Sam")
                self.air_there_and_back()
                self.assertEqual(self.js(NOTE + ".value"), "Ring Sam")
                self.write(NOTE, "")
                if leave_first:
                    self.js("document.activeElement.blur(); true")
                self.js("window.__go(); true")
                if not leave_first:
                    helpers.eventually(lambda: "Ring Sam" in self.stored())
                    self.js("document.activeElement.blur(); true")
                self.until(self.tab, self.NSTATE + " === 'Saved' && " + self.IN_TAB + " === null")
                helpers.eventually(lambda: self.stored() == "Old words")

    def test_on_air_the_line_turns_to_saved_by_itself_and_the_note_is_there_once(self):
        self.note_answers_lost(1, **self.AIR)
        self.again_after(1500)
        self.leave_note("Only on Monday")
        self.until(self.tab, self.NSTATE + ".startsWith('Not saved, or')")
        self.until(self.tab, self.NSTATE + " === 'Saved'")
        self.assertEqual([self.stored(), self.js(NOTE + ".value"), self.js(self.IN_TAB)], ["Only on Monday", "", None])

    def test_on_air_a_kept_note_is_added_once_after_another_task_and_a_reload(self):
        for way in (self.air_there_and_back, self.reload_page):
            for then in ("Only on Monday", "Only on Friday"):
                with self.subTest(way=way.__name__, then=then):
                    self.store.set_note("t/mail", "Old words", actor="founder")
                    self.note_answers_lost(1, **self.AIR)
                    self.again_after(600000)
                    self.leave_note("Only on Monday")
                    self.until(self.tab, self.NSTATE + ".startsWith('Not saved, or')")
                    with self.busy_board():
                        way()
                        self.until(self.tab, self.NSTATE + ".startsWith('Not saved, or')")
                        self.assertEqual(self.js(NOTE + ".value"), "Only on Monday")
                    self.leave_note(then)
                    helpers.eventually(lambda: self.stored() == "Old words\n" + then)
                    self.until(self.tab, self.IN_TAB + " === null")
                    time.sleep(1)
                    self.assertEqual(self.stored(), "Old words\n" + then)

    def test_a_save_that_waits_its_turn_never_goes_out_in_the_other_mode(self):
        self.open_board(ready="!!" + NOTE)
        self.js("""(() => { const f = window.fetch; window.__modes = []; window.fetch = async (u, o) => {
            if (String(u).endsWith('/note')) { window.__modes.push([o.headers['X-Ftask-Stream'], JSON.parse(o.body).note]); if (window.__modes.length === 1) await new Promise(r => { window.__go = r; }); }
            return f(u, o); }; return true; })()""")
        self.leave_note("Ring Sam")
        self.write(NOTE, "Ring Sam and Ann")
        self.js("document.getElementById('stream-toggle').click(); true")
        self.until(self.tab, "document.documentElement.hasAttribute('data-stream')")
        self.js("window.__go(); true")
        helpers.eventually(lambda: self.stored() == "Ring Sam")
        time.sleep(1)
        self.assertEqual(self.js("window.__modes"), [["0", "Ring Sam"]])
        self.js("window.confirm = () => true; document.getElementById('stream-toggle').click(); true")
        helpers.eventually(lambda: self.stored() == "Ring Sam and Ann")

    def test_a_note_refused_while_signed_out_goes_after_they_sign_in_and_asks_nothing_meanwhile(self):
        self.open_board(ready="!!" + NOTE)
        self.again_after(500)
        self.js("""(() => { const f = window.fetch; window.__out = true; window.fetch = (u, o) => window.__out && String(u) !== '/api/login' ? Promise.resolve(new Response('{}', { status: 401 })) : f(u, o); return true; })()""")
        self.leave_note("Ring Sam")
        self.until(self.tab, "document.getElementById('signin').open")
        self.js("document.getElementById('signin-cancel').click(); true")
        self.until(self.tab, self.NSTATE + ".startsWith('Not saved')")
        time.sleep(2)
        self.assertFalse(self.js("document.getElementById('signin').open"), "it asks to sign in by itself")
        self.js("window.__out = false; window.dispatchEvent(new StorageEvent('storage', { key: 'ftask_session', newValue: 'x' })); true")      # they signed in, in another tab
        helpers.eventually(lambda: self.stored() == "Ring Sam")

    def test_words_go_with_a_moved_post_also_when_another_edited_one_changed_or_went(self):
        for name, after, boxes in (("changed", lambda a, b: [{**a, "value": "New"}, a, {**b, "value": "Post B2"}], ["New", "W1", "Post B2"]),
                                   ("went", lambda a, b: [{**a, "value": "New"}, a], ["New", "W1"])):
            with self.subTest(name):
                a, b = self.two_posts("W1", "W2")
                self.steps_are(*after(a, b))
                self.js("window.__save(); true")
                self.until(self.tab, self.BOX % 1 + " && " + self.BOX % 0 + ".value === 'New'")
                self.until(self.tab, self.GONE + ".length === 1")
                for again in (False, True):
                    if again:
                        self.reload_page()
                        time.sleep(1.5)
                    self.assertEqual([self.boxes(), self.js(self.GONE), self.js(self.BESIDE)], [boxes, ["W2"], []])

    def test_the_focus_never_goes_from_one_notice_to_the_dismiss_of_another(self):
        a, b = self.two_posts("W1")
        self.js("window.__save(); true")                      # not this one: two notices first
        self.until(self.tab, "!!document.querySelector('.ap-state button')")
        self.store.set_approval("t/mail", 0, "clear", actor="founder")
        c, d = [{**a, "value": v} for v in ("Post C", "Post D")]
        self.steps_are(c, d, a, b)
        self.reload_page()
        self.js("sessionStorage.clear(); true")
        self.reload_page()
        for i, w in enumerate(("One", "Two", "W1")):
            self.write(self.BOX % i, w, focus=False)
        self.steps_become(a, b)
        self.until(self.tab, self.GONE + ".length === 2")
        self.js("window.__save = null; true")
        self.js(self.HOLD % "approve")
        self.until(self.tab, "[...document.querySelectorAll('.approve-step')[0].querySelectorAll('button')].some(x => !x.disabled && /my changes/.test(x.textContent))")
        self.js(self.CHANGES % (0, "my changes"))
        self.until(self.tab, "!!window.__save")
        self.js("document.querySelectorAll('.card .step-gone button')[1].focus(); true")
        self.steps_are({**a, "value": "New"}, a, b)
        self.js("window.__save(); true")
        self.until(self.tab, "document.querySelectorAll('.approve-step').length === 3")
        time.sleep(1)
        self.assertEqual([self.boxes()[:2], sorted(self.js(self.GONE)), self.js("document.activeElement.tagName")], [["New", "W1"], ["One", "Two"], "H3"])

    def test_undo_while_they_go_away_and_come_back(self):
        self.third()
        self.decided_with_an_edit()
        real = self.store.set_approval
        def slow(*a, **kw):
            time.sleep(2.5)
            return real(*a, **kw)
        with mock.patch.object(self.store, "set_approval", side_effect=slow):
            self.undo()
            self.away_and_back()
            self.js("history.back(); true")
            self.until(self.tab, TITLE + " === 'Approve the reply' && %s.value === 'Mine.'" % EDIT)

    def test_undo_after_a_reload(self):
        self.decided_with_an_edit()
        self.js("window.__old = true; location.reload(); true")
        self.until(self.tab, "!window.__old && document.readyState === 'complete' && !!document.querySelector('.ap-state button')")
        self.undo()
        self.until(self.tab, EDIT + ".value === 'Mine.'")

    def test_the_undo_button_keeps_the_focus(self):
        self.decided_with_an_edit()
        self.js("document.querySelector('.ap-state button').focus(); true")
        self.put("Newest", "t/poke")
        time.sleep(2.5)
        self.assertEqual(self.js("document.activeElement.textContent"), "Undo")



@unittest.skipUnless(CHROME, "Chrome is not installed")
class DonePageTests(ApproveUiCase):
    def job(self, key, **kw):
        self.store.upsert({"project": "Studio", "title": "Job " + key, "key": key, **kw}, actor="agent")
        self.store.set_status(key, "done", actor="agent")

    def done(self):
        return self.js("document.getElementById('cnt-done').textContent")

    def test_the_agents_old_jobs_are_not_counted_as_theirs(self):
        self.job("t/agents/0")
        self.job("ask/0")
        self.store.set_status("t/mail", "done", actor="agent")
        for i in range(1, 303):
            self.job("t/agents/%d" % i)
        self.open_board("#view=done", ready="!!document.getElementById('list-sum') && !document.getElementById('claude-hidden').hidden", task=None)
        self.assertEqual(self.done(), "1")                  # the one of theirs, though it is too old for the list too
        self.js("location.hash = '#task=t/agents/0'; true")  # an old one opened by a link is taken off once, not twice
        self.until(self.tab, TITLE + " === 'Job t/agents/0'")
        self.js("document.getElementById('claude-hidden-btn').click(); true")
        self.until(self.tab, "document.getElementById('cnt-done').textContent === '1'")
        self.js("document.getElementById('claude-hidden-btn').click(); true")
        self.until(self.tab, "document.getElementById('cnt-done').textContent === '304'")      # shown: the asks alone are left out


class OlderCountTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.s = st.Store(pathlib.Path(d.name) / "t.db")

    def test_what_is_too_old_for_the_list_is_counted_apart(self):
        for i in range(6):
            for project, key in (("Agents", "t/%d" % i), ("Studio", "s/%d" % i), ("Ask", "ask/%d" % i)):
                self.s.upsert({"project": project, "title": "Job", "key": key}, actor="agent")
                self.s.set_status(key, "done", actor="agent")
        for limit in (1, 4, 300):
            snap = self.s.snapshot(closed_limit=limit)
            theirs = sum(n for by in snap["counts"].values() for n in by.values()) \
                - sum(n for side in snap["older"].values() for by in side.values() for n in by.values()) \
                - sum(t["agents_own"] or t["is_ask"] for t in snap["tasks"])
            self.assertEqual(theirs, 6, limit)
        self.assertEqual(snap["older"], {"asks": {}, "agents": {}})
        v = self.s.snapshot()["version"]
        self.assertEqual(self.s.snapshot(closed_limit=4, since=v - 1)["older"], self.s.snapshot(closed_limit=4)["older"])

    def test_on_air_the_older_counts_name_no_project(self):
        self.s.upsert({"project": "sam@example.com", "title": "Job", "key": "t/agents/1"}, actor="agent")
        self.s.set_status("t/agents/1", "done", actor="agent")
        shown = redact.mask_payload(self.s.snapshot(closed_limit=0))
        self.assertNotIn("sam@example.com", json.dumps(shown))
        self.assertEqual([sum(c.values()) for c in shown["older"]["agents"].values()], [1])
