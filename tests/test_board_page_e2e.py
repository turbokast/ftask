"""What you do on a card every day, in a real headless Chrome on its own port: copy a value, give and take back a file, write a
note or a message and press Done. The rest of the page has its own files (approve steps, budget, notices)."""
import json
import threading
import time
import unittest
from unittest import mock

import helpers  # noqa: F401
from ftask import auth, server
from ftask import store as st
from chromecase import CHROME, ChromeCase

VALUE = "  First line, kept as it is\n\n\"quotes\" & <b>tags</b>, £5 \u2013 caf\u00e9\nlast line  "


@unittest.skipUnless(CHROME, "Chrome is not installed")
class CardCase(ChromeCase):
    KEY = "t/card"
    SAID = "(e => e && !e.hidden && e.textContent)(document.querySelector('.actions .not-closed'))"

    def setUp(self):
        super().setUp()
        auth.PATH_OVERRIDE = self.tmp / "auth.json"        # never this machine's own passphrase file
        self.addCleanup(lambda: setattr(auth, "PATH_OVERRIDE", None))
        self.srv = server.make_server(self.db, "127.0.0.1", 0)
        self.srv.quiet = True
        self.bport = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (self.srv.shutdown(), self.srv.server_close()))
        self.store = self.srv.app.store

    def make(self, steps=(), key=None, **kw):
        return self.store.upsert({"project": "P", "title": "The card", "key": key or self.KEY, "steps": list(steps), **kw}, actor="agent")["task"]

    def open(self, key=None, script="", ready="!!document.querySelector('.card')", size=(1280, 900)):
        self.tab = self.new_tab("about:blank")
        self.tab.call("Emulation.setDeviceMetricsOverride", width=size[0], height=size[1], deviceScaleFactor=1, mobile=False)
        self.tab.call("Page.enable")
        self.tab.call("Page.addScriptToEvaluateOnNewDocument", source="localStorage.setItem('ftask_session', %s);%s"
                      % (json.dumps(self.srv.app.sessions.create()), script))
        self.tab.call("Page.navigate", url=f"http://localhost:{self.bport}/" + (f"#task={key}" if key else ""))
        self.until(self.tab, "document.readyState === 'complete' && " + ready)

    def js(self, expr):
        return self.ev(self.tab, expr)

    def press(self, finder):
        """A real press of the mouse in the middle of the element: the box he was typing in loses the focus first, as it does for him."""
        x, y = self.js("(() => { const e = %s; e.scrollIntoView({block: 'center'}); const r = e.getBoundingClientRect(); "
                       "return [r.left + r.width / 2, r.top + r.height / 2]; })()" % finder)
        for kind in ("mousePressed", "mouseReleased"):
            self.tab.call("Input.dispatchMouseEvent", type=kind, x=x, y=y, button="left", clickCount=1)

    def button(self, words, within=".card"):
        return "[...document.querySelectorAll(%s)].find(b => b.firstChild && b.firstChild.textContent.trim() === %s)" % (
            json.dumps(within + " button, " + within + " a"), json.dumps(words))

    def type_in(self, selector, text):
        self.press("document.querySelector(%s)" % json.dumps(selector))
        self.tab.call("Input.insertText", text=text)

    def on_air(self, off=False):
        self.js("document.documentElement.hasAttribute('data-stream') === %s || document.dispatchEvent(new KeyboardEvent('keydown', "
                "{altKey: true, shiftKey: true, code: 'KeyS', key: 'S', bubbles: true})), 1" % ("false" if off else "true"))
        self.until(self.tab, "document.documentElement.hasAttribute('data-stream') === %s && (document.querySelector('.note label') || {textContent: ''}).textContent.startsWith('%s')"
                   % (("false", "Note for") if off else ("true", "Add to the note")))

    def kinds(self, *wanted):
        return [e["kind"] for e in self.store.task_events(self.KEY) if e["actor"] == "founder" and e["kind"] in wanted]


