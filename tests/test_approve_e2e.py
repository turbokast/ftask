"""The approve step in a real headless Chrome on its own debugging port (never the agent browser on 9222/9223): the to and
subject lines, the editable text, the three buttons, what each one stores, Undo, the stale note, a closed task and streaming mode.
Skipped when Chrome is not installed."""
import hashlib
import json
import threading
import unittest

import helpers  # noqa: F401
from ftask import server
from chromecase import CHROME, ChromeCase

TEXT = "Hi Sam,\n\nWe can start on Monday 14 December.\n\nBest wishes,\nAlex"


def sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@unittest.skipUnless(CHROME, "Chrome is not installed")
class ApproveUiCase(ChromeCase):
    def setUp(self):
        super().setUp()
        self.srv = server.make_server(self.db, "127.0.0.1", 0)
        self.srv.quiet = True
        self.bport = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (self.srv.shutdown(), self.srv.server_close()))
        self.store = self.srv.app.store
        self.session = self.srv.app.sessions.create()
        self.task = self.make()
        self.tab = None

    def step(self, **kw):
        d = {"text": "Approve this email to Sam", "value": TEXT, "approve": True, "to": "sam@example.com", "subject": "The pilot"}
        d.update(kw)
        return d

    def make(self, **kw):
        d = {"project": "Studio", "title": "Approve the reply", "key": "t/mail", "steps": ["Read the brief", self.step()]}
        d.update(kw)
        return self.store.upsert(d, actor="agent")["task"]

    def open_board(self, query="", ready="document.querySelectorAll('li.approve-step').length === 1", task="t/mail"):
        if task and "task=" not in query:   # the list holds short rows; a task's steps are on its own page
            query += ("&" if "#" in query else "#") + "task=" + task
        self.tab = self.new_tab("about:blank")
        self.tab.call("Page.enable")
        self.tab.call("Page.addScriptToEvaluateOnNewDocument", source=f"localStorage.setItem('ftask_session', {json.dumps(self.session)});")
        self.tab.call("Page.navigate", url=f"http://localhost:{self.bport}/{query}")
        self.until(self.tab, "document.readyState==='complete' && " + ready)

    def js(self, expr):
        return self.ev(self.tab, expr)

    def click(self, label):
        self.js("(() => { const b = [...document.querySelectorAll('li.approve-step button')].find(b => b.textContent.trim() === %s); b.click(); return true; })()" % json.dumps(label))

    def state(self):
        return self.js("document.querySelector('li.approve-step .ap-state').textContent")

    def decision(self):
        return self.store.get("t/mail")["answers"].get(1)

    def type_text(self, text):
        self.js("(() => { const t = document.querySelector('li.approve-step textarea'); t.value = %s; t.dispatchEvent(new Event('input')); return true; })()" % json.dumps(text))


class ShapeTests(ApproveUiCase):
    def test_shows_to_subject_text_and_three_buttons(self):
        self.open_board()
        self.assertEqual(self.js("[...document.querySelectorAll('li.approve-step .ap-meta')].map(e => e.textContent)"),
                         ["To: sam@example.com", "Subject: The pilot"])
        self.assertEqual(self.js("document.querySelector('li.approve-step textarea').value"), TEXT)
        self.assertEqual(self.js("[...document.querySelectorAll('li.approve-step .ap-actions button')].map(b => b.textContent)"),
                         ["Approve as written", "Approve my changes", "Do not send"])
        self.assertFalse(self.js("document.querySelector('li.approve-step textarea').readOnly"))
        font = self.js("(() => { const t = getComputedStyle(document.querySelector('li.approve-step textarea')); "
                       "return [t.fontFamily, getComputedStyle(document.querySelector('.card .why, .card h3')).fontFamily]; })()")
        self.assertNotIn("mono", font[0].lower())   # not monospace
        # "Approve my changes" only while the box differs from the original
        changed = "document.querySelector('li.approve-step .ap-actions button:nth-child(2)').disabled"
        self.assertTrue(self.js(changed))
        self.type_text(TEXT + " P.S.")
        self.assertFalse(self.js(changed))
        self.type_text(TEXT)
        self.assertTrue(self.js(changed))

    def test_nothing_is_stored_before_a_click(self):
        self.open_board()
        self.type_text("my edit")
        self.assertEqual(self.store.get("t/mail")["answers"], {})
        self.assertEqual(self.js("document.querySelector('li.approve-step').classList.contains('is-done')"), False)


LONG = "\n\n".join("Paragraph %d of an email that is long enough to need more than nine lines in the box." % n for n in range(1, 13))
FITS = "(() => { const t = document.querySelector('li.approve-step textarea'); return t.clientHeight > 0 && t.scrollHeight <= t.clientHeight + 2; })()"


class FitTests(ApproveUiCase):
    """They approve what they can read: the box shows the whole text, with no scrolling inside it."""

    def make(self, **kw):
        return super().make(steps=["Read the brief", self.step(value=LONG)], **kw)

    def height(self):
        return self.js("document.querySelector('li.approve-step textarea').clientHeight")

    def test_a_long_text_shows_in_full(self):
        self.open_board()
        self.until(self.tab, FITS)
        self.assertGreater(self.height(), 300)

    def test_the_box_grows_while_typing_and_never_shrinks(self):
        self.open_board()
        self.until(self.tab, FITS)
        # The box is measured again when its typeface arrives or its width changes: on a slow computer that can still be to come.
        self.js("document.fonts.load('1rem \"Mona Sans\"').then(() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(() => r(true)))))")
        before = self.height()
        self.type_text(LONG + "\n\nOne more paragraph.\n\nAnd another.")
        self.until(self.tab, FITS)
        self.assertGreater(self.height(), before)
        self.type_text("Short now.")
        self.assertGreaterEqual(self.height(), before)

    def test_the_approved_text_shows_in_full_after_a_reload(self):
        self.open_board()
        self.click("Approve as written")
        self.until(self.tab, "document.querySelector('li.approve-step').dataset.mode === 'decided'")
        self.open_board()
        self.until(self.tab, FITS)

    def test_a_short_text_keeps_a_sensible_box(self):
        self.store.upsert({"project": "Studio", "title": "Approve the reply", "key": "t/mail", "steps": ["Read the brief", self.step(value="Yes.")]}, actor="agent")
        self.open_board()
        self.until(self.tab, FITS)
        self.assertGreaterEqual(self.height(), 100)


