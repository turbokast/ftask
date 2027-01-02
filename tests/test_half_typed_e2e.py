"""Words they typed on a card and have not sent yet, in a real headless Chrome: an edited email and a message to the agent survive
going back to the list and a reload, never land in another text or on air, and an edit is never thrown away by the main button.
Also the small faults found by using the board on a phone ."""
import json
import time
import unittest

import helpers  # noqa: F401
from test_approve_e2e import TEXT, ApproveUiCase
from chromecase import CHROME

BOX = "document.querySelector('li.approve-step textarea')"
CHAT = "document.querySelector('.chat textarea')"
KEPT = "sessionStorage.getItem('ftask_drafts')"


@unittest.skipUnless(CHROME, "Chrome is not installed")
class HalfTypedTests(ApproveUiCase):
    def say(self, text):
        self.js("(() => { const t = %s; t.value = %s; t.dispatchEvent(new Event('input')); return true; })()" % (CHAT, json.dumps(text)))

    def leave_and_return(self):
        self.js("location.hash = '#view=todo'; true")
        self.until(self.tab, "!document.querySelector('.card') && !!document.querySelector('.row')")
        self.js("location.hash = '#task=t/mail'; true")
        self.until(self.tab, "!!" + BOX)

    def reload(self):
        self.js("window.__old = true; location.reload(); true")
        self.until(self.tab, "!window.__old && document.readyState === 'complete' && !!document.querySelector('.card')")

    def test_an_edit_and_a_message_are_there_after_the_list_and_after_a_reload(self):
        self.open_board()
        self.type_text("Hello Sam, Tuesday instead.")
        self.say("wait for my call")
        for back in (self.leave_and_return, self.reload):
            back()
            self.assertEqual(self.js(BOX + ".value"), "Hello Sam, Tuesday instead.")
            self.assertEqual(self.js(CHAT + ".value"), "wait for my call")
            self.assertIn("not approved yet", self.js("document.querySelector('.ap-hint').textContent"))
            self.assertIn("not sent", self.js("document.querySelector('.chat .save-state').textContent"))
        self.assertIsNone(self.decision())
        self.until(self.tab, "![...document.querySelectorAll('.ap-actions button')][1].disabled")
        self.click("Approve my changes")
        helpers.eventually(self.decision)
        self.assertEqual(self.decision()["text"], "Hello Sam, Tuesday instead.")
        self.js("[...document.querySelectorAll('.chat button')].find(b => b.textContent === 'Send').click(); true")
        helpers.eventually(lambda: [e for e in self.store.task_events("t/mail") if e["kind"] == "message"])
        self.until(self.tab, KEPT + " === null")            # approved and sent: nothing is kept

    def test_an_edit_for_a_text_that_changed_meanwhile_is_shown_beside_it(self):
        self.open_board()
        self.type_text("My own words.")
        self.js("location.hash = '#view=todo'; true")
        self.until(self.tab, "!document.querySelector('.card')")
        self.make(steps=["Read the brief", self.step(value="A new text.", to="other@example.com")])
        self.js("location.hash = '#task=t/mail'; true")
        self.reload()
        self.assertEqual(self.js(BOX + ".value"), "A new text.")
        self.assertIn("My own words.", self.js("document.querySelector('.step-gone').textContent"))
        for back in (self.leave_and_return, self.reload, self.reload):       # the notice stays, once, until they dismiss it
            back()
            self.assertEqual(self.js("[...document.querySelectorAll('.step-gone pre')].map(p => p.textContent)"), ["My own words."])
        self.js("document.querySelector('.step-gone button').click(); true")
        self.reload()
        self.assertEqual(self.js("[document.querySelectorAll('.step-gone').length, %s]" % KEPT), [0, None])

    def test_the_agents_new_text_stays_in_sight_beside_a_kept_edit(self):
        self.open_board()
        self.type_text("My own words.")
        self.make(steps=["Read the brief", self.step(value="Price 500.")])
        self.click("Approve my changes")
        shown = "(document.querySelector('.ap-moved:not([hidden]) pre') || {}).textContent"
        self.until(self.tab, shown + " === 'Price 500.'")
        for back in (self.leave_and_return, self.reload):
            back()
            self.assertEqual(self.js(BOX + ".value"), "My own words.")
            self.assertEqual(self.js(shown), "Price 500.")
            self.assertIn("Approve the agent\u2019s text", self.js("document.querySelector('.ap-actions').textContent"))

    def slow(self, name, fail=None):
        """The server's `name` waits for the returned event."""
        import threading
        from unittest import mock
        go, real = threading.Event(), getattr(self.store, name)

        def late(*a, **kw):
            go.wait(20)
            return real(*a, **kw)
        p = mock.patch.object(self.store, name, late)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(go.set)
        return go

    def test_a_message_that_was_sending_when_he_left_is_not_offered_again(self):
        self.open_board()
        self.say("Ring her first")
        go = self.slow("add_message")
        self.js("[...document.querySelectorAll('.chat button')].find(b => b.textContent === 'Send').click(); true")
        self.leave_and_return()
        self.assertIn("Sending", self.js("document.querySelector('.chat .save-state').textContent"))
        go.set()
        self.until(self.tab, CHAT + ".value === ''")
        self.assertRegex(self.js("document.querySelector('.chat .save-state').textContent"), "^(Sent|Saved)")
        self.assertIsNone(self.js(KEPT))
        self.reload()
        self.assertEqual(self.js(CHAT + ".value"), "")
        self.assertEqual(len([e for e in self.store.task_events("t/mail") if e["kind"] == "message"]), 1)

    def test_a_second_yes_that_failed_is_not_taken_for_the_first(self):
        from unittest import mock
        from ftask import store as st
        self.store.add_message("t/mail", "Yes", actor="founder")
        self.open_board()
        self.say("Yes")
        with mock.patch.object(self.store, "add_message", side_effect=st.DatabaseBusy("database is busy")):
            self.js("[...document.querySelectorAll('.chat button')].find(b => b.textContent === 'Send').click(); true")
            self.leave_and_return()
            self.until(self.tab, "!/sending/.test(%s)" % KEPT)
        self.reload()
        self.assertEqual(self.js(CHAT + ".value"), "Yes")

    def test_words_beside_a_changed_step_outlive_a_new_edit_and_the_hint_is_true(self):
        self.open_board()
        self.type_text("My own words.")
        self.make(steps=["Read the brief", self.step(value="Price 500.", subject="Another matter")])
        self.click("Approve my changes")
        self.until(self.tab, BOX + ".value === 'Price 500.'")
        self.assertNotIn("Your earlier edit", self.js("document.querySelector('.ap-hint').textContent"))
        self.leave_and_return()
        self.assertEqual(self.js("document.querySelector('.card').textContent.split('My own words.').length"), 2)       # once
        self.type_text("Price 400.")
        self.reload()
        self.assertEqual(self.js(BOX + ".value"), "Price 400.")
        self.assertEqual(self.js("[...document.querySelectorAll('.step-gone pre')].map(p => p.textContent)"), ["My own words."])

    def test_words_refused_after_he_left_and_came_back_show_once(self):
        self.open_board()
        self.type_text("My own words.")
        go = self.slow("set_approval")
        self.click("Approve my changes")
        self.leave_and_return()
        self.make(steps=["Read the brief", self.step(value="Price 500.")])
        go.set()
        self.until(self.tab, "!!document.querySelector('.step-gone')")
        self.until(self.tab, BOX + ".value === 'Price 500.'")
        self.assertEqual(self.js("[...document.querySelectorAll('.step-gone pre')].map(p => p.textContent)"), ["My own words."])
        self.reload()
        self.assertEqual(self.js("[...document.querySelectorAll('.step-gone pre')].map(p => p.textContent)"), ["My own words."])
        self.assertIsNone(self.decision())

    def test_an_edit_he_did_not_use_comes_back_with_undo(self):
        self.open_board()
        self.type_text("My own words.")
        self.assertIn(TEXT[:6], self.js("document.querySelector('.ap-orig:not([hidden]) pre').textContent"))
        self.click("Approve the original")
        helpers.eventually(self.decision)
        self.until(self.tab, "/Undo/.test(document.querySelector('.ap-state').textContent)")
        self.click("Undo")
        self.until(self.tab, BOX + ".value === 'My own words.'")

    OWN = "document.querySelector('.q-own input')"

    def ask(self, text="Which day?", value="100"):
        self.store.upsert({"project": "Studio", "title": "Q", "key": "t/q", "steps": ["Read it", {"text": text, "value": value, "choices": ["Mon", "Tue"]}]}, actor="agent")

    def open_question(self):
        self.ask()
        self.open_board(task="t/q", ready="document.querySelectorAll('.choice').length === 2")

    def own(self, text, enter=True):
        self.js("(() => { const o = %s; o.focus(); o.value = %s; o.dispatchEvent(new Event('input')); if (%s) o.dispatchEvent(new KeyboardEvent('keydown', "
                "{ key: 'Enter', bubbles: true })); return true; })()" % (self.OWN, json.dumps(text), json.dumps(enter)))

    def test_an_answer_put_back_after_a_change_outlives_leaving_a_reload_and_the_mode(self):
        self.open_question()
        self.ask(value="900")
        self.own("only half")
        self.until(self.tab, "!!document.querySelector('.ap-moved')")
        self.assertTrue(self.js("document.activeElement.matches('.ap-moved')"))     # not the top of the page
        self.js("location.hash = '#view=todo'; true")
        self.until(self.tab, "!document.querySelector('.card')")
        self.js("location.hash = '#task=t/q'; true")
        self.until(self.tab, "!!%s && %s.value === 'only half'" % (self.OWN, self.OWN))
        self.reload()
        self.assertEqual(self.js(self.OWN + ".value"), "only half")
        self.js("window.confirm = () => true; document.getElementById('stream-toggle').click(); true")
        self.until(self.tab, "!!document.querySelector('.card[data-stream=\"1\"]')")
        self.assertNotIn("only half", self.js("document.body.innerHTML"))
        self.js("document.getElementById('stream-toggle').click(); true")
        self.until(self.tab, "!!%s && %s.value === 'only half'" % (self.OWN, self.OWN))
        self.assertEqual(self.store.get("t/q")["answers"], {})
        self.own("only half")                                # Enter sends it, and nothing is kept
        helpers.eventually(lambda: self.store.get("t/q")["answers"].get(1) == ["only half"])
        self.until(self.tab, KEPT + " === null")

    def test_a_kept_answer_whose_question_changed_again_goes_in_a_notice(self):
        self.open_question()
        self.ask(value="900")
        self.own("only half")
        self.until(self.tab, "!!document.querySelector('.ap-moved')")
        self.js("location.hash = '#view=todo'; true")
        self.until(self.tab, "!document.querySelector('.card')")
        self.ask(text="Which month?")
        self.js("location.hash = '#task=t/q'; true")
        self.reload()
        self.assertEqual(self.js("[...document.querySelectorAll('.step-gone pre')].map(p => p.textContent)"), ["only half"])
        self.assertEqual(self.js(self.OWN + ".value"), "")

    SLOW = "(() => { const f = window.fetch; window.fetch = async (u, o) => { const r = await f(u, o); if (String(u).endsWith('/%s')) await new Promise(k => setTimeout(k, 700)); return r; }; return true; })()"

    def test_words_typed_while_an_answer_is_saving_stay(self):
        self.open_question()
        self.js(self.SLOW % "answer")
        self.own("only half")
        self.own("only half, after Friday", enter=False)
        helpers.eventually(lambda: self.store.get("t/q")["answers"].get(1) == ["only half"])
        self.until(self.tab, "document.querySelector('.q-own .save-state').textContent === 'Unsaved'")
        self.assertEqual(self.js(self.OWN + ".value"), "only half, after Friday")
        self.js(self.OWN + ".dispatchEvent(new Event('blur')); true")
        helpers.eventually(lambda: self.store.get("t/q")["answers"].get(1) == ["only half, after Friday"])

    def test_a_tick_on_a_step_the_agent_replaced_is_not_stored(self):
        self.open_question()
        self.store.upsert({"key": "t/q", "project": "Studio", "title": "Q", "steps": ["Pay it", {"text": "Which day?", "value": "100", "choices": ["Mon", "Tue"]}]}, actor="agent")
        self.js("(() => { const c = document.querySelector('input[data-index=\"0\"]'); c.focus(); c.click(); return true; })()")
        self.until(self.tab, "document.querySelector('.card').textContent.includes('Pay it')")
        self.until(self.tab, "document.getElementById('toast').textContent.includes('changed step 1')")
        self.assertEqual(self.store.get("t/q")["steps_done"], [])

    def tick(self):
        self.js("document.querySelector('input[data-index]').click(); true")

    def test_on_air_a_plain_step_can_be_ticked_and_a_replaced_one_not(self):
        self.ask()
        self.open_board(query="?stream=1", task=self.store.get("t/q")["id"], ready="document.querySelectorAll('.choice').length === 2")
        self.tick()
        helpers.eventually(lambda: self.store.get("t/q")["steps_done"] == [0])
        self.tick()
        helpers.eventually(lambda: self.store.get("t/q")["steps_done"] == [])
        # the page reads the change only after the tick, also on a slow computer
        self.js("(() => { const f = window.fetch, held = new Promise(ok => { window.__read = ok; }); window.fetch = (u, o) => /api\\/tasks(\\?|$)/.test(String(u)) ? held.then(() => f(u, o)) : f(u, o); return true; })()")
        self.store.upsert({"key": "t/q", "project": "Studio", "title": "Q", "steps": ["Pay it", {"text": "Which day?", "value": "100", "choices": ["Mon", "Tue"]}]}, actor="agent")
        self.tick()
        self.js("setTimeout(window.__read, 300); true")
        self.until(self.tab, "document.getElementById('toast').textContent.includes('changed step 1')")
        self.assertEqual(self.store.get("t/q")["steps_done"], [])

    def test_a_replaced_step_is_drawn_again_while_a_message_is_half_typed(self):
        self.open_question()
        self.say("wait for my")
        self.store.upsert({"key": "t/q", "project": "Studio", "title": "Q", "steps": ["Pay it", {"text": "Which day?", "value": "100", "choices": ["Mon", "Tue"]}]}, actor="agent")
        self.tick()
        self.until(self.tab, "document.querySelector('ol.steps').textContent.includes('Pay it')")
        self.assertEqual(self.js(CHAT + ".value"), "wait for my")
        self.tick()
        helpers.eventually(lambda: self.store.get("t/q")["steps_done"] == [0])

    def test_two_quick_saves_of_a_note_leave_only_the_last(self):
        self.open_question()
        self.js(self.SLOW % "note")
        for text in ("call Bob", "call Bob on Friday"):
            self.js("(() => { const n = document.querySelector('.note textarea'); n.value = %s; n.dispatchEvent(new Event('input')); n.dispatchEvent(new Event('blur')); return true; })()" % json.dumps(text))
        self.until(self.tab, "document.querySelector('.note .save-state').textContent === 'Saved'")
        self.assertEqual(self.store.get("t/q")["note"], "call Bob on Friday")

    def test_a_note_saved_over_an_agents_newer_one_keeps_both(self):
        self.open_question()
        self.js("(() => { const n = document.querySelector('.note textarea'); n.focus(); n.value = 'call me first'; n.dispatchEvent(new Event('input')); return true; })()")
        self.store.set_note("t/q", "The invoice came.", actor="agent")
        self.js("(() => { const n = document.querySelector('.note textarea'); n.blur(); n.dispatchEvent(new Event('blur')); return true; })()")
        helpers.eventually(lambda: self.store.get("t/q")["note"] == "call me first\n\nThe invoice came.")
        self.until(self.tab, "document.querySelector('.note textarea').value.includes('The invoice came.')")

    def test_a_link_to_a_task_added_since_the_list_was_read_opens_it(self):
        self.open_question()
        self.js("(() => { const f = window.fetch; window.fetch = (u, o) => window.__hold && String(u).includes('/api/version') ? new Promise(() => {}) : f(u, o); window.__hold = true; return true; })()")
        self.store.upsert({"project": "Studio", "title": "Brand new", "key": "t/new"}, actor="agent")
        self.js("location.hash = '#task=t/new'; true")
        self.until(self.tab, "(document.querySelector('.card h3') || {}).textContent === 'Brand new'")
        self.js("location.hash = '#task=t/nothing'; true")     # one that does not exist: the list, not a dead page
        self.until(self.tab, "!location.hash.includes('nothing')")

    HOLD = ("(() => { const f = window.fetch; window.fetch = async (u, o) => { if (String(u).includes('/api/version')) return new Promise(() => {}); "
            "if (%s) await new Promise(k => { window.__go = k; }); return f(u, o); }; return true; })()")
    NEW = "(document.querySelector('.card h3') || {}).textContent === 'Brand new'"

    def follow_new(self):
        self.store.upsert({"project": "Studio", "title": "Brand new", "key": "t/new"}, actor="agent")
        self.js("location.hash = '#task=t/new'; true")

    def test_a_link_to_a_new_task_opens_it_while_a_save_is_running(self):
        self.open_question()
        self.js(self.HOLD % "String(u).endsWith('/note')")
        self.js("(() => { const n = document.querySelector('.note textarea'); n.value = 'call Bob'; n.dispatchEvent(new Event('input')); n.dispatchEvent(new Event('blur')); return true; })()")
        self.until(self.tab, "!!window.__go")
        self.follow_new()
        time.sleep(1)                                        # the list was read, and dropped because of the save
        self.assertIn("t/new", self.js("location.hash"))
        self.js("window.__go(); true")
        self.until(self.tab, self.NEW)
        self.assertEqual(self.store.get("t/q")["note"], "call Bob")

    def test_a_link_to_a_new_task_opens_it_when_the_page_is_drawn_again_meanwhile(self):
        self.open_question()
        self.js(self.HOLD % "!window.__go && String(u).includes('/api/tasks?')")
        self.follow_new()
        self.until(self.tab, "!!window.__go")
        self.js("window.dispatchEvent(new Event('hashchange')); true")
        self.assertIn("t/new", self.js("location.hash"))
        self.js("window.__go(); true")
        self.until(self.tab, self.NEW)

    def test_a_link_to_a_new_task_opens_it_after_a_read_that_failed(self):
        self.open_question()
        self.js("(() => { const f = window.fetch; window.fetch = (u, o) => String(u).includes('/api/tasks?') && !window.__failed ? (window.__failed = true, Promise.reject(new TypeError('offline'))) : f(u, o); return true; })()")
        self.follow_new()
        self.until(self.tab, "!!window.__failed")
        self.until(self.tab, self.NEW)                       # the next poll reads it again

    def test_a_link_followed_too_early_opens_the_task_once_it_is_there(self):
        self.open_question()
        self.js(self.HOLD % "false")
        self.js("location.hash = '#task=t/new'; true")
        self.until(self.tab, "!location.hash.includes('t/new')")
        self.follow_new()
        self.until(self.tab, self.NEW)

    def test_a_link_to_the_open_task_keeps_it_open_in_any_view(self):
        t = self.store.upsert({"project": "Studio", "title": "Brand new", "key": "t/new", "waiting_on": "Sam"}, actor="agent")["task"]
        self.open_board("#task=t/new", ready=self.NEW)
        for ref in ("t/new", t["id"]):
            self.js("location.hash = '#task=%s'; true" % ref)
            self.until(self.tab, "location.hash.includes('view=')")
            self.assertTrue(self.js(self.NEW))
            self.assertIn("view=waiting", self.js("location.hash"))

    def test_a_link_looked_up_signed_out_asks_for_the_sign_in_once(self):
        self.open_question()
        self.js("(() => { const f = window.fetch; window.__asked = 0; window.fetch = async (u, o) => /^.api.tasks([?]|$)/.test(String(u)) ? new Response('{}', { status: 401 })"
                " : String(u) === '/api/session' ? new Response('{\"signed_in\": false, \"passphrase_set\": true}') : f(u, o); "
                "const d = document.getElementById('signin'), show = d.showModal.bind(d); d.showModal = () => { window.__asked++; show(); setTimeout(() => document.getElementById('signin-cancel').click(), 50); }; "
                "location.hash = '#task=t/nothing'; return true; })()")
        self.until(self.tab, "window.__asked === 1")
        time.sleep(7)                                        # a poll later
        self.assertEqual(self.js("window.__asked"), 1)
        self.assertNotIn("nothing", self.js("location.hash"))

    TITLE = "(document.querySelector('.card h3') || {}).textContent"
    CUT = ("(() => { const f = window.fetch; window.__f = f; window.fetch = (u, o) => o && o.method === 'POST' ? Promise.reject(new TypeError('offline')) : f(u, o); return true; })()")

    def test_a_link_to_a_task_that_does_not_exist_opens_no_other_one(self):
        self.open_question()
        self.js("location.hash = '#task=zzzzzz'; true")
        self.until(self.tab, "!location.hash.includes('zzzzzz') && !document.querySelector('.card')")
        self.until(self.tab, "document.getElementById('toast').textContent.includes('not on this board')")

    def test_a_link_to_a_finished_task_the_list_no_longer_holds_opens_it(self):
        old = self.store.upsert({"project": "Studio", "title": "The old one", "key": "t/old"}, actor="agent")["task"]
        self.store.set_status(old["id"], "done", actor="founder")
        for i in range(301):
            self.store.set_status(self.store.upsert({"project": "Studio", "title": "n%d" % i, "key": "n/%d" % i}, actor="agent")["task"]["id"], "done", actor="founder")
        self.open_question()
        for ref in ("t/old", old["id"]):
            self.js("location.hash = '#task=%s'; true" % ref)
            self.until(self.tab, self.TITLE + " === 'The old one'")
        self.store.add_reply(old["id"], "One more thing", actor="agent")                # a change is read, and the task stays open
        self.until(self.tab, "/One more thing/.test(document.querySelector('.card').textContent)")
        self.assertEqual(self.js(self.TITLE), "The old one")
        self.js("location.hash = '#view=todo'; true")
        self.until(self.tab, "!document.querySelector('.card') && !!document.querySelector('.row')")

    def test_a_note_and_an_answer_that_could_not_be_saved_are_there_again(self):
        self.open_question()
        self.js(self.CUT)
        for box, text in ((".note textarea", "call Bob first"), (".q-own input", "neither")):
            self.js("(() => { const n = document.querySelector(%s); n.focus(); n.value = %s; n.dispatchEvent(new Event('input', {bubbles: true})); n.dispatchEvent(new Event('blur')); return true; })()" % (json.dumps(box), json.dumps(text)))
        self.until(self.tab, "[...document.querySelectorAll('.card .save-state')].filter(x => x.textContent.startsWith('Not saved')).length === 2")
        self.js("location.hash = '#view=todo'; true")
        self.until(self.tab, "!document.querySelector('.card')")
        self.js("window.fetch = window.__f; location.hash = '#task=t/q'; true")
        self.until(self.tab, "!!document.querySelector('.card .q-own input')")
        self.assertEqual(self.js("document.querySelector('.q-own input').value"), "neither")
        helpers.eventually(lambda: self.store.get("t/q")["note"] == "call Bob first")      # the note is tried again by itself
        self.js("document.querySelector('.q-own input').dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', bubbles: true})); true")
        helpers.eventually(lambda: "neither" in json.dumps(self.store.get("t/q")["answers"]))
        self.until(self.tab, KEPT + " === null")

    SLOW_NOTE = ("(() => { const f = window.fetch; window.__f = f; window.fetch = async (u, o) => { if (String(u).endsWith('/note') && !window.__done) { window.__sent = true; "
                 "await new Promise(k => { window.__go = k; }); window.__done = true; throw new TypeError('offline'); } return f(u, o); }; return true; })()")

    def note(self, text, leave=True):
        self.js("(() => { const n = document.querySelector('.note textarea'); n.value = %s; n.dispatchEvent(new Event('input', {bubbles: true})); if (%s) n.dispatchEvent(new Event('blur')); return true; })()"
                % (json.dumps(text), json.dumps(leave)))

    def back_to_list(self):
        self.js("location.hash = '#view=todo'; true")
        self.until(self.tab, "!document.querySelector('.card')")

    def reopen(self):
        self.js("location.hash = '#task=t/q'; true")
        self.until(self.tab, "!!document.querySelector('.card .note textarea')")

    def test_a_task_opened_again_before_the_save_failed_shows_the_note_and_loses_nothing(self):
        self.open_question()
        self.js(self.SLOW_NOTE)
        self.note("call Bob first")
        self.until(self.tab, "window.__sent === true")
        self.back_to_list()
        self.reopen()
        self.assertEqual(self.js("document.querySelector('.note textarea').value"), "call Bob first")
        self.note("call Bob first and Ann", leave=False)
        self.js("window.__go(); true")
        self.until(self.tab, "window.__done === true")
        self.js("document.querySelector('.note textarea').dispatchEvent(new Event('blur')); true")
        helpers.eventually(lambda: self.store.get("t/q")["note"] == "call Bob first and Ann")
        self.until(self.tab, KEPT + " === null")

    def test_an_emptied_note_and_one_without_a_blur_are_saved_later(self):
        self.ask()
        self.store.set_note("t/q", "old words", actor="founder")
        self.open_board(task="t/q", ready="document.querySelectorAll('.choice').length === 2")
        self.note("", leave=False)                            # a browser that does not say that the box was left
        self.back_to_list()
        self.assertEqual(self.store.get("t/q")["note"], "old words")
        self.reopen()
        helpers.eventually(lambda: self.store.get("t/q")["note"] == "")
        self.until(self.tab, KEPT + " === null")

    HOLD_NOTE = ("(() => { let n = 0; const f = window.fetch; window.__f = f; window.fetch = async (u, o) => { if (String(u).endsWith('/note') && ++n === 1) { %s } return f(u, o); }; return true; })()")
    REPLY_LATE = "const r = await f(u, o); await new Promise(k => { window.__go = k; }); return r;"
    REPLY_LOST = "await f(u, o); throw new TypeError('offline');"

    def stays(self, note):
        helpers.eventually(lambda: self.store.get("t/q")["note"] == note)
        time.sleep(1.5)
        self.assertEqual(self.store.get("t/q")["note"], note)
        self.assertIsNone(self.js(KEPT))

    def test_on_air_a_task_opened_again_while_its_note_is_saving_adds_it_once(self):
        for more, want in (("", "ring the bank"), ("ring the bank now", "ring the bank now")):
            with self.subTest(more):
                self.ask()
                self.store.set_note("t/q", "", actor="founder")
                self.open_board("?stream=1#task=t/q", ready="document.documentElement.hasAttribute('data-stream') && !!document.querySelector('.card .note textarea')")
                at = self.js("location.hash")
                self.js(self.HOLD_NOTE % self.REPLY_LATE)
                self.note("ring the bank")
                self.until(self.tab, "!!window.__go")
                self.back_to_list()
                self.js("location.hash = %s; true" % json.dumps(at))
                self.until(self.tab, "!!document.querySelector('.card .note textarea')")
                if more:
                    self.note(more)
                self.js("window.__go(); true")
                self.stays(want)

    def test_an_older_save_that_arrives_late_does_not_double_the_note(self):
        self.open_question()
        self.js(self.HOLD_NOTE % "await new Promise(k => { window.__go = k; });")
        self.note("call Bob")
        self.until(self.tab, "!!window.__go")
        self.back_to_list()
        self.reopen()
        self.note("call Bob and Ann")
        self.js("window.__go(); true")
        self.stays("call Bob and Ann")

    def test_a_note_on_air_whose_answer_was_lost_is_never_added_twice(self):
        self.ask()
        self.open_board("?stream=1#task=t/q", ready="document.documentElement.hasAttribute('data-stream') && !!document.querySelector('.card .note textarea')")
        self.js(self.HOLD_NOTE % self.REPLY_LOST)
        self.note("ring the bank")
        self.until(self.tab, "/Not saved/.test(document.querySelector('.note .save-state').textContent)")
        self.js("window.confirm = () => true; document.getElementById('stream-toggle').click(); true")
        self.until(self.tab, "!document.documentElement.hasAttribute('data-stream') && !!document.querySelector('.card .banner button')")
        self.js("document.querySelector('.card .banner button').click(); true")
        self.stays("ring the bank")

    def test_a_dismissed_note_from_on_air_is_not_replaced_by_the_next_one(self):
        self.ask()
        self.open_board("?stream=1#task=t/q", ready="document.documentElement.hasAttribute('data-stream') && !!document.querySelector('.card .note textarea')")
        self.js("window.confirm = () => true; true")
        self.js(self.HOLD_NOTE % self.REPLY_LOST)
        self.note("ring the bank")
        self.until(self.tab, "/Not saved/.test(document.querySelector('.note .save-state').textContent)")
        self.js("document.getElementById('stream-toggle').click(); true")
        self.until(self.tab, "!document.documentElement.hasAttribute('data-stream') && !!document.querySelector('.card .banner button')")
        self.js("[...document.querySelectorAll('.card .banner button')].find(b => b.textContent === 'Dismiss').click(); true")
        self.until(self.tab, "!document.querySelector('.card .banner')")
        self.js("document.getElementById('stream-toggle').click(); true")
        self.until(self.tab, "document.documentElement.hasAttribute('data-stream') && !!document.querySelector('.card .note textarea')")
        self.note("second thought")
        helpers.eventually(lambda: "second thought" in self.store.get("t/q")["note"])
        self.assertIn("ring the bank", self.store.get("t/q")["note"])

    def test_a_note_that_had_arrived_does_not_come_back_over_what_was_done_since(self):
        for since in ("", "call Ann"):
            with self.subTest(since=since):
                self.ask()
                self.store.set_note("t/q", "", actor="founder")
                self.open_board(task="t/q", ready="document.querySelectorAll('.choice').length === 2")
                self.js(self.HOLD_NOTE % self.REPLY_LOST)
                self.note("call Bob first")
                self.back_to_list()
                helpers.eventually(lambda: self.store.get("t/q")["note"] == "call Bob first")
                self.store.set_note("t/q", since, actor="founder")      # on another device
                time.sleep(4)
                self.reopen()
                self.until(self.tab, "document.querySelector('.note textarea').value === " + json.dumps(since))
                self.stays(since)
                self.assertFalse(self.js("!!document.querySelector('.card .banner')"), "nothing to ask: the board knows that it had them")

    def test_a_note_kept_by_a_page_of_0_8_0_is_offered_or_saved(self):
        self.open_question()
        tid = self.js("document.querySelector('.card').dataset.id")
        for kept in ({tid + ":wrote": {"text": "call Bob"}}, {tid + ":note": {"text": "call Bob", "empty": True, "base": "", "at": "", "sent": ["call Bo"], "lot": None}}):
            with self.subTest(list(kept)[0]):
                self.store.set_note("t/q", "", actor="founder")
                self.js("sessionStorage.setItem('ftask_drafts', %s); window.__old = true; location.reload(); true" % json.dumps(json.dumps(kept)))
                self.until(self.tab, "!window.__old && !!document.querySelector('.card .note textarea')")
                if tid + ":wrote" in kept:
                    self.js("document.querySelector('.card .banner button').click(); true")
                self.stays("call Bob")

    def test_a_note_dismissed_off_air_is_not_sent_again_on_air(self):
        self.ask()
        self.open_board("?stream=1#task=t/q", ready="document.documentElement.hasAttribute('data-stream') && !!document.querySelector('.card .note textarea')")
        self.js("window.confirm = () => true; (() => { const f = window.setTimeout; window.setTimeout = (fn, t, ...a) => f(fn, t === 12000 ? 700 : t, ...a); })(); true")
        self.js(self.CUT)
        self.note("ring the bank")
        self.until(self.tab, "/Not saved/.test(document.querySelector('.note .save-state').textContent)")
        self.js("window.fetch = window.__f; document.getElementById('stream-toggle').click(); true")
        self.until(self.tab, "!document.documentElement.hasAttribute('data-stream') && !!document.querySelector('.card .banner button')")
        self.js("[...document.querySelectorAll('.card .banner button')].find(b => b.textContent === 'Dismiss').click(); true")
        self.until(self.tab, "!document.querySelector('.card .banner')")
        self.js("document.getElementById('stream-toggle').click(); true")
        self.until(self.tab, "document.documentElement.hasAttribute('data-stream') && !!document.querySelector('.card .note textarea')")
        time.sleep(2)
        self.stays("")

    def test_words_typed_on_while_saving_are_saved_later_without_a_false_word(self):
        self.open_question()
        self.js(self.HOLD_NOTE % self.REPLY_LATE)
        self.note("one")
        self.until(self.tab, "!!window.__go")
        self.note("one two", leave=False)
        self.js("window.__go(); window.fetch = (u, o) => o && o.method === 'POST' ? Promise.reject(new TypeError('offline')) : window.__f(u, o); true")
        self.until(self.tab, "/Unsaved/.test(document.querySelector('.note .save-state').textContent)")
        self.js("document.querySelector('.note textarea').dispatchEvent(new Event('blur')); true")
        self.until(self.tab, "/Not saved/.test(document.querySelector('.note .save-state').textContent)")
        self.back_to_list()
        self.js("window.fetch = window.__f; true")
        self.reopen()
        self.stays("one two")

    def test_a_note_that_failed_on_air_is_offered_off_air(self):
        self.open_question()
        self.js("sessionStorage.setItem('ftask_drafts', JSON.stringify({['air:' + document.querySelector('.card').dataset.id + ':note']: {text: 'said on air', base: ''}})); true")
        self.js("window.__old = true; location.reload(); true")
        self.until(self.tab, "!window.__old && !!document.querySelector('.card .banner button')")
        self.assertIn("said on air", self.js("document.querySelector('.card .banner pre').textContent"))
        self.js("document.querySelector('.card .banner button').click(); true")
        helpers.eventually(lambda: self.store.get("t/q")["note"] == "said on air")
        self.until(self.tab, KEPT + " === null")

    def test_the_mode_switched_while_a_link_is_looked_up_leaves_no_empty_page(self):
        self.open_question()
        self.js("(() => { const f = window.fetch; window.fetch = async (u, o) => { if (String(u).endsWith('/zzzzzz') && !window.__go) await new Promise(k => { window.__go = k; }); return f(u, o); }; "
                "location.hash = '#task=zzzzzz'; return true; })()")
        self.until(self.tab, "!!window.__go")
        self.js("document.getElementById('stream-toggle').click(); true")
        self.until(self.tab, "document.documentElement.hasAttribute('data-stream')")
        self.js("window.__go(); true")
        self.until(self.tab, "!!document.querySelector('#list .row') && !location.hash.includes('zzzzzz')")

    def test_a_note_kept_while_an_agent_wrote_one_keeps_both(self):
        self.open_question()
        self.js(self.CUT)
        self.js("(() => { const n = document.querySelector('.note textarea'); n.focus(); n.value = 'call Bob first'; n.dispatchEvent(new Event('blur')); return true; })()")
        self.until(self.tab, KEPT + " !== null")
        self.js("location.hash = '#view=todo'; true")
        self.until(self.tab, "!document.querySelector('.card')")
        self.store.set_note("t/q", "agent wrote this", actor="agent")
        time.sleep(5)                                         # the list has read it
        self.js("window.fetch = window.__f; location.hash = '#task=t/q'; true")
        helpers.eventually(lambda: all(x in self.store.get("t/q")["note"] for x in ("call Bob first", "agent wrote this")))

    def test_a_secret_is_not_kept(self):
        self.open_board()
        self.say("use " + "sk_" + "live_" + "4eC39HqLyjWDarjtT1zdp7dc4eC39Hq")
        self.assertIsNone(self.js(KEPT))

    def test_words_typed_off_air_do_not_show_on_air(self):
        self.open_board()
        self.say("Moira said yes")
        self.js("document.getElementById('stream-toggle').click(); true")
        self.until(self.tab, "document.documentElement.hasAttribute('data-stream') && !!" + CHAT)
        self.assertEqual(self.js(CHAT + ".value"), "")
        self.js("window.confirm = () => true; document.getElementById('stream-toggle').click(); true")
        self.until(self.tab, "!document.documentElement.hasAttribute('data-stream') && !!" + CHAT)
        self.assertEqual(self.js(CHAT + ".value"), "Moira said yes")

    def test_after_an_edit_the_main_button_uses_the_edit(self):
        look = "[...document.querySelectorAll('.ap-actions button')].map(b => [b.textContent, b.classList.contains('primary')])"
        self.open_board()
        plain = [["Approve as written", True], ["Approve my changes", False], ["Do not send", False]]
        self.assertEqual(self.js(look), plain)
        self.type_text("Hello Sam.")
        self.assertEqual(self.js(look), [["Approve my changes", True], ["Approve the original", False], ["Do not send", False]])
        self.type_text(TEXT)
        self.assertEqual(self.js(look), plain)