class WordsAndDoneTests(CardCase):
    """An agent hears of a card when he closes it (notify-on = close), so whatever he wrote has to be there by then."""

    def test_done_and_cancel_say_so_and_go_on_with_no_hook_set_up(self):
        """As on a fresh install: nothing tells an agent, and the page has to say what happened all the same."""
        self.make(key="t/next", title="The next one", priority=200)
        for word, status, said in (("Mark done", "done", "Done."), ("Cancel task", "cancelled", "Cancelled.")):
            self.make(key="t/" + status)
            self.open("t/" + status, script="window.confirm = () => true; window.__said = []; addEventListener('DOMContentLoaded', () => new MutationObserver("
                      "l => l.forEach(m => __said.push(m.target.textContent))).observe(document.body, {childList: true, subtree: true}));")
            self.press(self.button(word))
            self.until(self.tab, "document.querySelector('.card h3').textContent.includes('The next one')", timeout=4)
            self.assertEqual(self.store.get("t/" + status)["status"], status)
            words = "\n".join(self.js("__said"))
            self.assertIn(said, words)
            self.assertNotIn("Could not", words)

    def slow(self, name):
        real = getattr(self.store, name)

        def late(*a, **kw):
            time.sleep(1.0)
            return real(*a, **kw)
        p = mock.patch.object(self.store, name, late)
        p.start()
        self.addCleanup(p.stop)

    def test_a_note_still_being_saved_is_there_before_the_done(self):
        self.make()
        self.open(self.KEY)
        self.slow("set_note")
        self.type_in(".note textarea", "use the other account")
        self.press(self.button("Mark done"))
        helpers.eventually(lambda: self.store.get(self.KEY)["status"] == "done" and self.store.get(self.KEY)["note"])
        self.assertEqual(self.kinds("note", "done"), ["note", "done"])

    def test_his_own_answer_still_being_saved_is_there_before_the_done_and_is_not_called_missing(self):
        self.make([{"text": "When?", "choices": ["Monday", "Tuesday"]}])
        self.open(self.KEY, "window.__asked = []; window.confirm = m => { __asked.push(m); return true; };")
        self.slow("set_answer")
        self.type_in(".q-own input", "Friday at noon")
        self.press(self.button("Mark done"))
        helpers.eventually(lambda: self.store.get(self.KEY)["status"] == "done" and self.store.get(self.KEY)["answers"])
        self.assertEqual(self.kinds("answer", "done"), ["answer", "done"])
        self.assertEqual(self.js("window.__asked"), [])

    def test_a_note_that_could_not_be_saved_keeps_the_card_open_with_his_words(self):
        self.make()
        self.open(self.KEY)
        with mock.patch.object(self.store, "set_note", side_effect=st.DatabaseBusy("database is busy")):
            self.type_in(".note textarea", "do not send it to Sam")
            self.press(self.button("Mark done"))
            self.until(self.tab, "/not saved/i.test(document.querySelector('.note .save-state').textContent)")
            time.sleep(0.7)
        self.assertEqual(self.store.get(self.KEY)["status"], "open")
        self.assertEqual(self.js("document.querySelector('.note textarea').value"), "do not send it to Sam")
        self.press(self.button("Mark done"))                       # the second press saves the words and closes
        helpers.eventually(lambda: self.store.get(self.KEY)["status"] == "done")
        self.assertEqual(self.store.get(self.KEY)["note"], "do not send it to Sam")
        self.assertEqual(self.kinds("note", "done"), ["note", "done"])

    def test_a_message_he_typed_but_did_not_send_is_not_lost_by_done(self):
        self.make()
        self.open(self.KEY)
        self.type_in(".chat textarea", "wait for my call first")
        self.press(self.button("Mark done"))
        self.until(self.tab, "/did not send it/.test(%s)" % self.SAID)
        self.assertEqual(self.store.get(self.KEY)["status"], "open")
        self.assertEqual(self.js("document.querySelector('.chat textarea').value"), "wait for my call first")
        self.js("(e => { e.value = ''; e.dispatchEvent(new Event('input')); })(document.querySelector('.chat textarea'))")
        self.assertTrue(self.js("document.querySelector('.not-closed').hidden"))       # emptied, as it said: nothing left to say
        self.type_in(".chat textarea", "wait for my call first")
        self.press(self.button("Send"))
        self.js(self.button("Mark done") + ".click()")             # straight after: the message still arrives first
        helpers.eventually(lambda: self.store.get(self.KEY)["status"] == "done")
        self.assertEqual(self.kinds("message", "done"), ["message", "done"])

    def test_an_approval_still_being_saved_is_not_lost_by_done(self):
        self.make([{"text": "Approve this", "value": "Hi Sam", "approve": True}])
        self.open(self.KEY, "window.__asked = []; window.confirm = m => { __asked.push(m); return true; };",
                  "!!document.querySelector('.ap-actions button:not([disabled])')")
        self.slow("set_approval")
        self.press(self.button("Approve as written"))
        self.press(self.button("Mark done"))
        helpers.eventually(lambda: self.store.get(self.KEY)["status"] == "done")
        self.assertEqual(self.store.approvals(self.KEY, 0)[0]["text"], "Hi Sam")
        self.assertEqual(self.js("window.__asked"), [])

    def test_done_waits_for_the_save_and_not_for_the_list_after_it(self):
        self.make([{"text": "When?", "choices": ["Monday", "Tuesday"]}])
        self.open(self.KEY, "window.__asked = []; window.confirm = m => { __asked.push(m); return true; };")
        self.js("""(() => { const real = window.fetch;                       // the list hangs from now on, as on a bad line
          window.fetch = (u, o) => String(u).startsWith('/api/tasks?') ? new Promise(() => {}) : real(u, o); return true; })()""")
        self.press(self.button("Tuesday"))
        helpers.eventually(lambda: self.store.get(self.KEY)["answers"])
        self.press(self.button("Mark done"))
        helpers.eventually(lambda: self.store.get(self.KEY)["status"] == "done", 5)
        self.assertEqual(self.js("window.__asked"), [])

    def test_a_save_that_never_ends_is_said_and_the_button_comes_back(self):
        self.make()
        self.open(self.KEY)
        self.js("""(() => { const real = window.fetch;
          window.fetch = (u, o) => /\\/note$/.test(u) ? new Promise(() => {}) : real(u, o); return true; })()""")
        self.type_in(".note textarea", "ring first")
        self.press(self.button("Mark done"))
        self.until(self.tab, "/still being saved/.test(%s)" % self.SAID, 15)
        self.assertEqual(self.store.get(self.KEY)["status"], "open")
        self.assertFalse(self.js(self.button("Mark done") + ".disabled"))

    def test_a_changed_answer_or_an_undo_that_did_not_save_stops_the_done_once(self):
        """The card would close with the old answer, or with an approval he had just taken back, and an agent would act on it."""
        self.make([{"text": "When?", "choices": ["Monday", "Tuesday"]}, {"text": "Approve this", "value": "Hi Sam", "approve": True}])
        self.store.set_answer(self.KEY, 0, ["Monday"], actor="founder")
        self.store.set_approval(self.KEY, 1, "as_written")
        self.open(self.KEY)
        said = "document.querySelector('.actions .not-closed')"
        for name, press, step in (("set_answer", "Tuesday", 1), ("set_approval", "Undo", 2)):
            with self.subTest(press):
                with mock.patch.object(self.store, name, side_effect=st.DatabaseBusy("database is busy")):
                    self.press(self.button(press))
                    self.press(self.button("Mark done"))
                    self.until(self.tab, "!%s.hidden && /step %d was not saved/.test(%s.textContent)" % (said, step, said))
                self.assertEqual(self.store.get(self.KEY)["status"], "open")
                if press == "Tuesday":
                    self.press(self.button("Tuesday"))                       # he clicks it again and it saves: nothing more to say
                    helpers.eventually(lambda: self.store.get(self.KEY)["answers"][0] == ["Tuesday"])
        self.press(self.button("Mark done"))
        helpers.eventually(lambda: self.store.get(self.KEY)["status"] == "done")

    def test_a_step_the_agent_changed_as_he_clicked_does_not_close_unanswered_without_a_word(self):
        ask = lambda *c: [{"text": "When?", "choices": list(c)}, "Pay 10"]
        self.make(ask("Monday", "Tuesday"))
        self.store.set_answer(self.KEY, 0, ["Monday"], actor="founder")
        self.open(self.KEY)
        self.js("""(() => { const real = window.fetch;                       // the page has not heard of the change yet
          window.fetch = (u, o) => String(u).startsWith('/api/tasks?') ? new Promise(() => {}) : real(u, o); return true; })()""")
        self.make(ask("Monday", "Tuesday", "Friday"))
        self.press(self.button("Tuesday"))
        self.until(self.tab, "/Not saved/.test(document.querySelector('.card').textContent)")   # that line moves the button too
        self.press(self.button("Mark done"))
        self.until(self.tab, "/step 1 was not saved .the agent has just changed it/.test(%s)" % self.SAID)
        self.assertEqual(self.store.get(self.KEY)["status"], "open")

    def test_two_clicks_that_did_not_save_are_both_named(self):
        self.make([{"text": "When?", "choices": ["Monday", "Tuesday"]}, {"text": "Where?", "choices": ["Here", "There"]}])
        self.open(self.KEY)
        with mock.patch.object(self.store, "set_answer", side_effect=st.DatabaseBusy("database is busy")):
            self.press(self.button("Tuesday"))
            self.press(self.button("There"))
            self.press(self.button("Mark done"))
            self.until(self.tab, "/step 1 was not saved.*step 2 was not saved/.test(%s)" % self.SAID)
        self.assertEqual(self.store.get(self.KEY)["status"], "open")

    def test_a_click_that_failed_and_then_saved_is_not_brought_up_again(self):
        self.make([{"text": "When?", "choices": ["Monday", "Tuesday"]}])
        self.open(self.KEY)
        with mock.patch.object(self.store, "set_answer", side_effect=st.DatabaseBusy("database is busy")):
            self.press(self.button("Tuesday"))
            self.until(self.tab, "document.querySelector('.q-own .save-state, .q .save-state').textContent === 'Not saved'")
        self.press(self.button("Tuesday"))
        helpers.eventually(lambda: self.store.get(self.KEY)["answers"])
        self.press(self.button("Mark done"))
        helpers.eventually(lambda: self.store.get(self.KEY)["status"] == "done")

    ASKED = "window.__asked = []; window.confirm = m => { __asked.push(m); return true; };"

    def test_words_typed_for_the_question_before_it_changed_are_never_sent_as_the_answer_to_the_new_one(self):
        ask = lambda v: self.make([{"text": "Pay this?", "value": v, "choices": ["Yes", "No"]}])
        ask("10 pounds")
        self.open(self.KEY, self.ASKED)
        self.type_in(".q-own input", "yes, go ahead")
        ask("1000 pounds")
        for _ in range(3):
            self.press(self.button("Mark done"))
            self.until(self.tab, "/changed the question in step 1/.test(%s)" % self.SAID)
            time.sleep(0.4)
        self.assertEqual((self.store.get(self.KEY)["status"], self.store.get(self.KEY)["answers"]), ("open", {}))
        self.assertEqual(self.js("document.querySelector('.q-own input').value"), "yes, go ahead")
        self.js("document.querySelector('.q-own input').focus()")
        for kind in ("keyDown", "keyUp"):                          # read again, and meant for this one too
            self.tab.call("Input.dispatchKeyEvent", type=kind, key="Enter", code="Enter", windowsVirtualKeyCode=13)
        helpers.eventually(lambda: self.store.get(self.KEY)["answers"])
        self.until(self.tab, "document.querySelector('.q-own .save-state').textContent === 'Saved' || !document.querySelector('.ap-moved')")
        self.js(self.button("Mark done") + ".click()")
        helpers.eventually(lambda: self.store.get(self.KEY)["status"] == "done")
        self.assertEqual(self.store.get(self.KEY)["answers"][0], ["yes, go ahead"])

    def test_the_reason_is_shown_on_the_card_that_was_drawn_again_meanwhile(self):
        self.make([{"text": "When?", "choices": ["Monday", "Tuesday"]}])
        self.open(self.KEY, self.ASKED)
        self.js("window.__old = document.querySelector('.card'), 1")
        gate = threading.Event()
        self.addCleanup(gate.set)

        def refuse(*a, **kw):
            gate.wait(20)
            raise st.DatabaseBusy("database is busy")
        with mock.patch.object(self.store, "set_answer", refuse):
            self.press(self.button("Tuesday"))
            self.press(self.button("Mark done"))
            self.make([{"text": "When?", "choices": ["Monday", "Tuesday"]}], title="Another title")
            gate.set()
            self.until(self.tab, "document.querySelector('.card') !== window.__old && /step 1 was not saved/.test(%s)" % self.SAID)
        self.assertEqual(self.store.get(self.KEY)["status"], "open")

    def test_a_click_on_a_question_that_changed_is_said_beside_the_button_too(self):
        ask = lambda *c: self.make([{"text": "When?", "choices": list(c)}, "Pay 10"])
        ask("Monday", "Tuesday")
        self.store.set_answer(self.KEY, 0, ["Monday"], actor="founder")
        self.open(self.KEY, self.ASKED)
        ask("Monday", "Tuesday", "Friday")
        self.press(self.button("Tuesday"))
        self.until(self.tab, "document.querySelectorAll('.choice').length === 3")      # drawn again: a press measured before it misses the button
        self.press(self.button("Mark done"))
        self.until(self.tab, "/step 1 was not saved .the agent has just changed it/.test(%s)" % self.SAID)
        self.assertEqual(self.js("document.querySelectorAll('.choice').length"), 3)
        self.assertEqual(self.store.get(self.KEY)["status"], "open")

    def test_an_edited_text_that_was_not_approved_is_said_once_before_the_card_closes(self):
        self.make([{"text": "Approve this", "value": "Hi Sam", "approve": True}])
        self.open(self.KEY, self.ASKED, "!!document.querySelector('.ap-actions button:not([disabled])')")
        self.type_in(".ap-text", " and Alex")
        self.press(self.button("Cancel task"))
        self.until(self.tab, "/changes to the text in step 1 are not approved/.test(%s)" % self.SAID)
        self.assertEqual((self.store.get(self.KEY)["status"], self.js("window.__asked")), ("open", []))
        self.assertIn(" and Alex", self.js("document.querySelector('.ap-text').value"))
        self.press(self.button("Cancel task"))
        helpers.eventually(lambda: self.store.get(self.KEY)["status"] == "cancelled")

    def test_an_answer_the_board_will_not_take_keeps_the_card_open(self):
        self.make([{"text": "Which key?", "choices": ["The old one", "The new one"]}])
        self.open(self.KEY, self.ASKED)
        self.type_in(".q-own input", "ghp_" + "a1B2" * 9)            # looks like a token: refused in the page, never sent
        self.press(self.button("Mark done"))
        self.until(self.tab, "/your own answer is not saved/.test(%s)" % self.SAID)
        self.assertEqual(self.store.get(self.KEY)["status"], "open")

    def test_an_answer_that_failed_is_sent_again_by_done(self):
        self.make([{"text": "When?", "choices": ["Monday", "Tuesday"]}])
        self.open(self.KEY, self.ASKED)
        with mock.patch.object(self.store, "set_answer", side_effect=st.DatabaseBusy("database is busy")):
            self.type_in(".q-own input", "Friday")
            self.press("document.querySelector('.card h3')")
            self.until(self.tab, "document.querySelector('.q-own .save-state').textContent === 'Not saved'")
        self.press(self.button("Mark done"))
        helpers.eventually(lambda: self.store.get(self.KEY)["status"] == "done")
        self.assertEqual(self.store.get(self.KEY)["answers"][0], ["Friday"])

    def everywhere(self):
        """All the page holds: its markup (titles, labels, what a screen reader is told), what is in the boxes, what this tab keeps and what the board sent it on air."""
        return self.js("JSON.stringify([document.title, location.href, document.documentElement.outerHTML, "
                       "[...document.querySelectorAll('input, textarea')].map(x => x.value), {...localStorage}, {...sessionStorage}, window.__air])")

    # what the board answered on air, and the version of the last list it gave: the page is drawn from that at once
    AIR = ("window.__air = []; window.__list = 0; { const real = window.fetch; window.fetch = async (u, o) => { const r = await real(u, o), text = await r.clone().text().catch(() => ''); "
           "if (((o || {}).headers || {})['X-Ftask-Stream'] === '1') window.__air.push(text); "
           "if (/\\/api\\/tasks(\\?|$)/.test(String(u))) try { const v = JSON.parse(text).version; setTimeout(() => { window.__list = v; }, 200); } catch (e) {} return r; }; }")

    def drawn(self):
        self.until(self.tab, "window.__list >= %d" % self.store.version())

    def off_air(self):
        self.js("window.confirm = () => true, document.getElementById('stream-toggle').click(), 1")
        self.until(self.tab, "!document.documentElement.hasAttribute('data-stream') && /^Note for the agent/.test((document.querySelector('.note label') || {}).textContent)")

    def test_on_air_the_words_of_the_saved_note_are_nowhere_on_the_page(self):
        """'Saved note (hidden on stream)' stood above the note's own words (wf69kr)."""
        box = "(b => !!b && !b.hidden && b.getClientRects().length > 0 && b.textContent)(document.querySelector('.note-saved'))"
        self.make()
        self.open(self.KEY, self.ASKED + self.AIR)
        self.type_in(".note textarea", "Plant the tulips")
        self.press("document.querySelector('.card h3')")
        helpers.eventually(lambda: self.store.get(self.KEY)["note"] == "Plant the tulips")
        self.assertIn("tulips", self.everywhere())
        self.on_air()
        self.assertEqual(self.js(box), "Saved note (hidden on stream)")
        self.assertNotIn("tulips", self.everywhere())
        self.store.set_note(self.KEY, "Plant the tulips\nFetch the wheelbarrow", actor="founder")         # on their phone: it changes under the open card
        self.drawn()
        self.type_in(".note textarea", "and the marmalade")
        self.press("document.querySelector('.card h3')")
        self.until(self.tab, "document.querySelector('.note .save-state').textContent === 'Saved'")
        self.drawn()
        self.assertEqual(self.js(box), "Saved note (hidden on stream)")
        for word in ("tulips", "wheelbarrow", "marmalade"):
            self.assertNotIn(word, self.everywhere())
        note = self.store.get(self.KEY)["note"]
        for word in ("tulips", "wheelbarrow", "marmalade"):
            self.assertEqual(note.count(word), 1, note)
        self.off_air()
        self.assertEqual(self.js("document.querySelector('.note textarea').value"), note)
        self.press("document.querySelector('.note textarea')")                          # in and out of the box: nothing is saved over it
        self.press("document.querySelector('.card h3')")
        time.sleep(1)
        self.assertEqual(self.store.get(self.KEY)["note"], note)

    def test_a_note_half_typed_as_the_mode_changes_is_kept_and_not_shown(self):
        self.make()
        self.store.set_note(self.KEY, "Plant the tulips", actor="founder")
        self.open(self.KEY, self.ASKED + self.AIR)
        self.js("(e => { e.focus(); e.setSelectionRange(e.value.length, e.value.length); })(document.querySelector('.note textarea'))")
        self.tab.call("Input.insertText", text=" by the gate")
        self.on_air()
        helpers.eventually(lambda: self.store.get(self.KEY)["note"] == "Plant the tulips by the gate")
        self.drawn()
        for word in ("tulips", "gate"):
            self.assertNotIn(word, self.js("document.documentElement.outerHTML + JSON.stringify([window.__air, [...document.querySelectorAll('textarea')].map(x => x.value)])"))
        self.type_in(".note textarea", "and the marmalade")
        self.off_air()
        helpers.eventually(lambda: self.store.get(self.KEY)["note"] == "Plant the tulips by the gate\nand the marmalade")
        self.until(self.tab, "document.querySelector('.note textarea').value === 'Plant the tulips by the gate\\nand the marmalade'")

    def test_on_air_a_task_gets_the_line_with_its_first_note(self):
        shown = "!document.querySelector('.note-saved').hidden"
        self.make()
        self.open(self.KEY, self.ASKED + self.AIR)
        self.on_air()
        self.assertFalse(self.js(shown))
        self.store.set_note(self.KEY, "Fetch the wheelbarrow", actor="p/claude")
        self.until(self.tab, shown)
        self.assertNotIn("wheelbarrow", self.everywhere())

    def lose_the_first_reply(self):
        """The note is stored and the line breaks before the page hears so."""
        self.js("""(() => { const real = window.fetch; let n = 0;
          window.fetch = async (u, o) => { const r = await real(u, o); if (/\\/note$/.test(u) && !n++) throw new TypeError('Failed to fetch'); return r; }; return true; })()""")

    def test_on_air_a_note_whose_reply_was_lost_is_stored_once(self):
        self.make()
        self.open(self.KEY, self.ASKED)
        self.on_air()
        self.lose_the_first_reply()
        self.type_in(".note textarea", "ring first")
        self.press(self.button("Mark done"))
        helpers.eventually(lambda: self.store.get(self.KEY)["status"] == "done")
        self.assertEqual(self.store.get(self.KEY)["note"], "ring first")

    def test_on_air_a_refused_note_is_not_taken_for_stored_when_another_one_arrived(self):
        self.make()
        self.open(self.KEY, self.ASKED)
        self.on_air()
        with mock.patch.object(self.store, "set_note", side_effect=st.DatabaseBusy("database is busy")):
            self.type_in(".note textarea", "do not pay Sam")
            self.press("document.querySelector('.card h3')")
            self.until(self.tab, "/Not saved/.test(document.querySelector('.note .save-state').textContent)")
        self.store.set_note(self.KEY, "from the phone", actor="founder")
        self.press(self.button("Mark done"))
        helpers.eventually(lambda: self.store.get(self.KEY)["status"] == "done")
        self.assertEqual(self.store.get(self.KEY)["note"], "from the phone\ndo not pay Sam")

    def test_on_air_words_written_on_after_a_lost_reply_are_added_without_the_first_ones_again(self):
        self.make()
        self.open(self.KEY, self.ASKED)
        self.on_air()
        self.lose_the_first_reply()
        self.type_in(".note textarea", "ring first")
        self.press("document.querySelector('.card h3')")
        self.until(self.tab, "/Not saved/.test(document.querySelector('.note .save-state').textContent)")
        self.js("(e => { e.focus(); e.setSelectionRange(e.value.length, e.value.length); })(document.querySelector('.note textarea'))")
        self.tab.call("Input.insertText", text=", then pay")
        self.press(self.button("Mark done"))
        helpers.eventually(lambda: self.store.get(self.KEY)["status"] == "done")
        self.assertEqual(self.store.get(self.KEY)["note"], "ring first, then pay")

    def test_on_air_a_corrected_note_takes_the_place_of_the_one_whose_reply_was_lost_also_after_a_restart(self):
        self.make()
        self.store.set_note(self.KEY, "earlier", actor="founder")
        self.open(self.KEY, self.ASKED)
        self.on_air()
        self.lose_the_first_reply()
        self.type_in(".note textarea", "ring frist")
        self.press("document.querySelector('.card h3')")
        self.until(self.tab, "/Not saved/.test(document.querySelector('.note .save-state').textContent)")
        self.srv.app.store = st.Store(self.db)                     # what a restart does: nothing remembered
        self.js("(e => { e.focus(); e.value = 'ring first'; e.dispatchEvent(new Event('input')); })(document.querySelector('.note textarea'))")
        self.press(self.button("Mark done"))
        helpers.eventually(lambda: self.store.get(self.KEY)["status"] == "done")
        self.assertEqual(self.store.get(self.KEY)["note"], "earlier\nring first")

    def test_on_air_words_written_on_after_a_refusal_stay_one_line(self):
        self.make()
        self.open(self.KEY, self.ASKED)
        self.on_air()
        with mock.patch.object(self.store, "set_note", side_effect=st.DatabaseBusy("database is busy")):
            self.type_in(".note textarea", "pay Sam")
            self.press("document.querySelector('.card h3')")
            self.until(self.tab, "/Not saved/.test(document.querySelector('.note .save-state').textContent)")
        self.js("(e => { e.focus(); e.value += 'my 100'; e.dispatchEvent(new Event('input')); })(document.querySelector('.note textarea'))")
        self.press(self.button("Mark done"))
        helpers.eventually(lambda: self.store.get(self.KEY)["status"] == "done")
        self.assertEqual(self.store.get(self.KEY)["note"], "pay Sammy 100")

    def test_on_air_a_note_whose_reply_was_lost_and_that_was_then_refused_is_stored_once(self):
        self.make()
        self.open(self.KEY, self.ASKED)
        self.on_air()
        self.lose_the_first_reply()
        self.type_in(".note textarea", "ring first")
        leave = lambda said: (self.press("document.querySelector('.card h3')"),
                              self.until(self.tab, "/%s/.test(document.querySelector('.note .save-state').textContent)" % said))
        leave("answer was lost")
        with mock.patch.object(self.store, "set_note", side_effect=st.DatabaseBusy("database is busy")):
            self.js("document.querySelector('.note textarea').focus()")
            leave("database is busy")
        self.js("document.querySelector('.note textarea').focus()")
        leave("Saved")
        self.assertEqual(self.store.get(self.KEY)["note"], "ring first")

    def test_on_air_a_refused_correction_does_not_block_the_next_one(self):
        self.make()
        self.open(self.KEY, self.ASKED)
        self.on_air()
        self.lose_the_first_reply()
        self.type_in(".note textarea", "ring first")
        for words, said in ((None, "Not saved"), ("x" * 30000, "too long"), ("ring first, then pay", "Saved")):
            if words:
                self.js("(e => { e.focus(); e.value = %s; e.dispatchEvent(new Event('input')); })(document.querySelector('.note textarea'))" % json.dumps(words))
            self.press("document.querySelector('.card h3')")
            self.until(self.tab, "/%s/.test(document.querySelector('.note .save-state').textContent)" % said)
        self.assertEqual(self.store.get(self.KEY)["note"], "ring first, then pay")

    def test_done_says_why_when_its_own_try_finds_the_question_changed(self):
        ask = lambda v: self.make([{"text": "Pay this?", "value": v, "choices": ["Yes", "No"]}])
        ask("10 pounds")
        self.open(self.KEY, self.ASKED)
        with mock.patch.object(self.store, "set_answer", side_effect=st.DatabaseBusy("database is busy")):
            self.type_in(".q-own input", "yes, go ahead")
            self.press("document.querySelector('.card h3')")
            self.until(self.tab, "document.querySelector('.q-own .save-state').textContent === 'Not saved'")
        ask("1000 pounds")
        self.js(self.button("Mark done") + ".click()")
        self.until(self.tab, "/changed the question in step 1/.test(%s)" % self.SAID)
        self.assertEqual((self.store.get(self.KEY)["status"], self.store.get(self.KEY)["answers"]), ("open", {}))

    def held(self, multi=False):
        ask = lambda v: self.make([{"text": "Pay this?", "value": v, "choices": ["Yes", "No"], "multi": multi}])
        ask("10 pounds")
        self.make(key="t/other")
        self.open(self.KEY, self.ASKED)
        self.type_in(".q-own input", "yes, go ahead")
        ask("1000 pounds")
        self.press(self.button("Mark done"))
        self.until(self.tab, "/changed the question in step 1/.test(%s) && !document.querySelector('.choice').disabled" % self.SAID)

    OWN = "((document.querySelector('.q-own input') || {}).value)"

    def test_words_held_for_a_changed_question_are_there_after_leaving_and_a_reload(self):
        self.held()
        for go in (lambda: self.js("location.hash = '#task=t/other'; 1"), lambda: self.reload_tab(self.tab)):
            go()
            self.until(self.tab, "document.readyState === 'complete' && !!document.querySelector('.card')")
            self.js("location.hash = '#task=t/card'; 1")
            self.until(self.tab, self.OWN + " === 'yes, go ahead'")
            self.press("document.querySelector('.card h3')")
            time.sleep(0.4)
            self.assertEqual(self.store.get(self.KEY)["answers"], {})
        self.make([{"text": "Something else?", "choices": ["Yes", "No"]}])
        self.reload_tab(self.tab)
        self.until(self.tab, "document.readyState === 'complete' && [...document.querySelectorAll('.step-gone pre')].filter(p => p.textContent === 'yes, go ahead').length === 1")
        self.assertEqual(self.js(self.OWN), "")

    def test_held_words_beside_a_picked_option_say_unsaved_and_go_when_they_are_sent(self):
        self.held(multi=True)
        self.js(self.button("Yes") + ".click()")
        helpers.eventually(lambda: self.store.get(self.KEY)["answers"])
        self.until(self.tab, "!document.querySelector('.choice').disabled")
        self.assertRegex(self.js("document.querySelector('.q-own .save-state').textContent"), "^Unsaved")
        self.reload_tab(self.tab)
        self.until(self.tab, "document.readyState === 'complete' && " + self.OWN + " === 'yes, go ahead'")
        self.until(self.tab, "(e => { if (e) e.focus(); return !!e && document.activeElement === e; })(document.querySelector('.q-own input'))")
        for kind in ("keyDown", "keyUp"):
            self.tab.call("Input.dispatchKeyEvent", type=kind, key="Enter", code="Enter", windowsVirtualKeyCode=13)
        helpers.eventually(lambda: self.store.get(self.KEY)["answers"][0] == ["Yes", "yes, go ahead"])
        self.until(self.tab, "!sessionStorage.getItem('ftask_drafts')")

    # A person as fast as can be: they are in the box as soon as the card stands there, before the page has done its last bit of opening it.
    AT_ONCE = ("addEventListener('DOMContentLoaded', () => new MutationObserver((l, o) => { const e = document.querySelector('%s'); if (e) { o.disconnect(); "
               "e.focus(); } }).observe(document.body, {childList: true, subtree: true}));")

    def test_a_box_they_are_in_already_when_the_card_has_opened_keeps_the_focus_and_its_place(self):
        steps = [{"text": "Read page %d" % n} for n in range(30)] + [{"text": "When?", "choices": ["Monday", "Tuesday"]}]
        for size in ((1280, 700), (390, 700)):
            for box in (".q-own input", ".chat textarea", ".choice"):
                with self.subTest(size=size, box=box):
                    self.make(steps, key="t/fast")
                    self.open("t/fast", self.AT_ONCE % box, size=size)
                    self.js("new Promise(r => setTimeout(() => r(true), 300))")
                    self.assertTrue(self.js("document.activeElement === document.querySelector('%s')" % box), self.js("document.activeElement.outerHTML.slice(0, 80)"))
                    self.assertTrue(self.js("(r => r.top >= 0 && r.bottom <= innerHeight)(document.activeElement.getBoundingClientRect())"))
        for size in ((1280, 700), (390, 700)):               # nobody in a box: the title has it and the card begins at its top, as before
            self.open("t/fast", "addEventListener('DOMContentLoaded', () => new MutationObserver((l, o) => { if (document.querySelector('.card')) { o.disconnect(); "
                      "document.getElementById('detail').scrollTop = 400; scrollTo(0, 400); } }).observe(document.body, {childList: true, subtree: true}));", size=size)
            self.until(self.tab, "document.activeElement.matches('.card h3')")
            self.assertEqual(self.js("document.getElementById('detail').scrollTop + scrollY"), 0)
            if size[0] == 1280:       # two panes that scroll by themselves: what is hidden in them must not make the window scroll as well
                self.assertEqual(self.js("(scrollTo(0, 400), scrollY)"), 0)

    def test_the_reason_goes_when_they_have_dealt_with_it(self):
        self.make()
        self.make(key="t/other")
        self.open(self.KEY, self.ASKED)
        self.type_in(".chat textarea", "Ring me")
        self.press(self.button("Mark done"))
        self.until(self.tab, "/did not send it/.test(%s)" % self.SAID)
        self.js(self.button("Send") + ".click()")
        self.until(self.tab, "document.querySelector('.chat textarea').value === '' && document.querySelector('.not-closed').hidden")
        for key in ("t/other", "t/card"):
            self.js("location.hash = '#task=%s'; 1" % key)
            self.until(self.tab, "!!document.querySelector('.card[data-id=\"%s\"]')" % self.store.get(key)["id"])
        self.assertFalse(self.js(self.SAID))

    def test_a_reply_the_page_has_not_shown_yet_keeps_its_badge(self):
        self.make()
        self.store.add_message(self.KEY, "is it live")
        self.store.add_reply(self.KEY, "Building it", actor="p/claude")
        self.open(self.KEY, "", "document.querySelectorAll('.card .thread .msg.agent').length === 1")
        # the list is not read again from here on, so the page cannot know about the next reply
        self.js("(() => { const f = window.fetch; window.fetch = (u, o) => /\\/api\\/(tasks(\\?|$)|version|stream)/.test(String(u)) ? new Promise(() => {}) : f(u, o); return true; })()")
        self.store.add_reply(self.KEY, "It is live", actor="p/claude")
        self.js("document.querySelector('.card .badge.reply-new').click(), 1")
        read = lambda: [e for e in self.store.task_events(self.KEY) if e["kind"] == "read" and not e["detail"].get("opened")]
        helpers.eventually(read)
        self.assertEqual(self.store.get(self.KEY)["unread_replies"], 1)

    def test_picking_an_option_does_not_send_the_words_typed_before_the_question_changed(self):
        ask = lambda v: self.make([{"text": "Pay which?", "value": v, "choices": ["A", "B"], "multi": True}])
        ask("10 pounds")
        self.open(self.KEY, self.ASKED)
        self.type_in(".q-own input", "yes to all")
        ask("1000 pounds")
        self.press(self.button("Mark done"))
        self.until(self.tab, "/changed the question in step 1/.test(%s) && !document.querySelector('.choice').disabled" % self.SAID)
        self.js(self.button("A") + ".click()")
        helpers.eventually(lambda: self.store.get(self.KEY)["answers"])
        self.assertEqual(self.store.get(self.KEY)["answers"][0], ["A"])
        self.assertEqual(self.js("document.querySelector('.q-own input').value"), "yes to all")

    def test_a_card_with_nothing_unsaved_closes_at_once_and_cancel_still_asks_first(self):
        self.make()
        self.make(key="t/two")
        self.open(self.KEY, "window.__asked = []; window.confirm = m => { __asked.push(m); return false; };")
        self.press(self.button("Cancel task"))
        self.until(self.tab, "window.__asked.length === 1")
        self.assertEqual(self.store.get(self.KEY)["status"], "open")
        self.press(self.button("Mark done"))
        helpers.eventually(lambda: self.store.get(self.KEY)["status"] == "done")
        self.assertEqual(self.js("window.__asked.length"), 1)


