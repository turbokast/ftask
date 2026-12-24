"""Words they typed on a card and have not sent yet, in a real headless Chrome: an edited email and a message to the agent survive
going back to the list and a reload, never land in another text or on air, and an edit is never thrown away by the main button.
Also the small faults found by using the board on a phone ."""
import json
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
        self.assertIn("You pressed Send", self.js("document.querySelector('.chat .save-state').textContent"))
        go.set()
        self.until(self.tab, CHAT + ".value === ''")
        self.assertIn("Sent", self.js("document.querySelector('.chat .save-state').textContent"))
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
        self.store.upsert({"key": "t/q", "project": "Studio", "title": "Q", "steps": ["Pay it", {"text": "Which day?", "value": "100", "choices": ["Mon", "Tue"]}]}, actor="agent")
        self.tick()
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