@unittest.skipUnless(CHROME, "Chrome is not installed")
class SmallFaultTests(ApproveUiCase):
    def test_an_empty_view_says_only_its_own_words(self):
        self.open_board("#view=waiting", ready="!document.getElementById('empty').hidden", task=None)
        self.assertEqual(self.js("document.getElementById('empty').textContent"), "Nothing waitingNothing is waiting on anyone.")

    def test_undo_is_asked_once_until_the_agent_answers(self):
        n = self.store.upsert({"project": "P", "title": "Done for you: moved it", "key": "t/n", "kind": "notice", "why": "It was late"}, actor="agent")["task"]
        button = "document.querySelector('.card .actions button')"
        self.open_board("#view=done&task=t/n", ready="!!" + button)
        self.js(button + ".click(); true")
        self.until(self.tab, button + ".textContent === 'Undo asked' && " + button + ".disabled")
        self.assertIn("Undo this, please.", self.js("document.querySelector('.card .thread').textContent"))
        self.store.add_handled(n["id"], "Moved back.", actor="agent")
        self.until(self.tab, button + ".textContent === 'Undo this' && !" + button + ".disabled")

    def test_file_kinds_are_said_in_plain_words(self):
        self.make(key="t/f", steps=[{"text": "Add the film", "upload": True, "accept": "video/*,.csv", "label": "Film"}])
        self.open_board("#task=t/f", ready="!!document.querySelector('.dz-text')")
        self.assertIn("Accepted: videos, .csv.", self.js("document.querySelector('.dz-text').textContent"))