CLOCK = """(() => { const at = Date.parse(%s), D = Date, t0 = D.now(); const now = () => at + (D.now() - t0);
  window.Date = class extends D { constructor(...a) { a.length ? super(...a) : super(now()); } static now() { return now(); } }; })();"""


class CopyAndFilesTests(CardCase):
    def choose(self, selector, *paths):
        doc = self.tab.call("DOM.getDocument")["root"]["nodeId"]
        node = self.tab.call("DOM.querySelector", nodeId=doc, selector=selector)["nodeId"]
        self.tab.call("DOM.setFileInputFiles", nodeId=node, files=[str(p) for p in paths])

    def test_copy_gives_the_exact_value(self):
        self.make([{"text": "Paste this", "value": VALUE}, {"text": "And ring", "value": "020 7946 0000"}])
        self.open(self.KEY)
        self.tab.call("Browser.grantPermissions", permissions=["clipboardReadWrite", "clipboardSanitizedWrite"])
        self.tab.call("Page.bringToFront")
        self.press("document.querySelector('.value .btn.copy, .value button')")
        self.until(self.tab, "/Copied/.test(document.querySelector('.value button').textContent)")
        self.assertEqual(self.js("navigator.clipboard.readText()").replace("\r\n", "\n"), VALUE)     # Windows keeps its own line ends there
        self.assertEqual(self.js("[...document.querySelectorAll('.value a')].map(a => a.getAttribute('href'))"), ["tel:02079460000"])

    def test_a_chosen_file_arrives_whole_on_its_step_and_can_be_taken_back(self):
        self.make(["Read this", {"text": "Send the recording", "upload": True, "label": "Screen recording"}])
        self.open(self.KEY)
        data = bytes(range(256)) * 9000                            # 2.3 MB: more than one chunk
        (self.tmp / "my clip \u00e9.bin").write_bytes(data)
        self.choose('.attach[data-step="1"] input[type=file]', self.tmp / "my clip \u00e9.bin")
        self.until(self.tab, "!!document.querySelector('.attach[data-step=\"1\"] .frow')")
        (f,) = self.store.list_files(self.KEY)
        self.assertEqual((f["name"], f["step_index"], f["direction"]), ("my clip \u00e9.bin", 1, "founder"))
        with open(f["path"], "rb") as got:
            self.assertEqual(got.read(), data)
        self.js("window.confirm = () => true")
        self.press(self.button("Remove"))
        self.until(self.tab, "!document.querySelector('.frow')")
        self.assertEqual(self.store.list_files(self.KEY), [])

    def test_a_file_from_the_agent_downloads_as_it_is_and_has_no_remove_button(self):
        (self.tmp / "offer.pdf").write_bytes(b"%PDF-1.4 the offer")
        t = self.make()
        self.store.attach_path(t["id"], str(self.tmp / "offer.pdf"), by="agent")
        self.open(self.KEY, ready="!!document.querySelector('.frow')")
        self.assertEqual(self.js("(async () => (await fetch(document.querySelector('.frow a').href)).text())()"), "%PDF-1.4 the offer")
        self.assertEqual(self.js("[...document.querySelectorAll('.frow button')].map(b => b.textContent)"), ["Copy path"])
        self.assertEqual(self.js("document.querySelector('.fpath code').textContent"), self.store.list_files(t["id"])[0]["path"])

    def test_a_card_does_not_close_while_a_file_is_on_its_way(self):
        self.make()
        self.open(self.KEY)
        (self.tmp / "a.txt").write_text("the file")
        gate = threading.Event()
        self.addCleanup(gate.set)
        real = self.store.ingest
        with mock.patch.object(self.store, "ingest", lambda *a, **kw: (gate.wait(20), real(*a, **kw))[1]):
            self.choose(".attach input[type=file]", self.tmp / "a.txt")
            self.until(self.tab, "document.querySelector('.card').dataset.uploading === '1'")
            self.press(self.button("Mark done"))
            self.until(self.tab, "/still uploading/.test(%s)" % self.SAID)
            self.assertEqual(self.store.get(self.KEY)["status"], "open")
            gate.set()
            self.until(self.tab, "!!document.querySelector('.frow')")
        self.js(self.button("Mark done") + ".click()")
        helpers.eventually(lambda: self.store.get(self.KEY)["status"] == "done")

    def test_mark_done_works_as_soon_as_the_board_has_the_file(self):
        self.make()
        self.open(self.KEY)
        (self.tmp / "a.txt").write_text("the file")
        self.js("(() => { const f = window.fetch; window.fetch = async (u, o) => { if (String(u).startsWith('/api/tasks?') && !window.__go) await new Promise(r => setTimeout(r, 4000)); return f(u, o); }; return 1; })()")
        self.choose(".attach input[type=file]", self.tmp / "a.txt")
        self.until(self.tab, "document.getElementById('toast').textContent.startsWith('Uploaded')")
        self.press(self.button("Mark done"))                 # the list is still being read again
        helpers.eventually(lambda: self.store.get(self.KEY)["status"] == "done")

    def test_a_file_the_board_has_is_not_called_not_uploaded(self):
        self.make()
        self.open(self.KEY)
        (self.tmp / "a.txt").write_text("the file")
        self.js("(() => { const f = window.fetch; window.fetch = (u, o) => String(u).startsWith('/api/tasks?') && (window.__n = (window.__n || 0) + 1) < 3 ? Promise.reject(new TypeError('offline')) : f(u, o); return 1; })()")
        self.choose(".attach input[type=file]", self.tmp / "a.txt")
        self.until(self.tab, "window.__n >= 1 && !!document.querySelector('.frow')")
        self.assertFalse(self.js("!!document.querySelector('.uprow')"))

    def test_an_upload_cancelled_before_its_turn_does_not_hold_the_card_open(self):
        self.make()
        self.open(self.KEY)
        for n in ("a.txt", "b.txt"):
            (self.tmp / n).write_text("file " + n)
        gate = threading.Event()
        self.addCleanup(gate.set)
        real = self.store.ingest
        with mock.patch.object(self.store, "ingest", lambda *a, **kw: (gate.wait(20), real(*a, **kw))[1]):
            self.choose(".attach input[type=file]", self.tmp / "a.txt", self.tmp / "b.txt")
            self.until(self.tab, "document.querySelector('.card').dataset.uploading === '2'")
            self.js("document.querySelectorAll('.uprow button')[1].click()")
            gate.set()
            self.until(self.tab, "!!document.querySelector('.frow')")
        self.press(self.button("Mark done"))
        helpers.eventually(lambda: self.store.get(self.KEY)["status"] == "done")
        self.assertEqual([f["name"] for f in self.store.list_files(self.KEY)], ["a.txt"])

    def test_a_file_the_board_will_not_take_says_why_and_stores_nothing(self):
        self.make()
        self.srv.app.max_upload = 1000
        self.open(self.KEY)
        (self.tmp / "big.bin").write_bytes(b"x" * 5000)
        self.choose(".attach input[type=file]", self.tmp / "big.bin")
        self.until(self.tab, "!!document.querySelector('.uprow .err')")
        self.assertEqual(self.js("document.querySelector('.uprow .err').textContent"), "Not uploaded: big.bin is 5.0 KB; the limit is 1.0 KB.")
        self.press(self.button("Mark done"))
        self.until(self.tab, "/a file was not uploaded .big.bin./.test(%s)" % self.SAID)
        self.assertEqual((self.store.list_files(self.KEY), self.store.get(self.KEY)["status"]), ([], "open"))
        self.make(why="the agent wrote more")                      # the card is drawn again: the file is still said
        self.until(self.tab, "/the agent wrote more/.test(document.querySelector('.card').textContent) && document.querySelectorAll('.uprow').length === 1")
        (self.tmp / "small.txt").write_text("ok")                  # another file that is taken does not make this one arrive
        self.choose(".attach input[type=file]", self.tmp / "big.bin", self.tmp / "small.txt")
        self.until(self.tab, "!!document.querySelector('.frow') && document.querySelectorAll('.uprow').length === 2")
        self.press(self.button("Mark done"))
        self.until(self.tab, "/a file was not uploaded/.test(%s)" % self.SAID)
        self.assertEqual(self.store.get(self.KEY)["status"], "open")
        self.press(self.button("Mark done"))
        helpers.eventually(lambda: self.store.get(self.KEY)["status"] == "done")

    def test_a_file_that_failed_off_air_is_not_named_on_air(self):
        self.make([{"text": "Ring them", "link": "tel:+447700900123"}])
        self.srv.app.max_upload = 1000
        self.open(self.KEY, WordsAndDoneTests.ASKED)
        (self.tmp / "salary-sam.bin").write_bytes(b"x" * 5000)
        self.choose(".attach input[type=file]", self.tmp / "salary-sam.bin")
        self.until(self.tab, "!!document.querySelector('.uprow .err')")
        self.press(self.button("Mark done"))
        self.until(self.tab, "/was not uploaded .salary-sam.bin./.test(%s)" % self.SAID)
        self.on_air()
        self.until(self.tab, "document.querySelectorAll('.uprow .err').length === 1")
        self.assertNotIn("salary", self.js("document.body.innerText"))
        self.assertIn("Call (number hidden on stream)", self.js("document.querySelector('.card').innerText"))
        self.on_air(off=True)
        self.until(self.tab, "/salary-sam.bin/.test((document.querySelector('.uprow') || {}).textContent)")

    def hold_uploads(self):
        """An upload waits in the page, at the question how large a file may be, until window.__go()."""
        self.js("""(() => { const real = window.fetch, held = []; window.__go = () => held.splice(0).forEach(f => f());
          window.fetch = (u, o) => String(u) === '/api/config' ? new Promise(r => held.push(() => r(real(u, o)))) : real(u, o); return true; })()""")

    def test_a_file_on_its_way_when_streaming_starts_holds_the_card_open_and_is_not_named(self):
        for size, end in ((5000, "document.querySelectorAll('.uprow .err').length === 1"), (10, "/Uploaded a file/.test(document.getElementById('toast').textContent)")):
            with self.subTest(size):
                self.make(key="t/%d" % size)
                self.srv.app.max_upload = 1000
                self.open("t/%d" % size, WordsAndDoneTests.ASKED)
                self.hold_uploads()
                (self.tmp / "salary-sam.bin").write_bytes(b"x" * size)
                self.choose(".attach input[type=file]", self.tmp / "salary-sam.bin")
                self.on_air()
                self.until(self.tab, "document.querySelectorAll('.uprow progress').length === 1 && /^A file/.test(document.querySelector('.uprow').textContent)")
                self.press(self.button("Mark done"))
                self.until(self.tab, "/a file is still uploading/.test(%s)" % self.SAID)
                self.assertEqual(self.store.get("t/%d" % size)["status"], "open")
                self.js("window.__go(), 1")
                self.until(self.tab, end)
                self.until(self.tab, "document.querySelector('.not-closed').hidden")
                if size == 5000:
                    self.assertNotIn("salary", self.js("document.body.innerText"))
                    self.press(self.button("Mark done"))
                    self.until(self.tab, "/was not uploaded .A file./.test(%s)" % self.SAID)
                self.on_air(off=True)                              # the browser remembers it: the next one starts off air

    def test_a_failed_file_goes_with_its_step_and_its_reason_goes_with_it(self):
        want = {"text": "Your export", "upload": True}
        self.make([want])
        self.srv.app.max_upload = 1000
        self.open(self.KEY, WordsAndDoneTests.ASKED)
        (self.tmp / "big.bin").write_bytes(b"x" * 5000)
        self.choose(".attach[data-step='0'] input[type=file]", self.tmp / "big.bin")
        self.until(self.tab, "!!document.querySelector('.attach[data-step=\"0\"] .uprow .err')")
        self.make([{"text": "Another file", "upload": True}, want])
        self.until(self.tab, "!!document.querySelector('.attach[data-step=\"1\"] .uprow .err') && document.querySelectorAll('.uprow').length === 1")
        self.make(["Something else"])                              # its step has gone: with the files of the task
        self.until(self.tab, "!!document.querySelector('.attach[data-step=\"\"] .uprow .err') && document.querySelectorAll('.uprow').length === 1")
        self.press(self.button("Mark done"))
        self.until(self.tab, "/a file was not uploaded .big.bin./.test(%s)" % self.SAID)
        self.js("document.querySelector('.uprow button').click(), 1")
        self.until(self.tab, "document.querySelector('.not-closed').hidden && !document.querySelector('.uprow')")

    def test_a_file_attached_again_after_its_step_changed_is_not_called_missing(self):
        for i, steps in enumerate(([{"text": "Your export, as CSV", "upload": True}], [{"text": "Another file", "upload": True}, {"text": "Your export", "upload": True}])):
            with self.subTest(i):
                key = "t/%d" % i
                self.make([{"text": "Your export", "upload": True}], key=key)
                self.srv.app.max_upload = 1000
                self.open(key, WordsAndDoneTests.ASKED)
                (self.tmp / "big.bin").write_bytes(b"x" * 5000)
                self.choose(".attach[data-step='0'] input[type=file]", self.tmp / "big.bin")
                self.until(self.tab, "!!document.querySelector('.uprow .err')")
                self.make(steps, key=key)
                self.until(self.tab, "document.querySelector('.card').textContent.includes(%s) && !!document.querySelector('.uprow .err')" % json.dumps(steps[0]["text"]))
                (self.tmp / "big.bin").write_bytes(b"x" * 10)
                self.choose(".attach[data-step='%d'] input[type=file]" % i, self.tmp / "big.bin")
                self.until(self.tab, "!!document.querySelector('.frow') && !document.querySelector('.uprow')")
                self.press(self.button("Mark done"))
                helpers.eventually(lambda: self.store.get(key)["status"] == "done")

    def test_an_upload_can_be_cancelled_on_the_card_that_was_drawn_again(self):
        self.make()
        self.open(self.KEY, WordsAndDoneTests.ASKED)
        self.hold_uploads()
        (self.tmp / "a.txt").write_text("x")
        self.choose(".attach input[type=file]", self.tmp / "a.txt")
        self.on_air()
        self.until(self.tab, "document.querySelectorAll('.uprow progress').length === 1")
        self.js("document.querySelector('.uprow button').click(), window.__go(), 1")
        self.until(self.tab, "!document.querySelector('.uprow')")
        self.press(self.button("Mark done"))
        helpers.eventually(lambda: self.store.get(self.KEY)["status"] == "done")
        self.assertEqual(self.store.list_files(self.KEY), [])

    def test_after_a_restart_he_signs_in_once_and_the_file_and_the_note_he_was_on_go_through(self):
        auth.store_passphrase("a long enough passphrase")
        self.make()
        self.open(self.KEY)
        self.srv.app.sessions = auth.Sessions(generation=auth.generation)      # what a restart does: no session, a new form token
        self.srv.app.token = "another-token-after-the-restart"
        sent = []
        real = self.store.ingest
        p = mock.patch.object(self.store, "ingest", lambda *a, **kw: (sent.append(kw["name"]), real(*a, **kw))[1])
        p.start()
        self.addCleanup(p.stop)
        self.js("document.querySelector('.note textarea').value = 'typed before the restart'")
        (self.tmp / "a.txt").write_text("the file")
        self.choose(".attach input[type=file]", self.tmp / "a.txt")
        self.until(self.tab, "document.getElementById('signin').open")
        self.assertEqual(self.store.list_files(self.KEY), [])
        self.type_in("#signin-pass", "not the passphrase")
        self.js("document.getElementById('signin-form').requestSubmit()")
        self.until(self.tab, "!document.getElementById('signin-err').hidden")
        self.js("document.getElementById('signin-pass').value = 'a long enough passphrase'; document.getElementById('signin-form').requestSubmit()")
        self.until(self.tab, "!!document.querySelector('.frow')")
        self.assertEqual([f["name"] for f in self.store.list_files(self.KEY)], ["a.txt"])
        self.assertEqual(sent, ["a.txt"])
        self.js(self.button("Mark done") + ".click()")
        helpers.eventually(lambda: self.store.get(self.KEY)["status"] == "done")
        self.assertEqual(self.store.get(self.KEY)["note"], "typed before the restart")