class DecisionTests(ApproveUiCase):
    def test_approve_as_written(self):
        self.open_board()
        self.click("Approve as written")
        self.until(self.tab, "document.querySelector('li.approve-step').dataset.mode === 'decided'")
        self.assertRegex(self.state(), r"^Approved as written, .+Undo$")
        a = self.decision()
        self.assertEqual((a["decision"], a["text"], a["sha256"]), ("as_written", TEXT, sha(TEXT)))
        self.assertTrue(self.js("document.querySelector('li.approve-step').classList.contains('is-done')"))
        self.assertTrue(self.js("document.querySelector('li.approve-step .ap-actions').hidden"))
        self.assertTrue(self.js("document.querySelector('li.approve-step textarea').readOnly"))
        ev = [e for e in self.store.task_events("t/mail") if e["kind"] == "answer"]
        self.assertEqual((len(ev), ev[0]["actor"], ev[0]["detail"]["via"]), (1, "founder", "ui-session"))

    def test_approve_my_changes_stores_the_edited_text_and_never_touches_the_original(self):
        self.open_board()
        mine = "Hi Sam,\n\nTuesday 15th works better for us.\nAlex"
        self.type_text(mine)
        self.click("Approve my changes")
        self.until(self.tab, "document.querySelector('li.approve-step').dataset.mode === 'decided'")
        self.assertRegex(self.state(), r"^Approved with your changes, ")
        a = self.decision()
        self.assertEqual((a["decision"], a["text"], a["sha256"]), ("changed", mine, sha(mine)))
        self.assertEqual(self.store.get("t/mail")["steps"][1]["value"], TEXT)
        self.assertEqual(self.js("document.querySelector('li.approve-step textarea').value"), mine)

    def test_do_not_send(self):
        self.open_board()
        self.click("Do not send")
        self.until(self.tab, "document.querySelector('li.approve-step').dataset.mode === 'decided'")
        self.assertRegex(self.state(), r"^Not to be sent, ")
        self.assertEqual((self.decision()["decision"], self.decision()["text"]), ("refused", None))

    def test_undo_brings_the_buttons_back_with_his_text_still_in_the_box(self):
        self.open_board()
        self.type_text("edited")
        self.click("Approve my changes")
        self.until(self.tab, "document.querySelector('li.approve-step').dataset.mode === 'decided'")
        self.click("Undo")
        self.until(self.tab, "document.querySelector('li.approve-step').dataset.mode === 'pending'")
        self.assertEqual(self.store.get("t/mail")["answers"], {})
        self.assertFalse(self.js("document.querySelector('li.approve-step .ap-actions').hidden"))
        self.assertFalse(self.js("document.querySelector('li.approve-step textarea').readOnly"))
        self.until(self.tab, "document.querySelector('li.approve-step textarea').value === 'edited'")
        self.assertIn(TEXT, self.js("document.querySelector('.ap-orig:not([hidden]) pre').textContent"))
        self.assertEqual(self.store.get("t/mail")["steps_done"], [])

    def test_a_decision_made_elsewhere_shows_after_a_reload(self):
        self.store.set_approval("t/mail", 1, "as_written", actor="founder")
        self.open_board(ready="!!document.querySelector('li.approve-step[data-mode=decided]')")
        self.assertRegex(self.state(), r"^Approved as written")

    def test_a_credential_in_an_edited_text_is_not_sent(self):
        self.open_board()
        self.type_text("my key sk_live_" + "a1b2c3d4e5f6g7h8i9j0k1l2m3n4")
        self.click("Approve my changes")
        self.until(self.tab, "document.querySelector('li.approve-step .ap-state').textContent.startsWith('Not saved')")
        self.assertEqual(self.store.get("t/mail")["answers"], {})


class StateTests(ApproveUiCase):
    def test_a_file_swapped_under_their_eyes_is_said_before_they_press(self):
        f = self.tmp / "invoice.pdf"
        f.write_text("first")
        self.store.attach_path("t/mail", str(f), by="a")
        self.open_board()
        f.write_text("another")
        self.store.attach_path("t/mail", str(f), by="a")
        self.until(self.tab, "document.querySelector('li.approve-step .ap-state').textContent.startsWith('The agent changed the files')")
        self.assertEqual(self.store.get("t/mail")["answers"], {})
        self.click("Approve as written")                       # they looked, and it goes through
        self.until(self.tab, "document.querySelector('li.approve-step').dataset.mode === 'decided'")
        f.write_text("a third")
        self.store.attach_path("t/mail", str(f), by="a")
        self.until(self.tab, "document.querySelector('li.approve-step').dataset.mode === 'pending'")
        self.assertIn("changed or removed a file", self.js("document.querySelector('li.approve-step .banner').textContent"))

    def test_the_agent_changing_the_text_shows_approve_again(self):
        self.store.set_approval("t/mail", 1, "as_written", actor="founder")
        self.make(steps=["Read the brief", self.step(value=TEXT + "\nP.S. one more thing")])
        self.open_board()
        self.assertEqual(self.js("document.querySelector('li.approve-step').dataset.mode"), "pending")
        banner = self.js("document.querySelector('li.approve-step .banner').textContent")
        self.assertEqual(banner, "The text or link changed after you approved it: approve again.")
        self.assertFalse(self.js("document.querySelector('li.approve-step .banner').hidden"))
        self.assertFalse(self.js("document.querySelector('li.approve-step .ap-actions').hidden"))
        self.click("Approve as written")
        self.until(self.tab, "document.querySelector('li.approve-step').dataset.mode === 'decided'")
        self.assertTrue(self.js("document.querySelector('li.approve-step .banner').hidden"))
        self.assertEqual(self.decision()["text"], TEXT + "\nP.S. one more thing")

    def test_an_unchanged_re_add_keeps_the_decision_on_screen(self):
        self.store.set_approval("t/mail", 1, "changed", "mine", actor="founder")
        self.make()
        self.open_board(ready="!!document.querySelector('li.approve-step[data-mode=decided]')")
        self.assertEqual(self.js("document.querySelector('li.approve-step textarea').value"), "mine")

    def test_a_closed_task_shows_the_state_but_no_buttons_and_no_undo(self):
        self.store.set_approval("t/mail", 1, "as_written", actor="founder")
        self.store.set_status("t/mail", "done", actor="founder")
        self.open_board("#view=done", ready="document.querySelector('li.approve-step') && document.querySelector('li.approve-step').dataset.mode === 'decided'")
        self.assertTrue(self.js("document.querySelector('li.approve-step .ap-actions').hidden"))
        self.assertRegex(self.state(), r"^Approved as written, [^U]*$")   # no Undo link
        self.assertEqual(self.js("document.querySelectorAll('li.approve-step .ap-state button').length"), 0)

    def test_a_card_being_edited_is_not_overwritten_by_a_refresh(self):
        self.open_board()
        self.type_text("half written")
        self.js("document.querySelector('li.approve-step textarea').focus(); true")
        self.js("Object.defineProperty(document, 'hidden', { value: false, configurable: true }); true")   # a background headless tab does not poll
        self.store.add_reply("t/mail", "an agent update", actor="agent")   # the page refreshes the card on the next poll
        self.until(self.tab, "!!document.querySelector('.msg.agent')", timeout=20)
        self.assertEqual(self.js("document.querySelector('li.approve-step textarea').value"), "half written")

    def test_on_air_the_text_is_hidden_and_there_are_no_buttons(self):
        self.open_board("?stream=1", ready="document.documentElement.hasAttribute('data-stream') && document.querySelectorAll('li.approve-step').length === 1")
        self.assertEqual(self.js("document.querySelectorAll('li.approve-step textarea, li.approve-step .ap-actions').length"), 0)
        page = self.js("document.body.innerText")
        for secret in ("We can start on Monday", "sam@example.com", "The pilot"):
            self.assertNotIn(secret, page)
        self.assertIn("Hidden on stream", self.js("document.querySelector('li.approve-step').textContent"))


