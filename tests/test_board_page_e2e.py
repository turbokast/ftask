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

    def kinds(self, *wanted):
        return [e["kind"] for e in self.store.task_events(self.KEY) if e["actor"] == "founder" and e["kind"] in wanted]


class WordsAndDoneTests(CardCase):
    """An agent hears of a card when he closes it (notify-on = close), so whatever he wrote has to be there by then."""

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

    def on_air(self):
        self.js("document.documentElement.hasAttribute('data-stream') || document.dispatchEvent(new KeyboardEvent('keydown', "
                "{altKey: true, shiftKey: true, code: 'KeyS', key: 'S', bubbles: true})), 1")
        self.until(self.tab, "document.documentElement.hasAttribute('data-stream') && /Add to the note/.test((document.querySelector('.note label') || {}).textContent)")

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
        self.assertEqual(self.store.get(self.KEY)["note"], "ring first\n, then pay")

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
        self.until(self.tab, "/a file was not uploaded/.test(%s)" % self.SAID)
        self.assertEqual((self.store.list_files(self.KEY), self.store.get(self.KEY)["status"]), ([], "open"))
        (self.tmp / "small.txt").write_text("ok")                  # another file that is taken does not make this one arrive
        self.choose(".attach input[type=file]", self.tmp / "big.bin", self.tmp / "small.txt")
        self.until(self.tab, "!!document.querySelector('.frow') && document.querySelectorAll('.uprow').length === 2")
        self.press(self.button("Mark done"))
        self.until(self.tab, "/a file was not uploaded/.test(%s)" % self.SAID)
        self.assertEqual(self.store.get(self.KEY)["status"], "open")
        self.press(self.button("Mark done"))
        helpers.eventually(lambda: self.store.get(self.KEY)["status"] == "done")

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