class EmptyBoardTests(CardCase):
    def test_the_first_screen_of_a_new_board_reads_as_it_is_written(self):
        self.make(key="t/old")
        self.store.set_status("t/old", "done", actor="founder")          # a board that never had a task: test_connect_first_e2e.py
        self.open(ready="/All clear/.test(document.body.innerText)")
        self.assertEqual(self.js("[...document.querySelectorAll('*')].filter(e => !e.children.length && /\\bnull\\b|undefined/.test(e.textContent) "
                                 "&& !e.matches('script, style')).length + (/null|undefined/.test(document.body.innerText) ? 1 : 0)"), 0)
        self.assertIn("New tasks from the agents land here.", self.js("document.body.innerText"))


class CallTimeTests(CardCase):
    """A ring task is in To do only in its call time, UK time, whatever the clock of the phone says."""

    def shown(self, at, windows, tz="America/New_York"):
        self.make(key="t/ring", title="Ring the hall", call_windows=windows)
        self.make(key="t/other", title="Another")
        self.tab = self.new_tab("about:blank")
        self.tab.call("Page.enable")
        self.tab.call("Emulation.setTimezoneOverride", timezoneId=tz)
        self.tab.call("Page.addScriptToEvaluateOnNewDocument", source=CLOCK % json.dumps(at) + "localStorage.setItem('ftask_session', %s);"
                      % json.dumps(self.srv.app.sessions.create()))
        self.tab.call("Page.navigate", url=f"http://localhost:{self.bport}/")
        self.until(self.tab, "document.readyState === 'complete' && /Another/.test(document.getElementById('list').textContent)")
        return self.js("document.getElementById('list').textContent.includes('Ring the hall')")

    def test_only_inside_the_window_in_uk_time_summer_and_winter(self):
        for at, inside in (("2027-01-13T09:59:00Z", False), ("2027-01-13T10:00:30Z", True), ("2027-01-13T11:59:00Z", True),
                           ("2027-01-13T12:00:00Z", False),
                           ("2027-07-14T08:59:00Z", False), ("2027-07-14T09:00:30Z", True), ("2027-07-14T11:00:00Z", False)):
            with self.subTest(at):
                self.assertEqual(self.shown(at, ["10:00-12:00"]), inside)

    def test_a_dated_window_is_that_day_only(self):
        for at, inside in (("2027-01-13T10:30:00Z", False), ("2027-01-14T10:30:00Z", True), ("2027-01-15T10:30:00Z", False)):
            with self.subTest(at):
                self.assertEqual(self.shown(at, ["2027-01-14 10:00-12:00"]), inside)


if __name__ == "__main__":
    unittest.main()