class ChangedMeanwhileTests(ApproveUiCase):
    """The agent changes the step while the page is open (this background tab does not poll, so the page is out of date)."""
    NEW = "I authorise the payment."
    MODE = "document.querySelector('li.approve-step').dataset.mode"
    MOVED = "(() => { const m = document.querySelector('li.approve-step .ap-moved'); return m && !m.hidden ? m.textContent : ''; })()"
    READY = "!document.querySelector('li.approve-step .ap-actions button').disabled"   # the buttons rest a moment under a changed text
    META = "[...document.querySelectorAll('li.approve-step .ap-meta')].map(e => e.textContent)"

    def swap(self, **kw):
        self.make(steps=["Read the brief", self.step(**kw)])

    def test_a_swapped_text_is_not_approved_but_shown_with_a_note(self):
        self.open_board()
        self.swap(value=self.NEW, to="other@example.com")
        self.click("Approve as written")
        self.until(self.tab, self.MOVED + " !== ''")
        self.assertIsNone(self.decision())
        self.assertEqual(self.js("document.querySelector('li.approve-step textarea').value"), self.NEW)
        self.assertIn("To: other@example.com", self.js(self.META))
        self.assertEqual(self.js(self.MODE), "pending")
        self.assertFalse(self.js(self.READY))
        self.until(self.tab, self.READY)
        self.click("Approve as written")                          # read again: now it counts, and Undo starts clean
        self.until(self.tab, self.MODE + " === 'decided'")
        self.assertEqual(self.decision()["text"], self.NEW)
        self.click("Undo")
        self.until(self.tab, self.MODE + " === 'pending'")
        self.assertEqual(self.js(self.MOVED), "")

    def test_an_edit_survives_and_the_new_text_is_shown(self):
        self.open_board()
        self.type_text("My own words.")
        self.swap(value=self.NEW)
        self.click("Approve my changes")
        self.until(self.tab, self.MOVED + " !== ''")
        self.assertIsNone(self.decision())
        self.assertEqual(self.js("document.querySelector('li.approve-step textarea').value"), "My own words.")
        self.assertIn(self.NEW, self.js(self.MOVED))
        self.until(self.tab, self.READY)
        self.click("Approve my changes")
        self.until(self.tab, self.MODE + " === 'decided'")
        self.assertEqual(self.decision()["text"], "My own words.")

    def test_an_edit_for_one_email_never_lands_in_the_box_of_another(self):
        self.open_board()
        self.type_text("Dear Sam, my own words.")
        self.make(steps=["Read the brief", self.step(text="Approve this email to Bob", value="Hi Bob", to="bob@example.com"), self.step()])
        self.click("Approve my changes")
        self.until(self.tab, self.MOVED + " !== ''")
        self.assertEqual(self.js("document.querySelector('li.approve-step textarea').value"), "Hi Bob")
        self.assertEqual(self.js("[...document.querySelectorAll('li.approve-step textarea')].map(x => x.value)"), ["Hi Bob", "Dear Sam, my own words."])       # not lost: in the box of its own text, at the new place
        self.assertNotIn("Dear Sam, my own words.", self.js(self.MOVED))       # and only there
        self.assertEqual(self.store.get("t/mail")["answers"], {})

    GONE = "[...document.querySelectorAll('.step-gone')].map(e => e.textContent).join('|')"

    def test_an_edit_for_a_removed_step_is_shown_and_the_card_moves_on(self):
        self.open_board()
        self.type_text("My own words.")
        self.make(steps=["Read the brief"])
        self.click("Approve my changes")
        self.until(self.tab, "document.querySelectorAll('li.approve-step').length === 0")
        self.until(self.tab, "document.querySelectorAll('ol.steps > li:not(.step-gone)').length === 1")
        self.assertIn("My own words.", self.js(self.GONE))
        self.assertIn("Nothing was saved", self.js(self.GONE))
        self.js("document.querySelector('.step-gone button').click(); true")
        self.assertEqual(self.js(self.GONE), "")

    def test_an_edit_for_a_text_that_became_a_question_does_not_block_the_question(self):
        self.open_board()
        self.type_text("My own words.")
        self.make(steps=["Read the brief", {"text": "Send it at all?", "choices": ["Yes", "No"]}])
        self.click("Approve my changes")
        self.until(self.tab, "document.querySelectorAll('.choice').length === 2 && !document.querySelector('.choice').disabled")
        self.assertIn("My own words.", self.js(self.GONE))
        self.js("document.querySelector('.choice').click(); true")
        self.until(self.tab, "document.querySelector('.choice').getAttribute('aria-pressed') === 'true' && !document.querySelector('.choice').disabled")
        self.assertEqual(self.decision(), ["Yes"])
        self.assertIn("My own words.", self.js(self.GONE))          # until they say so

    def test_a_typed_answer_does_not_block_the_approval_that_replaced_the_question(self):
        q = {"project": "Studio", "title": "Q", "key": "t/q"}
        self.store.upsert(dict(q, steps=[{"text": "Send it?", "choices": ["Yes", "No"]}]), actor="agent")
        self.open_board(task="t/q", ready="document.querySelectorAll('.choice').length === 2")
        self.store.upsert(dict(q, steps=[self.step()]), actor="agent")
        self.js("(() => { const o = document.querySelector('.q-own input'); o.focus(); o.value = 'only half'; o.dispatchEvent(new Event('input')); "
                "o.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true })); return true; })()")
        self.until(self.tab, "document.querySelectorAll('li.approve-step').length === 1 && document.querySelectorAll('.q-own').length === 0")
        self.assertIn("only half", self.js(self.GONE))
        self.until(self.tab, self.READY)
        self.click("Approve as written")
        self.until(self.tab, self.MODE + " === 'decided'")
        self.assertEqual(self.store.get("t/q")["answers"][0]["text"], TEXT)

    def test_a_note_being_written_survives_a_step_that_went(self):
        self.open_board()
        self.js("(() => { const n = document.querySelector('.note textarea'); n.value = 'half a note'; return true; })()")
        self.type_text("My own words.")
        self.make(steps=["Read the brief"])
        self.click("Approve my changes")
        self.until(self.tab, self.GONE + " !== ''")
        import time
        time.sleep(0.5)
        self.assertIn("My own words.", self.js(self.GONE))
        self.assertEqual(self.js("document.querySelector('.note textarea').value"), "half a note")

    OWN = ("(() => { const o = document.querySelector('.q-own input'); o.value = %s; o.dispatchEvent(new Event('input')); "
           "o.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true })); return true; })()")

    def test_on_air_a_removed_or_replaced_question_moves_on_too(self):
        q = {"project": "Studio", "title": "Q", "key": "t/q"}
        ask = {"text": "Which ones?", "choices": ["Red", "Blue", "Green"], "multi": True}
        for steps, after in ((["Read"], "1"), (["Read", "Post it"], "2"), (["Read", dict(ask, choices=["Pink", "Grey"])], "2")):
            with self.subTest(steps=steps):
                self.store.upsert(dict(q, steps=["Read", ask]), actor="agent")
                tid = self.store.get("t/q")["id"]
                self.store.set_answer(tid, 1, ["Green"], actor="founder")
                self.open_board("?stream=1", task=None, ready="document.querySelectorAll('#list [data-id] a').length === 2")
                self.js("[...document.querySelectorAll('#list [data-id] a')].find(a => a.closest('[data-id]').textContent.includes('Q')).click(); true")
                self.until(self.tab, "document.querySelectorAll('.choice').length === 3")
                self.store.upsert(dict(q, steps=steps), actor="agent")
                self.js(self.OWN % json.dumps("and yellow"))
                self.until(self.tab, "!!document.querySelector('.ap-moved') && document.querySelectorAll('ol.steps > li').length === " + after)
                self.assertIn("and yellow", self.js("document.querySelector('.detail .card, .card').textContent + [...document.querySelectorAll('.q-own input')].map(x => x.value)"))
                self.assertEqual(self.store.get(tid)["answers"], {})

    def test_words_kept_from_an_earlier_change_are_still_there_when_the_step_goes(self):
        self.open_board()
        self.type_text("Dear Sam, my own words.")
        self.make(steps=["Read the brief", self.step(text="Approve this email to Bob", value="Hi Bob", to="bob@example.com")])
        self.click("Approve my changes")
        self.until(self.tab, self.MOVED + " !== '' && " + self.READY)
        self.make(steps=["Read the brief"])
        self.click("Approve as written")
        self.until(self.tab, self.GONE + " !== ''")
        self.assertIn("Dear Sam, my own words.", self.js(self.GONE))
        self.assertEqual(self.js("document.querySelectorAll('.step-gone').length"), 1)

    def test_words_kept_from_an_earlier_change_show_once_on_a_card_drawn_again(self):
        self.open_board()
        self.type_text("Dear Sam, my own words.")
        self.make(steps=["Read the brief", self.step(text="Approve this email to Bob", value="Hi Bob", to="bob@example.com")])
        self.click("Approve my changes")
        self.until(self.tab, self.MOVED + " !== '' && " + self.READY)
        self.js("document.activeElement.blur(); true")
        self.make(steps=["Read the brief", {"text": "Send it at all?", "choices": ["Yes", "No"]}])
        self.click("Approve as written")
        self.until(self.tab, self.GONE + " !== ''")
        self.assertEqual(self.js("document.querySelector('.card').textContent.split('Dear Sam, my own words.').length - 1"), 1)

    def test_words_typed_while_the_answer_was_saving_are_kept(self):
        q = {"project": "Studio", "title": "Q", "key": "t/q"}
        self.store.upsert(dict(q, steps=[{"text": "Send it?", "choices": ["Yes", "No"]}]), actor="agent")
        self.open_board(task="t/q", ready="document.querySelectorAll('.choice').length === 2")
        self.store.upsert(dict(q, steps=["Post it"]), actor="agent")
        self.js("(() => { const f = window.fetch; window.fetch = (u, o) => String(u).endsWith('/answer') ? new Promise(r => setTimeout(r, 600)).then(() => f(u, o)) : f(u, o); return true; })()")
        self.js(self.OWN % json.dumps("first"))
        self.js("document.querySelector('.q-own input').value = 'first and more'; true")
        self.until(self.tab, self.GONE + " !== ''")
        self.assertIn("first and more", self.js(self.GONE))

    def test_a_click_on_a_removed_step_says_so_even_with_nothing_typed(self):
        self.open_board()
        self.js("document.activeElement.blur(); true")             # as after a real click: nothing holds the card
        self.make(steps=["Read the brief"])
        self.click("Approve as written")
        self.until(self.tab, self.GONE + " !== ''", timeout=5)
        self.assertEqual(self.js("document.querySelectorAll('li.approve-step').length"), 0)

    def test_the_longest_text_can_be_approved_with_an_edit(self):
        text = "\u6587" * 199_990
        self.make(steps=["Read the brief", self.step(value=text)])
        self.open_board()
        self.type_text(text + "!")
        self.click("Approve my changes")
        self.until(self.tab, self.MODE + " === 'decided'")
        self.assertEqual(self.decision()["text"], text + "!")

    CARD = "(document.querySelector('.detail .card') || {textContent: ''}).textContent"
    SLOW = ("(() => { const f = window.fetch; window.fetch = (u, o) => /\\/(answer|approve)$/.test(String(u)) ? "
            "new Promise(r => setTimeout(r, 900)).then(() => f(u, o)) : f(u, o); return true; })()")

    def question(self, text="Send it?", choices=("Yes", "No")):
        self.store.upsert({"project": "Studio", "title": "Q", "key": "t/q", "steps": [{"text": text, "choices": list(choices)}]}, actor="agent")

    def go(self, key):
        self.js("location.hash = 'task=%s'; true" % self.store.get(key)["id"])
        title = json.dumps(self.store.get(key)["title"])
        self.until(self.tab, "(document.querySelector('.detail .card h3') || {}).textContent === " + title)

    def test_kept_words_stay_when_the_step_goes_without_a_click(self):
        for steps in (["Read the brief"], ["Read the brief", "Post it"]):
            with self.subTest(steps=steps):
                self.make()
                self.open_board()
                self.type_text("Dear Sam, my own words.")
                self.make(steps=["Read the brief", self.step(text="Approve this email to Bob", value="Hi Bob", to="bob@example.com")])
                self.click("Approve my changes")
                self.until(self.tab, self.MOVED + " !== '' && " + self.READY)
                self.make(steps=steps)                                              # only a refresh
                self.until(self.tab, "!document.querySelector('li.approve-step')")
                self.assertEqual(self.js(self.CARD + ".split('Dear Sam, my own words.').length - 1"), 1)

    def test_words_are_there_on_coming_back_after_leaving_while_it_saved(self):
        self.question()
        self.open_board()
        self.js(self.SLOW)
        self.type_text("Dear Sam, my own words.")
        self.make(steps=["Read the brief", self.step(value="Hi Sam, a new text")])
        self.click("Approve my changes")
        self.go("t/q")
        self.js("(() => { const o = document.querySelector('.q-own input'); o.value = 'maybe later'; o.dispatchEvent(new Event('input')); "
                "o.dispatchEvent(new Event('blur')); return true; })()")
        self.question(choices=("Now", "Never"))
        self.go("t/mail")
        self.until(self.tab, self.CARD + ".includes('Dear Sam, my own words.')")
        import time
        time.sleep(1.2)                                                             # the refused answer is back too
        self.go("t/q")
        self.until(self.tab, self.CARD + ".includes('maybe later')")
        self.assertEqual((self.store.get("t/mail")["answers"], self.store.get("t/q")["answers"]), ({}, {}))

    def open_on_air(self):
        self.open_board("?stream=1", task=None, ready="document.querySelectorAll('#list [data-id] a').length === 2")
        self.js("[...document.querySelectorAll('#list [data-id] a')].find(a => a.closest('[data-id]').textContent.includes('Q')).click(); true")
        self.until(self.tab, "document.querySelectorAll('.choice').length === 2")

    def test_on_air_an_answer_never_moves_into_another_question(self):
        self.question()
        self.open_on_air()
        self.question("Delete the account?", ("Keep", "Delete"))
        self.js(self.OWN % json.dumps("yes please"))
        self.until(self.tab, "document.querySelector('.q-text').textContent === 'Delete the account?'")
        self.assertEqual(self.js("document.querySelector('.q-own input').value"), "")
        self.assertIn("yes please", self.js("(document.querySelector('.ap-moved') || {}).textContent || ''"))                            # shown beside it

    def test_words_written_on_air_are_still_there_in_normal_mode_but_not_the_other_way(self):
        self.question()
        self.open_on_air()
        self.store.upsert({"project": "Studio", "title": "Q", "key": "t/q", "steps": ["Post it"]}, actor="agent")
        self.js(self.OWN % json.dumps("said on air"))
        self.until(self.tab, self.GONE + ".includes('said on air')")
        self.js("window.confirm = () => true; document.getElementById('stream-toggle').click(); true")
        self.until(self.tab, self.GONE + ".includes('said on air')")
        self.go("t/mail")
        self.type_text("Private words.")
        self.make(steps=["Read the brief"])
        self.click("Approve my changes")
        self.until(self.tab, self.GONE + ".includes('Private words.')")
        self.js("document.getElementById('stream-toggle').click(); true")
        self.until(self.tab, "document.documentElement.hasAttribute('data-stream') && " + self.CARD + " !== ''")
        self.assertNotIn("Private words.", self.js("document.body.textContent"))

    def test_leaving_while_an_answer_saves_makes_one_notice(self):
        self.question()
        self.open_board(task="t/q", ready="document.querySelectorAll('.choice').length === 2")
        self.js(self.SLOW)
        self.store.upsert({"project": "Studio", "title": "Q", "key": "t/q", "steps": ["Post it"]}, actor="agent")
        self.js("document.querySelector('.q-own input').focus(); true")
        self.js(self.OWN % json.dumps("mine"))
        self.js("document.querySelector('.q-own input').dispatchEvent(new Event('blur')); true")
        self.go("t/mail")
        import time
        time.sleep(1.8)
        self.go("t/q")
        self.until(self.tab, self.GONE + " !== ''")
        self.assertEqual(self.js("document.querySelectorAll('.step-gone').length"), 1)

    def test_a_refused_click_is_said_also_when_an_older_notice_is_there(self):
        second = self.step(text="Approve the other one", value="Other")
        self.make(steps=[self.step(), second])
        self.open_board(ready="document.querySelectorAll('li.approve-step').length === 2")
        self.type_text("My own words.")
        self.make(steps=["Post it", second])
        self.click("Approve my changes")
        self.until(self.tab, self.GONE + " !== '' && document.querySelectorAll('li.approve-step').length === 1 && " + self.READY)
        self.js("document.activeElement.blur(); true")
        self.make(steps=["Post it"])
        self.click("Approve as written")
        self.until(self.tab, "!document.getElementById('toast').hidden && document.getElementById('toast').textContent.includes('Nothing was saved')")
        self.assertEqual(self.store.get("t/mail")["answers"], {})

    def test_the_search_box_keeps_the_focus(self):
        self.open_board()
        self.tab.call("Emulation.setFocusEmulationEnabled", enabled=True)
        self.js(self.SLOW)
        self.type_text("My own words.")
        self.make(steps=["Read the brief"])
        self.click("Approve my changes")
        self.js("(() => { const x = document.createElement('input'); x.id = 'elsewhere'; document.body.append(x); x.focus(); return true; })()")
        self.until(self.tab, self.GONE + " !== ''")
        self.assertEqual(self.js("document.activeElement.id"), "elsewhere")

    def test_a_changed_question_says_so_also_when_another_save_is_running(self):
        """A list read while another save runs is dropped, so one read is not enough to have the changed question."""
        q = lambda *c: self.store.upsert({"project": "Studio", "title": "Q", "key": "t/q", "steps": ["Look first", {"text": "Keep it?", "choices": list(c)}]}, actor="agent")
        q("Yes", "No")
        self.open_board(task="t/q", ready="document.querySelectorAll('.choice').length === 2")
        self.js("(() => { const f = window.fetch; window.fetch = (u, o) => String(u).endsWith('/step') ? "
                "new Promise(r => setTimeout(r, 3000)).then(() => f(u, o)) : f(u, o); return true; })()")
        self.js("document.querySelector('.card input[data-index]').click(); true")
        q("No", "Yes")
        self.js("document.querySelector('.choice').click(); true")
        self.until(self.tab, "!!document.querySelector('.ap-moved')")
        self.assertEqual(self.js("document.querySelector('.choice').textContent"), "No")
        self.assertEqual(self.store.get("t/q")["answers"], {})

    def test_a_change_shows_although_the_title_has_the_focus(self):
        """Opening a task puts the focus on its title; that must not hold back what an agent changes afterwards."""
        self.open_board()
        self.tab.call("Emulation.setFocusEmulationEnabled", enabled=True)
        self.go("t/mail")
        self.js("document.querySelector('.detail .card h3').focus(); true")
        self.make(steps=["Read the brief", "Post it"])
        self.js("Object.defineProperty(document, 'hidden', { value: false, configurable: true }); true")
        self.until(self.tab, "!document.querySelector('li.approve-step')", timeout=20)
        self.assertTrue(self.js("document.activeElement.matches('.detail .card h3')"))

    def switch(self):
        self.js("window.confirm = () => true; document.getElementById('stream-toggle').click(); true")

    def test_words_in_the_answer_box_go_on_air_only_masked_when_the_mode_is_switched(self):
        """The shortcut switches the mode with the cursor still in the box: leaving the box saves it, in the mode it was written in.
        A saved answer is shown on air as the server masks it; one that was refused is not shown there at all."""
        for changed in (True, False):               # refused first: nothing is saved yet then
            with self.subTest(changed=changed):
                self.question(choices=("Yes", "No"))
                self.open_board(task="t/q", ready="document.querySelectorAll('.choice').length === 2")
                self.tab.call("Emulation.setFocusEmulationEnabled", enabled=True)
                self.js("(() => { const o = document.querySelector('.q-own input'); o.focus(); o.value = 'Private words, sam@example.com'; o.dispatchEvent(new Event('input')); return true; })()")
                if changed:
                    self.question("Another one?", ("Now", "Never"))
                self.js("document.dispatchEvent(new KeyboardEvent('keydown', { key: 'S', code: 'KeyS', altKey: true, shiftKey: true, bubbles: true })); true")
                self.until(self.tab, "document.documentElement.hasAttribute('data-stream') && " + self.CARD + " !== ''")
                import time
                time.sleep(1.5)
                self.assertNotIn("Private words" if changed else "sam@example.com", self.js("document.body.textContent + [...document.querySelectorAll('input')].map(x => x.value)"))
                self.assertEqual(self.store.get("t/q")["answers"], {} if changed else {0: ["Private words, sam@example.com"]})
                self.switch()
                self.until(self.tab, "!document.documentElement.hasAttribute('data-stream') && (" + self.CARD + " + [...document.querySelectorAll('.q-own input')].map(x => x.value)).includes('Private words, sam@example.com')")

    def test_an_edit_survives_switching_the_mode_while_it_saves(self):
        self.open_board()
        self.js(self.SLOW)
        self.type_text("My own words.")
        self.swap(value=self.NEW)
        self.click("Approve my changes")
        self.switch()
        self.until(self.tab, "document.documentElement.hasAttribute('data-stream') && " + self.CARD + " !== ''")
        import time
        time.sleep(1.5)
        self.assertNotIn("My own words.", self.js("document.body.textContent"))
        self.switch()
        self.until(self.tab, self.GONE + ".includes('My own words.')")
        self.assertEqual(self.store.get("t/mail")["answers"], {})

    # Holds every request that matches until window.release() is called; window.held counts them. So the mode is switched at
    # one known moment, however slow the computer is.
    HOLD = ("(() => { const f = window.fetch, gate = new Promise(r => { window.release = r; }); window.held = 0; "
            "window.fetch = (u, o) => /%s/.test(String(u)) ? (window.held++, gate.then(() => f(u, o))) : f(u, o); return true; })()")
    LISTS, ANSWERS = r"\/api\/tasks(\?|$)", r"\/answer$"

    def test_words_written_in_private_stay_off_air_when_the_mode_is_switched_after_the_refusal(self):
        self.open_board()
        self.js(self.HOLD % self.LISTS)
        self.type_text("Private words.")
        self.swap(value=self.NEW)
        self.click("Approve my changes")
        self.until(self.tab, "window.held > 0")                                     # refused, and reading the list again
        self.switch()
        self.js("window.release(); true")
        self.until(self.tab, "document.documentElement.hasAttribute('data-stream') && " + self.CARD + " !== ''")
        import time
        time.sleep(2)
        self.assertNotIn("Private words.", self.js("document.body.textContent + [...document.querySelectorAll('input, textarea')].map(x => x.value)"))
        self.switch()
        self.until(self.tab, self.GONE + ".includes('Private words.')")
        self.assertEqual(self.store.get("t/mail")["answers"], {})

    def test_words_written_on_air_show_at_once_when_the_mode_is_switched_after_the_refusal(self):
        self.question()
        self.open_on_air()
        self.js(self.HOLD % self.LISTS)
        self.question("Another one?", ("Now", "Never"))
        self.js(self.OWN % json.dumps("said on air"))
        self.until(self.tab, "window.held > 0")
        self.switch()
        self.js("window.release(); true")
        self.until(self.tab, "!document.documentElement.hasAttribute('data-stream') && " + self.GONE + ".includes('said on air')")
        self.assertEqual(self.js("document.querySelectorAll('.step-gone').length"), 1)
        self.assertEqual(self.store.get("t/q")["answers"], {})

    def test_words_sent_twice_make_one_notice_when_the_mode_is_switched(self):
        """Enter sends the words, and switching the mode leaves the box, which sends them again."""
        self.question()
        self.open_board(task="t/q", ready="document.querySelectorAll('.choice').length === 2")
        self.tab.call("Emulation.setFocusEmulationEnabled", enabled=True)
        self.js(self.HOLD % self.ANSWERS)
        self.question("Another one?", ("Now", "Never"))
        self.js("document.querySelector('.q-own input').focus(); true")
        self.js(self.OWN % json.dumps("mine"))
        self.switch()
        self.assertEqual(self.js("window.held"), 2)
        self.js("window.release(); true")
        self.until(self.tab, "document.documentElement.hasAttribute('data-stream') && " + self.CARD + " !== ''")
        import time
        time.sleep(1.5)
        self.assertNotIn("mine", self.js(self.GONE))
        self.switch()
        self.until(self.tab, self.GONE + ".includes('mine')")
        self.assertEqual(self.js("document.querySelectorAll('.step-gone').length"), 1)

    NO_LIST = ("(() => { const f = window.fetch; window.fetch = (u, o) => /\\/api\\/tasks(\\?|$)/.test(String(u)) ? "
               "Promise.reject(new TypeError('no connection')) : f(u, o); return true; })()")

    def test_a_refused_approval_says_not_saved_when_the_change_cannot_be_read(self):
        self.open_board()
        self.js(self.NO_LIST)
        self.type_text("My own words.")
        self.swap(value=self.NEW)
        self.click("Approve my changes")
        self.until(self.tab, "document.querySelector('li.approve-step .ap-state').textContent.startsWith('Not saved')")
        self.assertEqual(self.js("document.querySelector('li.approve-step textarea').value"), "My own words.")
        self.assertEqual(self.js(self.MOVED), "")
        self.assertTrue(self.js(self.READY))                                        # they can press again
        self.assertIsNone(self.decision())

    def test_a_refused_answer_says_not_saved_when_the_change_cannot_be_read(self):
        self.question()
        self.open_board(task="t/q", ready="document.querySelectorAll('.choice').length === 2")
        self.js(self.NO_LIST)
        self.question("Another one?", ("Now", "Never"))
        self.js(self.OWN % json.dumps("mine"))
        self.until(self.tab, "document.querySelector('.q-own .save-state').textContent === 'Not saved'")
        self.assertEqual(self.js("document.querySelector('.q-own input').value"), "mine")
        self.assertFalse(self.js("!!document.querySelector('.ap-moved') || document.querySelector('.choice').disabled"))
        self.assertEqual(self.store.get("t/q")["answers"], {})

    def test_a_refused_answer_says_so_when_the_task_has_left_the_list(self):
        self.question()
        self.open_board(task="t/q", ready="document.querySelectorAll('.choice').length === 2")
        self.js("""(() => { const f = window.fetch, id = document.querySelector('.detail .card').dataset.id;
            window.fetch = async (u, o) => { const r = await f(u, o); if (!/\\/api\\/tasks(\\?|$)/.test(String(u))) return r;
              const d = await r.json(); d.tasks = d.tasks.filter(t => t.id !== id); if (d.order) d.order = d.order.filter(x => x !== id);
              return new Response(JSON.stringify(d), { status: r.status, headers: r.headers }); }; return true; })()""")
        self.question("Another one?", ("Now", "Never"))
        self.js(self.OWN % json.dumps("mine"))
        self.until(self.tab, "document.getElementById('conn').textContent.startsWith('Could not save')")
        self.assertEqual(self.store.get("t/q")["answers"], {})

    BOB = dict(text="Approve this email to Bob", value="Hi Bob", to="bob@example.com")

    def two_changes(self):
        self.open_board()
        self.type_text("First words.")
        self.make(steps=["Read the brief", self.step(**self.BOB)])
        self.click("Approve my changes")
        self.until(self.tab, self.MOVED + ".includes('First words.') && " + self.READY)
        self.type_text("Second words.")

    def test_words_kept_from_two_changes_are_both_shown(self):
        self.two_changes()
        self.make(steps=["Read the brief", self.step(text="Approve this email to Cat", value="Hi Cat", to="cat@example.com")])
        self.click("Approve my changes")
        self.until(self.tab, self.MOVED + ".includes('Second words.')")
        self.assertIn("First words.", self.js(self.MOVED))
        self.assertFalse(self.js(self.READY))                                       # the new text rests, however often it is drawn

    def test_kept_words_and_new_ones_are_both_in_the_notice_when_the_step_goes(self):
        self.two_changes()
        self.make(steps=["Read the brief"])
        self.click("Approve my changes")
        self.until(self.tab, self.GONE + ".includes('Second words.')")
        self.assertIn("First words.", self.js(self.GONE))

    def test_an_edit_is_there_when_a_task_that_left_the_list_comes_back(self):
        self.question()
        self.open_board()
        self.js("""(() => { const f = window.fetch, id = document.querySelector('.detail .card').dataset.id; window.leave = true;
            window.fetch = async (u, o) => { const r = await f(u, o); if (!window.leave || !/\\/api\\/tasks(\\?|$)/.test(String(u))) return r;
              const d = await r.json(); d.tasks = d.tasks.filter(t => t.id !== id); if (d.order) d.order = d.order.filter(x => x !== id);
              return new Response(JSON.stringify(d), { status: r.status, headers: r.headers }); }; return true; })()""")
        self.type_text("My own words.")
        self.swap(value=self.NEW)
        self.click("Approve my changes")
        self.until(self.tab, "!!document.querySelector('.left-note')")       # the card stays, with their words, until they go on
        self.assertIn("My own words.", self.js("[...document.querySelectorAll('.detail .card textarea')].map(x => x.value).join() + " + self.CARD))
        for _ in range(8):                                # what is not saved is said once; the next press goes on
            if self.js("(document.querySelector('.detail .card h3') || {}).textContent") == "Q":
                break
            self.js("(b => b && b.click())(document.querySelector('.left-note button')); true")
            helpers.time.sleep(1)
        self.until(self.tab, "(document.querySelector('.detail .card h3') || {}).textContent === 'Q'")
        import time
        time.sleep(1)
        self.js("window.leave = false; true")
        self.make(title="Back again", steps=["Read the brief", self.step(value=self.NEW)])
        self.js("document.getElementById('stream-toggle').click(); window.confirm = () => true; true")
        self.until(self.tab, "document.documentElement.hasAttribute('data-stream') && " + self.CARD + " !== ''")
        self.js("document.getElementById('stream-toggle').click(); true")
        self.until(self.tab, "!document.documentElement.hasAttribute('data-stream') && " + self.CARD + " !== ''")
        self.go("t/mail")
        self.assertIn("My own words.", self.js(self.CARD))

    def test_dismiss_forgets_only_that_notice(self):
        self.question()
        self.make(steps=[self.step(), self.step(text="Approve the other one", value="Other")])
        self.open_board(ready="document.querySelectorAll('li.approve-step').length === 2")
        self.js("document.querySelectorAll('li.approve-step textarea').forEach((t, i) => { t.value = 'mine ' + i; t.dispatchEvent(new Event('input')); }); true")
        self.make(steps=["Post it"])
        self.js("[...document.querySelectorAll('li.approve-step button')].filter(b => b.textContent === 'Approve my changes').forEach(b => b.click()); true")
        self.until(self.tab, self.GONE + ".includes('mine 0') && " + self.GONE + ".includes('mine 1')")
        self.js("[...document.querySelectorAll('.step-gone')].find(e => e.textContent.includes('mine 0')).querySelector('button').click(); true")
        self.go("t/q"); self.go("t/mail")
        self.assertIn("mine 1", self.js(self.GONE))
        self.assertNotIn("mine 0", self.js(self.GONE))

    def test_words_kept_beside_a_question_on_air_are_there_in_normal_mode(self):
        self.question()
        self.open_on_air()
        self.question("Another one?", ("Now", "Never"))
        self.js(self.OWN % json.dumps("said on air"))
        self.until(self.tab, "(document.querySelector('.ap-moved') || {textContent: ''}).textContent.includes('said on air')")
        self.switch()
        self.until(self.tab, "!document.documentElement.hasAttribute('data-stream') && " + self.CARD + " !== ''")
        self.assertIn("said on air", self.js(self.CARD))

    def test_words_kept_beside_a_question_in_private_stay_off_air(self):
        self.question()
        self.open_board(task="t/q", ready="document.querySelectorAll('.choice').length === 2")
        self.question("Another one?", ("Now", "Never"))
        self.js(self.OWN % json.dumps("Private words"))
        self.until(self.tab, "(document.querySelector('.ap-moved') || {textContent: ''}).textContent.includes('Private words')")
        self.switch()
        self.until(self.tab, "document.documentElement.hasAttribute('data-stream') && " + self.CARD + " !== ''")
        self.assertNotIn("Private words", self.js("document.body.textContent"))

    def test_words_typed_while_an_approval_was_saving_are_kept(self):
        self.open_board()
        self.js(self.SLOW)
        self.type_text("first")
        self.swap(value=self.NEW)
        self.click("Approve my changes")
        self.type_text("first and more")
        self.until(self.tab, self.MOVED + " !== ''")
        self.assertEqual(self.js("document.querySelector('li.approve-step textarea').value"), "first and more")

    def test_a_refused_choice_shows_the_earlier_choice_again(self):
        self.question()
        self.store.set_answer(self.store.get("t/q")["id"], 0, ["Yes"], actor="founder")
        self.open_board(task="t/q", ready="document.querySelectorAll('.choice').length === 2")
        self.js(self.NO_LIST)
        self.question("Another one?", ("Now", "Never"))
        self.js("document.querySelectorAll('.choice')[1].click(); true")
        self.until(self.tab, "document.querySelector('.q-own .save-state').textContent === 'Not saved'")
        self.assertEqual(self.js("[...document.querySelectorAll('.choice')].map(b => b.getAttribute('aria-pressed')).join()"), "true,false")

    def test_words_kept_beside_a_text_go_once_it_is_decided(self):
        self.question()
        self.open_board()
        self.type_text("First words.")
        self.make(steps=["Read the brief", self.step(**self.BOB)])
        self.click("Approve my changes")
        self.until(self.tab, self.MOVED + ".includes('First words.') && " + self.READY)
        self.click("Approve as written")
        self.until(self.tab, self.MODE + " === 'decided'")
        self.make(steps=["Post it"])
        self.go("t/q"); self.js("document.dispatchEvent(new Event('visibilitychange')); Object.defineProperty(document, 'hidden', { value: false, configurable: true }); document.dispatchEvent(new Event('visibilitychange')); true")
        import time
        time.sleep(1)
        self.go("t/mail")
        self.assertEqual(self.js(self.GONE), "")

    def test_words_kept_beside_a_question_go_once_it_is_answered(self):
        self.question()
        self.open_board(task="t/q", ready="document.querySelectorAll('.choice').length === 2")
        self.question("Another one?", ("Now", "Never"))
        self.js(self.OWN % json.dumps("First words."))
        self.until(self.tab, self.CARD + ".includes('First words.')")
        self.assertTrue(self.js("document.querySelector('.choice').disabled"))
        self.until(self.tab, "!document.querySelector('.choice').disabled")
        self.js("document.querySelector('.choice').click(); true")
        self.until(self.tab, "document.querySelector('.choice').getAttribute('aria-pressed') === 'true' && !document.querySelector('.choice').disabled")
        self.go("t/mail")
        self.go("t/q")
        self.assertNotIn("First words.", self.js(self.CARD))

    def test_the_notice_says_whether_the_step_changed_or_went(self):
        self.question()
        for steps, says in ((["Read the brief"], "replaced or removed"), (["Read the brief", self.step(value=self.NEW)], "The agent changed")):
            with self.subTest(says=says):
                self.make()
                self.open_board()
                self.js(self.SLOW)
                self.type_text("My own words.")
                self.make(steps=steps)
                self.click("Approve my changes")
                self.go("t/q")
                import time
                time.sleep(1.8)
                self.go("t/mail")
                self.until(self.tab, self.GONE + ".includes('My own words.')")
                self.assertIn(says, self.js(self.GONE))

    # Notes in the page how long the first button under a changed step rested: from the moment `says` is on the card to the moment
    # the button can be pressed. Seen by a MutationObserver: a poll from here would be late, and timers in a hidden tab are slow.
    RESTED = """(() => { const says = %s, sel = %s; window.rest = {}; const look = () => { const r = window.rest, b = document.querySelector(sel);
        if (r.shown === undefined) { const m = document.querySelector('.ap-moved'); if (!m || m.hidden || !m.textContent.includes(says)) return; r.shown = performance.now(); }
        if (r.ready === undefined && b && !b.disabled) r.ready = performance.now(); };
        new MutationObserver(look).observe(document.body, { childList: true, subtree: true, attributes: true, characterData: true }); return true; })()"""
    AP_BUTTON, CHOICE = "li.approve-step .ap-actions button", ".choice"

    def watch_rest(self, says, button):
        self.js(self.RESTED % (json.dumps(says), json.dumps(button)))

    def assertRested(self):
        self.until(self.tab, "window.rest.ready !== undefined")
        self.assertGreater(self.js("window.rest.ready - window.rest.shown"), 1000)       # 1500 less the drawing on a busy machine; the fault gave 4-185

    def test_the_buttons_rest_under_a_new_text_also_when_words_were_typed(self):
        for name, step in (("another email", self.BOB), ("the same email", {"value": self.NEW})):      # words beside it, and back in the box
            with self.subTest(name):
                self.make()
                self.open_board()
                self.type_text("My own words.")
                self.make(steps=["Read the brief", self.step(**step)])
                self.watch_rest("", self.AP_BUTTON)
                self.click("Approve my changes")
                self.assertRested()

    def test_the_options_rest_under_a_new_question_also_when_words_were_typed(self):
        self.question()
        self.open_board(task="t/q", ready="document.querySelectorAll('.choice').length === 2")
        self.question("Another one?", ("Now", "Never"))
        self.watch_rest("My own words.", self.CHOICE)
        self.js(self.OWN % json.dumps("My own words."))
        self.assertRested()

    def test_the_buttons_rest_also_when_the_new_step_came_at_another_place(self):
        ask = {"text": "Pay 900?", "choices": ["Now", "Never"]}
        gone = "document.querySelector('.step-gone')"
        for name, after, button in (("fewer steps", [ask], self.CHOICE), ("more steps", ["Read", "Look", "Check", ask], self.CHOICE),
                                    ("an email, fewer", [self.step(**self.BOB)], self.AP_BUTTON), ("an email, more", ["Read", "Look", "Check", self.step(**self.BOB)], self.AP_BUTTON)):
            with self.subTest(name):
                self.make(steps=["Read", "Look", {"text": "Send it?", "choices": ["Yes", "No"]}])
                self.open_board(ready="document.querySelectorAll('.choice').length === 2")
                self.js("document.activeElement.blur(); true")
                self.make(steps=after)
                self.watch_rest("", button)
                self.js("document.querySelector('.choice').click(); true")
                self.until(self.tab, "!!" + gone)
                self.assertRested()
                self.assertEqual(self.store.get("t/mail")["answers"], {})

    def test_a_task_opened_for_the_first_time_does_not_rest(self):
        self.make(steps=["Read", {"text": "Send it?", "choices": ["Yes", "No"]}, self.step()])
        self.open_board(ready="document.querySelectorAll('.choice').length === 2")
        self.assertFalse(self.js("[...document.querySelectorAll('.choice, li.approve-step .ap-actions button')].every(b => b.disabled)"))
        self.assertFalse(self.js("document.querySelector('.choice').disabled"))
        self.assertTrue(self.js(self.READY))

    def test_an_own_answer_saved_during_the_rest_does_not_end_it(self):
        self.question()
        self.open_board(task="t/q", ready="document.querySelectorAll('.choice').length === 2")
        self.question("Another one?", ("Now", "Never"))
        self.watch_rest("", self.CHOICE)
        self.js("document.querySelectorAll('.choice')[1].click(); true")
        self.until(self.tab, "window.rest.shown !== undefined")
        self.js(self.OWN % json.dumps("Later"))
        self.until(self.tab, "document.querySelector('.q-own .save-state').textContent === 'Saved'")
        self.assertRested()
        self.assertEqual(self.store.get("t/q")["answers"], {0: ["Later"]})

    def test_an_edit_never_moves_into_another_text_with_the_same_wording(self):
        post = lambda v: {"text": "Approve this post", "value": v, "approve": True}
        for before, after in (("ABC", "BC"), ("A", "NA"), ("AB", "NAB")):       # removed, or a new one put above it
            with self.subTest(before=before, after=after):
                self.make(steps=[post("Post " + x) for x in before])
                self.open_board(ready="document.querySelectorAll('li.approve-step').length === %d" % len(before))
                self.type_text("Post A, my edit")
                self.make(steps=[post("Post " + x) for x in after])
                self.click("Approve my changes")
                self.until(self.tab, self.MOVED + (".includes('Post A, my edit')" if "A" not in after else " !== ''"))       # beside, when its own text went
                self.settles(lambda: self.js("[...document.querySelectorAll('li.approve-step textarea')].map(x => x.value)"), ["Post A, my edit" if x == "A" else "Post " + x for x in after])
                self.assertEqual("Post A, my edit" in self.js(self.MOVED), "A" not in after)
                self.assertEqual(self.store.get("t/mail")["answers"], {})

    def test_an_edit_never_moves_into_a_text_that_was_once_at_that_place(self):
        post = lambda v: {"text": "Approve this post", "value": v, "approve": True}
        self.make(steps=[post("Post A"), post("Post B")])
        self.open_board(ready="document.querySelectorAll('li.approve-step').length === 2")
        self.js("Object.defineProperty(document, 'hidden', { value: false, configurable: true }); document.activeElement.blur(); true")
        first = "document.querySelector('li.approve-step textarea').value"
        for order in ("BA", "AB"):
            self.make(steps=[post("Post " + x) for x in order])
            self.until(self.tab, first + " === 'Post " + order[0] + "'", timeout=20)
        self.type_text("Post A, my edit")
        self.make(steps=[post("Post B")])
        self.until(self.tab, self.READY)
        self.click("Approve my changes")
        self.until(self.tab, self.MOVED + ".includes('Post A, my edit')")
        self.assertEqual(self.js(first), "Post B")

    def test_kept_words_show_once_after_leaving_twice_while_it_saved(self):
        self.question()
        self.open_board()
        self.type_text("Dear Sam, my own words.")
        self.make(steps=["Read the brief", self.step(text="Approve this email to Bob", value="Hi Bob", to="bob@example.com")])
        self.click("Approve my changes")
        self.until(self.tab, self.MOVED + " !== '' && " + self.READY)
        self.js(self.SLOW.replace("900", "2500"))
        self.make(steps=["Read the brief"])
        self.click("Approve as written")
        import time
        self.go("t/q")
        self.go("t/mail")
        time.sleep(0.3)
        self.go("t/q")
        time.sleep(3.5)
        self.go("t/mail")
        self.until(self.tab, self.CARD + ".includes('Dear Sam, my own words.')")
        self.assertEqual(self.js(self.CARD + ".split('Dear Sam, my own words.').length - 1"), 1)

    def test_a_refresh_that_brings_a_new_text_says_so(self):
        self.open_board()
        self.swap(value=self.NEW)
        self.js("Object.defineProperty(document, 'hidden', { value: false, configurable: true }); true")   # now it polls
        self.until(self.tab, self.MOVED + " !== ''", timeout=20)
        self.assertEqual(self.js("document.querySelector('li.approve-step textarea').value"), self.NEW)

    def test_a_question_that_changed_is_asked_again(self):
        q = lambda text: self.store.upsert({"project": "Studio", "title": "Q", "key": "t/q", "steps": [{"text": text, "choices": ["Yes", "No"]}]}, actor="agent")
        q("Send the invoice?")
        self.open_board(task="t/q", ready="document.querySelectorAll('.choice').length === 2")
        q("Pay the invoice?")
        self.js("document.querySelector('.choice').click(); true")
        self.until(self.tab, "document.querySelector('.q-text').textContent === 'Pay the invoice?'")
        self.assertEqual(self.store.get("t/q")["answers"], {})
        self.assertIn("The agent changed this question", self.js("document.querySelector('.ap-moved').textContent"))
        self.until(self.tab, "!document.querySelector('.choice').disabled")
        self.js("document.querySelector('.choice').click(); true")
        self.until(self.tab, "document.querySelector('.choice').getAttribute('aria-pressed') === 'true' && !document.querySelector('.choice').disabled")
        self.assertEqual(self.store.get("t/q")["answers"], {0: ["Yes"]})
        self.until(self.tab, "!document.querySelector('.ap-moved')")

    def test_a_typed_answer_is_not_lost_when_the_question_changed(self):
        q = lambda text, value: self.store.upsert({"project": "Studio", "title": "Q", "key": "t/q", "steps": [{"text": text, "value": value, "choices": ["Yes", "No"]}]}, actor="agent")
        for text, where in (("Send the invoice?", "document.querySelector('.q-own input').value"), ("Pay the invoice?", "document.querySelector('.ap-moved').textContent")):
            q("Send the invoice?", "100")
            self.open_board(task="t/q", ready="document.querySelectorAll('.choice').length === 2")
            q(text, "900")
            self.js("(() => { const o = document.querySelector('.q-own input'); o.focus(); o.value = 'only half, after Friday'; o.dispatchEvent(new Event('input')); "
                    "o.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true })); return true; })()")
            self.until(self.tab, "!!document.querySelector('.ap-moved')")
            import time
            time.sleep(0.5)                                         # also after the page has read the list again
            self.assertIn("only half, after Friday", self.js(where))
            self.assertEqual(self.store.get("t/q")["answers"], {})

    def test_on_air_a_question_whose_choices_were_swapped_is_asked_again(self):
        q = lambda *c: self.store.upsert({"project": "Studio", "title": "Q", "key": "t/q", "steps": [{"text": "Keep it?", "choices": list(c)}]}, actor="agent")
        q("Yes", "No")
        tid = self.store.get("t/q")["id"]
        self.open_board("?stream=1", task=None, ready="document.querySelectorAll('#list [data-id] a').length === 2")
        q("No", "Yes")
        self.js("[...document.querySelectorAll('#list [data-id] a')].find(a => a.closest('[data-id]').textContent.includes('Q')).click(); true")
        self.until(self.tab, "document.querySelectorAll('.choice').length === 2")
        self.js("document.querySelector('.choice').click(); true")
        self.until(self.tab, "!!document.querySelector('.ap-moved')")
        self.assertEqual(self.store.get(tid)["answers"], {})


class DoneGuardTests(ApproveUiCase):
    def test_an_undecided_approve_step_counts_as_unanswered_when_pressing_done(self):
        self.open_board()
        self.js("window.__asked = []; window.confirm = m => { __asked.push(m); return false; }; true")
        self.js("[...document.querySelectorAll('.actions button')].find(b => b.textContent === 'Mark done').click(); true")
        asked = self.until(self.tab, "window.__asked.length && window.__asked")
        self.assertEqual(len(asked), 1)
        self.assertIn("Step 2 has no answer yet", asked[0])
        self.assertEqual(self.store.get("t/mail")["status"], "open")


if __name__ == "__main__":
    unittest.main()
